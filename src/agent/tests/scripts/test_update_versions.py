from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest


def load_update_versions_module():
    repo_root = Path(__file__).resolve().parents[4]
    script_path = repo_root / "scripts" / "update_versions.py"
    spec = importlib.util.spec_from_file_location("update_versions", script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load script module from {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dedent(content).lstrip(), encoding="utf-8")


def create_repo_fixture(repo_root: Path) -> None:
    write_file(
        repo_root / "src/agent/pyproject.toml",
        """
        [project]
        version = "1.1.0b13"
        """,
    )
    write_file(
        repo_root / "src/plugins/aidev_bkplugin/pyproject.toml",
        """
        [project]
        version = "1.1.0b9"
        dependencies = [
            "aidev-agent>=1.1.0b9",
        ]
        """,
    )
    write_file(
        repo_root / "src/plugins/aidev_wxbot/pyproject.toml",
        """
        [project]
        version = "1.1.0b2"
        dependencies = [
            "aidev-bkplugin>=1.1.0b3",
        ]
        """,
    )
    write_file(
        repo_root / "src/plugins/aidev_wxbot/aidev_wxbot/__init__.py",
        """
        __version__ = "1.0.0"
        """,
    )
    write_file(
        repo_root / "src/plugins/aidev_ai_blueking/pyproject.toml",
        """
        [project]
        version = "2.0.0-dev.31"
        dependencies = [
            "aidev-agent>=1.1.0b5",
        ]
        """,
    )
    write_file(
        repo_root / "template/builtin/{{cookiecutter.project_name}}/pyproject.toml",
        """
        [project]
        version = "1.1.0rc5"
        dependencies = [
            "aidev-agent[opentelemetry]==1.1.0b12",
            "aidev-bkplugin==1.1.0b9",
            "aidev-wxbot==1.1.0b2",
            "aidev-ai-blueking==2.0.0.dev31",
        ]
        """,
    )
    write_file(
        repo_root / "template/builtin/{{cookiecutter.project_name}}/requirements.txt",
        """
        aidev-agent[opentelemetry]==1.1.0b13
        aidev-ai-blueking==2.0.0.dev31
        aidev-bkplugin==1.1.0b9
        aidev-wxbot==1.1.0b2
        """,
    )
    write_file(
        repo_root / "template/builtin/{{cookiecutter.project_name}}/bk_plugin/versions/assistant.py",
        """
        class CommonAgent:
            class Meta:
                version = "1.0.0assistant"
        """,
    )
    write_file(
        repo_root / "template/builtin/{{cookiecutter.project_name}}/readme.md",
        """
        curl -X POST http://127.0.0.1:8000/bk_plugin/invoke/1.0.0assistant
        curl -X POST https://example.com/prod/invoke/1.0.0assistant/
        """,
    )
    write_file(
        repo_root / "template/builtin/{{cookiecutter.project_name}}/VERSION",
        """2.0.0rc12""",
    )
    write_file(
        repo_root / "template/remote/{{cookiecutter.project_name}}/pyproject.toml",
        """
        [project]
        version = "1.1.0rc5"
        dependencies = [
            "aidev-agent==1.1.0b12",
            "aidev-bkplugin==1.1.0b9",
            "aidev-ai-blueking==2.0.0.dev31",
        ]
        """,
    )
    write_file(
        repo_root / "template/remote/{{cookiecutter.project_name}}/requirements.txt",
        """
        aidev-agent==1.1.0b12
        aidev-bkplugin==1.1.0b9
        aidev-ai-blueking==2.0.0.dev31
        """,
    )
    write_file(
        repo_root / "template/remote/{{cookiecutter.project_name}}/VERSION",
        """2.0.0rc12""",
    )


def test_update_repo_versions_updates_all_target_files(tmp_path):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)

    updated_files = module.update_repo_versions(repo_root, "2.0.0b1", templates="builtin,remote")

    assert {path.as_posix() for path in updated_files} == {
        "src/agent/pyproject.toml",
        "src/plugins/aidev_bkplugin/pyproject.toml",
        "src/plugins/aidev_wxbot/pyproject.toml",
        "src/plugins/aidev_wxbot/aidev_wxbot/__init__.py",
        "template/builtin/{{cookiecutter.project_name}}/pyproject.toml",
        "template/builtin/{{cookiecutter.project_name}}/requirements.txt",
        "template/builtin/{{cookiecutter.project_name}}/VERSION",
        "template/remote/{{cookiecutter.project_name}}/pyproject.toml",
        "template/remote/{{cookiecutter.project_name}}/requirements.txt",
        "template/remote/{{cookiecutter.project_name}}/VERSION",
    }
    assert 'version = "2.0.0b1"' in (repo_root / "src/agent/pyproject.toml").read_text(encoding="utf-8")
    assert '"aidev-agent>=2.0.0b1"' in (repo_root / "src/plugins/aidev_bkplugin/pyproject.toml").read_text(
        encoding="utf-8"
    )
    assert '"aidev-bkplugin>=2.0.0b1"' in (repo_root / "src/plugins/aidev_wxbot/pyproject.toml").read_text(
        encoding="utf-8"
    )
    assert '__version__ = "2.0.0b1"' in (repo_root / "src/plugins/aidev_wxbot/aidev_wxbot/__init__.py").read_text(
        encoding="utf-8"
    )
    # aidev-ai-blueking 的 aidev-agent 依赖下限独立维护，不随统一发版抬高
    assert '"aidev-agent>=1.1.0b5"' in (repo_root / "src/plugins/aidev_ai_blueking/pyproject.toml").read_text(
        encoding="utf-8"
    )
    assert 'version = "2.0.0b1"' in (
        repo_root / "template/builtin/{{cookiecutter.project_name}}/pyproject.toml"
    ).read_text(encoding="utf-8")
    requirements_text = (repo_root / "template/builtin/{{cookiecutter.project_name}}/requirements.txt").read_text(
        encoding="utf-8"
    )
    assert "aidev-agent[opentelemetry]==2.0.0b1" in requirements_text
    # 由于 commit: 54a25435a9eb22a5c3181daf406067716543f9ba 这个提交表示 aidev-ai-blueking 不再由统一 version 提交，不要删除本注释
    # assert "aidev-ai-blueking==2.0.0b1" in requirements_text
    assert "aidev-bkplugin==2.0.0b1" in requirements_text
    assert "aidev-wxbot==2.0.0b1" in requirements_text
    assert (repo_root / "template/builtin/{{cookiecutter.project_name}}/VERSION").read_text(
        encoding="utf-8"
    ) == "2.0.0b1"

    remote_pyproject = (repo_root / "template/remote/{{cookiecutter.project_name}}/pyproject.toml").read_text(
        encoding="utf-8"
    )
    assert 'version = "2.0.0b1"' in remote_pyproject
    assert '"aidev-agent==2.0.0b1"' in remote_pyproject
    assert '"aidev-bkplugin==2.0.0b1"' in remote_pyproject
    assert '"aidev-ai-blueking==2.0.0.dev31"' in remote_pyproject
    remote_requirements = (repo_root / "template/remote/{{cookiecutter.project_name}}/requirements.txt").read_text(
        encoding="utf-8"
    )
    assert "aidev-agent==2.0.0b1" in remote_requirements
    assert "aidev-bkplugin==2.0.0b1" in remote_requirements
    assert "aidev-ai-blueking==2.0.0.dev31" in remote_requirements
    assert (repo_root / "template/remote/{{cookiecutter.project_name}}/VERSION").read_text(
        encoding="utf-8"
    ) == "2.0.0b1"

    assistant_text = (
        repo_root / "template/builtin/{{cookiecutter.project_name}}/bk_plugin/versions/assistant.py"
    ).read_text(encoding="utf-8")
    assert 'version = "1.0.0assistant"' in assistant_text
    readme_text = (repo_root / "template/builtin/{{cookiecutter.project_name}}/readme.md").read_text(encoding="utf-8")
    assert "invoke/1.0.0assistant" in readme_text


