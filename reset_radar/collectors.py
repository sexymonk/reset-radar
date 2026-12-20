"""Multi-source quota & PM reset announcement collectors.

Priority order:
1. Optional local official CLIs (auto-discovered via PATH: `agy usage --json`, `magpie quota <provider> --json`)
2. Open-source community PM reset trackers (NextReset, ResetBeacon, AGYResets, ResetGemini, T Salon)
3. Official X lead profile indexes via Google News RSS (`site:x.com/<handle>`)
4. Official status RSS (`status.openai.com/history.rss`) & topic Google News RSS

Graceful behavior:
- If `magpie` or `agy` is not installed on a user's machine, those optional local probes
  are skipped cleanly without error while all community trackers and RSS sources work out of the box.
- Never reads cookies, passwords, tokens, API keys, or raw session files.
- Never consumes model quota or calls inference endpoints.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote
from xml.etree import ElementTree

import httpx

from .db import log_jsonl, record_source_health, store_evidence
from .paths import resolve_binary
from .security import account_stable_id, is_excluded_obj, is_excluded_text, mask_account, scrub_string
from .timeutil import extract_announcement_time, is_stale_announcement, iso_now, iso_utc, parse_timestamp, utc_now

RESET_RE = re.compile(
    r"(?:\b(?:reset|resets|resetting|refill(?:ed)?|replenish(?:ed|ment)?|restor(?:ed|ing)\s+quota|wipe(?:d)?\s+limits?)\b|\bback\s+to\s+100%|(?:重置|刷新额度|恢复额度))",
    re.I,
)
QUOTA_RE = re.compile(
    r"\b(quota|allowance|credits?|rate\s*limits?|usage\s*limits?|limits?|capacity|usage)\b|(?:额度|配额|用量)",
    re.I,
)
QUOTA_ACTION_RE = re.compile(
    r"\b(used|remaining|left|until|depleted|out\s+of|refill(?:ed)?|replenish(?:ed)?|refresh(?:es|ed|ing)?|bump(?:ed)?|doubl(?:ed|ing)|global)\b",
    re.I,
)
SCHEDULE_RE = re.compile(
    r"\b(tomorrow|today|tonight|soon|incoming|landing|until|left|in\s+\d+\s+(?:hours?|days?|minutes?)|"
    r"at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?|\d{1,2}:\d{2}\s*(?:utc|pst|pdt|pt|est|edt|et|cst|jst)?|"
    r"(?:utc|pst|pdt|est|edt|weekly|daily|monthly|next|just\s+reset|has\s+been\s+reset|reset\s+now))\b|(?:明天|今天|今晚|小时后)",
    re.I,
)

AGENT_PATTERNS = {
    "Codex": re.compile(r"\b(?:codex|thsottiaux|tibo|astra|gpt-6\.3|chatgpt\s+(?:pro|plus)\s+codex)\b", re.I),
    "Antigravity": re.compile(r"\b(?:antigravity|agy|_mohansolo|varun\s+mohan)\b", re.I),
    "Gemini Web": re.compile(r"\b(?:gemini(?:\s+web|\s+app|\s+4|\s+pro|\s+ultra)?|geminiapp)\b", re.I),
    "Cursor": re.compile(r"\b(?:cursor|grok\s+build|@build)\b", re.I),
    "Grok Bot": re.compile(r"\b(?:grok\s+bot|grok\b|xai)\b", re.I),
}

QUOTA_TYPE_LABELS = {
    "x_global_manual_reset": "X 公告全局手动重置",
    "codex_weekly_official": "Codex 周额度",
    "codex_5h_rolling": "Codex 5h 窗口",
    "rolling_5h": "5h 滚动窗口",
    "weekly_window": "周额度",
    "cursor_cycle": "Cursor 周期额度",
    "grok_bot_cycle": "Grok Bot 周期额度",
    "monthly_renewal": "月度/订阅周期",
    "model_group_reset": "模型组额度窗口",
}


def quota_label(quota_type: str, fallback: str | None = None) -> str:
    return QUOTA_TYPE_LABELS.get(quota_type, fallback or quota_type)


def make_window_id(agent: str, account_id: str, model_group: str, quota_type: str) -> str:
    raw = f"{agent.lower()}|{account_id.lower()}|{model_group.lower()}|{quota_type.lower()}"
    return "win_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _run_json_cmd(cmd: list[str], env: dict[str, str] | None = None, timeout: int = 30) -> tuple[Any | None, str | None, int]:
    t0 = time.monotonic()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return None, f"CLI timeout after {timeout}s", int((time.monotonic() - t0) * 1000)
    except OSError as exc:
        return None, f"CLI exec error: {type(exc).__name__}: {exc}", int((time.monotonic() - t0) * 1000)
    ms = int((time.monotonic() - t0) * 1000)
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    if proc.returncode != 0:
        return None, scrub_string((stderr or stdout or f"exit code {proc.returncode}")[:400]), ms
    if not stdout:
        return None, scrub_string((stderr or "empty stdout")[:400]), ms
    try:
        return json.loads(stdout), None, ms
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON output: {exc}", ms


def _detect_agent_from_text(text: str, hint_agent: str | None = None) -> str | None:
    if is_excluded_text(text):
        return None
    for name in ("Codex", "Antigravity", "Grok Bot", "Cursor", "Gemini Web"):
        if AGENT_PATTERNS[name].search(text):
            return name
    return hint_agent


def _magpie_bin(cfg: dict) -> str | None:
    return resolve_binary((cfg.get("local_sources") or {}).get("magpie_bin"), "magpie")


def _agy_bin(cfg: dict) -> str | None:
    return resolve_binary((cfg.get("local_sources") or {}).get("agy_bin"), "agy")


def collect_codex(conn: sqlite3.Connection, cfg: dict) -> list[dict[str, Any]]:
    magpie = _magpie_bin(cfg)
    if not magpie:
        return []
    source_id = "local:magpie:codex"
    source_name = "Codex Local CLI (magpie quota codex)"
    now = iso_now()
    data, err, ms = _run_json_cmd([magpie, "quota", "codex", "--json"], timeout=30)
    if err or not isinstance(data, list):
        record_source_health(conn, source_id=source_id, source_name=source_name, kind="official_cli", priority=1, agent="Codex", ok=False, error=err or "unexpected payload", duration_ms=ms)
        eid = store_evidence(conn, kind="official_quota_error", agent="Codex", source_name=source_name, source_url="local://magpie/quota/codex", payload={"error": err})
        return [{
            "window_id": make_window_id("Codex", "codex-all", "Codex", "codex_weekly_official"),
            "agent": "Codex", "account_id": "codex-all", "account_masked": "Codex",
            "plan": None, "model_group": "Codex", "quota_type": "codex_weekly_official",
            "quota_type_label": quota_label("codex_weekly_official"),
            "remaining_pct": None, "used_pct": None, "display_value": None, "disabled": 0,
            "last_read_at_utc": now, "official_reset_at_utc": None, "original_timezone": "UTC",
            "source_name": source_name, "source_url": "local://magpie/quota/codex", "source_priority": 1,
            "credibility": "official", "read_status": "error", "read_error": err or "read failed",
            "evidence_id": eid, "notes": None,
        }]

    record_source_health(conn, source_id=source_id, source_name=source_name, kind="official_cli", priority=1, agent="Codex", ok=True, duration_ms=ms)
    exclude_5h = bool((cfg.get("panel") or {}).get("exclude_5h_windows", True))
    records: list[dict[str, Any]] = []
    for item in data:
        if is_excluded_obj(item):
            continue
        raw_user = str(item.get("user") or "default")
        plan = str(item.get("plan") or "").strip() or None
        acc_id = account_stable_id("Codex", raw_user)
        acc_masked = mask_account(raw_user, alias=(f"Codex-{plan.capitalize()}" if plan else None))
        read_dt, read_tz = parse_timestamp(item.get("readAt"))
        read_utc = iso_utc(read_dt) or now
        eid = store_evidence(conn, kind="official_quota", agent="Codex", source_name=source_name, source_url="local://magpie/quota/codex", payload=item, captured_at_utc=read_utc)
        if item.get("error"):
            records.append({
                "window_id": make_window_id("Codex", acc_id, "Codex", "codex_weekly_official"),
                "agent": "Codex", "account_id": acc_id, "account_masked": acc_masked,
                "plan": plan, "model_group": "Codex", "quota_type": "codex_weekly_official",
                "quota_type_label": quota_label("codex_weekly_official"),
                "remaining_pct": None, "used_pct": None, "display_value": None, "disabled": 0,
                "last_read_at_utc": read_utc, "official_reset_at_utc": None, "original_timezone": read_tz,
                "source_name": source_name, "source_url": "local://magpie/quota/codex", "source_priority": 1,
                "credibility": "official", "read_status": "error", "read_error": scrub_string(str(item["error"])),
                "evidence_id": eid, "notes": None,
            })
            continue

        resets_obj = item.get("resets")
        reset_credit_count = resets_obj.get("count") if isinstance(resets_obj, dict) else 0
        balance = item.get("balance")
        for w in item.get("windows") or []:
            wname = str(w.get("name") or "").strip()
            low = wname.lower()
            if "5 hour" in low or "5h" in low:
                if exclude_5h:
                    continue
                qtype = "codex_5h_rolling"
            elif "7 day" in low or "week" in low:
                qtype = "codex_weekly_official"
            else:
                continue
            reset_dt, orig_tz = parse_timestamp(w.get("resetsAt"))
            rem = w.get("remaining")
            used = w.get("used")
            note_parts = []
            if plan:
                note_parts.append(plan.capitalize())
            if reset_credit_count and qtype == "codex_weekly_official":
                note_parts.append(f"含 {reset_credit_count} 次官方手动重置券")
            if balance and qtype == "codex_weekly_official":
                note_parts.append(f"余额 {balance}")
            records.append({
                "window_id": make_window_id("Codex", acc_id, f"Codex ({plan or 'default'})", qtype),
                "agent": "Codex", "account_id": acc_id, "account_masked": acc_masked,
                "plan": plan, "model_group": f"{(plan or 'default').capitalize()} 周额度",
                "quota_type": qtype, "quota_type_label": quota_label(qtype, f"Codex {wname}"),
                "remaining_pct": float(rem) if rem is not None else None,
                "used_pct": float(used) if used is not None else None,
                "display_value": w.get("display"), "disabled": 0,
                "last_read_at_utc": read_utc, "official_reset_at_utc": iso_utc(reset_dt),
                "original_timezone": orig_tz if reset_dt else read_tz,
                "source_name": source_name, "source_url": "local://magpie/quota/codex", "source_priority": 1,
                "credibility": "official", "read_status": "ok", "read_error": None,
                "evidence_id": eid, "notes": " · ".join(note_parts) if note_parts else None,
            })
    return records


def collect_cursor_and_grok(conn: sqlite3.Connection, cfg: dict) -> list[dict[str, Any]]:
    magpie = _magpie_bin(cfg)
    if not magpie:
        return []
    source_id = "local:magpie:cursor"
    source_name = "Cursor / Grok Bot Local CLI (magpie quota cursor)"
    now = iso_now()
    data, err, ms = _run_json_cmd([magpie, "quota", "cursor", "--json"], timeout=30)
    if err or not isinstance(data, list):
        record_source_health(conn, source_id=source_id, source_name=source_name, kind="official_cli", priority=1, agent="Cursor", ok=False, error=err or "unexpected payload", duration_ms=ms)
        return []

    record_source_health(conn, source_id=source_id, source_name=source_name, kind="official_cli", priority=1, agent="Cursor", ok=True, duration_ms=ms)
    records: list[dict[str, Any]] = []
    for item in data:
        if is_excluded_obj(item):
            continue
        raw_user = str(item.get("user") or "default")
        plan = str(item.get("plan") or "").strip() or None
        read_dt, read_tz = parse_timestamp(item.get("readAt"))
        read_utc = iso_utc(read_dt) or now
        eid = store_evidence(conn, kind="official_quota", agent="Cursor", source_name=source_name, source_url="local://magpie/quota/cursor", payload=item, captured_at_utc=read_utc)

        sub_notes: list[str] = []
        total_win = None
        for w in item.get("windows") or []:
            wname = str(w.get("name") or "").strip()
            low = wname.lower()
            reset_dt, orig_tz = parse_timestamp(w.get("resetsAt"))
            rem = w.get("remaining")
            used = w.get("used")
            if "grok" in low:
                acc_id = account_stable_id("Grok Bot", raw_user)
                acc_masked = mask_account(raw_user, alias="Grok Bot")
                record_source_health(conn, source_id="local:magpie:grok-bot", source_name="Grok Bot Local CLI", kind="official_cli", priority=1, agent="Grok Bot", ok=True, duration_ms=ms)
                records.append({
                    "window_id": make_window_id("Grok Bot", acc_id, "Grok Bot", "grok_bot_cycle"),
                    "agent": "Grok Bot", "account_id": acc_id, "account_masked": acc_masked,
                    "plan": plan, "model_group": "Grok Bot 周期额度",
                    "quota_type": "grok_bot_cycle", "quota_type_label": quota_label("grok_bot_cycle"),
                    "remaining_pct": round(float(rem), 2) if rem is not None else None,
                    "used_pct": round(float(used), 2) if used is not None else None,
                    "display_value": w.get("display"), "disabled": 0,
                    "last_read_at_utc": read_utc, "official_reset_at_utc": iso_utc(reset_dt),
                    "original_timezone": orig_tz if reset_dt else read_tz,
                    "source_name": "Grok Bot Local CLI", "source_url": "local://magpie/quota/cursor#grok-bot", "source_priority": 1,
                    "credibility": "official", "read_status": "ok", "read_error": None,
                    "evidence_id": eid, "notes": "独立于 Cursor 主周期窗口",
                })
            elif low == "total":
                total_win = (w, reset_dt, orig_tz)
            elif low in ("cursor models", "other models") and rem is not None:
                lbl = "Cursor模型" if "cursor" in low else "其他模型"
                sub_notes.append(f"{lbl} {float(rem):.0f}%")

        if total_win is not None:
            w, reset_dt, orig_tz = total_win
            acc_id = account_stable_id("Cursor", raw_user)
            acc_masked = mask_account(raw_user, alias=(f"Cursor-{plan}" if plan else None))
            rem = w.get("remaining")
            used = w.get("used")
            records.append({
                "window_id": make_window_id("Cursor", acc_id, "Total", "cursor_cycle"),
                "agent": "Cursor", "account_id": acc_id, "account_masked": acc_masked,
                "plan": plan, "model_group": f"{plan or 'Plan'} 周期额度",
                "quota_type": "cursor_cycle", "quota_type_label": quota_label("cursor_cycle"),
                "remaining_pct": round(float(rem), 2) if rem is not None else None,
                "used_pct": round(float(used), 2) if used is not None else None,
                "display_value": w.get("display"), "disabled": 0,
                "last_read_at_utc": read_utc, "official_reset_at_utc": iso_utc(reset_dt),
                "original_timezone": orig_tz if reset_dt else read_tz,
                "source_name": "Cursor Local CLI", "source_url": "local://magpie/quota/cursor", "source_priority": 1,
                "credibility": "official", "read_status": "ok", "read_error": None,
                "evidence_id": eid, "notes": " · ".join(sub_notes) if sub_notes else None,
            })
    return records


def collect_gemini_web(conn: sqlite3.Connection, cfg: dict) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    magpie = _magpie_bin(cfg)
    if not magpie:
        return [], []
    source_id = "local:magpie:gemini-browser"
    source_name = "Gemini Web Local CLI (magpie quota gemini-browser)"
    now = iso_now()
    records: list[dict[str, Any]] = []
    crosschecks: list[dict[str, Any]] = []

    data, err, ms = _run_json_cmd([magpie, "quota", "gemini-browser", "--json"], timeout=30)
    if err or not isinstance(data, list) or not data:
        # Optional provider may not be installed on every user's machine; skip cleanly if absent
        if err and ("unknown" in err.lower() or "not found" in err.lower()):
            return [], []
        record_source_health(conn, source_id=source_id, source_name=source_name, kind="official_cli", priority=1, agent="Gemini Web", ok=False, error=err or "empty", duration_ms=ms)
        return [], []

    record_source_health(conn, source_id=source_id, source_name=source_name, kind="official_cli", priority=1, agent="Gemini Web", ok=True, duration_ms=ms)
    exclude_5h = bool((cfg.get("panel") or {}).get("exclude_5h_windows", True))
    for item in data:
        if is_excluded_obj(item):
            continue
        raw_user = str(item.get("user") or item.get("name") or "default")
        acc_id = account_stable_id("Gemini Web", raw_user)
        acc_masked = mask_account(raw_user)
        read_dt, read_tz = parse_timestamp(item.get("readAt"))
        read_utc = iso_utc(read_dt) or now
        eid = store_evidence(conn, kind="official_quota", agent="Gemini Web", source_name=source_name, source_url="local://magpie/quota/gemini-browser", payload=item, captured_at_utc=read_utc)
        for w in item.get("windows") or []:
            low = str(w.get("name") or "").lower()
            if "5 hour" in low or "5h" in low:
                if exclude_5h:
                    continue
                qtype, qlabel = "rolling_5h", "Gemini Web 5h 窗口"
            elif "7 day" in low or "week" in low:
                qtype, qlabel = "weekly_window", "Gemini Web 周额度"
            else:
                continue
            reset_dt, orig_tz = parse_timestamp(w.get("resetsAt"))
            rem = w.get("remaining")
            used = w.get("used")
            records.append({
                "window_id": make_window_id("Gemini Web", acc_id, "Gemini Web", qtype),
                "agent": "Gemini Web", "account_id": acc_id, "account_masked": acc_masked,
                "plan": "Gemini Web", "model_group": "周额度",
                "quota_type": qtype, "quota_type_label": qlabel,
                "remaining_pct": round(float(rem), 2) if rem is not None else None,
                "used_pct": round(float(used), 2) if used is not None else None,
                "display_value": w.get("display"), "disabled": 0,
                "last_read_at_utc": read_utc, "official_reset_at_utc": iso_utc(reset_dt),
                "original_timezone": orig_tz if reset_dt else read_tz,
                "source_name": source_name, "source_url": "local://magpie/quota/gemini-browser", "source_priority": 1,
                "credibility": "official", "read_status": "ok", "read_error": None,
                "evidence_id": eid, "notes": None,
            })
    return records, crosschecks


def collect_antigravity(conn: sqlite3.Connection, cfg: dict) -> list[dict[str, Any]]:
    agy = _agy_bin(cfg)
    if not agy:
        return []
    ls = cfg.get("local_sources") or {}
    accounts = list(ls.get("antigravity_accounts") or [])
    if not accounts and ls.get("antigravity_auto_default_home", True):
        accounts = [{"alias": "Default", "email": "default", "home_dir": None, "fallback_default_home": True}]

    exclude_5h = bool((cfg.get("panel") or {}).get("exclude_5h_windows", True))
    records: list[dict[str, Any]] = []
    now = iso_now()

    for acct in accounts:
        email = str(acct.get("email") or acct.get("alias") or "default")
        alias = str(acct.get("alias") or "Default")
        home_dir = acct.get("home_dir")
        if home_dir:
            home_dir = str(Path(str(home_dir)).expanduser())
        acc_id = account_stable_id("Antigravity", email)
        acc_masked = mask_account(email, alias=alias)
        source_id = f"local:agy:{alias.lower()}"
        source_name = f"Antigravity CLI (agy usage · {alias})"
        source_url = f"local://agy/usage/{alias.lower()}"

        env = os.environ.copy()
        if home_dir and Path(home_dir).is_dir():
            env["HOME"] = home_dir
        elif not acct.get("fallback_default_home"):
            err = f"Configured HOME dir not found for {alias}"
            record_source_health(conn, source_id=source_id, source_name=source_name, kind="official_cli", priority=1, agent="Antigravity", ok=False, error=err)
            continue

        data, err, ms = _run_json_cmd([agy, "usage", "--json"], env=env, timeout=30)
        if err or not isinstance(data, dict) or data.get("status") != "SUCCESS":
            full_err = err or f"agy status={data.get('status') if isinstance(data, dict) else 'unknown'}"
            record_source_health(conn, source_id=source_id, source_name=source_name, kind="official_cli", priority=1, agent="Antigravity", ok=False, error=full_err, duration_ms=ms)
            continue

        groups = ((data.get("command") or {}).get("data") or {}).get("groups") or []
        if not groups:
            record_source_health(conn, source_id=source_id, source_name=source_name, kind="official_cli", priority=1, agent="Antigravity", ok=False, error="empty model groups", duration_ms=ms)
            continue

        record_source_health(conn, source_id=source_id, source_name=source_name, kind="official_cli", priority=1, agent="Antigravity", ok=True, duration_ms=ms)
        eid = store_evidence(conn, kind="official_quota", agent="Antigravity", source_name=source_name, source_url=source_url, payload={"alias": alias, "groups": groups}, captured_at_utc=now)
        for grp in groups:
            gname = str(grp.get("name") or "Unknown Group").strip()
            gshort = "Gemini 周额度" if "gemini" in gname.lower() else ("Claude/GPT 周额度" if "claude" in gname.lower() else gname)
            for bucket in grp.get("buckets") or []:
                bwin = str(bucket.get("window") or "").lower()
                if bwin == "5h":
                    if exclude_5h:
                        continue
                    qtype, qlabel = "rolling_5h", f"Antigravity 5h ({gname})"
                elif bwin == "weekly":
                    qtype, qlabel = "weekly_window", f"Antigravity {gshort}"
                else:
                    continue
                disabled = 1 if bucket.get("disabled") else 0
                frac = bucket.get("remaining_fraction")
                rem_pct = round(float(frac) * 100.0, 2) if (frac is not None and not disabled) else (0.0 if disabled else None)
                used_pct = round(100.0 - rem_pct, 2) if rem_pct is not None else None
                reset_dt, orig_tz = parse_timestamp(bucket.get("reset_time"))
                records.append({
                    "window_id": make_window_id("Antigravity", acc_id, gname, qtype),
                    "agent": "Antigravity", "account_id": acc_id, "account_masked": acc_masked,
                    "plan": "Antigravity", "model_group": gname,
                    "quota_type": qtype, "quota_type_label": qlabel,
                    "remaining_pct": rem_pct, "used_pct": used_pct,
                    "display_value": ("已达周上限" if disabled else None), "disabled": disabled,
                    "last_read_at_utc": now, "official_reset_at_utc": iso_utc(reset_dt),
                    "original_timezone": orig_tz if reset_dt else "UTC",
                    "source_name": source_name, "source_url": source_url, "source_priority": 1,
                    "credibility": "official", "read_status": "ok", "read_error": None,
                    "evidence_id": eid, "notes": str(bucket.get("description") or "").strip() or None,
                })
    return records


def _fetch_google_news_rss(client: httpx.Client, query: str, timeout: float) -> list[dict[str, Any]]:
    url = "https://news.google.com/rss/search?q=" + quote(query) + "&hl=en-US&gl=US&ceid=US:en"
    resp = client.get(url, timeout=timeout)
    resp.raise_for_status()
    root = ElementTree.fromstring(resp.text)
    channel = root.find("channel")
    if channel is None:
        return []
    posts: list[dict[str, Any]] = []
    for item in channel.findall("item"):
        title = (item.findtext("title") or "").strip()
        if title.endswith(" - X"):
            title = title[:-4].rstrip()
        dt, _ = parse_timestamp(item.findtext("pubDate") or "")
        if dt is None:
            continue
        guid = item.findtext("guid") or item.findtext("link") or title
        m_handle = re.match(r"^(@[A-Za-z0-9_]{1,30})\s*[:\-]", title)
        author = m_handle.group(1) if m_handle else "@unknown_x_source"
        posts.append({
            "id": "gn:" + hashlib.sha256(guid.encode("utf-8")).hexdigest()[:24],
            "author": author,
            "text": title,
            "created_at": iso_utc(dt) or iso_now(),
            "url": item.findtext("link") or "",
        })
    return posts


def _fetch_status_rss(client: httpx.Client, url: str, source_name: str, agent: str, timeout: float) -> list[dict[str, Any]]:
    resp = client.get(url, timeout=timeout)
    resp.raise_for_status()
    root = ElementTree.fromstring(resp.text)
    channel = root.find("channel")
    if channel is None:
        return []
    items: list[dict[str, Any]] = []
    for elem in channel.findall("item")[:20]:
        title = (elem.findtext("title") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", (elem.findtext("description") or "")).strip()
        text = f"{title} — {desc}"[:500]
        if not (RESET_RE.search(text) or QUOTA_RE.search(text)):
            continue
        dt, orig_tz = parse_timestamp(elem.findtext("pubDate") or "")
        if dt is None:
            continue
        link = elem.findtext("link") or url
        items.append({
            "id": "rss:" + hashlib.sha256(f"{url}|{link}|{title}".encode("utf-8")).hexdigest()[:24],
            "agent": _detect_agent_from_text(text, hint_agent=agent) or agent,
            "author": source_name, "text": text, "published_at_utc": iso_utc(dt),
            "original_timezone": orig_tz, "url": link, "source_name": source_name,
            "source_priority": 4, "base_credibility": "official", "is_official_lead": True,
            "default_tz": "UTC", "source_instance": source_name, "query": url,
        })
    return items


def _fetch_community_trackers(
    client: httpx.Client,
    conn: sqlite3.Connection,
    cfg: dict,
    timeout: float,
) -> tuple[list[dict[str, Any]], int, int]:
    candidates: list[dict[str, Any]] = []
    fetched = 0
    errors = 0
    now_dt = utc_now()

    for tr in cfg.get("community_trackers") or []:
        tid = tr["id"]
        tname = tr["name"]
        kind = tr["kind"]
        agent_default = tr.get("agent", "Codex")
        url = tr["url"]
        fallback_url = tr.get("fallback_url")
        prio = int(tr.get("priority", 2))
        sid = f"tracker:{tid}"

        resp = None
        last_err = None
        t0 = time.monotonic()
        for try_url in [u for u in (url, fallback_url) if u]:
            try:
                r = client.get(try_url, timeout=timeout)
                r.raise_for_status()
                resp = r
                break
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
        ms = int((time.monotonic() - t0) * 1000)
        if resp is None:
            errors += 1
            record_source_health(conn, source_id=sid, source_name=tname, kind=kind, priority=prio, agent=agent_default, ok=False, error=last_err or "request failed", duration_ms=ms)
            continue

        try:
            if kind == "nextreset_json":
                events = (resp.json() or {}).get("events") or []
                fetched += len(events)
                for ev in events[:10]:
                    if is_excluded_obj(ev):
                        continue
                    lifecycle = str(ev.get("lifecycle") or "").lower()
                    if lifecycle == "expired_unconfirmed":
                        continue
                    summary_obj = ev.get("summary") or {}
                    summary_txt = summary_obj.get("zh") or summary_obj.get("en") or str(ev.get("targetWindowText") or "Codex reset")
                    if ev.get("targetWindowText") and ev["targetWindowText"] not in summary_txt:
                        summary_txt = f"{summary_txt} ({ev['targetWindowText']})"
                    is_done = lifecycle == "confirmed"
                    pub_raw = ev.get("confirmedAt") if is_done else (ev.get("announcementAt") or ev.get("lastSupportingEvidenceAt"))
                    pub_dt, _ = parse_timestamp(pub_raw)
                    exp_dt, _ = parse_timestamp(ev.get("expectedAt") or pub_raw)
                    if not pub_dt:
                        continue
                    candidates.append({
                        "id": f"nextreset:{ev.get('eventId')}:{lifecycle}",
                        "post_id": str(ev.get("eventId") or ""),
                        "agent": agent_default, "author": "@thsottiaux (NextReset)", "text": summary_txt,
                        "published_at_utc": iso_utc(pub_dt), "original_timezone": "UTC (NextReset API)",
                        "url": ev.get("sourceUrl") or url, "source_name": tname,
                        "source_instance": f"tracker:{tid}", "source_priority": prio,
                        "base_credibility": "high" if ev.get("verificationStatus") == "primary_verified" else "medium",
                        "is_official_lead": True, "force_relevant": True,
                        "override_time": {
                            "time_kind": "immediate" if is_done else "absolute",
                            "is_relative": False,
                            "raw_time_phrase": ev.get("targetWindowText") or ("Confirmed" if is_done else None),
                            "announced_reset_at_utc": iso_utc(pub_dt if is_done else exp_dt),
                            "original_timezone": "UTC (NextReset)",
                            "relative_explanation": None,
                        },
                        "default_tz": "UTC", "query": url,
                    })

            elif kind == "resetbeacon_json":
                items = (resp.json() or {}).get("items") or []
                fetched += len(items)
                for it in items[-8:]:
                    if is_excluded_obj(it):
                        continue
                    ekind = str(it.get("eventKind") or "").lower()
                    status = str(it.get("status") or "").lower()
                    if ekind not in ("scheduled", "completed"):
                        continue
                    pub_dt, _ = parse_timestamp(it.get("announcedAt"))
                    target_dt, _ = parse_timestamp(it.get("targetAt") or it.get("announcedAt"))
                    if not pub_dt:
                        continue
                    is_done = (ekind == "completed" or status == "completed")
                    srcs = it.get("sources") or []
                    src_url = srcs[0].get("url") if srcs and isinstance(srcs[0], dict) else url
                    candidates.append({
                        "id": f"resetbeacon:{it.get('id')}:{status}",
                        "post_id": str(it.get("id") or ""),
                        "agent": agent_default, "author": "@thsottiaux (ResetBeacon)",
                        "text": str(it.get("summary") or it.get("operativeSentence") or "Codex reset"),
                        "published_at_utc": iso_utc(pub_dt), "original_timezone": "UTC (ResetBeacon API)",
                        "url": src_url, "source_name": tname,
                        "source_instance": f"tracker:{tid}", "source_priority": prio,
                        "base_credibility": "high", "is_official_lead": True, "force_relevant": True,
                        "override_time": {
                            "time_kind": "immediate" if is_done else "absolute",
                            "is_relative": False,
                            "raw_time_phrase": "Confirmed" if is_done else (it.get("date") or None),
                            "announced_reset_at_utc": iso_utc(pub_dt if is_done else target_dt),
                            "original_timezone": "UTC (ResetBeacon)",
                            "relative_explanation": None,
                        },
                        "default_tz": "UTC", "query": url,
                    })

            elif kind == "agyresets_json":
                payload = (resp.json() or {}).get("data") or {}
                fetched += 1
                sched = payload.get("scheduled_reset")
                if isinstance(sched, dict) and not is_excluded_obj(sched):
                    pub_dt, _ = parse_timestamp(sched.get("announced_at"))
                    tgt_dt, _ = parse_timestamp(sched.get("scheduled_at") or sched.get("target_at") or sched.get("announced_at"))
                    src_obj = sched.get("source") or {}
                    candidates.append({
                        "id": f"agyresets:sched:{sched.get('id') or iso_utc(tgt_dt)}",
                        "post_id": str(sched.get("id") or "sched"),
                        "agent": "Antigravity",
                        "author": "@" + str(src_obj.get("author") or "_mohansolo").lstrip("@"),
                        "text": str(sched.get("text") or sched.get("note") or "Antigravity scheduled global reset"),
                        "published_at_utc": iso_utc(pub_dt) or iso_now(),
                        "original_timezone": "UTC (AGYResets API)",
                        "url": src_obj.get("url") or "https://agyresets.com/",
                        "source_name": tname, "source_instance": f"tracker:{tid}", "source_priority": prio,
                        "base_credibility": "high", "is_official_lead": True, "force_relevant": True,
                        "override_time": {
                            "time_kind": "absolute", "is_relative": False,
                            "raw_time_phrase": "Scheduled Reset",
                            "announced_reset_at_utc": iso_utc(tgt_dt),
                            "original_timezone": "UTC (AGYResets)", "relative_explanation": None,
                        },
                        "default_tz": "UTC", "query": url,
                    })
                latest = payload.get("latest_reset")
                if isinstance(latest, dict) and not is_excluded_obj(latest):
                    pub_dt, _ = parse_timestamp(latest.get("announced_at"))
                    src_obj = latest.get("source") or {}
                    if pub_dt:
                        candidates.append({
                            "id": f"agyresets:latest:{latest.get('id')}",
                            "post_id": str(latest.get("id") or "latest"),
                            "agent": "Antigravity",
                            "author": "@" + str(src_obj.get("author") or "_mohansolo").lstrip("@"),
                            "text": str(latest.get("text") or latest.get("note") or "Antigravity global reset"),
                            "published_at_utc": iso_utc(pub_dt), "original_timezone": "UTC (AGYResets API)",
                            "url": src_obj.get("url") or "https://agyresets.com/",
                            "source_name": tname, "source_instance": f"tracker:{tid}", "source_priority": prio,
                            "base_credibility": "high", "is_official_lead": True, "force_relevant": True,
                            "override_time": {
                                "time_kind": "immediate", "is_relative": False,
                                "raw_time_phrase": "Global Reset Announced",
                                "announced_reset_at_utc": iso_utc(pub_dt),
                                "original_timezone": "UTC (AGYResets)", "relative_explanation": None,
                            },
                            "default_tz": "UTC", "query": url,
                        })
                watch = payload.get("active_watch")
                if isinstance(watch, dict) and not is_excluded_obj(watch):
                    exp_dt, _ = parse_timestamp(watch.get("expires_at"))
                    obs_dt, _ = parse_timestamp(watch.get("observed_at"))
                    if exp_dt and exp_dt > now_dt:
                        track_txt = str(watch.get("track_record") or watch.get("rule") or "").strip()
                        zh_summary = f"AGYResets 重置观察期（{watch.get('level', 'elevated')}）：新模型上线未附带重置，历史同类观察常在短期内触发全局重置。"
                        if track_txt:
                            zh_summary = f"{zh_summary} ({track_txt})"
                        candidates.append({
                            "id": f"agyresets:watch:{watch.get('observed_at')}",
                            "post_id": f"watch-{watch.get('observed_at')}",
                            "agent": "Antigravity", "author": "AGYResets 预警", "text": zh_summary,
                            "published_at_utc": iso_utc(obs_dt) or iso_now(),
                            "original_timezone": "UTC (AGYResets Watch)",
                            "url": "https://agyresets.com/",
                            "source_name": tname, "source_instance": f"tracker:{tid}", "source_priority": prio,
                            "base_credibility": "high", "is_official_lead": True, "force_relevant": True,
                            "override_time": {
                                "time_kind": "predicted", "is_relative": False,
                                "raw_time_phrase": f"观察期至 {iso_utc(exp_dt)}",
                                "announced_reset_at_utc": iso_utc(exp_dt),
                                "original_timezone": "UTC (AGYResets Watch)",
                                "relative_explanation": "社区统计预测观察窗口（非官方确认时间）",
                            },
                            "default_tz": "UTC", "query": url,
                        })

            elif kind == "tracker_rss":
                root = ElementTree.fromstring(resp.text)
                channel = root.find("channel")
                rss_items = channel.findall("item") if channel is not None else []
                fetched += len(rss_items)
                for elem in rss_items[:12]:
                    title = (elem.findtext("title") or "").strip()
                    desc = re.sub(r"<[^>]+>", " ", (elem.findtext("description") or "")).strip()
                    full_txt = f"{title} — {desc}"[:500] if desc else title
                    if is_excluded_text(full_txt):
                        continue
                    pub_dt, orig_tz = parse_timestamp(elem.findtext("pubDate") or "")
                    if not pub_dt:
                        continue
                    link = (elem.findtext("link") or url).strip()
                    det_agent = _detect_agent_from_text(full_txt, hint_agent=agent_default) or agent_default
                    is_done_rss = bool(re.search(r"\b(resetting|quota\s+reset|全局重置|指定范围重置|重置（)\b", full_txt, re.I))
                    candidates.append({
                        "id": f"trss:{tid}:" + hashlib.sha256(f"{link}|{title}".encode()).hexdigest()[:18],
                        "post_id": hashlib.sha256(link.encode()).hexdigest()[:16],
                        "agent": det_agent, "author": f"{tname.split()[0]} Tracker", "text": full_txt,
                        "published_at_utc": iso_utc(pub_dt), "original_timezone": orig_tz,
                        "url": link, "source_name": tname, "source_instance": f"tracker:{tid}",
                        "source_priority": prio, "base_credibility": "high",
                        "is_official_lead": True, "force_relevant": True,
                        "override_time": {
                            "time_kind": "immediate" if is_done_rss else "unspecified",
                            "is_relative": False, "raw_time_phrase": title[:60],
                            "announced_reset_at_utc": iso_utc(pub_dt) if is_done_rss else None,
                            "original_timezone": orig_tz, "relative_explanation": None,
                        },
                        "default_tz": "UTC", "query": url,
                    })

            record_source_health(conn, source_id=sid, source_name=tname, kind=kind, priority=prio, agent=agent_default, ok=True, duration_ms=ms)
        except Exception as exc:
            errors += 1
            record_source_health(conn, source_id=sid, source_name=tname, kind=kind, priority=prio, agent=agent_default, ok=False, error=f"{type(exc).__name__}: {exc}", duration_ms=ms)

    return candidates, fetched, errors


def _is_reset_relevant(text: str, is_official_lead: bool) -> tuple[bool, int]:
    if is_excluded_text(text):
        return False, 0
    has_reset = bool(RESET_RE.search(text))
    has_quota = bool(QUOTA_RE.search(text))
    has_action = bool(QUOTA_ACTION_RE.search(text))
    has_schedule = bool(SCHEDULE_RE.search(text))
    if re.search(r"\b(?:password|git|hard|factory|bios|router)\s+reset\b", text, re.I) and not has_quota:
        return False, 0
    score = (3 if has_reset else 0) + (2 if has_quota else 0) + (2 if has_schedule else 0) + (1 if has_action else 0)
    if is_official_lead and (has_reset or (has_quota and has_action)):
        return True, max(score, 6)
    if has_reset and (has_quota or has_schedule):
        return True, max(score, 6)
    if has_quota and has_action and has_schedule:
        return True, max(score, 6)
    return False, score


def collect_public_sources(conn: sqlite3.Connection, cfg: dict, bootstrap: bool = False) -> dict[str, Any]:
    timeout = float(cfg.get("request_timeout_seconds", 15))
    max_age_h = int(cfg.get("max_post_age_hours", 72))
    delay = float(cfg.get("request_delay_seconds", 1.2))
    lead_handles = {a["handle"].lstrip("@").lower(): a for a in cfg.get("official_x_accounts") or []}
    headers = {
        "User-Agent": "ResetRadar/1.0 (+https://github.com/sexymonk/reset-radar)",
        "Accept": "application/json, application/rss+xml, application/xml;q=0.9, */*;q=0.8",
    }

    raw_candidates: list[dict[str, Any]] = []
    fetched = 0
    errors = 0

    with httpx.Client(headers=headers, follow_redirects=True) as client:
        tr_cands, tr_fetched, tr_errors = _fetch_community_trackers(client, conn, cfg, timeout)
        raw_candidates.extend(tr_cands)
        fetched += tr_fetched
        errors += tr_errors

        for acct_cfg in cfg.get("official_x_accounts") or []:
            handle = acct_cfg["handle"].lstrip("@")
            agent = acct_cfg["agent"]
            default_tz = acct_cfg.get("default_tz", "PT")
            gn_id = f"gnews:profile:{handle.lower()}"
            gn_name = f"Google News Index · @{handle} ({agent})"
            t0 = time.monotonic()
            try:
                gn_posts = _fetch_google_news_rss(client, f"site:x.com/{handle}", timeout)
                ms = int((time.monotonic() - t0) * 1000)
                record_source_health(conn, source_id=gn_id, source_name=gn_name, kind="x_official_index", priority=2, agent=agent, ok=True, duration_ms=ms)
                fetched += len(gn_posts)
                for post in gn_posts:
                    if is_excluded_text(post["text"]):
                        continue
                    raw_candidates.append({
                        "id": f"gnp:{handle.lower()}:{post['id']}", "post_id": post["id"],
                        "agent": _detect_agent_from_text(post["text"], hint_agent=agent) or agent,
                        "author": f"@{handle}", "text": post["text"],
                        "published_at_utc": post["created_at"], "original_timezone": "UTC (GMT RSS)",
                        "url": post["url"], "source_name": gn_name,
                        "source_instance": f"google-news-profile:{handle.lower()}", "source_priority": 2,
                        "base_credibility": acct_cfg.get("credibility", "high"),
                        "is_official_lead": True, "default_tz": default_tz, "query": f"site:x.com/{handle}",
                    })
            except Exception as exc:
                errors += 1
                record_source_health(conn, source_id=gn_id, source_name=gn_name, kind="x_official_index", priority=2, agent=agent, ok=False, error=f"{type(exc).__name__}: {exc}")
            if delay > 0:
                time.sleep(delay)

        for rss_cfg in cfg.get("official_status_rss") or []:
            sid = f"rss:{rss_cfg['id']}"
            sname = rss_cfg["name"]
            t0 = time.monotonic()
            try:
                items = _fetch_status_rss(client, rss_cfg["url"], sname, rss_cfg["agent"], timeout)
                ms = int((time.monotonic() - t0) * 1000)
                record_source_health(conn, source_id=sid, source_name=sname, kind="official_rss", priority=4, agent=rss_cfg["agent"], ok=True, duration_ms=ms)
                fetched += len(items)
                raw_candidates.extend(items)
            except Exception as exc:
                errors += 1
                record_source_health(conn, source_id=sid, source_name=sname, kind="official_rss", priority=4, agent=rss_cfg["agent"], ok=False, error=f"{type(exc).__name__}: {exc}")

        for q_cfg in cfg.get("google_news_queries") or []:
            q_agent = q_cfg["agent"] if isinstance(q_cfg, dict) else None
            q_str = q_cfg["query"] if isinstance(q_cfg, dict) else str(q_cfg)
            sid = f"gnews:{(q_agent or 'all').lower().replace(' ', '_')}"
            sname = f"Google News RSS ({q_agent or 'All'})"
            t0 = time.monotonic()
            try:
                posts = _fetch_google_news_rss(client, q_str, timeout)
                ms = int((time.monotonic() - t0) * 1000)
                record_source_health(conn, source_id=sid, source_name=sname, kind="google_news_rss", priority=4, agent=q_agent or "All", ok=True, duration_ms=ms)
                fetched += len(posts)
                for post in posts:
                    if is_excluded_text(post["text"]):
                        continue
                    is_lead = post["author"].lstrip("@").lower() in lead_handles
                    raw_candidates.append({
                        "id": post["id"], "post_id": post["id"],
                        "agent": _detect_agent_from_text(post["text"], hint_agent=q_agent) or (q_agent or "Codex"),
                        "author": post["author"], "text": post["text"],
                        "published_at_utc": post["created_at"], "original_timezone": "UTC (GMT RSS)",
                        "url": post["url"], "source_name": sname, "source_instance": "google-news",
                        "source_priority": 4, "base_credibility": "high" if is_lead else "medium",
                        "is_official_lead": is_lead, "default_tz": "PT", "query": q_str,
                    })
            except Exception as exc:
                errors += 1
                record_source_health(conn, source_id=sid, source_name=sname, kind="google_news_rss", priority=4, agent=q_agent or "All", ok=False, error=f"{type(exc).__name__}: {exc}")
            if delay > 0:
                time.sleep(delay)

    relevant_anns: list[dict[str, Any]] = []
    triggered_agents: set[str] = set()
    now_dt = utc_now()

    for cand in raw_candidates:
        if is_excluded_obj(cand):
            continue
        is_rel, _ = (True, 8) if cand.get("force_relevant") else _is_reset_relevant(cand["text"], bool(cand.get("is_official_lead")))
        pub_utc = cand["published_at_utc"]
        post_key = cand["id"]
        conn.execute(
            """INSERT OR IGNORE INTO posts(post_key,post_id,author,text,created_at,url,query,instance,first_seen_at,relevant)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (post_key, cand.get("post_id", post_key), cand["author"], cand["text"][:1000], pub_utc, cand.get("url", ""), cand.get("query", ""), cand.get("source_instance", "unknown"), iso_now(), int(is_rel)),
        )
        if not is_rel:
            continue

        tinfo = cand.get("override_time") or extract_announcement_time(cand["text"], pub_utc, default_author_tz=cand.get("default_tz", "PT"))
        if tinfo["time_kind"] == "predicted":
            exp_dt, _ = parse_timestamp(tinfo["announced_reset_at_utc"])
            stale = bool(exp_dt and exp_dt <= now_dt)
        else:
            stale = is_stale_announcement(pub_utc, tinfo["announced_reset_at_utc"], max_post_age_hours=max_age_h, now=now_dt)
        if stale:
            continue

        ann_id = "ann_" + hashlib.sha256(f"{cand['agent']}|{cand['author'].lower()}|{cand['url'] or cand['text'][:120]}".encode("utf-8")).hexdigest()[:16]
        eid = store_evidence(conn, kind="public_announcement", agent=cand["agent"], source_name=cand["source_name"], source_url=cand.get("url"), payload=cand, captured_at_utc=iso_now())
        existing = conn.execute("SELECT * FROM announcements WHERE announcement_id=?", (ann_id,)).fetchone()
        indep_sources = json.loads(existing["independent_sources"]) if existing else []
        src_tag = f"{cand['source_instance']}:{cand['author']}"
        if src_tag not in indep_sources:
            indep_sources.append(src_tag)

        target_day = (tinfo["announced_reset_at_utc"] or pub_utc)[:10]
        peer_rows = conn.execute(
            """SELECT independent_sources FROM announcements
               WHERE agent=? AND is_simulated=0 AND status NOT IN ('stale', 'completed_archived')
                 AND substr(COALESCE(announced_reset_at_utc, published_at_utc), 1, 10)=?
                 AND announcement_id != ?""",
            (cand["agent"], target_day, ann_id),
        ).fetchall()
        distinct_channels = {cand["source_instance"]}
        for pr in peer_rows:
            for s in json.loads(pr["independent_sources"] or "[]"):
                distinct_channels.add(s.split(":", 1)[0])
        evidence_count = max(len(indep_sources), len(distinct_channels))

        cred = cand["base_credibility"]
        is_digest = bool(re.search(r"\b(?:daily\s+ai\s+brief|weekly\s+roundup|newsletter)\b", cand["text"], re.I))
        is_anonymous = cand["author"].lower() in ("@unknown_x_source", "unknown", "")
        if cred == "medium" and evidence_count >= 2 and not is_digest and not is_anonymous and RESET_RE.search(cand["text"]):
            cred = "high"
        elif cred == "low" and evidence_count >= 2 and not is_digest and not is_anonymous:
            cred = "medium"

        now_s = iso_now()
        is_global = bool(re.search(r"\b(global|everyone|all\s+users|all\s+accounts)\b", cand["text"], re.I)) or cand.get("is_official_lead")
        qtype = "x_global_manual_reset" if is_global else "model_group_reset"
        qlabel = quota_label(qtype)

        if existing:
            conn.execute(
                "UPDATE announcements SET credibility=?, evidence_count=?, independent_sources=?, updated_at_utc=? WHERE announcement_id=?",
                (cred, evidence_count, json.dumps(indep_sources, ensure_ascii=False), now_s, ann_id),
            )
        else:
            conn.execute(
                """INSERT INTO announcements(
                     announcement_id, agent, account_scope, quota_type, quota_type_label,
                     author, text, source_name, source_priority, source_url,
                     published_at_utc, original_timezone, time_kind, is_relative,
                     raw_time_phrase, relative_explanation, announced_reset_at_utc, predicted_reset_at_utc,
                     credibility, evidence_count, independent_sources, status,
                     evidence_id, is_simulated, first_seen_at_utc, updated_at_utc
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ann_id, cand["agent"], "global" if is_global else "community_report",
                    qtype, qlabel, cand["author"], cand["text"][:1000],
                    cand["source_name"], cand["source_priority"], cand.get("url"),
                    pub_utc, tinfo["original_timezone"] or cand["original_timezone"],
                    tinfo["time_kind"], int(bool(tinfo["is_relative"])),
                    tinfo["raw_time_phrase"], tinfo["relative_explanation"],
                    tinfo["announced_reset_at_utc"],
                    tinfo["announced_reset_at_utc"] if (tinfo["is_relative"] or tinfo["time_kind"] == "predicted") else None,
                    cred, evidence_count, json.dumps(indep_sources, ensure_ascii=False),
                    "announced", eid, 0, now_s, now_s,
                ),
            )
            if not bootstrap:
                log_jsonl({"type": "announcement_detected", "announcement_id": ann_id, "agent": cand["agent"], "author": cand["author"], "credibility": cred, "time_kind": tinfo["time_kind"], "announced_reset_at_utc": tinfo["announced_reset_at_utc"]})
            if cred in ("official", "high") and tinfo["announced_reset_at_utc"] and tinfo["time_kind"] not in ("predicted", "immediate"):
                triggered_agents.add(cand["agent"])
            relevant_anns.append({"announcement_id": ann_id, "agent": cand["agent"], "credibility": cred})

    return {"fetched": fetched, "relevant": len(relevant_anns), "errors": errors, "triggered_agents": sorted(triggered_agents)}
