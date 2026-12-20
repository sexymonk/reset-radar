"""State analyzer: quota deltas, actual reset confirmation, conflict detection, and completed-reset auto-archival."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from .db import log_jsonl, store_evidence
from .security import is_excluded_obj
from .timeutil import format_countdown, is_stale_announcement, iso_now, parse_timestamp, to_display_str, utc_now


def upsert_quota_window(
    conn: sqlite3.Connection,
    rec: dict[str, Any],
    *,
    now: datetime | None = None,
    unconfirmed_grace_minutes: int = 15,
    events_path=None,
) -> dict[str, Any]:
    if is_excluded_obj(rec):
        return {"skipped": True}

    ref_dt = now or utc_now()
    ref_iso = rec.get("last_read_at_utc") or iso_now()
    wid = rec["window_id"]
    prev = conn.execute("SELECT * FROM quota_windows WHERE window_id=?", (wid,)).fetchone()

    new_rem = rec.get("remaining_pct")
    new_reset = rec.get("official_reset_at_utc")
    read_status = rec.get("read_status", "ok")

    prev_rem = prev["remaining_pct"] if prev else None
    prev_reset = prev["official_reset_at_utc"] if prev else None
    last_delta = prev["last_quota_delta"] if prev else None
    last_change_at = prev["last_quota_change_at_utc"] if prev else None
    actual_confirmed = int(prev["actual_reset_confirmed"]) if prev else 0
    confirmed_at = prev["confirmed_reset_at_utc"] if prev else None
    recovered = int(prev["quota_recovered_after_reset"]) if prev else 0
    unconfirmed_flag = int(prev["reset_unconfirmed_flag"]) if prev else 0
    notified_stages = prev["notified_stages"] if prev else "[]"

    newly_confirmed = False
    newly_unconfirmed = False

    if read_status == "ok":
        if prev_rem is not None and new_rem is not None and abs(new_rem - prev_rem) >= 0.05:
            diff = round(new_rem - prev_rem, 2)
            sign = "+" if diff > 0 else ""
            last_delta = f"{prev_rem:.1f}% → {new_rem:.1f}% ({sign}{diff:.1f}%)"
            last_change_at = ref_iso

        prev_reset_dt, _ = parse_timestamp(prev_reset)
        new_reset_dt, _ = parse_timestamp(new_reset)
        reset_rolled_forward = prev_reset_dt is not None and new_reset_dt is not None and (new_reset_dt - prev_reset_dt).total_seconds() >= 1800
        quota_jumped_up = prev_rem is not None and new_rem is not None and ((new_rem - prev_rem) >= 10.0 or (prev_rem < 95.0 and new_rem >= 98.0))

        if quota_jumped_up or (reset_rolled_forward and new_rem is not None and new_rem >= 98.0 and (prev_rem is None or prev_rem < 98.0)):
            actual_confirmed = 1
            recovered = 1
            confirmed_at = ref_iso
            unconfirmed_flag = 0
            newly_confirmed = True
            if prev_rem is not None and new_rem is not None:
                diff = round(new_rem - prev_rem, 2)
                last_delta = f"重置恢复: {prev_rem:.1f}% → {new_rem:.1f}% (+{diff:.1f}%)"
                last_change_at = ref_iso
            log_jsonl(
                {
                    "type": "reset_confirmed", "window_id": wid, "agent": rec["agent"],
                    "account": rec["account_masked"], "quota_type": rec["quota_type"],
                    "prev_remaining_pct": prev_rem, "new_remaining_pct": new_rem,
                },
                events_path=events_path,
            )
        elif reset_rolled_forward:
            unconfirmed_flag = 0
        else:
            if new_reset_dt is not None and (ref_dt - new_reset_dt) > timedelta(minutes=unconfirmed_grace_minutes):
                if new_rem is not None and new_rem < 95.0 and not quota_jumped_up:
                    if not unconfirmed_flag:
                        newly_unconfirmed = True
                    unconfirmed_flag = 1
                    actual_confirmed = 0
                    recovered = 0
                else:
                    unconfirmed_flag = 0
            else:
                unconfirmed_flag = 0

    conn.execute(
        """INSERT INTO quota_windows(
             window_id, agent, account_id, account_masked, plan, model_group,
             quota_type, quota_type_label, remaining_pct, used_pct, display_value, disabled,
             last_read_at_utc, official_reset_at_utc, x_announced_reset_at_utc, predicted_reset_at_utc,
             original_timezone, source_name, source_url, source_priority, credibility,
             read_status, read_error, prev_remaining_pct, prev_reset_at_utc,
             last_quota_delta, last_quota_change_at_utc, actual_reset_confirmed,
             confirmed_reset_at_utc, quota_recovered_after_reset, reset_unconfirmed_flag,
             has_conflict, conflict_summary, notified_stages, evidence_id, notes, is_simulated, updated_at_utc
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(window_id) DO UPDATE SET
             account_masked=excluded.account_masked, plan=excluded.plan,
             model_group=excluded.model_group, quota_type_label=excluded.quota_type_label,
             remaining_pct=excluded.remaining_pct, used_pct=excluded.used_pct,
             display_value=excluded.display_value, disabled=excluded.disabled,
             last_read_at_utc=excluded.last_read_at_utc, official_reset_at_utc=excluded.official_reset_at_utc,
             x_announced_reset_at_utc=COALESCE(excluded.x_announced_reset_at_utc, quota_windows.x_announced_reset_at_utc),
             predicted_reset_at_utc=COALESCE(excluded.predicted_reset_at_utc, quota_windows.predicted_reset_at_utc),
             original_timezone=excluded.original_timezone, source_name=excluded.source_name,
             source_url=excluded.source_url, source_priority=excluded.source_priority,
             credibility=excluded.credibility, read_status=excluded.read_status, read_error=excluded.read_error,
             prev_remaining_pct=excluded.prev_remaining_pct, prev_reset_at_utc=excluded.prev_reset_at_utc,
             last_quota_delta=excluded.last_quota_delta, last_quota_change_at_utc=excluded.last_quota_change_at_utc,
             actual_reset_confirmed=excluded.actual_reset_confirmed, confirmed_reset_at_utc=excluded.confirmed_reset_at_utc,
             quota_recovered_after_reset=excluded.quota_recovered_after_reset,
             reset_unconfirmed_flag=excluded.reset_unconfirmed_flag,
             evidence_id=excluded.evidence_id, notes=excluded.notes,
             is_simulated=excluded.is_simulated, updated_at_utc=excluded.updated_at_utc""",
        (
            wid, rec["agent"], rec["account_id"], rec["account_masked"], rec.get("plan"),
            rec["model_group"], rec["quota_type"], rec["quota_type_label"],
            new_rem, rec.get("used_pct"), rec.get("display_value"), int(rec.get("disabled") or 0),
            ref_iso, new_reset, rec.get("x_announced_reset_at_utc"), rec.get("predicted_reset_at_utc"),
            rec.get("original_timezone") or "UTC", rec["source_name"], rec.get("source_url"),
            int(rec.get("source_priority", 1)), rec.get("credibility", "official"),
            read_status, rec.get("read_error"), prev_rem, prev_reset, last_delta, last_change_at,
            actual_confirmed, confirmed_at, recovered, unconfirmed_flag,
            int(prev["has_conflict"]) if prev else 0, prev["conflict_summary"] if prev else None,
            notified_stages, rec.get("evidence_id"), rec.get("notes"), int(rec.get("is_simulated") or 0), ref_iso,
        ),
    )
    conn.execute(
        "INSERT INTO window_history(window_id, recorded_at_utc, remaining_pct, official_reset_at_utc, read_status, read_error) VALUES(?,?,?,?,?,?)",
        (wid, ref_iso, new_rem, new_reset, read_status, rec.get("read_error")),
    )
    return {"window_id": wid, "newly_confirmed": newly_confirmed, "newly_unconfirmed": newly_unconfirmed}


def reconcile_announcements_and_conflicts(
    conn: sqlite3.Connection,
    cfg: dict,
    *,
    crosschecks: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    ref_dt = now or utc_now()
    ref_iso = iso_now()
    panel_cfg = cfg.get("panel") or {}
    threshold_min = int(panel_cfg.get("conflict_threshold_minutes", 60))
    grace_min = int(panel_cfg.get("unconfirmed_grace_minutes", 15))
    confirm_ttl_min = int(panel_cfg.get("confirmed_highlight_minutes", 30))
    max_age_h = int(cfg.get("max_post_age_hours", 72))

    conn.execute("UPDATE quota_windows SET has_conflict=0, conflict_summary=NULL, x_announced_reset_at_utc=NULL")
    conn.execute("UPDATE conflicts SET status='resolved', updated_at_utc=? WHERE status='open'", (ref_iso,))

    anns = conn.execute("SELECT * FROM announcements ORDER BY published_at_utc DESC").fetchall()
    open_conflicts = 0
    unconfirmed_anns = 0
    archived_completed = 0

    completed_watermark: dict[str, datetime] = {}
    for ann in anns:
        if ann["status"] == "completed_archived":
            pdt, _ = parse_timestamp(ann["published_at_utc"])
            if pdt and (ann["agent"] not in completed_watermark or pdt > completed_watermark[ann["agent"]]):
                completed_watermark[ann["agent"]] = pdt
            continue
        if ann["status"] == "stale":
            continue
        if ann["time_kind"] == "immediate" and ann["credibility"] in ("official", "high"):
            pdt, _ = parse_timestamp(ann["published_at_utc"])
            if pdt and (ann["agent"] not in completed_watermark or pdt > completed_watermark[ann["agent"]]):
                completed_watermark[ann["agent"]] = pdt

    for cr in conn.execute("SELECT agent, confirmed_reset_at_utc FROM quota_windows WHERE actual_reset_confirmed=1 AND confirmed_reset_at_utc IS NOT NULL").fetchall():
        cdt, _ = parse_timestamp(cr["confirmed_reset_at_utc"])
        if cdt and (cr["agent"] not in completed_watermark or cdt > completed_watermark[cr["agent"]]):
            completed_watermark[cr["agent"]] = cdt

    for wrow in conn.execute("SELECT window_id, confirmed_reset_at_utc FROM quota_windows WHERE actual_reset_confirmed=1").fetchall():
        cdt, _ = parse_timestamp(wrow["confirmed_reset_at_utc"])
        if cdt and (ref_dt - cdt) > timedelta(minutes=confirm_ttl_min):
            conn.execute("UPDATE quota_windows SET actual_reset_confirmed=0, quota_recovered_after_reset=0 WHERE window_id=?", (wrow["window_id"],))

    for ann in anns:
        ann_id = ann["announcement_id"]
        if ann["status"] == "completed_archived":
            continue
        if not ann["is_simulated"]:
            if ann["time_kind"] == "predicted":
                exp_dt, _ = parse_timestamp(ann["announced_reset_at_utc"])
                if exp_dt and exp_dt <= ref_dt:
                    conn.execute("UPDATE announcements SET status='stale', updated_at_utc=? WHERE announcement_id=?", (ref_iso, ann_id))
                    continue
            elif is_stale_announcement(ann["published_at_utc"], ann["announced_reset_at_utc"], max_post_age_hours=max_age_h, now=ref_dt):
                conn.execute("UPDATE announcements SET status='stale', updated_at_utc=? WHERE announcement_id=?", (ref_iso, ann_id))
                continue

        agent = ann["agent"]
        ann_reset = ann["announced_reset_at_utc"]
        ann_dt, _ = parse_timestamp(ann_reset)
        pub_dt, _ = parse_timestamp(ann["published_at_utc"])

        wins = conn.execute(
            "SELECT * FROM quota_windows WHERE agent=? AND read_status='ok' AND disabled=0 AND quota_type NOT IN ('monthly_renewal', 'codex_manual_reset_credit')",
            (agent,),
        ).fetchall()

        wm = completed_watermark.get(agent)
        rem_vals = [float(w["remaining_pct"]) for w in wins if w["remaining_pct"] is not None]
        all_quota_high = bool(rem_vals) and min(rem_vals) >= 90.0
        already_done = False
        if wm and pub_dt:
            if pub_dt < wm:
                already_done = True
            elif pub_dt == wm and ann["time_kind"] == "immediate":
                if (ref_dt - pub_dt) > timedelta(minutes=confirm_ttl_min) or all_quota_high:
                    already_done = True
        if not already_done and not ann["is_simulated"] and ann["time_kind"] != "predicted" and ann_dt and ann_dt <= ref_dt and all_quota_high:
            already_done = True

        if already_done:
            conn.execute(
                "UPDATE announcements SET status='completed_archived', actual_reset_confirmed=1, quota_recovered_after_reset=1, updated_at_utc=? WHERE announcement_id=?",
                (ref_iso, ann_id),
            )
            archived_completed += 1
            continue

        linked_ids = [w["window_id"] for w in wins]
        any_recovered = False
        ann_has_conflict = False

        for w in wins:
            if ann_reset and ann["time_kind"] not in ("immediate", "predicted"):
                conn.execute("UPDATE quota_windows SET x_announced_reset_at_utc=? WHERE window_id=?", (ann_reset, w["window_id"]))
            if w["actual_reset_confirmed"] and w["confirmed_reset_at_utc"]:
                cdt, _ = parse_timestamp(w["confirmed_reset_at_utc"])
                if cdt and pub_dt and cdt >= pub_dt:
                    any_recovered = True

            off_dt, _ = parse_timestamp(w["official_reset_at_utc"])
            if ann_dt and off_dt and ann["time_kind"] not in ("immediate", "predicted") and ann["credibility"] in ("official", "high"):
                diff_sec = abs((ann_dt - off_dt).total_seconds())
                if diff_sec > threshold_min * 60:
                    diff_h = round(diff_sec / 3600.0, 2)
                    cid = "conf_" + hashlib.sha256(f"{w['window_id']}|{ann_id}".encode("utf-8")).hexdigest()[:16]
                    explanation = (
                        f"公告 ({ann['author']}) 与官方「{w['quota_type_label']}」相差 {diff_h:.1f} 小时。"
                        "全局手动重置与个人周期窗口可能属于不同额度池，已分别保留展示。"
                    )
                    eid = store_evidence(
                        conn, kind="time_conflict", agent=agent,
                        source_name=f"{w['source_name']} vs {ann['source_name']}",
                        source_url=ann["source_url"] or w["source_url"],
                        payload={"official_reset_utc": w["official_reset_at_utc"], "announced_reset_utc": ann_reset, "diff_hours": diff_h, "explanation": explanation},
                        captured_at_utc=ref_iso,
                    )
                    conn.execute(
                        """INSERT INTO conflicts(
                             conflict_id, agent, account_masked, window_id, announcement_id,
                             window_a_label, window_a_reset_utc, window_a_orig_tz, window_a_source,
                             window_b_label, window_b_reset_utc, window_b_orig_tz, window_b_source,
                             diff_hours, explanation, status, evidence_id, is_simulated, detected_at_utc, updated_at_utc
                           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open',?,?,?,?)
                           ON CONFLICT(conflict_id) DO UPDATE SET
                             window_a_reset_utc=excluded.window_a_reset_utc, window_b_reset_utc=excluded.window_b_reset_utc,
                             diff_hours=excluded.diff_hours, explanation=excluded.explanation, status='open',
                             evidence_id=excluded.evidence_id, updated_at_utc=excluded.updated_at_utc""",
                        (
                            cid, agent, w["account_masked"], w["window_id"], ann_id,
                            f"官方 · {w['quota_type_label']}", w["official_reset_at_utc"], w["original_timezone"], w["source_name"],
                            f"公告 ({ann['author']})", ann_reset, ann["original_timezone"], ann["source_name"],
                            diff_h, explanation, eid, int(ann["is_simulated"] or w["is_simulated"]), ref_iso, ref_iso,
                        ),
                    )
                    conn.execute("UPDATE quota_windows SET has_conflict=1, conflict_summary=? WHERE window_id=?", (explanation, w["window_id"]))
                    open_conflicts += 1
                    ann_has_conflict = True

        new_status = ann["status"]
        actual_conf = int(ann["actual_reset_confirmed"])
        quota_rec = int(ann["quota_recovered_after_reset"])
        if any_recovered:
            new_status, actual_conf, quota_rec = "confirmed", 1, 1
        elif ann["time_kind"] == "predicted":
            new_status = "watch"
        elif ann_dt and (ref_dt - ann_dt) > timedelta(minutes=grace_min):
            new_status, actual_conf, quota_rec = "unconfirmed", 0, 0
            unconfirmed_anns += 1
        elif ann_has_conflict:
            new_status = "conflict"
        else:
            new_status = "announced"

        conn.execute(
            "UPDATE announcements SET status=?, linked_window_ids=?, actual_reset_confirmed=?, quota_recovered_after_reset=?, updated_at_utc=? WHERE announcement_id=?",
            (new_status, json.dumps(linked_ids), actual_conf, quota_rec, ref_iso, ann_id),
        )

    return {"open_conflicts": open_conflicts, "unconfirmed_announcements": unconfirmed_anns, "archived_completed": archived_completed}


def classify_color(
    *,
    read_status: str,
    has_conflict: bool,
    actual_reset_confirmed: bool,
    primary_reset_utc: str | None,
    now: datetime | None = None,
) -> tuple[str, str, float | None, str]:
    sec, countdown = format_countdown(primary_reset_utc, now=now)
    if read_status != "ok":
        return "gray", "读取失败", sec, countdown
    if has_conflict:
        return "purple", "多源冲突", sec, countdown
    if actual_reset_confirmed:
        return "green", "已确认重置", sec, countdown
    if sec is not None:
        if 0 <= sec <= 3600:
            return "red", "1小时内", sec, countdown
        if 3600 < sec <= 21600:
            return "orange", "6小时内", sec, countdown
        if 21600 < sec <= 86400:
            return "yellow", "24小时内", sec, countdown
        if sec < 0:
            return "red", "已到点", sec, countdown
    return "slate", "24h+", sec, countdown


def enrich_window_row(row: sqlite3.Row, now: datetime | None = None) -> dict[str, Any]:
    d = dict(row)
    primary_utc = d["official_reset_at_utc"] or d["x_announced_reset_at_utc"] or d["predicted_reset_at_utc"]
    color, color_label, sec, countdown = classify_color(
        read_status=d["read_status"], has_conflict=bool(d["has_conflict"]),
        actual_reset_confirmed=bool(d["actual_reset_confirmed"]), primary_reset_utc=primary_utc, now=now,
    )
    stages = json.loads(d.get("notified_stages") or "[]")
    d.update({
        "primary_reset_utc": primary_utc,
        "primary_reset_shanghai": to_display_str(primary_utc),
        "last_read_at_shanghai": to_display_str(d["last_read_at_utc"]),
        "official_reset_at_shanghai": to_display_str(d["official_reset_at_utc"]),
        "x_announced_reset_at_shanghai": to_display_str(d["x_announced_reset_at_utc"]),
        "predicted_reset_at_shanghai": to_display_str(d["predicted_reset_at_utc"]),
        "confirmed_reset_at_shanghai": to_display_str(d["confirmed_reset_at_utc"]),
        "seconds_to_reset": sec, "countdown_label": countdown, "color": color, "color_label": color_label,
        "notified": len(stages) > 0, "notified_stages_list": stages,
        "actual_reset_confirmed_bool": bool(d["actual_reset_confirmed"]),
        "quota_recovered_after_reset_bool": bool(d["quota_recovered_after_reset"]),
        "has_conflict_bool": bool(d["has_conflict"]), "reset_unconfirmed_bool": bool(d["reset_unconfirmed_flag"]),
    })
    return d


def enrich_announcement_row(row: sqlite3.Row, now: datetime | None = None) -> dict[str, Any]:
    d = dict(row)
    primary_utc = d["announced_reset_at_utc"] or d["predicted_reset_at_utc"]
    color, color_label, sec, countdown = classify_color(
        read_status="ok", has_conflict=(d["status"] == "conflict"),
        actual_reset_confirmed=bool(d["actual_reset_confirmed"]), primary_reset_utc=primary_utc, now=now,
    )
    stages = json.loads(d.get("notified_stages") or "[]")
    d.update({
        "published_at_shanghai": to_display_str(d["published_at_utc"]),
        "announced_reset_at_shanghai": to_display_str(d["announced_reset_at_utc"]),
        "predicted_reset_at_shanghai": to_display_str(d["predicted_reset_at_utc"]),
        "primary_reset_shanghai": to_display_str(primary_utc),
        "seconds_to_reset": sec, "countdown_label": countdown, "color": color, "color_label": color_label,
        "notified": len(stages) > 0, "notified_stages_list": stages,
        "independent_sources_list": json.loads(d.get("independent_sources") or "[]"),
        "linked_window_ids_list": json.loads(d.get("linked_window_ids") or "[]"),
        "time_kind_label": {
            "absolute": "绝对时间", "relative": "相对时间换算", "immediate": "即时公告",
            "predicted": "预测预警", "unspecified": "未指明时刻",
        }.get(d["time_kind"], d["time_kind"]),
    })
    return d
