"""只从镜像指定的私有源安装 Adapter wheel。引擎、依赖和用户卷保持不变。"""

import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextvars import ContextVar
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit

from . import native
from ..protocols.models import Settings

TIMINGS: ContextVar[dict | None] = ContextVar("upgrade_timings", default=None)
PACKAGE = "aidev-agent-adapter"
CURRENT_VERSION = version(PACKAGE)
_VERSION = re.compile(
    r"(?P<major>0|[1-9][0-9]*)\.(?P<minor>0|[1-9][0-9]*)\.(?P<patch>0|[1-9][0-9]*)"
    r"(?:(?P<pre_type>a|b|rc)(?P<pre_num>0|[1-9][0-9]*))?"
)
_PRE_RANK = {"a": 0, "b": 1, "rc": 2}
_PROBE = """
import ast
import sys
from importlib.metadata import distribution, version
from importlib.util import find_spec
from pathlib import Path
try:
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
except ImportError:
    from pip._vendor.packaging.requirements import Requirement
    from pip._vendor.packaging.specifiers import SpecifierSet

root = Path(sys.argv[2]).resolve()
dist = distribution("aidev-agent-adapter")
package = root / "aidev_agent_adapter"
if dist.name != "aidev-agent-adapter" or dist.version != sys.argv[1] or dist.locate_file("").resolve() != root:
    sys.exit(1)
if Path(find_spec("aidev_agent_adapter").origin).resolve() != package / "__init__.py":
    sys.exit(1)
if not any(ep.group == "console_scripts" and ep.name == dist.name and ep.value == "aidev_agent_adapter.cli:main"
           for ep in dist.entry_points):
    sys.exit(1)
if not SpecifierSet(dist.metadata.get("Requires-Python","")).contains(".".join(map(str,sys.version_info[:3]))):
    sys.exit(1)
for raw in dist.requires or ():
    req = Requirement(raw)
    if (not req.marker or req.marker.evaluate({"extra":""})) and not req.specifier.contains(version(req.name),prereleases=True):
        sys.exit(1)
for required in ("cli.py","services/upgrade.py","runtimes/registry.py","services/runner.py"):
    if not (package/required).is_file():
        sys.exit(1)
for source in package.rglob("*.py"):
    if not source.resolve().is_relative_to(package):
        sys.exit(1)
    compile(source.read_bytes(),str(source),"exec")
if not any(isinstance(node,ast.FunctionDef) and node.name=="main" for node in ast.parse((package/"cli.py").read_bytes()).body):
    sys.exit(1)
"""


class RestartAdapter(Exception):
    """退出引擎及代理上下文后再替换进程，凭据不进入异常文本。"""

    def __init__(self, directory: Path, settings: Settings, reload=None, carrier=None):
        super().__init__("Adapter upgrade prepared")
        self.prepared_at = time.monotonic_ns()
        self.directory = directory
        self.settings = settings
        self.reload = reload
        self.carrier = carrier or {}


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


def _install(target: str, *, require_native: bool = False, parent: str = "/tmp") -> Path:
    if not isinstance(target, str) or len(target) > 32 or not _VERSION.fullmatch(target):
        raise ValueError("invalid Adapter version")
    index = os.environ.get("AIDEV_ADAPTER_INDEX_URL") or os.environ.get("PIP_EXTRA_INDEX_URL", "")
    if any(char.isspace() for char in index):
        raise ValueError("expected a single Adapter index")
    url = urlsplit(index)
    if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
        raise ValueError("missing trusted Adapter index")
    directory = Path(tempfile.mkdtemp(prefix="aidev-wheel-", dir=parent))
    # 不继承业务票据、用户 pip 配置、全局 extra-index 或工作目录的模块搜索路径。
    env = {"PIP_CONFIG_FILE": os.devnull, "HOME": str(directory), "PATH": os.defpath}
    timings = TIMINGS.get()
    started = time.monotonic()
    stage = "install"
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
        if timings is not None:
            timings["install_ms"] = int((time.monotonic() - started) * 1000)
        stage = "verify"
        started = time.monotonic()
        subprocess.run(
            [sys.executable, "-P", "-s", "-c", _PROBE, target, str(directory)],
            cwd=directory,
            env={**env, "PYTHONPATH": str(directory)},
            check=True,
            timeout=10,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        package = directory / "aidev_agent_adapter"
        if require_native or os.path.lexists(package / "_native"):
            native.verify(package, target)
        if timings is not None:
            timings["verify_ms"] = int((time.monotonic() - started) * 1000)
    except BaseException:
        if timings is not None:
            timings["failed_stage"] = stage
            timings[stage + "_ms"] = int((time.monotonic() - started) * 1000)
        shutil.rmtree(directory, ignore_errors=True)
        raise
    return directory


async def prepare_upgrade(target: str) -> Path:
    return await asyncio.to_thread(_install, target)


def restart(directory: Path, environment: dict[str, str]) -> None:
    # -P 禁止从可写 workspace 加载 Python 模块，-s 禁止用户 site-packages。
    env = {**environment, "PYTHONPATH": str(directory)}
    env.pop("AIDEV_TARGET_ADAPTER_VERSION", None)
    if "AIDEV_UPGRADE_PREPARED_NS" in env:
        env["AIDEV_UPGRADE_EXEC_NS"] = str(time.monotonic_ns())
    os.execve(
        sys.executable,
        [sys.executable, "-P", "-s", "-c", "from aidev_agent_adapter.cli import main; main()", "serve", "--runner"],
        env,
    )


def exec_native(command: str) -> None:
    """Pure wheels keep Python entry points. An explicit override also permits emergency fallback."""
    package = Path(__file__).resolve().parents[1]
    if os.getenv("AIDEV_ADAPTER_IMPLEMENTATION") == "python" or not os.path.lexists(package / "_native"):
        return
    try:
        root = native.verify(package, CURRENT_VERSION)
        env = {**os.environ, "AIDEV_NATIVE_PYTHON": sys.executable}
        target = env.pop("AIDEV_TARGET_ADAPTER_VERSION", "")
        bootstrap = ["serve", "--runner"] if command == PACKAGE else ["--runner"]
        if sys.argv[1:] == bootstrap and should_upgrade(target):
            try:
                directory = _install(target)
                if not os.path.lexists(directory / "aidev_agent_adapter" / "_native"):
                    restart(directory, env)
                    return
                binary = directory / "aidev_agent_adapter" / "_native" / command
                os.execve(binary, [str(binary), *sys.argv[1:]], env)
            except Exception:
                print("Adapter upgrade failed; retaining current version", file=sys.stderr)
        binary = root / command
        os.execve(binary, [str(binary), *sys.argv[1:]], env)
    except Exception:
        raise SystemExit("Native Adapter validation or launch failed") from None
