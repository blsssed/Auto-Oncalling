from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select

from super_ai.auth.rate_limit import LoginRateLimiter
from super_ai.auth.service import AuthError, AuthService, hash_token
from super_ai.auth.settings import AuthSettings, load_auth_settings
from super_ai.auth.sqlite import SQLiteAuthRepository
from super_ai.memory.database import create_memory_engine, create_memory_session_factory
from super_ai.memory.models import AuthSessionModel, UserModel

_PASSWORD = "correct horse battery staple"


@pytest.mark.asyncio
async def test_register_hashes_password_and_creates_revocable_session(
    migrated_database_url: str,
) -> None:
    engine = create_memory_engine(migrated_database_url)
    try:
        session_factory = create_memory_session_factory(engine)
        service = AuthService(SQLiteAuthRepository(session_factory))

        auth_result = await service.register(
            email="Timi@Example.COM",
            display_name="Timi",
            password="correct horse battery staple",
        )

        async with session_factory() as session:
            user_stmt = select(UserModel).where(UserModel.email == "timi@example.com")
            user_row = (
                await session.scalars(user_stmt)
            ).one()
            session_row = (
                await session.scalars(
                    select(AuthSessionModel).where(AuthSessionModel.user_id == auth_result.user.id)
                )
            ).one()
    finally:
        await engine.dispose()

    assert auth_result.user.email == "timi@example.com"
    assert auth_result.access_token
    assert auth_result.token_type == "bearer"
    assert user_row.password_hash != "correct horse battery staple"
    assert user_row.password_hash.startswith("$argon2")
    assert session_row.token_hash != auth_result.access_token
    assert len(session_row.token_hash) == 64
    assert session_row.revoked_at is None


@pytest.mark.asyncio
async def test_duplicate_email_and_invalid_login_fail_safely(migrated_database_url: str) -> None:
    engine = create_memory_engine(migrated_database_url)
    try:
        service = AuthService(SQLiteAuthRepository(create_memory_session_factory(engine)))
        await service.register(
            email="timi@example.com",
            display_name="Timi",
            password="correct horse battery staple",
        )

        with pytest.raises(AuthError) as duplicate_exc:
            await service.register(
                email="TIMI@example.com",
                display_name="Another Timi",
                password="correct horse battery staple",
            )
        with pytest.raises(AuthError) as invalid_exc:
            await service.login(email="timi@example.com", password="wrong password")
        with pytest.raises(AuthError) as unknown_exc:
            await service.login(email="nobody@example.com", password="wrong password")
    finally:
        await engine.dispose()

    assert duplicate_exc.value.code == "BUSINESS_CONFLICT"
    assert invalid_exc.value.code == "AUTH_INVALID_CREDENTIALS"
    assert unknown_exc.value.code == "AUTH_INVALID_CREDENTIALS"
    assert "password" not in str(invalid_exc.value).lower()


@pytest.mark.asyncio
async def test_token_validation_and_logout_revocation(migrated_database_url: str) -> None:
    engine = create_memory_engine(migrated_database_url)
    try:
        service = AuthService(SQLiteAuthRepository(create_memory_session_factory(engine)))
        auth_result = await service.register(
            email="timi@example.com",
            display_name="Timi",
            password="correct horse battery staple",
        )

        current_user = await service.authenticate_token(auth_result.access_token)
        await service.logout(auth_result.access_token)
        with pytest.raises(AuthError) as revoked_exc:
            await service.authenticate_token(auth_result.access_token)
    finally:
        await engine.dispose()

    assert current_user.id == auth_result.user.id
    assert revoked_exc.value.code == "AUTH_SESSION_REVOKED"


