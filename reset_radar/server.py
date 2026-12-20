"""Localhost-only HTTP server for ResetRadar."""

from __future__ import annotations

import json
import signal
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .engine import (
    build_dashboard_snapshot,
    cleanup_completed_items,
    get_evidence,
    load_config,
    refresh_all,
    send_test_notification,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


def make_handler(db_path: Path | None = None, events_path: Path | None = None, config_path: Path | None = None):
    class RadarHandler(BaseHTTPRequestHandler):
        server_version = "ResetRadar/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stdout.write(f"[reset-radar] {self.command} {urlparse(self.path).path} -> {fmt % args}\n")
            sys.stdout.flush()

        def _send_json(self, payload: Any, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html_bytes: bytes, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.end_headers()
            self.wfile.write(html_bytes)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            if path in ("/", "/index.html"):
                f = STATIC_DIR / "index.html"
                if not f.exists():
                    self._send_json({"error": "index.html missing"}, status=500)
                    return
                self._send_html(f.read_bytes())
                return
            if path == "/api/health":
                self._send_json({"status": "ok", "service": "reset-radar"})
                return
            if path == "/api/dashboard":
                inc = qs.get("include_simulated", ["0"])[0] in ("1", "true", "yes")
                self._send_json(build_dashboard_snapshot(db_path=db_path, config_path=config_path, include_simulated=inc))
                return
            if path == "/api/evidence":
                snap = build_dashboard_snapshot(db_path=db_path, config_path=config_path)
                self._send_json({"items": snap["evidence_index"]})
                return
            if path.startswith("/api/evidence/"):
                eid = path.split("/api/evidence/", 1)[1].strip("/")
                ev = get_evidence(eid, db_path=db_path)
                self._send_json(ev if ev else {"error": "not found"}, status=200 if ev else 404)
                return
            self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(min(length, 65536)) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except json.JSONDecodeError:
                body = {}
            if path == "/api/refresh":
                summary = refresh_all(db_path=db_path, events_path=events_path, config_path=config_path, skip_public=bool(body.get("skip_public", False)))
                self._send_json({"ok": True, "summary": summary})
                return
            if path == "/api/cleanup-completed":
                summary = cleanup_completed_items(db_path=db_path, events_path=events_path, config_path=config_path)
                self._send_json({"ok": True, "summary": summary})
                return
            if path == "/api/test-notification":
                res = send_test_notification(db_path=db_path, events_path=events_path, config_path=config_path)
                self._send_json({"ok": True, "result": res})
                return
            self._send_json({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

    return RadarHandler


def serve(
    host: str | None = None,
    port: int | None = None,
    *,
    db_path: Path | None = None,
    events_path: Path | None = None,
    config_path: Path | None = None,
) -> None:
    cfg = load_config(config_path)
    panel_cfg = cfg.get("panel") or {}
    bind_host = host or panel_cfg.get("host", "127.0.0.1")
    bind_port = int(port or panel_cfg.get("port", 18790))
    if bind_host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"Refusing to bind to non-loopback address: {bind_host}")

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

    httpd = ReusableThreadingHTTPServer((bind_host, bind_port), make_handler(db_path, events_path, config_path))

    def _shutdown(signum: int, _frame: Any) -> None:
        sys.stdout.write(f"[reset-radar] signal {signum}, shutting down...\n")
        sys.stdout.flush()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    sys.stdout.write(f"[reset-radar] listening on http://{bind_host}:{bind_port}\n")
    sys.stdout.flush()
    httpd.serve_forever()
