"""Local OS notification dispatcher (macOS osascript / Linux notify-send) with SQLite UNIQUE deduplication."""

from __future__ import annotations

import hashlib
import json
import platform
import shutil
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .db import log_jsonl
from .security import is_excluded_obj, scrub_string
from .timeutil import iso_now, parse_timestamp, to_display_str, utc_now

CREDIBILITY_LABELS = {
    "official": "官方确认 (official)",
    "high": "高可信度 (high)",
    "medium": "中可信度 (medium)",
    "low": "低可信度 (low)",
}


def send_local_notification(title: str, subtitle: str, body: str) -> tuple[bool, str]:
    system = platform.system()
    if system == "Darwin":
        script = (
            f"display notification {json.dumps(body, ensure_ascii=False)} "
            f"with title {json.dumps(title, ensure_ascii=False)} "
            f"subtitle {json.dumps(subtitle, ensure_ascii=False)}"
        )
        try:
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10, check=False)
            return (True, "delivered via osascript") if proc.returncode == 0 else (False, scrub_string((proc.stderr or proc.stdout or f"exit {proc.returncode}")[:200]))
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"osascript error: {exc}"
    if system == "Linux" and shutil.which("notify-send"):
        try:
            proc = subprocess.run(["notify-send", title, f"{subtitle}\n{body}"], capture_output=True, text=True, timeout=10, check=False)
            return (True, "delivered via notify-send") if proc.returncode == 0 else (False, f"exit {proc.returncode}")
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"notify-send error: {exc}"
    return False, f"no native notifier on {system} (logged locally)"


def _format_body(
    *,
    agent: str,
    account_masked: str,
    quota_type_label: str,
    expected_local: str | None,
    original_timezone: str | None,
    source_label: str,
    credibility: str,
    extra: str | None = None,
) -> str:
    cred_txt = CREDIBILITY_LABELS.get(credibility, credibility)
    t_str = expected_local or "未指定"
    if original_timezone:
        t_str = f"{t_str} (原时区: {original_timezone})"
    parts = [
        f"Agent: {agent} | 账号: {account_masked}",
        f"额度类型: {quota_type_label}",
        f"预计时间: {t_str}",
        f"来源: {source_label} | 可信度: {cred_txt}",
    ]
    if extra:
        parts.append(extra)
    return " · ".join(parts)


