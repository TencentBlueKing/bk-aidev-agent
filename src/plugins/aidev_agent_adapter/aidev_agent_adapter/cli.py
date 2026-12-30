"""本机同步、轮询、ACP Chat、事件续传与多 Runtime 统一运行入口。凭据仅从环境读取。"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from .api.bk_aidev import PlatformClient
from .packages.process import run_until_terminated
from .protocols.models import load_settings
from .runtimes.registry import run_from_env, run_runtime
from .services.adapter import Adapter
from .services.config_sync import ConfigSynchronizer
from .services.device import run_device
from .services.journal import Journal

__all__ = ["load_settings", "main", "run"]


async def run(args) -> None:
    if args.action == "device":
        await run_device(args.config, args.operation)
        return
    if args.action == "serve":
        if args.config:
            await run_runtime(args.config, None if args.runner else sys.stdin.read())
        else:
            await run_from_env()
        return

    settings = load_settings(args.config)
    if args.action == "replay":
        journal = Journal(settings.journal_path, settings.identity)
        try:
            after = args.after
            while batch := journal.replay(args.run_id, after):
                for envelope in batch:
                    print(json.dumps(envelope, ensure_ascii=False), flush=True)
                    after = envelope["sequence"]
        finally:
            journal.close()
        return
    platform = PlatformClient(settings)
    sync = ConfigSynchronizer(settings, platform)
    try:
        if args.action in {"sync", "watch"}:
            while True:
                try:
                    snapshot = await sync.sync()
                    print(
                        json.dumps(
                            {
                                "revision": snapshot.revision,
                                "path": str(snapshot.path),
                                "environment": snapshot.environment,
                            }
                        ),
                        flush=True,
                    )
                except Exception:
                    if args.action != "watch":
                        raise
                    print("Configuration sync failed; previous snapshot retained", file=sys.stderr, flush=True)
                if args.action != "watch":
                    return
                await asyncio.sleep(settings.poll_seconds)
        snapshot = await sync.sync()
        adapter = Adapter(settings, snapshot)
        try:
            if args.action == "chat":
                await adapter.submit(args.run_id, args.thread_id, sys.stdin.read())
            async for envelope in adapter.events(args.run_id, args.after):
                print(json.dumps(envelope, ensure_ascii=False), flush=True)
        finally:
            await adapter.close()
    finally:
        await platform.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="AIDev 配置同步、ACP / AG-UI 适配与多 Runtime 启动")
    parser.add_argument("--config", type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("device").add_argument("operation", choices=("enroll", "start", "discover", "revoke"))
    sub.add_parser("sync")
    sub.add_parser("watch")
    serve = sub.add_parser("serve")
    serve.add_argument("--runner", action="store_true")
    for action in ("chat", "replay"):
        command = sub.add_parser(action)
        command.add_argument("--run-id", required=True)
        command.add_argument("--after", type=int, default=0)
        if action == "chat":
            command.add_argument("--thread-id", required=True)
    args = parser.parse_args()
    if args.action == "serve":
        if not args.config and not args.runner:
            parser.error("--config is required for a single prompt")
    elif not args.config:
        parser.error("--config is required for this action")
    try:
        asyncio.run(run_until_terminated(run(args)))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Exception:
        # HTTP 异常、校验异常和引擎异常可能携带凭据，不直接打印原始异常。
        print("Adapter failed; check configuration, platform access and engine availability", file=sys.stderr)
        raise SystemExit(1) from None
