"""只从镜像指定的私有源安装 Adapter wheel。引擎、依赖和用户卷保持不变。"""

import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit

from ..protocols.models import Settings

PACKAGE = "aidev-agent-adapter"
CURRENT_VERSION = version(PACKAGE)
_VERSION = re.compile(
    r"(?P<major>0|[1-9][0-9]*)\.(?P<minor>0|[1-9][0-9]*)\.(?P<patch>0|[1-9][0-9]*)"
    r"(?:(?P<pre_type>a|b|rc)(?P<pre_num>0|[1-9][0-9]*))?"
)
_PRE_RANK = {"a": 0, "b": 1, "rc": 2}
_PROBE = """
import sys
from importlib.metadata import version
from pathlib import Path
from aidev_agent_adapter import cli
from aidev_agent_adapter.services.upgrade import CURRENT_VERSION
if CURRENT_VERSION != sys.argv[1] or version("aidev-agent-adapter") != sys.argv[1]:
    sys.exit(1)
if not Path(cli.__file__).is_relative_to(sys.argv[2]):
    sys.exit(1)
"""


class RestartAdapter(Exception):
    """退出引擎及代理上下文后再替换进程，凭据不进入异常文本。"""

    def __init__(self, directory: Path, settings: Settings):
        super().__init__("Adapter upgrade prepared")
        self.directory = directory
        self.settings = settings


def parse_version(raw: str | None) -> tuple[int, int, int, int, int] | None:
    """解析 x.y.z 及可选 a/b/rc 预发布版本号，非法值返回 None。"""
    if not isinstance(raw, str) or len(raw) > 32:
        return None
    match = _VERSION.fullmatch(raw)
    if match is None:
        return None
    pre_type = match.group("pre_type")
    pre_rank = _PRE_RANK[pre_type] if pre_type is not None else 3
    pre_num = int(match.group("pre_num")) if pre_type is not None else 0
    return (int(match.group("major")), int(match.group("minor")), int(match.group("patch")), pre_rank, pre_num)


def should_upgrade(target: str | None, *, current: str | None = None) -> bool:
    """仅当目标版本严格高于当前版本时才执行升级；非法目标版本交由安装阶段显式拒绝。"""
    if not target:
        return False
    active = CURRENT_VERSION if current is None else current
    if target == active:
        return False
    parsed_target = parse_version(target)
    parsed_current = parse_version(active)
    if parsed_target is None or parsed_current is None:
        return True
    return parsed_target > parsed_current


def _install(target: str) -> Path:
    if not isinstance(target, str) or len(target) > 32 or not _VERSION.fullmatch(target):
        raise ValueError("invalid Adapter version")
    index = os.environ.get("AIDEV_ADAPTER_INDEX_URL") or os.environ.get("PIP_EXTRA_INDEX_URL", "")
    if any(char.isspace() for char in index):
        raise ValueError("expected a single Adapter index")
    url = urlsplit(index)
    if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
        raise ValueError("missing trusted Adapter index")
    directory = Path(tempfile.mkdtemp(prefix="aidev-wheel-", dir="/tmp"))
    # 不继承业务票据、用户 pip 配置、全局 extra-index 或工作目录的模块搜索路径。
    env = {"PIP_CONFIG_FILE": os.devnull, "HOME": str(directory), "PATH": os.defpath}
    try:
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-input",
                "--no-cache-dir",
                "--only-binary=:all:",
                "--no-deps",
                "--no-compile",
                "--retries=1",
                "--index-url",
                index,
                "--target",
                str(directory),
                f"{PACKAGE}=={target}",
            ],
            cwd=directory,
            env=env,
            check=True,
            timeout=25,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        subprocess.run(
            [sys.executable, "-P", "-s", "-c", _PROBE, target, str(directory)],
            cwd=directory,
            env={**env, "PYTHONPATH": str(directory)},
            check=True,
            timeout=10,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except BaseException:
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return directory


async def prepare_upgrade(target: str) -> Path:
    return await asyncio.to_thread(_install, target)


def restart(directory: Path, environment: dict[str, str]) -> None:
    # -P 禁止从可写 workspace 加载 Python 模块，-s 禁止用户 site-packages。
    env = {**environment, "PYTHONPATH": str(directory)}
    env.pop("AIDEV_TARGET_ADAPTER_VERSION", None)
    os.execve(
        sys.executable,
        [sys.executable, "-P", "-s", "-c", "from aidev_agent_adapter.cli import main; main()", "serve", "--runner"],
        env,
    )