@pytest.mark.parametrize("selected, skipped", [("builtin", "remote"), ("remote", "builtin")])
def test_update_repo_versions_updates_only_selected_template(tmp_path, selected, skipped):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    untouched = repo_root / "template" / skipped / "{{cookiecutter.project_name}}"
    before = {path: path.read_bytes() for path in untouched.iterdir() if path.is_file()}

    module.update_repo_versions(repo_root, "2.0.0b1", templates=selected)

    target = repo_root / "template" / selected / "{{cookiecutter.project_name}}"
    assert (target / "VERSION").read_text(encoding="utf-8") == "2.0.0b1"
    assert "aidev-bkplugin==2.0.0b1" in (target / "requirements.txt").read_text(encoding="utf-8")
    assert all(path.read_bytes() == content for path, content in before.items())


def test_parse_templates_defaults_to_builtin_and_remote():
    module = load_update_versions_module()
    assert module.parse_templates(None) == ("builtin", "remote")


@pytest.mark.parametrize("raw_templates", ["", "   ", "builtin,", ",remote", "unknown"])
def test_parse_templates_rejects_empty_or_unknown(raw_templates):
    module = load_update_versions_module()
    with pytest.raises(ValueError):
        module.parse_templates(raw_templates)


def test_main_updates_both_templates_by_default(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)

    monkeypatch.setattr(
        sys,
        "argv",
        ["update_versions.py", "2.0.0b1", "--repo-root", str(repo_root)],
    )
    assert module.main() == 0
    for name in ("builtin", "remote"):
        template = repo_root / "template" / name / "{{cookiecutter.project_name}}"
        assert (template / "VERSION").read_text(encoding="utf-8") == "2.0.0b1"
        for filename in ("pyproject.toml", "requirements.txt"):
            assert "aidev-bkplugin==2.0.0b1" in (template / filename).read_text(encoding="utf-8")
    assert "Error:" not in capsys.readouterr().out


