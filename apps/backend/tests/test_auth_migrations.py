from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

from super_ai.memory.models import Base


def test_auth_tables_are_migrated_without_plaintext_secret_columns(tmp_path: Path) -> None:
    database_path = tmp_path / "auth.sqlite3"
    command.upgrade(alembic_config(database_path), "head")

    engine = create_engine(f"sqlite:///{database_path}")
    try:
        inspector = inspect(engine)
        table_names = set(inspector.get_table_names())
        user_columns = {column["name"] for column in inspector.get_columns("users")}
        session_columns = {column["name"] for column in inspector.get_columns("auth_sessions")}
        index_names = {
            index["name"]
            for table_name in ("users", "auth_sessions")
            for index in inspector.get_indexes(table_name)
        }
    finally:
        engine.dispose()

    assert {"users", "auth_sessions"} <= table_names
    expected_user_columns = {
        "id",
        "email",
        "display_name",
        "password_hash",
        "created_at",
        "updated_at",
    }
    expected_session_columns = {
        "id",
        "user_id",
        "token_hash",
        "created_at",
        "last_seen_at",
        "expires_at",
        "revoked_at",
    }

    assert expected_user_columns <= user_columns
    assert {"password", "plain_password"} & user_columns == set()
    assert expected_session_columns <= session_columns
    assert {"token", "access_token"} & session_columns == set()
    assert {"ix_users_email", "ix_auth_sessions_token_hash"} <= index_names


def test_auth_session_expiry_migration_backfills_and_downgrades(tmp_path: Path) -> None:
    database_path = tmp_path / "auth-expiry.sqlite3"
    config = alembic_config(database_path)
    config.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{database_path}")

    # 先停在加列前的 revision，写入一条历史会话。
    command.upgrade(config, "202610290001")
    engine = create_engine(f"sqlite:///{database_path}")
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO users "
                    "(id, email, display_name, password_hash, created_at, updated_at) "
                    "VALUES ('user_legacy', 'legacy@example.com', 'Legacy', 'hash', "
                    "'2026-01-01 00:00:00.000000', '2026-01-01 00:00:00.000000')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO auth_sessions "
                    "(id, user_id, token_hash, created_at, last_seen_at, revoked_at) "
                    "VALUES ('session_legacy', 'user_legacy', 'token_hash', "
                    "'2026-01-01 00:00:00.000000', '2026-01-05 00:00:00.000000', NULL)"
                )
            )
    finally:
        engine.dispose()

    command.upgrade(config, "head")
    engine = create_engine(f"sqlite:///{database_path}")
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT created_at, last_seen_at, expires_at FROM auth_sessions "
                    "WHERE id = 'session_legacy'"
                )
            ).one()
    finally:
        engine.dispose()

    created_at = datetime.fromisoformat(str(row[0]))
    last_seen_at = datetime.fromisoformat(str(row[1]))
    expires_at = datetime.fromisoformat(str(row[2]))
    assert expires_at - created_at == timedelta(days=30)
    # 迁移不得覆盖旧版本持续维护的空闲基准。
    assert last_seen_at == datetime.fromisoformat("2026-01-05 00:00:00.000000")

    command.downgrade(config, "202610290001")
    engine = create_engine(f"sqlite:///{database_path}")
    try:
        session_columns = {
            column["name"] for column in inspect(engine).get_columns("auth_sessions")
        }
    finally:
        engine.dispose()
    assert "expires_at" not in session_columns


def test_auth_metadata_exposes_user_and_session_tables() -> None:
    tables = Base.metadata.tables

    assert {"users", "auth_sessions"} <= set(tables)
    assert "password_hash" in tables["users"].c
    assert "token_hash" in tables["auth_sessions"].c
    assert "password" not in tables["users"].c
    assert "token" not in tables["auth_sessions"].c


def alembic_config(database_path: Path) -> Config:
    config = Config("alembic.ini")
    config.set_main_option("script_location", "alembic")
    config.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{database_path}")
    return config
