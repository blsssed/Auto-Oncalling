"""出站 URL 安全校验：Prometheus 与 MCP 连接共用的 SSRF 防线。

校验分两层：

1. 语法与主机名固定黑名单（非 http/https、userinfo、云元数据主机名）；
2. DNS 解析后对**所有**解析结果做 IP 段校验，避免只检查第一个地址被绕过。

调用方必须在保存配置时校验一次，并在真正发请求前再次校验，防止 DNS 在
两次检查之间变更（TOCTOU）。
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from super_ai.project_config import (
    DEFAULT_PROJECT_CONFIG_PATH,
    ProjectConfigurationError,
    load_project_config,
    user_config_path_for,
)

ALLOW_PRIVATE = "allow-private"
PUBLIC_ONLY = "public-only"
SUPPORTED_OUTBOUND_POLICIES = frozenset({ALLOW_PRIVATE, PUBLIC_ONLY})
DNS_TIMEOUT_SECONDS = 5.0

logger = logging.getLogger(__name__)

# 已知的云元数据地址与主机名；即使策略允许私网也不能访问。
_METADATA_ADDRESSES = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)
_METADATA_HOSTNAMES = frozenset(
    {
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "instance-data.ec2.internal",
    }
)


class OutboundUrlError(ValueError):
    """出站 URL 不在允许范围内。"""


@dataclass(frozen=True, slots=True)
class OutboundPolicy:
    """``security.outboundPolicy`` 的运行时表示。"""

    mode: str = ALLOW_PRIVATE

    @property
    def allow_private(self) -> bool:
        return self.mode == ALLOW_PRIVATE


def load_outbound_policy(config_path: Path | str | None = None) -> OutboundPolicy:
    """读取 ``security.outboundPolicy``；缺失时默认 ``allow-private``。"""
    base_path = Path(config_path) if config_path is not None else DEFAULT_PROJECT_CONFIG_PATH
    if not base_path.exists() and not user_config_path_for(base_path).exists():
        return OutboundPolicy()
    try:
        config = load_project_config(config_path)
    except ProjectConfigurationError as exc:
        # 配置损坏时回退到更保守的策略：不允许回环/私网，不阻断启动。
        logger.warning("outbound policy unavailable; using public-only: %s", exc)
        return OutboundPolicy(mode=PUBLIC_ONLY)
    section = config.get("security")
    if section is None:
        return OutboundPolicy()
    if not isinstance(section, Mapping):
        raise ProjectConfigurationError("security must be an object.")
    security = cast(Mapping[str, Any], section)
    mode = security.get("outboundPolicy", ALLOW_PRIVATE)
    if not isinstance(mode, str) or mode not in SUPPORTED_OUTBOUND_POLICIES:
        raise ProjectConfigurationError(
            "security.outboundPolicy must be one of: "
            + ", ".join(sorted(SUPPORTED_OUTBOUND_POLICIES))
        )
    return OutboundPolicy(mode=mode)


async def validate_outbound_url(
    url: str,
    *,
    policy: OutboundPolicy | None = None,
) -> str:
    """解析并校验出站 URL；不合法时抛出 :class:`OutboundUrlError`。"""
    resolved_policy = policy or OutboundPolicy()
    normalized = url.strip()
    parsed = urlsplit(normalized)
    if parsed.scheme not in {"http", "https"}:
        raise OutboundUrlError("出站地址必须使用 http 或 https。")
    if not parsed.hostname:
        raise OutboundUrlError("出站地址缺少主机名。")
    if parsed.username is not None or parsed.password is not None:
        raise OutboundUrlError("出站地址不能包含用户名或密码。")
    try:
        port = parsed.port
    except ValueError as exc:
        raise OutboundUrlError("出站地址端口无效。") from exc
    hostname = parsed.hostname.rstrip(".").lower()
    if hostname in _METADATA_HOSTNAMES:
        raise OutboundUrlError("禁止访问云元数据地址。")
    resolved_port = port or (443 if parsed.scheme == "https" else 80)
    addresses = await _resolve_addresses(hostname, resolved_port)
    for address in addresses:
        _validate_address(address, policy=resolved_policy)
    return normalized


async def _resolve_addresses(hostname: str, port: int) -> set[str]:
    try:
        infos = await asyncio.wait_for(
            asyncio.to_thread(
                socket.getaddrinfo,
                hostname,
                port,
                type=socket.SOCK_STREAM,
            ),
            timeout=DNS_TIMEOUT_SECONDS,
        )
    except (socket.gaierror, OSError, asyncio.TimeoutError) as exc:
        raise OutboundUrlError("出站地址无法解析。") from exc
    addresses = {str(info[4][0]) for info in infos}
    if not addresses:
        raise OutboundUrlError("出站地址无法解析。")
    return addresses


def _validate_address(raw_address: str, *, policy: OutboundPolicy) -> None:
    # IPv6 link-local 可能带 zone id，例如 ``fe80::1%eth0``，校验时去掉。
    address_text = raw_address.split("%", 1)[0]
    try:
        address = ipaddress.ip_address(address_text)
    except ValueError as exc:
        raise OutboundUrlError("出站地址解析结果无效。") from exc

    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [address]
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        candidates.append(address.ipv4_mapped)
    for candidate in candidates:
        if candidate in _METADATA_ADDRESSES:
            raise OutboundUrlError("禁止访问云元数据地址。")
        if candidate.is_link_local:
            raise OutboundUrlError("禁止访问链路本地地址。")
        if candidate.is_unspecified:
            raise OutboundUrlError("禁止访问未指定地址。")
        if candidate.is_multicast:
            raise OutboundUrlError("禁止访问多播地址。")
        if candidate.is_reserved:
            raise OutboundUrlError("禁止访问保留地址。")
        if not policy.allow_private and (
            candidate.is_loopback or candidate.is_private
        ):
            raise OutboundUrlError("当前安全策略只允许访问公网地址。")