def test_main_fails_when_templates_empty(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)

    for extra_args in (["--templates", ""], ["--templates", "   "]):
        monkeypatch.setattr(
            sys,
            "argv",
            ["update_versions.py", "2.0.0b1", "--repo-root", str(repo_root), *extra_args],
        )
        assert module.main() == 1
        assert "Error:" in capsys.readouterr().out


def test_main_updates_only_specified_component_versions(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "update_versions.py",
            "--aidev-ai-blueking-version",
            "3.0.0rc1",
            "--templates",
            "builtin,remote",
            "--repo-root",
            str(repo_root),
        ],
    )

    exit_code = module.main()

    assert exit_code == 0
    assert 'version = "1.1.0b13"' in (repo_root / "src/agent/pyproject.toml").read_text(encoding="utf-8")
    assert 'version = "3.0.0rc1"' in (repo_root / "src/plugins/aidev_ai_blueking/pyproject.toml").read_text(
        encoding="utf-8"
    )
    template_text = (repo_root / "template/builtin/{{cookiecutter.project_name}}/pyproject.toml").read_text(
        encoding="utf-8"
    )
    assert '"aidev-agent[opentelemetry]==1.1.0b12"' in template_text
    assert '"aidev-ai-blueking==3.0.0rc1"' in template_text
    requirements_text = (repo_root / "template/builtin/{{cookiecutter.project_name}}/requirements.txt").read_text(
        encoding="utf-8"
    )
    assert "aidev-agent[opentelemetry]==1.1.0b13" in requirements_text
    assert "aidev-ai-blueking==3.0.0rc1" in requirements_text
    remote_template_text = (repo_root / "template/remote/{{cookiecutter.project_name}}/pyproject.toml").read_text(
        encoding="utf-8"
    )
    assert '"aidev-bkplugin==1.1.0b9"' in remote_template_text
    assert '"aidev-ai-blueking==3.0.0rc1"' in remote_template_text
    remote_requirements = (repo_root / "template/remote/{{cookiecutter.project_name}}/requirements.txt").read_text(
        encoding="utf-8"
    )
    assert "aidev-ai-blueking==3.0.0rc1" in remote_requirements
    assert "Error:" not in capsys.readouterr().out


def test_sync_template_sdk_versions_supports_selected_templates(tmp_path):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)

    _, updated_files = module.sync_template_sdk_versions(repo_root, templates="remote")

    assert {path.as_posix() for path in updated_files} == {
        "template/remote/{{cookiecutter.project_name}}/pyproject.toml",
        "template/remote/{{cookiecutter.project_name}}/requirements.txt",
    }
    for filename in ("pyproject.toml", "requirements.txt"):
        remote = repo_root / "template/remote/{{cookiecutter.project_name}}" / filename
        assert "aidev-agent==1.1.0b13" in remote.read_text(encoding="utf-8")
    assert '"aidev-bkplugin==1.1.0b9"' in (
        repo_root / "template/remote/{{cookiecutter.project_name}}/pyproject.toml"
    ).read_text(encoding="utf-8")
    assert '"aidev-ai-blueking==2.0.0-dev.31"' in (
        repo_root / "template/remote/{{cookiecutter.project_name}}/pyproject.toml"
    ).read_text(encoding="utf-8")


