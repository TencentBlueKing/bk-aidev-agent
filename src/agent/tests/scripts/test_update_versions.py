from __future__ import annotations

import importlib.util
import json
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
        repo_root / "src/plugins/aidev_agent_adapter/pyproject.toml",
        """
        [project]
        name = "aidev-agent-adapter"
        version = "0.2.89"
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
        "template/adapter/manifest.json",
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
    assert module.check_adapter_version_consistency(repo_root) == "0.2.89"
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
        "template/adapter/manifest.json",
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


def _set_adapter_fixture(
    repo_root: Path, pyproject_version: str = "0.2.89", template_version: str | None = "0.2.89"
) -> None:
    write_file(
        repo_root / "src/plugins/aidev_agent_adapter/pyproject.toml",
        f"""
        [project]
        name = "aidev-agent-adapter"
        version = "{pyproject_version}"
        """,
    )
    adapter_version_file = repo_root / "template/adapter/manifest.json"
    if template_version is None:
        adapter_version_file.unlink(missing_ok=True)
    else:
        write_file(
            adapter_version_file,
            json.dumps(
                {
                    "schema_version": 1,
                    "version": template_version,
                    "default_impl": "python",
                    "launcher_contract_version": 1,
                }
            ),
        )


def test_real_repo_adapter_version_matches_template():
    module = load_update_versions_module()
    repo_root = Path(__file__).resolve().parents[4]
    version = module.check_adapter_version_consistency(repo_root)
    assert version == module.read_adapter_version(repo_root)


@pytest.mark.parametrize("initial_template_version", ["0.2.89", None])
def test_bulk_release_version_reads_adapter_version_from_pyproject_even_with_builtin_only(
    tmp_path, monkeypatch, capsys, initial_template_version
):
    """不传 adapter 参数，批量发版直接读取 aidev_agent_adapter/pyproject.toml 写入 adapter/manifest.json"""
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _set_adapter_fixture(repo_root, "0.2.90", initial_template_version)

    monkeypatch.setattr(
        sys,
        "argv",
        ["update_versions.py", "3.2.0rc305", "--templates", "builtin", "--repo-root", str(repo_root)],
    )
    assert module.main() == 0
    assert "Error:" not in capsys.readouterr().out
    assert (repo_root / "template/builtin/{{cookiecutter.project_name}}/VERSION").read_text(
        encoding="utf-8"
    ) == "3.2.0rc305"
    # 仅选 builtin 时，remote 的 SDK 版本保持原样，adapter/manifest.json 直接从源包 pyproject.toml 同步
    assert (repo_root / "template/remote/{{cookiecutter.project_name}}/VERSION").read_text(
        encoding="utf-8"
    ) == "2.0.0rc12"
    assert '"aidev-bkplugin==1.1.0b9"' in (
        repo_root / "template/remote/{{cookiecutter.project_name}}/pyproject.toml"
    ).read_text(encoding="utf-8")
    assert module.check_adapter_version_consistency(repo_root) == "0.2.90"


@pytest.mark.parametrize("bad_adapter_version", ["0.2.90rc01", "0.2.90.dev1", "01.2.3", "0.2", "latest"])
def test_bulk_release_rejects_invalid_adapter_pyproject_without_modifying_files(
    tmp_path, monkeypatch, capsys, bad_adapter_version
):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _set_adapter_fixture(repo_root, bad_adapter_version, "0.2.89")
    before = {path: path.read_bytes() for path in repo_root.rglob("*") if path.is_file()}

    monkeypatch.setattr(
        sys,
        "argv",
        ["update_versions.py", "3.2.0rc305", "--templates", "builtin,remote", "--repo-root", str(repo_root)],
    )
    assert module.main() == 1
    assert "Error:" in capsys.readouterr().out
    assert {path: path.read_bytes() for path in repo_root.rglob("*") if path.is_file()} == before


def test_bulk_release_fails_when_adapter_pyproject_missing(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    (repo_root / "src/plugins/aidev_agent_adapter/pyproject.toml").unlink()
    before = {path: path.read_bytes() for path in repo_root.rglob("*") if path.is_file()}

    monkeypatch.setattr(
        sys,
        "argv",
        ["update_versions.py", "3.2.0rc305", "--templates", "builtin", "--repo-root", str(repo_root)],
    )
    assert module.main() == 1
    assert "Error:" in capsys.readouterr().out
    assert {path: path.read_bytes() for path in repo_root.rglob("*") if path.is_file()} == before


def test_check_and_sync_adapter_version_consistency(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _set_adapter_fixture(repo_root, "0.2.90", "0.2.89")

    with pytest.raises(ValueError, match="manifest.json"):
        module.check_adapter_version_consistency(repo_root)

    monkeypatch.setattr(sys, "argv", ["update_versions.py", "--sync-adapter-version", "--repo-root", str(repo_root)])
    assert module.main() == 0
    assert module.check_adapter_version_consistency(repo_root) == "0.2.90"

    monkeypatch.setattr(sys, "argv", ["update_versions.py", "--check-adapter-version", "--repo-root", str(repo_root)])
    assert module.main() == 0
    assert "Adapter version consistent: 0.2.90" in capsys.readouterr().out


@pytest.mark.parametrize("scenario", ["missing_file", "mismatch"])
def test_check_adapter_version_cli_fails_on_missing_or_mismatch(tmp_path, monkeypatch, capsys, scenario):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _set_adapter_fixture(repo_root, "0.2.90", None if scenario == "missing_file" else "0.2.89")

    monkeypatch.setattr(sys, "argv", ["update_versions.py", "--check-adapter-version", "--repo-root", str(repo_root)])
    assert module.main() == 1
    assert "Error:" in capsys.readouterr().out


@pytest.mark.parametrize("prerelease_version", ["0.2.90a1", "0.2.90b2", "0.2.90rc1", "0.2.93rc333"])
def test_sync_and_check_adapter_version_accepts_prerelease_suffixes(tmp_path, monkeypatch, capsys, prerelease_version):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _set_adapter_fixture(repo_root, prerelease_version, "0.2.89")

    monkeypatch.setattr(sys, "argv", ["update_versions.py", "--sync-adapter-version", "--repo-root", str(repo_root)])
    assert module.main() == 0
    assert json.loads((repo_root / "template/adapter/manifest.json").read_text()) == {
        "schema_version": 1,
        "launcher_contract_version": 1,
        "default_impl": "python",
        "version": prerelease_version,
    }
    assert not (repo_root / "template/adapter/VERSION").exists()
    assert module.check_adapter_version_consistency(repo_root) == prerelease_version

    monkeypatch.setattr(sys, "argv", ["update_versions.py", "--check-adapter-version", "--repo-root", str(repo_root)])
    assert module.main() == 0
    assert f"Adapter version consistent: {prerelease_version}" in capsys.readouterr().out


def test_sync_adapter_version_cli_fails_on_invalid_source_version(tmp_path, monkeypatch, capsys):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    _set_adapter_fixture(repo_root, "0.2.90.dev1", "0.2.89")

    monkeypatch.setattr(sys, "argv", ["update_versions.py", "--sync-adapter-version", "--repo-root", str(repo_root)])
    assert module.main() == 1
    assert "Error:" in capsys.readouterr().out
    assert json.loads((repo_root / module.ADAPTER_MANIFEST_REL_PATH).read_text())["version"] == "0.2.89"


@pytest.mark.parametrize("bad_version", ['1.0.0"\nmalicious="1', "1.0.0;rm -rf /", "invalid-ver"])
def test_main_rejects_invalid_bulk_version_without_modifying_files(tmp_path, monkeypatch, capsys, bad_version):
    module = load_update_versions_module()
    repo_root = tmp_path / "repo"
    create_repo_fixture(repo_root)
    before = {path: path.read_bytes() for path in repo_root.rglob("*") if path.is_file()}

    monkeypatch.setattr(
        sys,
        "argv",
        ["update_versions.py", bad_version, "--templates", "builtin,remote", "--repo-root", str(repo_root)],
    )
    assert module.main() == 1
    assert "Error:" in capsys.readouterr().out
    assert {path: path.read_bytes() for path in repo_root.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        "{",
        "[]",
        "{}",
        '{"schema_version":1,"default_impl":"python","version":"0.2.89"}',
        '{"schema_version":1,"default_impl":"python","version":"0.2.89","launcher_contract_version":true}',
        '{"schema_version":1,"default_impl":"python","version":"0.2.89","launcher_contract_version":1.0}',
        '{"schema_version":1,"default_impl":"python","version":"0.2.89","launcher_contract_version":2}',
        '{"schema_version":1,"launcher_contract_version":1,"default_impl":"python","version":"0.2.88","version":"0.2.89"}',
        '{"schema_version":true,"launcher_contract_version":1,"default_impl":"python","version":"0.2.89"}',
        '{"schema_version":1,"launcher_contract_version":1,"default_impl":"python","python":{"version":"0.2.90"}}',
        '{"schema_version":1,"launcher_contract_version":1,"default_impl":"python","version":"0.2.89","extra":{}}',
    ],
)
def test_manifest_check_is_read_only_and_sync_repairs(tmp_path, monkeypatch, capsys, invalid):
    module = load_update_versions_module()
    create_repo_fixture(tmp_path)
    manifest = tmp_path / "template/adapter/manifest.json"
    if invalid is not None:
        write_file(manifest, invalid)
    monkeypatch.setattr(sys, "argv", ["update_versions.py", "--check-adapter-version", "--repo-root", str(tmp_path)])
    assert module.main() == 1
    assert "manifest.json" in capsys.readouterr().out
    assert (manifest.read_text() if manifest.exists() else None) == invalid
    module.sync_template_adapter_version(tmp_path)
    assert module.main() == 0


def test_builtin_sdk_sync_skips_adapter(tmp_path):
    module = load_update_versions_module()
    create_repo_fixture(tmp_path)
    (tmp_path / module.ADAPTER_PYPROJECT_REL_PATH).unlink()
    manifest = tmp_path / module.ADAPTER_MANIFEST_REL_PATH
    write_file(manifest, "untouched")
    _, updated = module.sync_template_sdk_versions(tmp_path, templates="builtin")
    assert all(path.parts[:2] == ("template", "builtin") for path in updated)
    assert manifest.read_text() == "untouched"
    with pytest.raises(ValueError, match="Unknown template"):
        module.parse_templates("adapter")


def test_sync_creates_shared_metadata_without_remote(tmp_path):
    module = load_update_versions_module()
    write_file(tmp_path / module.ADAPTER_PYPROJECT_REL_PATH, '[project]\nversion = "0.2.93rc333"')
    module.sync_template_adapter_version(tmp_path)
    assert module.check_adapter_version_consistency(tmp_path) == "0.2.93rc333"
    assert not (tmp_path / "template/remote").exists()
    assert not (
        Path(__file__).resolve().parents[4] / "template/remote/{{cookiecutter.project_name}}/ADAPTER_VERSION"
    ).exists()


@pytest.mark.parametrize("invalid", [" 0.2.89", "0.2.89 ", "0.2.89\n\n", "0.2.89\n1.0.0"])
def test_shared_version_check_rejects_noncanonical_content(tmp_path, invalid):
    module = load_update_versions_module()
    create_repo_fixture(tmp_path)
    module.sync_template_adapter_version(tmp_path)
    shared = tmp_path / module.ADAPTER_MANIFEST_REL_PATH
    invalid = json.dumps(module.adapter_manifest(invalid))
    shared.write_text(invalid)
    with pytest.raises(ValueError):
        module.check_adapter_version_consistency(tmp_path)
    assert shared.read_text() == invalid


def test_release_ignores_legacy_remote_version(tmp_path):
    module = load_update_versions_module()
    create_repo_fixture(tmp_path)
    legacy = tmp_path / "template/remote/{{cookiecutter.project_name}}/ADAPTER_VERSION"
    write_file(legacy, "9.9.9")
    _set_adapter_fixture(tmp_path, "0.2.93rc333", None)
    module.update_repo_versions(tmp_path, "3.2.0", templates="builtin")
    assert legacy.read_text() == "9.9.9"
    assert module.check_adapter_version_consistency(tmp_path) == "0.2.93rc333"
