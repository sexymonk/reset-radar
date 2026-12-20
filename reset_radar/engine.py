"""Orchestration engine with cross-process locking, refresh, cleanup, and snapshot building."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

from . import __version__
from .analyzer import (
    enrich_announcement_row,
    enrich_window_row,
    reconcile_announcements_and_conflicts,
    upsert_quota_window,
)
from .collectors import (
    collect_antigravity,
    collect_codex,
    collect_cursor_and_grok,
    collect_gemini_web,
    collect_public_sources,
)
from .db import connect_db, log_jsonl
from .notifier import dispatch_dedup_notification, evaluate_and_notify
from .paths import resolve_config_path, resolve_db_path, resolve_events_path
from .security import configure_security, is_excluded_obj
from .timeutil import get_display_timezone_name, iso_now, set_display_timezone, to_display_str, utc_now

_REFRESH_LOCK = threading.Lock()


def load_config(config_path: Path | str | None = None) -> dict[str, Any]:
    path = resolve_config_path(config_path)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    configure_security(
        excluded_keywords=cfg.get("excluded_keywords"),
        account_aliases=cfg.get("account_aliases"),
    )
    set_display_timezone((cfg.get("panel") or {}).get("display_timezone", "Asia/Shanghai"))
    return cfg


@contextlib.contextmanager
def _cross_process_lock(db_path: Path) -> Iterator[None]:
    lock_path = db_path.parent / "refresh.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _REFRESH_LOCK:
        with lock_path.open("a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def refresh_agent_local(
    conn: sqlite3.Connection,
    cfg: dict[str, Any],
    agent: str,
    *,
    events_path: Path | None = None,
) -> tuple[int, list[dict[str, Any]]]:
    records: list[dict[str, Any]] = []
    crosschecks: list[dict[str, Any]] = []
    if agent == "Codex":
        records = collect_codex(conn, cfg)
    elif agent in ("Cursor", "Grok Bot"):
        records = collect_cursor_and_grok(conn, cfg)
    elif agent == "Gemini Web":
        records, crosschecks = collect_gemini_web(conn, cfg)
    elif agent == "Antigravity":
        records = collect_antigravity(conn, cfg)

    grace_min = int((cfg.get("panel") or {}).get("unconfirmed_grace_minutes", 15))
    for rec in records:
        upsert_quota_window(conn, rec, unconfirmed_grace_minutes=grace_min, events_path=events_path)
    return len(records), crosschecks


def refresh_all(
    *,
    db_path: Path | None = None,
    events_path: Path | None = None,
    config_path: Path | None = None,
    bootstrap: bool = False,
    skip_public: bool = False,
    sender: Callable[[str, str, str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    target_db = resolve_db_path(db_path)
    ev_path = resolve_events_path(events_path)
    with _cross_process_lock(target_db):
        cfg = load_config(config_path)
        conn = connect_db(target_db)
        run_id = hashlib.sha256(f"{time.time_ns()}".encode()).hexdigest()[:16]
        started = iso_now()

        if (cfg.get("panel") or {}).get("exclude_5h_windows", True):
            conn.execute(
                "DELETE FROM quota_windows WHERE is_simulated=0 AND quota_type IN ('rolling_5h', 'codex_5h_rolling', 'monthly_renewal', 'codex_manual_reset_credit', 'model_group_reset')"
            )
            conn.commit()

        local_count = 0
        all_crosschecks: list[dict[str, Any]] = []
        for agent in ("Codex", "Cursor", "Gemini Web", "Antigravity"):
            cnt, xc = refresh_agent_local(conn, cfg, agent, events_path=ev_path)
            local_count += cnt
            all_crosschecks.extend(xc)
            conn.commit()

        pub_res = {"fetched": 0, "relevant": 0, "errors": 0, "triggered_agents": []}
        if not skip_public:
            pub_res = collect_public_sources(conn, cfg, bootstrap=bootstrap)
            conn.commit()
            for trig_agent in pub_res.get("triggered_agents") or []:
                cnt, xc = refresh_agent_local(conn, cfg, trig_agent, events_path=ev_path)
                local_count += cnt
                all_crosschecks.extend(xc)
                conn.commit()

        reconcile_res = reconcile_announcements_and_conflicts(conn, cfg, crosschecks=all_crosschecks)
        notifs = evaluate_and_notify(conn, sender=sender, events_path=ev_path, suppress_send=bootstrap)

        finished = iso_now()
        conn.execute(
            "INSERT INTO runs(run_id, started_at, finished_at, fetched, relevant, errors) VALUES(?,?,?,?,?,?)",
            (run_id, started, finished, pub_res["fetched"] + local_count, pub_res["relevant"], pub_res["errors"]),
        )
        conn.commit()
        conn.close()

        summary = {
            "run_id": run_id, "started_at_utc": started, "finished_at_utc": finished,
            "finished_at_shanghai": to_display_str(finished),
            "local_windows_updated": local_count, "public_fetched": pub_res["fetched"],
            "public_relevant": pub_res["relevant"], "public_errors": pub_res["errors"],
            "triggered_immediate_refresh": pub_res["triggered_agents"],
            "open_conflicts": reconcile_res["open_conflicts"],
            "unconfirmed_announcements": reconcile_res["unconfirmed_announcements"],
            "notifications_sent": len(notifs), "bootstrap": bootstrap,
        }
        log_jsonl({"type": "refresh_run", **summary}, events_path=ev_path)
        return summary


def cleanup_completed_items(
    *,
    db_path: Path | None = None,
    events_path: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, Any]:
    cfg = load_config(config_path)
    conn = connect_db(db_path)
    now_iso = iso_now()
    c1 = conn.execute("UPDATE quota_windows SET actual_reset_confirmed=0, quota_recovered_after_reset=0 WHERE actual_reset_confirmed=1").rowcount
    c2 = conn.execute(
        """UPDATE announcements SET status='completed_archived', updated_at_utc=?
           WHERE status NOT IN ('stale', 'completed_archived')
             AND (actual_reset_confirmed=1 OR time_kind='immediate'
                  OR (time_kind != 'predicted' AND announced_reset_at_utc IS NOT NULL AND announced_reset_at_utc <= ?))""",
        (now_iso, now_iso),
    ).rowcount
    reconcile_res = reconcile_announcements_and_conflicts(conn, cfg)
    conn.commit()
    conn.close()
    summary = {
        "cleared_confirmed_windows": c1,
        "archived_announcements": c2 + reconcile_res.get("archived_completed", 0),
        "remaining_open_conflicts": reconcile_res.get("open_conflicts", 0),
    }
    log_jsonl({"type": "cleanup_completed", **summary}, events_path=events_path)
    return summary


def send_test_notification(
    *,
    db_path: Path | None = None,
    events_path: Path | None = None,
    config_path: Path | None = None,
    sender: Callable[[str, str, str], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    load_config(config_path)
    conn = connect_db(db_path)
    now_iso = iso_now()
    res = dispatch_dedup_notification(
        conn, dedup_key=f"manual_test_{time.time_ns()}", trigger_type="manual_test",
        agent="ResetRadar", account_masked="local-test", quota_type_label="通知通道自检",
        expected_time_utc=now_iso, original_timezone=get_display_timezone_name(),
        source_label="ResetRadar", credibility="official",
        title="测试通知 · ResetRadar", subtitle="本机通知与去重日志已就绪",
        extra="当周额度临界或出现新的 PM 重置公告时将即时提醒",
        is_simulated=True, sender=sender, events_path=events_path,
    )
    conn.commit()
    conn.close()
    return res


def get_evidence(evidence_id: str, *, db_path: Path | None = None) -> dict[str, Any] | None:
    conn = connect_db(db_path)
    row = conn.execute("SELECT * FROM evidence WHERE evidence_id=?", (evidence_id,)).fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    d["captured_at_shanghai"] = to_display_str(d["captured_at_utc"])
    try:
        d["payload"] = json.loads(d["payload_json"])
    except json.JSONDecodeError:
        d["payload"] = d["payload_json"]
    d.pop("payload_json", None)
    return d


def build_dashboard_snapshot(
    *,
    db_path: Path | None = None,
    config_path: Path | None = None,
    include_simulated: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    cfg = load_config(config_path)
    conn = connect_db(db_path)
    ref_dt = now or utc_now()
    sim_clause = "" if include_simulated else "WHERE is_simulated=0"
    sim_and = "" if include_simulated else "AND is_simulated=0"

    win_rows = conn.execute(f"SELECT * FROM quota_windows {sim_clause}").fetchall()
    ann_rows = conn.execute(f"SELECT * FROM announcements WHERE status NOT IN ('stale', 'completed_archived') {sim_and} ORDER BY published_at_utc DESC").fetchall()
    conf_rows = conn.execute(f"SELECT * FROM conflicts WHERE status='open' {sim_and} ORDER BY detected_at_utc DESC").fetchall()
    notif_rows = conn.execute(f"SELECT * FROM notifications {sim_clause} ORDER BY id DESC LIMIT 40").fetchall()
    src_rows = conn.execute("SELECT * FROM source_health ORDER BY priority ASC, agent ASC, source_id ASC").fetchall()
    last_run = conn.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
    ev_rows = conn.execute("SELECT evidence_id, kind, agent, source_name, source_url, captured_at_utc FROM evidence ORDER BY captured_at_utc DESC LIMIT 60").fetchall()
    conn.close()

    exclude_5h = bool((cfg.get("panel") or {}).get("exclude_5h_windows", True)) and not include_simulated
    windows = [
        enrich_window_row(r, now=ref_dt)
        for r in win_rows
        if not is_excluded_obj(dict(r)) and not (exclude_5h and r["quota_type"] in ("rolling_5h", "codex_5h_rolling"))
    ]
    announcements = [enrich_announcement_row(r, now=ref_dt) for r in ann_rows if not is_excluded_obj(dict(r))]

    conflicts = []
    for r in conf_rows:
        d = dict(r)
        if is_excluded_obj(d):
            continue
        d["window_a_reset_shanghai"] = to_display_str(d["window_a_reset_utc"])
        d["window_b_reset_shanghai"] = to_display_str(d["window_b_reset_utc"])
        d["detected_at_shanghai"] = to_display_str(d["detected_at_utc"])
        d["color"], d["color_label"] = "purple", "多源冲突"
        conflicts.append(d)

    def sort_key(item: dict[str, Any]) -> tuple[int, float]:
        sec = item.get("seconds_to_reset")
        if sec is None:
            return (2, 1e12)
        return (0, sec) if sec < 0 else (1, sec)

    upcoming = sorted([w for w in windows if w["read_status"] == "ok" and not w["actual_reset_confirmed_bool"] and not w["reset_unconfirmed_bool"]], key=sort_key)
    announced_unconfirmed_anns = [a for a in announcements if not a["actual_reset_confirmed"]]
    unconfirmed_wins = [w for w in windows if w["read_status"] == "ok" and w["reset_unconfirmed_bool"]]
    confirmed_wins = [w for w in windows if w["actual_reset_confirmed_bool"]]
    confirmed_anns = [a for a in announcements if a["actual_reset_confirmed"]]
    failed_wins = [w for w in windows if w["read_status"] != "ok"]

    all_sources, failed_sources = [], []
    for s in src_rows:
        sd = dict(s)
        if is_excluded_obj(sd):
            continue
        sd["last_success_at_shanghai"] = to_display_str(sd.get("last_success_at_utc"))
        sd["last_failure_at_shanghai"] = to_display_str(sd.get("last_failure_at_utc"))
        all_sources.append(sd)
        if sd["status"] != "ok":
            failed_sources.append(sd)

    notifications = []
    for n in notif_rows:
        nd = dict(n)
        if is_excluded_obj(nd):
            continue
        nd["sent_at_shanghai"] = to_display_str(nd.get("sent_at_utc"))
        nd["expected_time_shanghai"] = nd.get("expected_time_local")
        notifications.append(nd)

    evidence_index = []
    for e in ev_rows:
        ed = dict(e)
        if is_excluded_obj(ed):
            continue
        ed["captured_at_shanghai"] = to_display_str(ed.get("captured_at_utc"))
        evidence_index.append(ed)

    color_counts = {c: 0 for c in ("red", "orange", "yellow", "green", "gray", "purple", "slate")}
    for w in windows:
        color_counts[w["color"]] = color_counts.get(w["color"], 0) + 1

    return {
        "meta": {
            "version": __version__, "now_utc": iso_now(), "now_shanghai": to_display_str(iso_now()),
            "display_timezone": get_display_timezone_name(),
            "refresh_interval_seconds": (cfg.get("panel") or {}).get("refresh_interval_seconds", 720),
            "last_run": {
                "run_id": last_run["run_id"], "started_at_utc": last_run["started_at"],
                "finished_at_utc": last_run["finished_at"], "finished_at_shanghai": to_display_str(last_run["finished_at"]),
                "fetched": last_run["fetched"], "relevant": last_run["relevant"], "errors": last_run["errors"],
            } if last_run else None,
        },
        "summary": {
            "total_windows": len(windows), "upcoming_count": len(upcoming),
            "announced_unconfirmed_count": len(announced_unconfirmed_anns) + len(unconfirmed_wins),
            "confirmed_count": len(confirmed_wins) + len(confirmed_anns),
            "conflict_count": len(conflicts), "failure_count": len(failed_wins) + len(failed_sources),
            "color_counts": color_counts,
        },
        "sections": {
            "upcoming": upcoming,
            "announced_unconfirmed": {"announcements": announced_unconfirmed_anns, "unconfirmed_windows": unconfirmed_wins},
            "confirmed_reset": {"windows": confirmed_wins, "announcements": confirmed_anns},
            "conflicts_and_failures": {"conflicts": conflicts, "failed_windows": failed_wins, "failed_sources": failed_sources},
        },
        "all_windows": sorted(windows, key=sort_key),
        "sources": all_sources, "notifications": notifications, "evidence_index": evidence_index,
    }