@pytest.mark.parametrize("bad_version", ['1.0.0"\nmalicious="1', r"1.0.0\g<1>", "1.0.0;rm -rf /", ""])
def test_normalize_versions_rejects_unsafe_version_strings(bad_version):
    module = load_update_versions_module()
    with pytest.raises(ValueError, match="Invalid version string"):
        module.normalize_versions(bad_version)


def _add_adapter_fixture(repo_root: Path, pyproject_version: str = "0.2.89", template_version: str = "0.2.89") -> None:
    write_file(
        repo_root / "src/plugins/aidev_agent_adapter/pyproject.toml",
        f"""
        [project]
        name = "aidev-agent-adapter"
        version = "{pyproject_version}"
        """,
    )
    write_file(
        repo_root / "template/remote/{{cookiecutter.project_name}}/ADAPTER_VERSION",
        f"{template_version}\n",
    )


def test_real_repo_adapter_version_matches_template():
    module = load_update_versions_module()
    repo_root = Path(__file__).resolve().parents[4]
    version = module.check_adapter_version_consistency(repo_root)
    assert version == module.read_adapter_version(repo_root)


def test_bulk_release_version_does_not_touch_adapter_version(tmp_path):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _add_adapter_fixture(repo_root, "0.2.89", "0.2.89")

    updated_files = module.update_repo_versions(repo_root, "3.2.0rc1", templates="builtin,remote")

    updated_posix = {path.as_posix() for path in updated_files}
    assert "src/plugins/aidev_agent_adapter/pyproject.toml" not in updated_posix
    assert "template/remote/{{cookiecutter.project_name}}/ADAPTER_VERSION" not in updated_posix
    assert module.check_adapter_version_consistency(repo_root) == "0.2.89"


def test_main_updates_adapter_version_independently(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _add_adapter_fixture(repo_root, "0.2.89", "0.2.89")

    monkeypatch.setattr(
        sys,
        "argv",
        ["update_versions.py", "--aidev-agent-adapter-version", "0.2.90", "--repo-root", str(repo_root)],
    )
    assert module.main() == 0
    assert module.check_adapter_version_consistency(repo_root) == "0.2.90"
    assert (repo_root / "template/remote/{{cookiecutter.project_name}}/VERSION").read_text(
        encoding="utf-8"
    ) == "2.0.0rc12"
    assert "Error:" not in capsys.readouterr().out


@pytest.mark.parametrize("bad_adapter_version", ["0.2.90rc1", "0.2.90b1", "01.2.3", "0.2", "latest"])
def test_main_rejects_non_strict_adapter_version(tmp_path, monkeypatch, capsys, bad_adapter_version):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _add_adapter_fixture(repo_root, "0.2.89", "0.2.89")

    monkeypatch.setattr(
        sys,
        "argv",
        ["update_versions.py", "--aidev-agent-adapter-version", bad_adapter_version, "--repo-root", str(repo_root)],
    )
    assert module.main() == 1
    assert "Error:" in capsys.readouterr().out
    assert module.check_adapter_version_consistency(repo_root) == "0.2.89"


def test_check_and_sync_adapter_version_consistency(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _add_adapter_fixture(repo_root, "0.2.90", "0.2.89")

    with pytest.raises(ValueError, match="Adapter version mismatch"):
        module.check_adapter_version_consistency(repo_root)

    monkeypatch.setattr(sys, "argv", ["update_versions.py", "--sync-adapter-version", "--repo-root", str(repo_root)])
    assert module.main() == 0
    assert module.check_adapter_version_consistency(repo_root) == "0.2.90"

    monkeypatch.setattr(sys, "argv", ["update_versions.py", "--check-adapter-version", "--repo-root", str(repo_root)])
    assert module.main() == 0
    assert "Adapter version consistent: 0.2.90" in capsys.readouterr().out


def test_main_updates_bulk_version_and_adapter_version_with_builtin_only(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _add_adapter_fixture(repo_root, "0.2.89", "0.2.89")

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "update_versions.py",
            "3.2.0rc305",
            "--templates",
            "builtin",
            "--aidev-agent-adapter-version",
            "0.2.90",
            "--repo-root",
            str(repo_root),
        ],
    )
    assert module.main() == 0
    assert "Error:" not in capsys.readouterr().out
    assert (repo_root / "template/builtin/{{cookiecutter.project_name}}/VERSION").read_text(
        encoding="utf-8"
    ) == "3.2.0rc305"
    # 仅选 builtin 时，remote 的 SDK 版本保持原样，但 adapter 源包与 remote ADAPTER_VERSION 同步更新保持一致
    assert (repo_root / "template/remote/{{cookiecutter.project_name}}/VERSION").read_text(
        encoding="utf-8"
    ) == "2.0.0rc12"
    assert '"aidev-bkplugin==1.1.0b9"' in (
        repo_root / "template/remote/{{cookiecutter.project_name}}/pyproject.toml"
    ).read_text(encoding="utf-8")
    assert module.check_adapter_version_consistency(repo_root) == "0.2.90"


def test_main_bulk_version_with_invalid_adapter_version_modifies_no_files(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _add_adapter_fixture(repo_root, "0.2.89", "0.2.89")
    before = {path: path.read_bytes() for path in repo_root.rglob("*") if path.is_file()}

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "update_versions.py",
            "3.2.0rc305",
            "--templates",
            "builtin,remote",
            "--aidev-agent-adapter-version",
            "0.2.90rc1",
            "--repo-root",
            str(repo_root),
        ],
    )
    assert module.main() == 1
    assert "Error:" in capsys.readouterr().out
    assert {path: path.read_bytes() for path in repo_root.rglob("*") if path.is_file()} == before


