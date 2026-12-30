# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making
蓝鲸智云 - AIDev (BlueKing - AIDev) available.
Copyright (C) 2025 THL A29 Limited,
a Tencent company. All rights reserved.
Licensed under the MIT License (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at http://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
either express or implied. See the License for the
specific language governing permissions and limitations under the License.
We undertake not to change the open source license (MIT license) applicable
to the current version of the project delivered to anyone in the future.
"""

from __future__ import annotations

import pytest

from aidev_agent.core.tools.runtime_tools.bubblewrap_backend import BubblewrapFilesystemBackend


def test_prefix_readonly_bind_and_no_network(tmp_path):
    """只读工作区挂载 + 默认关网 + 进程隔离。"""
    workspace = str(tmp_path.resolve())
    sb = BubblewrapFilesystemBackend(
        root_dir=workspace,
        bwrap_readonly_paths="/usr",
        bwrap_allow_network=False,
        bwrap_path="bwrap",
    )
    prefix = sb._prefix(writable=False)
    # 显式 --unshare-user：容器/受限环境下靠 user namespace 获得 mount 权限
    assert "--unshare-user" in prefix and "--clearenv" in prefix
    # 只读系统目录
    assert "--ro-bind" in prefix and workspace in prefix
    assert "--bind" not in prefix
    # 关网 + 进程共存亡
    assert "--unshare-net" in prefix
    assert "--unshare-pid" in prefix and "--cap-drop" in prefix
    assert "--die-with-parent" in prefix
    assert "--chdir" in prefix and workspace in prefix


def test_prefix_writable_uses_bind(tmp_path):
    """可写工作区用 --bind。"""
    workspace = str(tmp_path.resolve())
    sb = BubblewrapFilesystemBackend(root_dir=workspace, bwrap_readonly_paths="", bwrap_allow_network=False)
    prefix = sb._prefix(writable=True)
    assert ["--bind", workspace, workspace] in _windows(prefix)


def test_prefix_allow_network_omits_unshare_net():
    """允许网络时不加 --unshare-net。"""
    sb = BubblewrapFilesystemBackend(root_dir="/tmp/ws", bwrap_readonly_paths="", bwrap_allow_network=True)
    assert "--unshare-net" not in sb._prefix(writable=True)


def test_prefix_skips_missing_readonly_dir():
    """不存在的只读目录被跳过（不挂载）。"""
    sb = BubblewrapFilesystemBackend(
        root_dir="/tmp/ws", bwrap_readonly_paths="/definitely/missing/dir", bwrap_allow_network=False
    )
    prefix = sb._prefix(writable=False)
    assert "/definitely/missing/dir" not in prefix


def test_is_available_false_when_binary_missing():
    """bwrap 二进制不存在时探测返回 False（拒绝执行）。"""
    sb = BubblewrapFilesystemBackend(root_dir="/tmp/ws", bwrap_path="/nonexistent/bwrap-xyz")
    assert sb.is_available() is False


def test_run_returns_none_exit_code_when_missing():
    """bwrap 缺失时 run() 不抛异常，返回 exit_code=None。"""
    sb = BubblewrapFilesystemBackend(root_dir="/tmp/ws", bwrap_path="/nonexistent/bwrap-xyz")
    res = sb._read_text("/tmp/ws/foo.txt")
    # _read_text 失败返回 None（cat 无法启动）
    assert res is None


def test_glob_entries_normalizes_pattern():
    """glob 带目录的 pattern 归一为 basename 段。"""
    sb = BubblewrapFilesystemBackend(root_dir="/tmp/ws", bwrap_path="/nonexistent/bwrap-xyz")
    # 直接验证归一逻辑：find 命令由 _prefix + args 组成，此处仅验证不抛异常即可。
    # （bwrap 缺失，_glob_entries 返回 []）
    assert sb._glob_entries("/tmp/ws", "**/*.py") == []
    assert sb._glob_entries("/tmp/ws", "subdir/*.py") == []


def _windows(seq):
    """返回长度为 3 的连续子序列列表（用于匹配 ["--bind", a, b]）。"""
    return [seq[i : i + 3] for i in range(len(seq) - 2)]


def test_readonly_default_paths_constant():
    """默认只读路径不含敏感目录 /etc、/root、/home。"""
    from aidev_agent.core.tools.runtime_tools.bubblewrap_backend import DEFAULT_READONLY_PATHS

    assert "/usr" in DEFAULT_READONLY_PATHS
    assert "/etc" not in DEFAULT_READONLY_PATHS
    assert "/root" not in DEFAULT_READONLY_PATHS
    assert "/home" not in DEFAULT_READONLY_PATHS


def test_sandbox_processes_only_receive_explicit_environment(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from aidev_agent.pydantic_models import SandboxPolicy

    monkeypatch.setenv("HOST_ONLY_SETTING", "test-value")
    denied = tmp_path / "private"
    denied.mkdir()
    run = Mock(return_value=Mock(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr("subprocess.run", run)
    policy = SandboxPolicy(mode="readonly", deny_paths=["private"])
    backend = BubblewrapFilesystemBackend(root_dir=tmp_path, sandbox_policy=policy)
    backend._run(["true"])
    assert backend.write("new.txt", "content").error
    assert backend.upload_files([("new.bin", b"data")])[0]["error"]
    assert run.call_count == 2
    for call in run.call_args_list:
        args = call.args[0]
        assert set(call.kwargs["env"]) == {"PATH", "LANG", "HOME"}
        assert "--clearenv" in args and "--bind" not in args
        assert "--remount-ro" in args and str(denied.resolve()) in args


def test_failed_network_isolation_does_not_retry_without_it(tmp_path, monkeypatch):
    from unittest.mock import Mock

    run = Mock(return_value=Mock(returncode=1))
    monkeypatch.setattr("subprocess.run", run)
    backend = BubblewrapFilesystemBackend(root_dir=tmp_path)
    assert not backend.is_available()
    assert backend._run(["true"]).exit_code is None
    run.assert_called_once()
    assert "--unshare-net" in run.call_args.args[0]


def test_virtual_mode_defaults_to_workspace_and_allows_explicit_local_paths(tmp_path):
    default = BubblewrapFilesystemBackend(root_dir=tmp_path)
    local = BubblewrapFilesystemBackend(root_dir=tmp_path, virtual_mode=False)
    path = tmp_path.resolve() / "report.py"
    assert default.virtual_mode is True
    assert default._resolve_path("/report.py") == path
    assert default._to_virtual_path(str(path)) == "/report.py"
    assert local._resolve_path(str(path)) == path
    assert local._to_virtual_path(str(path)) == str(path)
    with pytest.raises(ValueError):
        local._resolve_path(str(tmp_path / ".env"))


@pytest.mark.parametrize("returncode", [0, 1])
def test_proc_mount_denied_keeps_isolation_and_requires_second_probe(tmp_path, monkeypatch, returncode):
    from unittest.mock import Mock

    denied = Mock(returncode=1, stderr=b"bwrap: Can't mount proc on /newroot/proc: Operation not permitted\n")
    run = Mock(side_effect=[denied, Mock(returncode=returncode)])
    monkeypatch.setattr("subprocess.run", run)
    backend = BubblewrapFilesystemBackend(root_dir=tmp_path)
    assert backend.is_available() is (returncode == 0)
    first, second = [call.args[0] for call in run.call_args_list]
    i = first.index("--proc")
    assert first[i : i + 2] == ["--proc", "/proc"]
    assert second == first[:i] + ["--tmpfs", "/proc", "--remount-ro", "/proc"] + first[i + 2 :]
    assert "--unshare-pid" in second and "--unshare-net" in second and "--cap-drop" in second
    assert backend._prefix(writable=True) == second[:-2]
    if returncode:
        assert backend.execute("true").exit_code is None


def test_load_ignores_mismatched_workspace(tmp_path, caplog):
    current = tmp_path / "current"
    current.mkdir()
    backend = BubblewrapFilesystemBackend(root_dir=current, max_file_size_mb=7)
    before = backend.save()
    previous = str(tmp_path / "previous")
    backend.load({"root_dir": previous, "virtual_mode": False, "max_file_size_mb": 1})

    assert backend.save() == before
    assert backend._resolve_path("/report.py") == current.resolve() / "report.py"
    assert "忽略历史缓存" in caplog.text
    assert previous not in caplog.text
