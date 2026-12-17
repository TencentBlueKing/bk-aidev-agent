"""将 Adapter 渲染的受管文件复制到引擎运行目录，不触碰会话和用户状态。"""

import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path

from ..packages.isolation import grant_engine_readonly_access


def copy_resource(source: Path, destination: Path) -> None:
    if source.is_symlink():
        raise ValueError("unexpected runtime resource symlink")
    if source.is_dir():
        destination.mkdir(mode=0o700)
        for child in source.iterdir():
            copy_resource(child, destination / child.name)
    elif source.is_file():
        shutil.copyfile(source, destination, follow_symlinks=False)
        destination.chmod(source.stat().st_mode & 0o700)
    elif source.exists():
        raise ValueError("unexpected runtime resource file type")


@contextmanager
def runtime_files(home: Path, snapshot: Path, names: list[str]):
    """先在同一文件系统暂存并改写代理地址，再替换受管项，移除已解绑的资源。"""
    if snapshot.is_symlink():
        raise ValueError("unexpected runtime snapshot symlink")
    with tempfile.TemporaryDirectory(prefix=".runtime-", dir=home.parent) as tmp:
        stage, backup = Path(tmp) / "next", Path(tmp) / "previous"
        stage.mkdir()
        backup.mkdir()
        for name in names:
            copy_resource(snapshot / name, stage / name)
        yield stage
        moved, installed = [], []
        try:
            for name in names:
                target = home / name
                if target.is_symlink() or target.exists():
                    target.rename(backup / name)
                    moved.append(name)
                if (stage / name).exists():
                    grant_engine_readonly_access(stage / name)
                    (stage / name).rename(target)
                    installed.append(name)
        except OSError:
            for name in reversed(installed):
                (home / name).rename(stage / name)
            for name in reversed(moved):
                (backup / name).rename(home / name)
            raise