@pytest.mark.asyncio
async def test_session_absolute_expiry_rejects_and_revokes(
    migrated_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_memory_engine(migrated_database_url)
    try:
        repository = SQLiteAuthRepository(create_memory_session_factory(engine))
        service = AuthService(repository)
        now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
        monkeypatch.setattr("super_ai.auth.service._utc_now", lambda: now[0])

        result = await service.register(
            email="timi@example.com",
            display_name="Timi",
            password=_PASSWORD,
        )
        now[0] += timedelta(days=31)

        with pytest.raises(AuthError) as expired_exc:
            await service.authenticate_token(result.access_token)
        session = await repository.find_session_by_token_hash(hash_token(result.access_token))
        # 吊销后再次使用同一 token 走 revoked 分支，而不是重复报告过期。
        with pytest.raises(AuthError) as revoked_exc:
            await service.authenticate_token(result.access_token)
    finally:
        await engine.dispose()

    assert expired_exc.value.code == "AUTH_SESSION_EXPIRED"
    assert session is not None and session.revoked_at is not None
    assert revoked_exc.value.code == "AUTH_SESSION_REVOKED"


@pytest.mark.asyncio
async def test_session_idle_timeout_rejects_before_absolute_expiry(
    migrated_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_memory_engine(migrated_database_url)
    try:
        repository = SQLiteAuthRepository(create_memory_session_factory(engine))
        service = AuthService(repository)
        now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
        monkeypatch.setattr("super_ai.auth.service._utc_now", lambda: now[0])

        result = await service.register(
            email="timi@example.com",
            display_name="Timi",
            password=_PASSWORD,
        )
        # 空闲 7 天后过期，即使 30 天的绝对有效期尚未到。
        now[0] += timedelta(days=8)

        with pytest.raises(AuthError) as expired_exc:
            await service.authenticate_token(result.access_token)
        session = await repository.find_session_by_token_hash(hash_token(result.access_token))
    finally:
        await engine.dispose()

    assert expired_exc.value.code == "AUTH_SESSION_EXPIRED"
    assert session is not None and session.revoked_at is not None


@pytest.mark.asyncio
async def test_successful_authentication_touches_idle_baseline(
    migrated_database_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_memory_engine(migrated_database_url)
    try:
        repository = SQLiteAuthRepository(create_memory_session_factory(engine))
        service = AuthService(repository)
        now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
        monkeypatch.setattr("super_ai.auth.service._utc_now", lambda: now[0])

        result = await service.register(
            email="timi@example.com",
            display_name="Timi",
            password=_PASSWORD,
        )
        now[0] += timedelta(days=6)
        await service.authenticate_token(result.access_token)
        # 距离上次 touch 只有 6 天，虽然距创建已 12 天，仍应有效。
        now[0] += timedelta(days=6)
        user = await service.authenticate_token(result.access_token)
    finally:
        await engine.dispose()

    assert user.email == "timi@example.com"


@pytest.mark.asyncio
async def test_login_rate_limit_blocks_then_recovers_after_window(
    migrated_database_url: str,
) -> None:
    engine = create_memory_engine(migrated_database_url)
    now = [0.0]
    try:
        repository = SQLiteAuthRepository(create_memory_session_factory(engine))
        limiter = LoginRateLimiter(
            max_failures=5,
            window_seconds=900,
            clock=lambda: now[0],
        )
        service = AuthService(repository, login_rate_limiter=limiter)
        await service.register(
            email="timi@example.com",
            display_name="Timi",
            password=_PASSWORD,
        )

        for _ in range(5):
            with pytest.raises(AuthError) as invalid_exc:
                await service.login(
                    email="timi@example.com",
                    password="wrong password",
                    client_ip="203.0.113.7",
                )
            assert invalid_exc.value.code == "AUTH_INVALID_CREDENTIALS"

        # 达到阈值后即使密码正确也先返回限流，避免暴力破解继续消耗哈希校验。
        with pytest.raises(AuthError) as limited_exc:
            await service.login(
                email="timi@example.com",
                password=_PASSWORD,
                client_ip="203.0.113.7",
            )
        # 另一个 IP 不受该 key 影响。
        await service.login(
            email="timi@example.com",
            password=_PASSWORD,
            client_ip="203.0.113.8",
        )

        now[0] += 901
        recovered = await service.login(
            email="timi@example.com",
            password=_PASSWORD,
            client_ip="203.0.113.7",
        )
    finally:
        await engine.dispose()

    assert limited_exc.value.code == "AUTH_LOGIN_RATE_LIMITED"
    assert recovered.access_token


@pytest.mark.asyncio
async def test_successful_login_resets_failure_window(migrated_database_url: str) -> None:
    engine = create_memory_engine(migrated_database_url)
    now = [0.0]
    try:
        repository = SQLiteAuthRepository(create_memory_session_factory(engine))
        limiter = LoginRateLimiter(
            max_failures=5,
            window_seconds=900,
            clock=lambda: now[0],
        )
        service = AuthService(repository, login_rate_limiter=limiter)
        await service.register(
            email="timi@example.com",
            display_name="Timi",
            password=_PASSWORD,
        )

        for _ in range(4):
            with pytest.raises(AuthError):
                await service.login(
                    email="timi@example.com",
                    password="wrong password",
                    client_ip="203.0.113.7",
                )
        await service.login(
            email="timi@example.com",
            password=_PASSWORD,
            client_ip="203.0.113.7",
        )
        # 成功登录已清零；再失败 4 次仍不应触发限流。
        for _ in range(4):
            with pytest.raises(AuthError):
                await service.login(
                    email="timi@example.com",
                    password="wrong password",
                    client_ip="203.0.113.7",
                )
        await service.login(
            email="timi@example.com",
            password=_PASSWORD,
            client_ip="203.0.113.7",
        )
    finally:
        await engine.dispose()


def test_login_rate_limit_tracks_ip_across_accounts() -> None:
    now = [0.0]
    limiter = LoginRateLimiter(
        max_failures=100,
        max_ip_failures=3,
        window_seconds=900,
        clock=lambda: now[0],
    )

    for index in range(3):
        limiter.record_failure(f"account-{index}", ip="203.0.113.9")

    assert limiter.is_limited("another-account", ip="203.0.113.9")
    assert not limiter.is_limited("another-account", ip="203.0.113.10")
    now[0] += 901
    assert not limiter.is_limited("another-account", ip="203.0.113.9")


def test_login_rate_limit_evicts_oldest_keys_at_capacity() -> None:
    now = [0.0]
    limiter = LoginRateLimiter(
        max_failures=2,
        window_seconds=900,
        max_keys=2,
        clock=lambda: now[0],
    )

    limiter.record_failure("a")
    limiter.record_failure("a")
    assert limiter.is_limited("a")
    limiter.record_failure("b")
    limiter.record_failure("c")

    # 容量为 2 时最久未失败的 a 被淘汰，记录随之消失。
    assert not limiter.is_limited("a")
    limiter.record_failure("a")
    limiter.record_failure("a")
    assert limiter.is_limited("a")


@pytest.mark.asyncio
async def test_password_policy_rejects_short_and_common_passwords(
    migrated_database_url: str,
) -> None:
    engine = create_memory_engine(migrated_database_url)
    try:
        service = AuthService(SQLiteAuthRepository(create_memory_session_factory(engine)))
        with pytest.raises(AuthError) as short_exc:
            await service.register(
                email="short@example.com",
                display_name="Short",
                password="short",
            )
        with pytest.raises(AuthError) as weak_exc:
            await service.register(
                email="weak@example.com",
                display_name="Weak",
                password="password1234",
            )
        with pytest.raises(AuthError) as blank_exc:
            await service.register(
                email="blank@example.com",
                display_name="Blank",
                password="            ",
            )

        result = await service.register(
            email="timi@example.com",
            display_name="Timi",
            password=_PASSWORD,
        )
        with pytest.raises(AuthError) as change_exc:
            await service.change_password(
                user_id=result.user.id,
                current_password=_PASSWORD,
                new_password="password1234",
            )
    finally:
        await engine.dispose()

    assert short_exc.value.code == "VALIDATION_INVALID_ARGUMENT"
    assert weak_exc.value.code == "VALIDATION_INVALID_ARGUMENT"
    assert "过于常见" in str(weak_exc.value)
    assert blank_exc.value.code == "VALIDATION_INVALID_ARGUMENT"
    assert "空白" in str(blank_exc.value)
    assert change_exc.value.code == "VALIDATION_INVALID_ARGUMENT"


def test_load_auth_settings_defaults_and_overrides(tmp_path: Path) -> None:
    missing_path = tmp_path / "missing.json"
    assert load_auth_settings(missing_path) == AuthSettings()

    path = tmp_path / "project.json"
    path.write_text(
        """
        {
          "auth": {
            "session": {"absoluteDays": 3, "idleDays": 1},
            "loginRateLimit": {"maxFailures": 9, "windowSeconds": 60}
          }
        }
        """,
        encoding="utf-8",
    )
    settings = load_auth_settings(path)
    assert settings.session_absolute_days == 3
    assert settings.session_idle_days == 1
    assert settings.login_max_failures == 9
    assert settings.login_window_seconds == 60


@pytest.fixture
def migrated_database_url(tmp_path: Path) -> str:
    database_path = tmp_path / "auth.sqlite3"
    config = Config("alembic.ini")
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{database_path}")
    command.upgrade(config, "head")
    return f"sqlite+aiosqlite:///{database_path}"
