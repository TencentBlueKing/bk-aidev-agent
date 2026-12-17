"""校验 exec 前保留的直接子进程，不从用户卷读取 PID。"""

import asyncio
import os

from .process import terminate_process_group


class InheritedGateway:
    """exec 保留父子关系，但原事件循环的 Process 句柄已失效。只接管直接子进程。"""

    def __init__(self, pid: int):
        if type(pid) is not int or pid <= 1:
            raise ValueError("invalid child pid")
        self.pid = pid
        self._status: int | None = None

    @property
    def returncode(self):
        if self._status is None:
            try:
                done, status = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                self._status = -1
            else:
                if done:
                    self._status = os.waitstatus_to_exitcode(status)
        return self._status

    async def wait(self):
        while self.returncode is None:
            await asyncio.sleep(0.2)
        return self.returncode

    async def close(self):
        if self.returncode is not None:
            return
        await terminate_process_group(self, term_timeout=10.0)
