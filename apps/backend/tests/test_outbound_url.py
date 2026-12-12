from __future__ import annotations

import socket
from pathlib import Path

import pytest

from super_ai.outbound_url import (
    ALLOW_PRIVATE,
    PUBLIC_ONLY,
    OutboundPolicy,
    OutboundUrlError,
    load_outbound_policy,
    validate_outbound_url,
)
from super_ai.project_config import ProjectConfigurationError


def _resolve_to(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> None:
    def fake_getaddrinfo(
        _host: str,
        port: int,
        **_kwargs: object,
    ) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
            for address in addresses
        ]

    monkeypatch.setattr("super_ai.outbound_url.socket.getaddrinfo", fake_getaddrinfo)


@pytest.mark.asyncio
async def test_rejects_non_http_and_userinfo_without_dns() -> None:
    with pytest.raises(OutboundUrlError):
        await validate_outbound_url("file:///tmp/socket")
    with pytest.raises(OutboundUrlError):
        await validate_outbound_url("http://user:password@127.0.0.1:9090")


@pytest.mark.asyncio
async def test_rejects_known_metadata_hostname() -> None:
    with pytest.raises(OutboundUrlError):
        await validate_outbound_url("http://metadata.google.internal/computeMetadata/v1/")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "address",
    [
        "169.254.169.254",
        "fd00:ec2::254",
        "fe80::1",
        "0.0.0.0",
        "224.0.0.1",
        "::ffff:169.254.169.254",
        "240.0.0.1",
    ],
)
async def test_rejects_link_local_metadata_multicast_and_reserved(
    monkeypatch: pytest.MonkeyPatch,
    address: str,
) -> None:
    _resolve_to(monkeypatch, address)
    with pytest.raises(OutboundUrlError):
        await validate_outbound_url("http://target.example:9090")


@pytest.mark.asyncio
async def test_rejects_when_any_resolved_address_is_unsafe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 只检查第一个地址的实现会漏掉后面的元数据地址。
    _resolve_to(monkeypatch, "93.184.216.34", "169.254.169.254")
    with pytest.raises(OutboundUrlError):
        await validate_outbound_url("http://target.example:9090")


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "192.168.1.10", "::1"])
async def test_public_only_rejects_loopback_and_private(
    monkeypatch: pytest.MonkeyPatch,
    address: str,
) -> None:
    _resolve_to(monkeypatch, address)
    with pytest.raises(OutboundUrlError):
        await validate_outbound_url(
            "http://target.example:9090",
            policy=OutboundPolicy(mode=PUBLIC_ONLY),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "192.168.1.10"])
async def test_allow_private_permits_local_targets(
    monkeypatch: pytest.MonkeyPatch,
    address: str,
) -> None:
    _resolve_to(monkeypatch, address)
    validated = await validate_outbound_url(
        "http://target.example:9090",
        policy=OutboundPolicy(mode=ALLOW_PRIVATE),
    )
    assert validated == "http://target.example:9090"


@pytest.mark.asyncio
async def test_dns_change_is_caught_on_each_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolutions = [["93.184.216.34"], ["169.254.169.254"]]

    def fake_getaddrinfo(
        _host: str,
        port: int,
        **_kwargs: object,
    ) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
            for address in resolutions.pop(0)
        ]

    monkeypatch.setattr("super_ai.outbound_url.socket.getaddrinfo", fake_getaddrinfo)
    await validate_outbound_url("http://target.example:9090")
    with pytest.raises(OutboundUrlError):
        await validate_outbound_url("http://target.example:9090")


def test_load_outbound_policy_defaults_and_validation(tmp_path: Path) -> None:
    assert load_outbound_policy(tmp_path / "missing.json").mode == ALLOW_PRIVATE

    path = tmp_path / "project.json"
    path.write_text("not valid json {", encoding="utf-8")
    assert load_outbound_policy(path).mode == PUBLIC_ONLY

    path.write_text('{"security": {"outboundPolicy": "public-only"}}', encoding="utf-8")
    assert load_outbound_policy(path).mode == PUBLIC_ONLY

    path.write_text('{"security": {"outboundPolicy": "anything"}}', encoding="utf-8")
    with pytest.raises(ProjectConfigurationError):
        load_outbound_policy(path)
