from __future__ import annotations

from pathlib import Path

from super_ai.project_config import inspect_config_file_permissions


def _write_pair(tmp_path: Path, mode: int) -> Path:
    base_path = tmp_path / "project.json"
    user_path = tmp_path / "user.project.json"
    base_path.write_text("{}", encoding="utf-8")
    user_path.write_text("{}", encoding="utf-8")
    base_path.chmod(mode)
    user_path.chmod(mode)
    return base_path


def test_owner_only_config_files_pass(tmp_path: Path) -> None:
    base_path = _write_pair(tmp_path, 0o600)

    findings = inspect_config_file_permissions(base_path)

    assert {finding.file for finding in findings} == {"project.json", "user.project.json"}
    assert all(finding.ok for finding in findings)
    assert not any(finding.group_readable or finding.world_readable for finding in findings)


def test_group_and_world_readable_config_files_warn(tmp_path: Path) -> None:
    base_path = _write_pair(tmp_path, 0o644)

    findings = inspect_config_file_permissions(base_path)
    project = next(finding for finding in findings if finding.file == "project.json")

    assert project.group_readable is True
    assert project.world_readable is True
    assert project.ok is False


def test_missing_config_files_are_skipped(tmp_path: Path) -> None:
    assert inspect_config_file_permissions(tmp_path / "project.json") == []
