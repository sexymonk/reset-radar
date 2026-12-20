"""SQLite WAL storage & scrubbed JSONL event audit log."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from . import __version__
from .paths import resolve_db_path, resolve_events_path
from .security import is_excluded_obj, scrub_obj
from .timeutil import iso_now

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA busy_timeout=30000;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS posts (
  post_key TEXT PRIMARY KEY,
  post_id TEXT,
  author TEXT,
  text TEXT,
  created_at TEXT,
  url TEXT,
  query TEXT,
  instance TEXT,
  first_seen_at TEXT,
  relevant INTEGER
);

CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  started_at TEXT,
  finished_at TEXT,
  fetched INTEGER DEFAULT 0,
  relevant INTEGER DEFAULT 0,
  errors INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS quota_windows (
  window_id TEXT PRIMARY KEY,
  agent TEXT NOT NULL,
  account_id TEXT NOT NULL,
  account_masked TEXT NOT NULL,
  plan TEXT,
  model_group TEXT NOT NULL,
  quota_type TEXT NOT NULL,
  quota_type_label TEXT NOT NULL,
  remaining_pct REAL,
  used_pct REAL,
  display_value TEXT,
  disabled INTEGER DEFAULT 0,
  last_read_at_utc TEXT NOT NULL,
  official_reset_at_utc TEXT,
  x_announced_reset_at_utc TEXT,
  predicted_reset_at_utc TEXT,
  original_timezone TEXT,
  source_name TEXT NOT NULL,
  source_url TEXT,
  source_priority INTEGER DEFAULT 1,
  credibility TEXT NOT NULL,
  read_status TEXT NOT NULL DEFAULT 'ok',
  read_error TEXT,
  prev_remaining_pct REAL,
  prev_reset_at_utc TEXT,
  last_quota_delta TEXT,
  last_quota_change_at_utc TEXT,
  actual_reset_confirmed INTEGER DEFAULT 0,
  confirmed_reset_at_utc TEXT,
  quota_recovered_after_reset INTEGER DEFAULT 0,
  reset_unconfirmed_flag INTEGER DEFAULT 0,
  has_conflict INTEGER DEFAULT 0,
  conflict_summary TEXT,
  notified_stages TEXT DEFAULT '[]',
  evidence_id TEXT,
  notes TEXT,
  is_simulated INTEGER DEFAULT 0,
  updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS window_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  window_id TEXT NOT NULL,
  recorded_at_utc TEXT NOT NULL,
  remaining_pct REAL,
  official_reset_at_utc TEXT,
  read_status TEXT NOT NULL,
  read_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_window_history_wid_time ON window_history(window_id, recorded_at_utc DESC);

CREATE TABLE IF NOT EXISTS announcements (
  announcement_id TEXT PRIMARY KEY,
  agent TEXT NOT NULL,
  account_scope TEXT NOT NULL DEFAULT 'global',
  quota_type TEXT NOT NULL,
  quota_type_label TEXT NOT NULL,
  author TEXT NOT NULL,
  text TEXT NOT NULL,
  source_name TEXT NOT NULL,
  source_priority INTEGER NOT NULL,
  source_url TEXT,
  published_at_utc TEXT NOT NULL,
  original_timezone TEXT NOT NULL,
  time_kind TEXT NOT NULL,
  is_relative INTEGER DEFAULT 0,
  raw_time_phrase TEXT,
  relative_explanation TEXT,
  announced_reset_at_utc TEXT,
  predicted_reset_at_utc TEXT,
  credibility TEXT NOT NULL,
  evidence_count INTEGER DEFAULT 1,
  independent_sources TEXT DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'announced',
  linked_window_ids TEXT DEFAULT '[]',
  actual_reset_confirmed INTEGER DEFAULT 0,
  quota_recovered_after_reset INTEGER DEFAULT 0,
  notified_stages TEXT DEFAULT '[]',
  evidence_id TEXT,
  is_simulated INTEGER DEFAULT 0,
  first_seen_at_utc TEXT NOT NULL,
  updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conflicts (
  conflict_id TEXT PRIMARY KEY,
  agent TEXT NOT NULL,
  account_masked TEXT NOT NULL,
  window_id TEXT NOT NULL,
  announcement_id TEXT,
  window_a_label TEXT NOT NULL,
  window_a_reset_utc TEXT,
  window_a_orig_tz TEXT,
  window_a_source TEXT NOT NULL,
  window_b_label TEXT NOT NULL,
  window_b_reset_utc TEXT,
  window_b_orig_tz TEXT,
  window_b_source TEXT NOT NULL,
  diff_hours REAL,
  explanation TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  notified INTEGER DEFAULT 0,
  evidence_id TEXT,
  is_simulated INTEGER DEFAULT 0,
  detected_at_utc TEXT NOT NULL,
  updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dedup_key TEXT NOT NULL UNIQUE,
  trigger_type TEXT NOT NULL,
  agent TEXT NOT NULL,
  account_masked TEXT NOT NULL,
  quota_type_label TEXT NOT NULL,
  expected_time_utc TEXT,
  expected_time_local TEXT,
  original_timezone TEXT,
  source_label TEXT NOT NULL,
  credibility TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  delivered INTEGER DEFAULT 0,
  delivery_note TEXT,
  is_simulated INTEGER DEFAULT 0,
  sent_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence (
  evidence_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  agent TEXT NOT NULL,
  source_name TEXT NOT NULL,
  source_url TEXT,
  captured_at_utc TEXT NOT NULL,
  payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_health (
  source_id TEXT PRIMARY KEY,
  source_name TEXT NOT NULL,
  kind TEXT NOT NULL,
  priority INTEGER NOT NULL,
  agent TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'unknown',
  successes INTEGER DEFAULT 0,
  failures INTEGER DEFAULT 0,
  last_success_at_utc TEXT,
  last_failure_at_utc TEXT,
  last_error TEXT,
  last_duration_ms INTEGER,
  updated_at_utc TEXT NOT NULL
);
"""


