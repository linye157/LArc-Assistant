"""CLI entry point for LArc Assistant v2."""
from __future__ import annotations

import argparse
import json
import threading
import time
import webbrowser

import uvicorn

from .core import LocalWorkspaceStore
from .engine import CaptureBackend, FrameCapture, discover_ldplayer_instances
from .server import AppRuntime, create_app


def _cmd_serve(args: argparse.Namespace) -> None:
    store = LocalWorkspaceStore()
    migrated = store.migrate_legacy_profiles()
    if migrated:
        print(f"[LArc v2] 已自动无损导入 {len(migrated)} 份本地备赛单至 local/plans/")
    rt = AppRuntime(store=store)
    app = create_app(rt)
    url = f"http://{args.host}:{args.port}"
    if not args.no_browser:
        def _open() -> None:
            time.sleep(0.7)
            webbrowser.open(url)
        threading.Thread(target=_open, daemon=True).start()
    print(f"[LArc v2] 控制台已启动：{url}（按 Ctrl+C 退出）")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


def _cmd_bench(args: argparse.Namespace) -> None:
    instances = discover_ldplayer_instances()
    if not instances:
        raise SystemExit("未检测到运行中的雷电模拟器 9 实例")
    inst = instances[min(args.index, len(instances) - 1)]
    backend = CaptureBackend(args.backend)
    with FrameCapture(inst.render_hwnd, backend=backend, adb_serial=inst.adb_serial) as cap:
        for _ in range(args.rounds):
            cap.grab()
        print(json.dumps({"device": inst.to_dict(), "stats": cap.stats.to_dict()}, ensure_ascii=False, indent=2))


def _cmd_migrate(_args: argparse.Namespace) -> None:
    store = LocalWorkspaceStore()
    imported = store.migrate_legacy_profiles()
    print(json.dumps({"imported": imported, "count": len(imported)}, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(prog="larc", description="LArc Assistant v2 — 极速凯旋门与备赛控制台")
    sub = parser.add_subparsers(dest="cmd")

    p_serve = sub.add_parser("serve", help="启动现代 Web 控制台（默认）")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--no-browser", action="store_true")

    p_bench = sub.add_parser("bench", help="实测雷电 9 抓帧速度（毫秒级）")
    p_bench.add_argument("--index", type=int, default=0)
    p_bench.add_argument("--backend", default="printwindow", choices=["printwindow", "bitblt", "adb_raw"])
    p_bench.add_argument("--rounds", type=int, default=20)

    sub.add_parser("migrate", help="将旧版 data/profiles/*.local.json 无损迁移至 local/plans/")

    args = parser.parse_args()
    if args.cmd == "bench":
        _cmd_bench(args)
    elif args.cmd == "migrate":
        _cmd_migrate(args)
    else:
        if not hasattr(args, "host"):
            args.host, args.port, args.no_browser = "127.0.0.1", 8765, False
        _cmd_serve(args)


if __name__ == "__main__":
    main()
