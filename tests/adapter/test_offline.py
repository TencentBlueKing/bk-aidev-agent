import io
import json
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile, ZipInfo

import pytest
from launcher import __main__ as entry
from launcher import installer as start


def wheel(name, version, files):
    buffer = io.BytesIO()
    prefix = f"{name}-{version}.dist-info"
    with ZipFile(buffer, "w") as z:
        z.writestr(
            prefix + "/METADATA",
            f"Metadata-Version: 2.1\nName: {name.replace('_', '-')}\nVersion: {version}\n",
        )
        z.writestr(
            prefix + "/WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        if name == "aidev_agent_adapter":
            z.writestr(
                prefix + "/entry_points.txt",
                "[console_scripts]\naidev-agent-adapter = aidev_agent_adapter.cli:main\n",
            )
        for path, data in files.items():
            z.writestr(path, data)
        z.writestr(prefix + "/RECORD", "".join(path + ",,\n" for path in z.namelist()))
    return buffer.getvalue()


@pytest.mark.parametrize("case", ["ok", "version", "path", "link", "metadata", "ambiguous"])
def test_offline_bundle(tmp_path, case):
    archive = tmp_path / "bundle.zip"
    with ZipFile(archive, "w") as z:
        z.writestr(
            "manifest.json",
            json.dumps(dict(schema_version=1, launcher_contract_version=1, version="1.0.0", default_impl="python")),
        )
        for entry in start.STARTUP:
            z.writestr(entry, b"entry")
        z.writestr(
            "python/aidev_agent_adapter-1.0.0-py3-none-any.whl",
            wheel(
                "aidev_agent_adapter",
                "1.0.0",
                {
                    "aidev_agent_adapter/": b"",
                    "aidev_agent_adapter/cli.py": "import sys\ndef main(): assert sys.argv[1:] == ['serve','--help']",
                },
            ),
        )
        z.writestr(
            "python/deps/example-1-py3-none-any.whl",
            wheel(
                "ExAmPle",
                "2" if case == "metadata" else "1",
                {"extra-1.dist-info/METADATA": "bad"}
                if case == "ambiguous"
                else {"example/": b"", "example/__init__.py": b""},
            ),
        )
        if case == "path":
            z.writestr("../outside", "bad")
        if case == "link":
            z.getinfo("launcher/installer.py").external_attr = 0o120777 << 16
    if case != "ok":
        with pytest.raises((ValueError, KeyError)):
            start.install(tmp_path, archive, "1.0.1" if case == "version" else "1.0.0")
        assert not (tmp_path / "outside").exists()
        return
    assert start.install(tmp_path, archive, "1.0.0") == "1.0.0"
    (tmp_path / "run.next").rename(tmp_path / "run")
    start.probe(tmp_path, "1.0.0")
    assert not (tmp_path / "run/python").exists()
    assert not (tmp_path / "run/launcher").exists()
    start.ensure_environment(tmp_path)
    (tmp_path / ".venv/.version").unlink()
    with pytest.raises(ValueError, match="incomplete"):
        start.ensure_environment(tmp_path)


def test_pac_template_has_only_startup_files():
    root = Path(__file__).resolve().parents[2] / "template/adapter"
    entries = {item.relative_to(root).as_posix(): item for item in root.rglob("*")}
    assert set(entries) == {
        "manifest.json",
        "supervisord.conf",
        "launcher",
        "launcher/__main__.py",
        "launcher/installer.py",
        "launcher/recovery.py",
        "launcher/diagnostics.py",
    }
    for name, item in entries.items():
        assert not item.is_symlink()
        assert item.is_dir() if name == "launcher" else item.is_file()


def test_install_only_does_not_patch_openclaw(tmp_path, monkeypatch):
    root = tmp_path / "adapter"
    root.mkdir()
    (root / "install.zip").touch()
    (root / "run.next").mkdir()
    openclaw = tmp_path / "runtime/node_modules/openclaw"
    openclaw.mkdir(parents=True)
    monkeypatch.setattr(entry, "ROOT", root)
    monkeypatch.setattr(entry.os, "umask", Mock())
    monkeypatch.setattr(entry.diagnostics, "event", Mock())
    monkeypatch.setattr(entry, "install", Mock(return_value="1.0.0"))
    monkeypatch.setattr(entry, "probe", Mock())
    bridge = Mock()
    monkeypatch.setattr("subprocess.run", bridge)
    assert entry.main(["--install-only", "1.0.0"]) == 0
    bridge.assert_not_called()
    assert (root / "run").exists() and not (root / "install.zip").exists()
    with pytest.raises(ValueError):
        entry.main(["--install-only", "1.0.0"])


@pytest.mark.parametrize(
    "path,mode,data,valid",
    [
        ("pkg/", 0, b"", True),
        ("pkg/", 0o040755, b"", True),
        ("pkg/", 0o040755, b"x", False),
        ("pkg/", 0o100644, b"", False),
        ("pkg/", 0o120777, b"", False),
        ("pkg", 0o040755, b"", False),
        ("pkg//", 0, b"", False),
        ("pkg//sub/", 0, b"", False),
        ("pkg/../", 0, b"", False),
        ("/pkg/", 0, b"", False),
        ("pkg/module.py/", 0, b"", False),
    ],
)
def test_wheel_directory_entries(path, mode, data, valid):
    buf = io.BytesIO()
    with ZipFile(buf, "w") as wheel:
        wheel.writestr("pkg/module.py", "pass")
        entry = ZipInfo(path)
        entry.external_attr = (mode << 16) | 0x10
        wheel.writestr(entry, data)
    with ZipFile(buf) as wheel:
        if valid:
            start._validate_wheel(wheel)
        else:
            with pytest.raises(ValueError, match="unsafe wheel"):
                start._validate_wheel(wheel)