def connect_db(db_path: Path | None = None) -> sqlite3.Connection:
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    return conn


def log_jsonl(event: dict[str, Any], events_path: Path | None = None) -> bool:
    if is_excluded_obj(event):
        return False
    safe = scrub_obj(event, mask_emails=True)
    safe.setdefault("at_utc", iso_now())
    safe.setdefault("version", __version__)
    path = resolve_events_path(events_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(safe, ensure_ascii=False) + "\n")
    return True


def store_evidence(
    conn: sqlite3.Connection,
    *,
    kind: str,
    agent: str,
    source_name: str,
    source_url: str | None,
    payload: Any,
    captured_at_utc: str | None = None,
) -> str:
    ts = captured_at_utc or iso_now()
    safe_payload = scrub_obj(payload, mask_emails=True)
    serialized = json.dumps(safe_payload, ensure_ascii=False, sort_keys=True)
    eid = "ev_" + hashlib.sha256(f"{kind}|{agent}|{source_name}|{ts[:16]}|{serialized}".encode("utf-8")).hexdigest()[:16]
    conn.execute(
        """INSERT OR REPLACE INTO evidence(evidence_id, kind, agent, source_name, source_url, captured_at_utc, payload_json)
           VALUES(?,?,?,?,?,?,?)""",
        (eid, kind, agent, source_name, source_url, ts, serialized),
    )
    return eid


def record_source_health(
    conn: sqlite3.Connection,
    *,
    source_id: str,
    source_name: str,
    kind: str,
    priority: int,
    agent: str,
    ok: bool,
    error: str | None = None,
    duration_ms: int | None = None,
) -> None:
    if is_excluded_obj({"id": source_id, "name": source_name, "agent": agent}):
        return
    now = iso_now()
    clean_err = scrub_obj(error[:500], mask_emails=True) if error else None
    if ok:
        conn.execute(
            """INSERT INTO source_health(source_id, source_name, kind, priority, agent, status, successes, failures, last_success_at_utc, last_error, last_duration_ms, updated_at_utc)
               VALUES(?,?,?,?,?,'ok',1,0,?,NULL,?,?)
               ON CONFLICT(source_id) DO UPDATE SET
                 source_name=excluded.source_name, kind=excluded.kind, priority=excluded.priority,
                 agent=excluded.agent, status='ok', successes=source_health.successes+1,
                 last_success_at_utc=excluded.last_success_at_utc, last_error=NULL,
                 last_duration_ms=excluded.last_duration_ms, updated_at_utc=excluded.updated_at_utc""",
            (source_id, source_name, kind, priority, agent, now, duration_ms, now),
        )
    else:
        conn.execute(
            """INSERT INTO source_health(source_id, source_name, kind, priority, agent, status, successes, failures, last_failure_at_utc, last_error, last_duration_ms, updated_at_utc)
               VALUES(?,?,?,?,?,'error',0,1,?,?,?,?)
               ON CONFLICT(source_id) DO UPDATE SET
                 source_name=excluded.source_name, kind=excluded.kind, priority=excluded.priority,
                 agent=excluded.agent, status='error', failures=source_health.failures+1,
                 last_failure_at_utc=excluded.last_failure_at_utc, last_error=excluded.last_error,
                 last_duration_ms=excluded.last_duration_ms, updated_at_utc=excluded.updated_at_utc""",
            (source_id, source_name, kind, priority, agent, now, clean_err, duration_ms, now),
        )