def test_makefile_release_versions_supports_adapter_version_args():
    repo_root = Path(__file__).resolve().parents[4]

    dry_combo = subprocess.run(
        ["make", "-n", "release_versions", "VERSION=3.2.0rc305", "TEMPLATES=builtin", "ADAPTER_VERSION=0.2.90"],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    assert '--aidev-agent-adapter-version "0.2.90"' in dry_combo.stdout

    dry_alias = subprocess.run(
        [
            "make",
            "-n",
            "release_versions",
            "VERSION=3.2.0rc305",
            "TEMPLATES=builtin",
            "aidev_agent_adapter_version=0.2.90",
        ],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    assert '--aidev-agent-adapter-version "0.2.90"' in dry_alias.stdout

    dry_empty = subprocess.run(
        ["make", "-n", "release_versions", "VERSION=3.2.0rc305", "TEMPLATES=builtin", "ADAPTER_VERSION="],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "--aidev-agent-adapter-version" not in dry_empty.stdout

    conflict = subprocess.run(
        [
            "make",
            "release_versions",
            "VERSION=3.2.0rc305",
            "TEMPLATES=builtin",
            "ADAPTER_VERSION=0.2.89",
            "aidev_agent_adapter_version=0.2.90",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    assert conflict.returncode != 0
    assert "conflict" in conflict.stdout


@pytest.mark.parametrize("scenario", ["missing_file", "mismatch"])
def test_check_adapter_version_cli_fails_on_missing_or_mismatch(tmp_path, monkeypatch, capsys, scenario):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _add_adapter_fixture(repo_root, "0.2.90", "0.2.89")
    if scenario == "missing_file":
        (repo_root / "template/remote/{{cookiecutter.project_name}}/ADAPTER_VERSION").unlink()

    monkeypatch.setattr(sys, "argv", ["update_versions.py", "--check-adapter-version", "--repo-root", str(repo_root)])
    assert module.main() == 1
    assert "Error:" in capsys.readouterr().out


def test_sync_adapter_version_cli_fails_on_invalid_source_version(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _add_adapter_fixture(repo_root, "0.2.90rc1", "0.2.89")

    monkeypatch.setattr(sys, "argv", ["update_versions.py", "--sync-adapter-version", "--repo-root", str(repo_root)])
    assert module.main() == 1
    assert "Error:" in capsys.readouterr().out
    assert (repo_root / "template/remote/{{cookiecutter.project_name}}/ADAPTER_VERSION").read_text(
        encoding="utf-8"
    ).strip() == "0.2.89"


@pytest.mark.parametrize("bad_version", ['1.0.0"\nmalicious="1', "1.0.0;rm -rf /", "invalid-ver"])
def test_main_rejects_invalid_bulk_version_without_modifying_files(tmp_path, monkeypatch, capsys, bad_version):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _add_adapter_fixture(repo_root, "0.2.89", "0.2.89")
    before = {path: path.read_bytes() for path in repo_root.rglob("*") if path.is_file()}

    monkeypatch.setattr(
        sys,
        "argv",
        ["update_versions.py", bad_version, "--templates", "builtin,remote", "--repo-root", str(repo_root)],
    )
    assert module.main() == 1
    assert "Error:" in capsys.readouterr().out
    assert {path: path.read_bytes() for path in repo_root.rglob("*") if path.is_file()} == before
