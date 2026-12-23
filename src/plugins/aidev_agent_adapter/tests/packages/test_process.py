import asyncio
import os
import signal
import sys
import time

import pytest
from aidev_agent_adapter.packages import process as process_mod
from aidev_agent_adapter.packages.process import (
    run_until_terminated,
    signal_process_group,
    terminate_process_group,
)


async def test_sigterm_unwinds_runtime_cleanup_once(monkeypatch):
    loop = asyncio.get_running_loop()
    callbacks = {}
    monkeypatch.setattr(loop, "add_signal_handler", callbacks.__setitem__)
    monkeypatch.setattr(loop, "remove_signal_handler", callbacks.pop)
    cleaned = []

    async def runtime():
        try:
            loop.call_soon(callbacks[signal.SIGTERM])
            loop.call_soon(callbacks[signal.SIGTERM])
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)
            cleaned.append(True)

    await asyncio.create_task(run_until_terminated(runtime()))
    assert cleaned == [True]
    assert not callbacks


async def test_terminate_process_group_reaps_leader_and_grandchild():
    """OPT-07a: 独立进程组启动的子进程及其后台孙进程在停止时被 killpg 整组清场。"""
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdout is not None
    grandchild_pid = int((await asyncio.wait_for(proc.stdout.readline(), timeout=5.0)).decode().strip())
    assert os.getpgid(proc.pid) == proc.pid
    assert os.getpgid(grandchild_pid) == proc.pid

    await terminate_process_group(proc, term_timeout=2.0, isolated=True)
    assert proc.returncode is not None

    # 等待内核回收孙进程，确认不存在存活的孤儿进程
    for _ in range(40):
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.05)
    else:
        os.kill(grandchild_pid, signal.SIGKILL)
        pytest.fail("grandchild process survived terminate_process_group")


def test_signal_process_group_handles_permission_and_missing_errors(monkeypatch):
    """OPT-07a: signal_process_group 妥善忽略 ProcessLookupError 与 PermissionError 且绝不误杀自身进程组。"""
    killpg_calls: list[tuple[int, int]] = []
    kill_calls: list[tuple[int, int]] = []

    def fake_killpg(pgid: int, sig: int) -> None:
        killpg_calls.append((pgid, sig))
        raise PermissionError("denied")

    def fake_kill(pid: int, sig: int) -> None:
        kill_calls.append((pid, sig))
        raise ProcessLookupError("gone")

    monkeypatch.setattr(process_mod.os, "getpgrp", lambda: 100)
    monkeypatch.setattr(process_mod.os, "getpgid", lambda pid: pid)
    monkeypatch.setattr(process_mod.os, "killpg", fake_killpg)
    monkeypatch.setattr(process_mod.os, "kill", fake_kill)

    signal_process_group(200, signal.SIGTERM)
    assert killpg_calls == [(200, signal.SIGTERM)]
    assert kill_calls == [(200, signal.SIGTERM)]

    # 不对自身进程组调用 killpg
    killpg_calls.clear()
    kill_calls.clear()
    signal_process_group(100, signal.SIGTERM)
    assert killpg_calls == []
    assert kill_calls == [(100, signal.SIGTERM)]


async def test_terminate_process_group_bounds_blocked_stdin_close():
    """P2-2: 子进程不读取 stdin 且缓冲区写满 1 MiB 时，关闭 stdin 必须受超时预算约束并继续终止进程组。"""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)",
        stdin=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdin is not None
    # 写入 1 MiB 填满管道缓冲，确保 drain() 在不读 stdin 的子进程上必然阻塞
    proc.stdin.write(b"x" * (1024 * 1024))

    started = time.monotonic()
    await terminate_process_group(
        proc,
        stdin_timeout=0.05,
        term_timeout=0.05,
        close_stdin=True,
        isolated=True,
    )
    elapsed = time.monotonic() - started

    assert proc.returncode is not None
    assert elapsed < 0.5
    with pytest.raises(ProcessLookupError):
        os.kill(proc.pid, 0)


async def test_terminate_process_group_bounds_sigkill_wait_when_stderr_pipe_paused():
    """子进程忽略 SIGTERM 且在关闭 stdin 后向无人排空的 stderr 写入大量数据时，SIGKILL 收尾仍受有界超时保护。"""
    script = (
        "import os, signal, sys, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "sys.stdin.read()\n"
        "for _ in range(100):\n"
        "    try:\n"
        "        os.write(2, b'E' * 4096)\n"
        "    except OSError:\n"
        "        break\n"
        "time.sleep(60)\n"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    started = time.monotonic()
    await terminate_process_group(
        proc,
        stdin_timeout=0.1,
        term_timeout=0.1,
        kill_timeout=0.2,
        close_stdin=True,
        isolated=True,
    )
    elapsed = time.monotonic() - started

    assert proc.returncode is not None
    assert elapsed < 1.5
    with pytest.raises(ProcessLookupError):
        os.kill(proc.pid, 0)
