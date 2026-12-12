"""Authentication lifecycle and login rate-limit configuration."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from super_ai.project_config import (
    DEFAULT_PROJECT_CONFIG_PATH,
    ProjectConfigurationError,
    load_project_config,
    user_config_path_for,
)

DEFAULT_SESSION_ABSOLUTE_DAYS = 30
DEFAULT_SESSION_IDLE_DAYS = 7
DEFAULT_LOGIN_MAX_FAILURES = 5
DEFAULT_LOGIN_WINDOW_SECONDS = 900

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AuthSettings:
    """认证会话与登录限流参数；缺省值即代码默认值。"""

    session_absolute_days: int = DEFAULT_SESSION_ABSOLUTE_DAYS
    session_idle_days: int = DEFAULT_SESSION_IDLE_DAYS
    login_max_failures: int = DEFAULT_LOGIN_MAX_FAILURES
    login_window_seconds: int = DEFAULT_LOGIN_WINDOW_SECONDS


def load_auth_settings(config_path: Path | str | None = None) -> AuthSettings:
    """读取 ``auth`` 配置段；完全无配置文件时返回代码默认值。

    配置存在但字段非法时明确报错，避免“看似限流实际未生效”的静默失效。
    """
    base_path = Path(config_path) if config_path is not None else DEFAULT_PROJECT_CONFIG_PATH
    if not base_path.exists() and not user_config_path_for(base_path).exists():
        return AuthSettings()
    try:
        config = load_project_config(config_path)
    except ProjectConfigurationError as exc:
        # 启动阶段配置损坏不应阻断应用；具体错误由 /config/check 暴露。
        logger.warning("auth settings unavailable; using defaults: %s", exc)
        return AuthSettings()
    section = config.get("auth")
    if section is None:
        return AuthSettings()
    if not isinstance(section, Mapping):
        raise ProjectConfigurationError("auth must be an object.")
    auth = cast(Mapping[str, Any], section)
    session = _optional_mapping(auth, "session", "auth.session")
    rate_limit = _optional_mapping(auth, "loginRateLimit", "auth.loginRateLimit")
    return AuthSettings(
        session_absolute_days=_positive_int(
            session,
            "absoluteDays",
            DEFAULT_SESSION_ABSOLUTE_DAYS,
            "auth.session.absoluteDays",
        ),
        session_idle_days=_positive_int(
            session,
            "idleDays",
            DEFAULT_SESSION_IDLE_DAYS,
            "auth.session.idleDays",
        ),
        login_max_failures=_positive_int(
            rate_limit,
            "maxFailures",
            DEFAULT_LOGIN_MAX_FAILURES,
            "auth.loginRateLimit.maxFailures",
        ),
        login_window_seconds=_positive_int(
            rate_limit,
            "windowSeconds",
            DEFAULT_LOGIN_WINDOW_SECONDS,
            "auth.loginRateLimit.windowSeconds",
        ),
    )


def _optional_mapping(
    source: Mapping[str, Any],
    key: str,
    field: str,
) -> Mapping[str, Any]:
    value = source.get(key)
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ProjectConfigurationError(f"{field} must be an object.")
    return cast(Mapping[str, Any], value)


def _positive_int(
    source: Mapping[str, Any],
    key: str,
    default: int,
    field: str,
) -> int:
    value = source.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ProjectConfigurationError(f"{field} must be a positive integer.")
    return value
