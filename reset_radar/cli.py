"""Command-line entrypoint for ResetRadar."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .engine import build_dashboard_snapshot, cleanup_completed_items, refresh_all, send_test_notification
from .server import serve


def main() -> int:
    parser = argparse.ArgumentParser(prog="reset-radar", description="Minimal AI subscription quota & PM reset announcement monitor")
    parser.add_argument("--config", type=Path, default=None, help="Path to config.json")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="Run one collection + analysis + notification pass")
    p_check.add_argument("--bootstrap", action="store_true", help="Seed without sending notifications")
    p_check.add_argument("--skip-public", action="store_true", help="Only query local CLIs")

    p_serve = sub.add_parser("serve", help="Run local HTTP API & minimalist Web dashboard")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)

    sub.add_parser("status", help="Print current windows, reset news, and source health")
    sub.add_parser("cleanup", help="Archive completed resets and clear resolved banners")
    sub.add_parser("test-notify", help="Send a test local notification")

    args = parser.parse_args()
    if args.cmd == "check":
        print(json.dumps(refresh_all(config_path=args.config, bootstrap=args.bootstrap, skip_public=args.skip_public), ensure_ascii=False))
        return 0
    if args.cmd == "serve":
        serve(host=args.host, port=args.port, config_path=args.config)
        return 0
    if args.cmd == "cleanup":
        print(json.dumps(cleanup_completed_items(config_path=args.config), ensure_ascii=False))
        return 0
    if args.cmd == "test-notify":
        print(json.dumps(send_test_notification(config_path=args.config), ensure_ascii=False))
        return 0
    if args.cmd == "status":
        snap = build_dashboard_snapshot(config_path=args.config)
        print(json.dumps({"meta": snap["meta"], "summary": snap["summary"]}, ensure_ascii=False, indent=2))
        for w in snap["all_windows"]:
            print(f"[{w['color'].upper():6}] {w['agent']:11} | {w['account_masked']:26} | {w['model_group']:20} | rem={w['remaining_pct']}% | reset={w['primary_reset_shanghai']}")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