def dispatch_dedup_notification(
    conn: sqlite3.Connection,
    *,
    dedup_key: str,
    trigger_type: str,
    agent: str,
    account_masked: str,
    quota_type_label: str,
    expected_time_utc: str | None,
    original_timezone: str | None,
    source_label: str,
    credibility: str,
    title: str,
    subtitle: str,
    extra: str | None = None,
    is_simulated: bool = False,
    sender: Callable[[str, str, str], tuple[bool, str]] | None = None,
    events_path: Path | None = None,
) -> dict[str, Any]:
    if is_excluded_obj({"agent": agent, "account": account_masked, "source": source_label, "title": title}):
        return {"sent": False, "deduplicated": False, "excluded": True}

    if conn.execute("SELECT id FROM notifications WHERE dedup_key=?", (dedup_key,)).fetchone():
        return {"sent": False, "deduplicated": True, "dedup_key": dedup_key}

    expected_local = to_display_str(expected_time_utc)
    body = _format_body(
        agent=agent, account_masked=account_masked, quota_type_label=quota_type_label,
        expected_local=expected_local, original_timezone=original_timezone,
        source_label=source_label, credibility=credibility, extra=extra,
    )
    ok, note = (sender or send_local_notification)(title, subtitle, body)
    sent_at = iso_now()

    conn.execute(
        """INSERT INTO notifications(
             dedup_key, trigger_type, agent, account_masked, quota_type_label,
             expected_time_utc, expected_time_local, original_timezone,
             source_label, credibility, title, body, delivered, delivery_note, is_simulated, sent_at_utc
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (dedup_key, trigger_type, agent, account_masked, quota_type_label, expected_time_utc, expected_local, original_timezone or "UTC", source_label, credibility, title, body, int(ok), note, int(is_simulated), sent_at),
    )
    log_jsonl(
        {
            "type": "notification_sent", "trigger_type": trigger_type, "dedup_key": dedup_key,
            "agent": agent, "account": account_masked, "quota_type": quota_type_label,
            "expected_time_utc": expected_time_utc, "delivered": ok, "is_simulated": is_simulated,
        },
        events_path=events_path,
    )
    return {"sent": True, "deduplicated": False, "delivered": ok, "delivery_note": note, "dedup_key": dedup_key, "title": title, "subtitle": subtitle, "body": body}


def _append_stage(conn: sqlite3.Connection, table: str, id_col: str, row_id: str, stage: str) -> None:
    row = conn.execute(f"SELECT notified_stages FROM {table} WHERE {id_col}=?", (row_id,)).fetchone()
    if not row:
        return
    stages = json.loads(row["notified_stages"] or "[]")
    if stage not in stages:
        stages.append(stage)
        conn.execute(f"UPDATE {table} SET notified_stages=? WHERE {id_col}=?", (json.dumps(stages), row_id))


def evaluate_and_notify(
    conn: sqlite3.Connection,
    *,
    now: datetime | None = None,
    sender: Callable[[str, str, str], tuple[bool, str]] | None = None,
    events_path: Path | None = None,
    suppress_send: bool = False,
) -> list[dict[str, Any]]:
    if suppress_send:
        return []
    ref_dt = now or utc_now()
    emitted: list[dict[str, Any]] = []

    for w in conn.execute("SELECT * FROM quota_windows WHERE read_status='ok' AND disabled=0").fetchall():
        wid, agent, acc, qlabel = w["window_id"], w["agent"], w["account_masked"], w["quota_type_label"]
        reset_utc, orig_tz, source, cred, sim = w["official_reset_at_utc"], w["original_timezone"], w["source_name"], w["credibility"], bool(w["is_simulated"])

        if w["actual_reset_confirmed"] and w["quota_recovered_after_reset"]:
            anchor = w["confirmed_reset_at_utc"] or reset_utc or "confirmed"
            dkey = hashlib.sha256(f"confirmed_reset|{wid}|{anchor[:13]}".encode()).hexdigest()[:24]
            res = dispatch_dedup_notification(
                conn, dedup_key=dkey, trigger_type="confirmed_reset", agent=agent, account_masked=acc,
                quota_type_label=qlabel, expected_time_utc=w["confirmed_reset_at_utc"] or reset_utc,
                original_timezone=orig_tz, source_label=source, credibility=cred,
                title=f"已确认重置 · {agent}", subtitle=f"{acc} · {qlabel}",
                extra=f"额度变化: {w['last_quota_delta'] or '已恢复'}", is_simulated=sim, sender=sender, events_path=events_path,
            )
            if res.get("sent"):
                _append_stage(conn, "quota_windows", "window_id", wid, "confirmed")
                emitted.append(res)

        if w["reset_unconfirmed_flag"]:
            dkey = hashlib.sha256(f"unconfirmed_reset|{wid}|{reset_utc}".encode()).hexdigest()[:24]
            res = dispatch_dedup_notification(
                conn, dedup_key=dkey, trigger_type="unconfirmed_reset", agent=agent, account_masked=acc,
                quota_type_label=qlabel, expected_time_utc=reset_utc, original_timezone=orig_tz,
                source_label=source, credibility=cred, title=f"重置未确认 · {agent}",
                subtitle=f"{acc} · 到点未见额度恢复", extra=f"当前剩余: {w['remaining_pct']}%",
                is_simulated=sim, sender=sender, events_path=events_path,
            )
            if res.get("sent"):
                _append_stage(conn, "quota_windows", "window_id", wid, "unconfirmed")
                emitted.append(res)

        if reset_utc:
            rdt, _ = parse_timestamp(reset_utc)
            if rdt:
                sec = (rdt - ref_dt).total_seconds()
                stage, stage_zh = None, None
                if 0 < sec <= 3600:
                    stage, stage_zh = "1h", "1小时内即将重置"
                elif 3600 < sec <= 21600:
                    stage, stage_zh = "6h", "6小时内即将重置"
                elif 21600 < sec <= 86400:
                    stage, stage_zh = "24h", "24小时内即将重置"
                if stage:
                    dkey = hashlib.sha256(f"countdown_{stage}|{wid}|{reset_utc}".encode()).hexdigest()[:24]
                    rem_str = f"{w['remaining_pct']:.0f}%" if w["remaining_pct"] is not None else "未知"
                    res = dispatch_dedup_notification(
                        conn, dedup_key=dkey, trigger_type=f"countdown_{stage}", agent=agent, account_masked=acc,
                        quota_type_label=qlabel, expected_time_utc=reset_utc, original_timezone=orig_tz,
                        source_label=source, credibility=cred, title=f"{stage_zh} · {agent}",
                        subtitle=f"{acc} · 剩余 {rem_str}", is_simulated=sim, sender=sender, events_path=events_path,
                    )
                    if res.get("sent"):
                        _append_stage(conn, "quota_windows", "window_id", wid, stage)
                        emitted.append(res)

    for ann in conn.execute("SELECT * FROM announcements WHERE status NOT IN ('stale', 'completed_archived')").fetchall():
        aid, cred = ann["announcement_id"], ann["credibility"]
        if cred not in ("official", "high") or ann["time_kind"] == "predicted":
            continue
        ann_utc, sim, agent = ann["announced_reset_at_utc"], bool(ann["is_simulated"]), ann["agent"]
        acc = f"全局/{ann['author']}" if ann["account_scope"] == "global" else ann["author"]
        qlabel = ann["quota_type_label"]
        src = f"{ann['source_name']} ({ann['source_url'] or 'local'})"

        if ann_utc or ann["raw_time_phrase"]:
            dkey = hashlib.sha256(f"announced_high|{aid}".encode()).hexdigest()[:24]
            res = dispatch_dedup_notification(
                conn, dedup_key=dkey, trigger_type="announced_high", agent=agent, account_masked=acc,
                quota_type_label=qlabel, expected_time_utc=ann_utc, original_timezone=ann["original_timezone"],
                source_label=src, credibility=cred, title=f"重置新公告 · {agent}",
                subtitle=f"{ann['author']} 发布重置预告",
                extra=(f"原始表述: {ann['raw_time_phrase']}" if ann["raw_time_phrase"] else None),
                is_simulated=sim, sender=sender, events_path=events_path,
            )
            if res.get("sent"):
                _append_stage(conn, "announcements", "announcement_id", aid, "announced")
                emitted.append(res)

        if ann["status"] == "unconfirmed":
            dkey = hashlib.sha256(f"ann_unconfirmed|{aid}|{ann_utc}".encode()).hexdigest()[:24]
            res = dispatch_dedup_notification(
                conn, dedup_key=dkey, trigger_type="unconfirmed_reset", agent=agent, account_masked=acc,
                quota_type_label=qlabel, expected_time_utc=ann_utc, original_timezone=ann["original_timezone"],
                source_label=src, credibility=cred, title=f"重置未确认 · {agent}",
                subtitle=f"{ann['author']} 公告时间已过但额度未恢复", is_simulated=sim, sender=sender, events_path=events_path,
            )
            if res.get("sent"):
                _append_stage(conn, "announcements", "announcement_id", aid, "unconfirmed")
                emitted.append(res)

    for conf in conn.execute("SELECT * FROM conflicts WHERE status='open'").fetchall():
        cid = conf["conflict_id"]
        dkey = hashlib.sha256(f"time_conflict|{cid}|{conf['window_a_reset_utc']}|{conf['window_b_reset_utc']}".encode()).hexdigest()[:24]
        both = f"窗口A({conf['window_a_label']}): {to_display_str(conf['window_a_reset_utc']) or '未知'} | 窗口B({conf['window_b_label']}): {to_display_str(conf['window_b_reset_utc']) or '未知'}（可能属不同额度池）"
        res = dispatch_dedup_notification(
            conn, dedup_key=dkey, trigger_type="time_conflict", agent=conf["agent"], account_masked=conf["account_masked"],
            quota_type_label="多来源时间冲突", expected_time_utc=conf["window_b_reset_utc"] or conf["window_a_reset_utc"],
            original_timezone=f"{conf['window_a_orig_tz']} / {conf['window_b_orig_tz']}",
            source_label=f"{conf['window_a_source']} vs {conf['window_b_source']}", credibility="high",
            title=f"时间冲突 · {conf['agent']}", subtitle=f"{conf['account_masked']} · 相差 {conf['diff_hours']}h",
            extra=both, is_simulated=bool(conf["is_simulated"]), sender=sender, events_path=events_path,
        )
        if res.get("sent"):
            conn.execute("UPDATE conflicts SET notified=1 WHERE conflict_id=?", (cid,))
            emitted.append(res)

    return emitted
