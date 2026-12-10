from __future__ import annotations

import importlib.util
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
            "aidev-bkplugin==1.1.0b9",
            "aidev-ai-blueking==2.0.0.dev31",
        ]
        """,
    )
    write_file(
        repo_root / "template/remote/{{cookiecutter.project_name}}/requirements.txt",
        """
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
        "src/plugins/aidev_ai_blueking/pyproject.toml",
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
    assert '"aidev-agent>=2.0.0b1"' in (repo_root / "src/plugins/aidev_ai_blueking/pyproject.toml").read_text(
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
    assert '"aidev-bkplugin==2.0.0b1"' in remote_pyproject
    assert '"aidev-ai-blueking==2.0.0.dev31"' in remote_pyproject
    remote_requirements = (repo_root / "template/remote/{{cookiecutter.project_name}}/requirements.txt").read_text(
        encoding="utf-8"
    )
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


def test_update_repo_versions_updates_only_selected_template(tmp_path):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)

    updated_files = module.update_repo_versions(repo_root, "2.0.0b1", templates="remote")

    assert "template/remote/{{cookiecutter.project_name}}/VERSION" in {p.as_posix() for p in updated_files}
    assert "template/builtin/{{cookiecutter.project_name}}/VERSION" not in {p.as_posix() for p in updated_files}
    assert (repo_root / "template/remote/{{cookiecutter.project_name}}/VERSION").read_text(
        encoding="utf-8"
    ) == "2.0.0b1"
    assert (repo_root / "template/builtin/{{cookiecutter.project_name}}/VERSION").read_text(
        encoding="utf-8"
    ) == "2.0.0rc12"


def test_parse_templates_defaults_to_builtin():
    module = load_update_versions_module()
    assert module.parse_templates(None) == ("builtin",)


@pytest.mark.parametrize("raw_templates", ["", "   ", "builtin,", ",remote", "unknown"])
def test_parse_templates_rejects_empty_or_unknown(raw_templates):
    module = load_update_versions_module()
    with pytest.raises(ValueError):
        module.parse_templates(raw_templates)


def test_main_defaults_to_builtin_when_templates_omitted(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)

    monkeypatch.setattr(
        sys,
        "argv",
        ["update_versions.py", "2.0.0b1", "--repo-root", str(repo_root)],
    )
    assert module.main() == 0
    assert (repo_root / "template/builtin/{{cookiecutter.project_name}}/VERSION").read_text(
        encoding="utf-8"
    ) == "2.0.0b1"
    assert (repo_root / "template/remote/{{cookiecutter.project_name}}/VERSION").read_text(
        encoding="utf-8"
    ) == "2.0.0rc12"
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
