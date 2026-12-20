"""UTC storage, configurable local timezone display, and X/RSS reset time extraction."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

UTC_TZ = timezone.utc
_DISPLAY_TZ_NAME = "Asia/Shanghai"
_DISPLAY_TZ = ZoneInfo(_DISPLAY_TZ_NAME)

TZ_MAP = {
    "UTC": timezone.utc,
    "GMT": timezone.utc,
    "Z": timezone.utc,
    "PST": timezone(timedelta(hours=-8)),
    "PDT": timezone(timedelta(hours=-7)),
    "PT": ZoneInfo("America/Los_Angeles"),
    "EST": timezone(timedelta(hours=-5)),
    "EDT": timezone(timedelta(hours=-4)),
    "ET": ZoneInfo("America/New_York"),
    "CST": timezone(timedelta(hours=-6)),
    "CDT": timezone(timedelta(hours=-5)),
    "CT": ZoneInfo("America/Chicago"),
    "MST": timezone(timedelta(hours=-7)),
    "MDT": timezone(timedelta(hours=-6)),
    "JST": timezone(timedelta(hours=9)),
    "KST": timezone(timedelta(hours=9)),
    "HKT": timezone(timedelta(hours=8)),
    "SGT": timezone(timedelta(hours=8)),
    "BJT": timezone(timedelta(hours=8)),
    "CET": timezone(timedelta(hours=1)),
    "CEST": timezone(timedelta(hours=2)),
}

TZ_DISPLAY_NAMES = {
    "PT": "America/Los_Angeles (PT)",
    "PST": "UTC-08:00 (PST)",
    "PDT": "UTC-07:00 (PDT)",
    "ET": "America/New_York (ET)",
    "EST": "UTC-05:00 (EST)",
    "EDT": "UTC-04:00 (EDT)",
    "CT": "America/Chicago (CT)",
    "UTC": "UTC",
    "GMT": "UTC (GMT)",
    "Z": "UTC",
    "JST": "UTC+09:00 (JST)",
    "BJT": "Asia/Shanghai (UTC+08:00)",
}

MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def set_display_timezone(tz_name: str | None) -> None:
    global _DISPLAY_TZ_NAME, _DISPLAY_TZ
    if not tz_name:
        return
    try:
        _DISPLAY_TZ = ZoneInfo(tz_name)
        _DISPLAY_TZ_NAME = tz_name
    except Exception:
        pass


def get_display_timezone_name() -> str:
    return _DISPLAY_TZ_NAME


def utc_now() -> datetime:
    return datetime.now(UTC_TZ)


def iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(UTC_TZ).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def iso_now() -> str:
    return iso_utc(utc_now()) or ""


def parse_timestamp(raw: str | None) -> tuple[datetime | None, str]:
    if not raw or not isinstance(raw, str):
        return None, "unknown"
    s = raw.strip()
    if not s:
        return None, "unknown"

    iso_s = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        dt = datetime.fromisoformat(iso_s)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC_TZ), "UTC (assumed)"
        offset = dt.utcoffset()
        if s.endswith("Z") or (offset == timedelta(0)):
            orig_tz = "UTC"
        else:
            total_min = int(offset.total_seconds() // 60)
            sign = "+" if total_min >= 0 else "-"
            h, m = divmod(abs(total_min), 60)
            orig_tz = f"UTC{sign}{h:02d}:{m:02d}"
            if orig_tz == "UTC+08:00":
                orig_tz = "Asia/Shanghai (UTC+08:00)"
        return dt.astimezone(UTC_TZ), orig_tz
    except ValueError:
        pass

    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC_TZ), "UTC (assumed)"
        offset = dt.utcoffset()
        if offset == timedelta(0):
            orig_tz = "UTC (GMT)"
        else:
            total_min = int(offset.total_seconds() // 60)
            sign = "+" if total_min >= 0 else "-"
            h, m = divmod(abs(total_min), 60)
            orig_tz = f"UTC{sign}{h:02d}:{m:02d}"
        return dt.astimezone(UTC_TZ), orig_tz
    except (TypeError, ValueError):
        return None, "unknown"


def to_display_str(utc_iso: str | None, tz_name: str | None = None) -> str | None:
    if not utc_iso:
        return None
    dt, _ = parse_timestamp(utc_iso)
    if dt is None:
        return None
    tz = ZoneInfo(tz_name) if tz_name else _DISPLAY_TZ
    local_dt = dt.astimezone(tz)
    offset = local_dt.strftime("%z")
    off_fmt = f"{offset[:3]}:{offset[3:]}" if len(offset) == 5 else "+00:00"
    return local_dt.strftime("%Y-%m-%d %H:%M:%S ") + off_fmt


def format_countdown(utc_iso: str | None, now: datetime | None = None) -> tuple[float | None, str]:
    if not utc_iso:
        return None, "未知"
    dt, _ = parse_timestamp(utc_iso)
    if dt is None:
        return None, "未知"
    ref = now or utc_now()
    sec = (dt - ref).total_seconds()
    abs_sec = abs(int(sec))
    days, rem = divmod(abs_sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins or not parts:
        parts.append(f"{mins}m")
    label = " ".join(parts)
    if sec < 0:
        return sec, f"已过 {label}"
    return sec, label


def _apply_ampm(hour: int, ampm: str | None) -> int:
    if not ampm:
        return hour
    ap = ampm.lower()
    if ap == "pm" and hour < 12:
        return hour + 12
    if ap == "am" and hour == 12:
        return 0
    return hour


def extract_announcement_time(
    text: str,
    published_at_utc: str | None,
    default_author_tz: str = "PT",
) -> dict:
    pub_dt, _ = parse_timestamp(published_at_utc) if published_at_utc else (utc_now(), "UTC")
    if pub_dt is None:
        pub_dt = utc_now()
    default_tz = TZ_MAP.get(default_author_tz.upper(), ZoneInfo("America/Los_Angeles"))
    default_tz_label = TZ_DISPLAY_NAMES.get(default_author_tz.upper(), default_author_tz)

    # 1. Explicit ISO datetime
    m = re.search(
        r"\b(20\d{2}-\d{2}-\d{2})[T\s](\d{1,2}:\d{2}(?::\d{2})?)\s*(Z|UTC|GMT|PST|PDT|PT|EST|EDT|ET|CST|CDT|JST|BJT|[+-]\d{2}:?\d{2})?\b",
        text,
        re.I,
    )
    if m:
        date_part, time_part, tz_tok = m.group(1), m.group(2), (m.group(3) or "UTC").upper()
        parts = [int(x) for x in time_part.split(":")]
        h, mi = parts[0], parts[1]
        se = parts[2] if len(parts) > 2 else 0
        y, mo, da = [int(x) for x in date_part.split("-")]
        if tz_tok in TZ_MAP:
            tz = TZ_MAP[tz_tok]
            tz_label = TZ_DISPLAY_NAMES.get(tz_tok, tz_tok)
        elif re.match(r"^[+-]\d{2}:?\d{2}$", tz_tok):
            tclean = tz_tok.replace(":", "")
            sign = 1 if tclean[0] == "+" else -1
            tz = timezone(timedelta(hours=sign * int(tclean[1:3]), minutes=sign * int(tclean[3:5])))
            tz_label = f"UTC{tclean[:3]}:{tclean[3:]}"
        else:
            tz, tz_label = UTC_TZ, "UTC"
        dt = datetime(y, mo, da, h, mi, se, tzinfo=tz)
        return {
            "time_kind": "absolute", "is_relative": False, "raw_time_phrase": m.group(0),
            "announced_reset_at_utc": iso_utc(dt), "original_timezone": tz_label, "relative_explanation": None,
        }

    # 2. Month Day + time/tz
    m = re.search(
        r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t|tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s*(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?)?(?:\s*(UTC|GMT|PST|PDT|PT|EST|EDT|ET|CST|CDT|JST|BJT))?\b",
        text,
        re.I,
    )
    if m and (m.group(3) or m.group(6)):
        mon = MONTHS[m.group(1).lower()]
        day = int(m.group(2))
        tz_tok = (m.group(6) or default_author_tz).upper()
        tz = TZ_MAP.get(tz_tok, default_tz)
        tz_label = TZ_DISPLAY_NAMES.get(tz_tok, default_tz_label)
        h = _apply_ampm(int(m.group(3)), m.group(5)) if m.group(3) else 9
        mi = int(m.group(4)) if m.group(4) else 0
        year = pub_dt.astimezone(tz).year
        dt = datetime(year, mon, day, h, mi, tzinfo=tz)
        if (dt.astimezone(UTC_TZ) - pub_dt).days < -180:
            dt = dt.replace(year=year + 1)
        return {
            "time_kind": "absolute", "is_relative": False, "raw_time_phrase": m.group(0),
            "announced_reset_at_utc": iso_utc(dt), "original_timezone": tz_label, "relative_explanation": None,
        }

    # 3. Relative day + explicit clock time
    m = re.search(
        r"\b(tomorrow|today|tonight)\s+(?:at\s+|by\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(UTC|GMT|PST|PDT|PT|EST|EDT|ET|CST|CDT|JST|BJT)?\b",
        text,
        re.I,
    )
    if m and (m.group(4) or m.group(5) or m.group(3)):
        rel_word = m.group(1).lower()
        tz_tok = (m.group(5) or default_author_tz).upper()
        tz = TZ_MAP.get(tz_tok, default_tz)
        tz_label = TZ_DISPLAY_NAMES.get(tz_tok, default_tz_label)
        base_local = pub_dt.astimezone(tz)
        if rel_word == "tomorrow":
            base_local = base_local + timedelta(days=1)
        h = _apply_ampm(int(m.group(2)), m.group(4))
        mi = int(m.group(3)) if m.group(3) else 0
        dt = base_local.replace(hour=h, minute=mi, second=0, microsecond=0)
        return {
            "time_kind": "relative", "is_relative": True, "raw_time_phrase": m.group(0),
            "announced_reset_at_utc": iso_utc(dt), "original_timezone": tz_label,
            "relative_explanation": f"相对时间 '{m.group(0)}' 基于原帖发布时间按 {tz_label} 换算",
        }

    # 4. Explicit clock time + timezone
    m = re.search(
        r"\b(?:at\s+|by\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(UTC|GMT|PST|PDT|PT|EST|EDT|ET|CST|CDT|JST|BJT)\b",
        text,
        re.I,
    )
    if m and (m.group(2) or m.group(3)):
        tz_tok = m.group(4).upper()
        tz = TZ_MAP.get(tz_tok, UTC_TZ)
        tz_label = TZ_DISPLAY_NAMES.get(tz_tok, tz_tok)
        base_local = pub_dt.astimezone(tz)
        h = _apply_ampm(int(m.group(1)), m.group(3))
        mi = int(m.group(2)) if m.group(2) else 0
        dt = base_local.replace(hour=h, minute=mi, second=0, microsecond=0)
        if dt.astimezone(UTC_TZ) < pub_dt - timedelta(minutes=15):
            dt = dt + timedelta(days=1)
        return {
            "time_kind": "absolute", "is_relative": False, "raw_time_phrase": m.group(0),
            "announced_reset_at_utc": iso_utc(dt), "original_timezone": tz_label, "relative_explanation": None,
        }

    # 5. Relative duration
    m = re.search(r"\bin\s+(\d{1,3})\s*(hours?|hrs?|days?|minutes?|mins?)\b", text, re.I)
    if m:
        val = int(m.group(1))
        unit = m.group(2).lower()
        dt = pub_dt + (timedelta(days=val) if unit.startswith("d") else (timedelta(hours=val) if unit.startswith("h") else timedelta(minutes=val)))
        return {
            "time_kind": "relative", "is_relative": True, "raw_time_phrase": m.group(0),
            "announced_reset_at_utc": iso_utc(dt), "original_timezone": "UTC (relative to post)",
            "relative_explanation": f"相对时长 '{m.group(0)}' 基于原帖发布时间换算",
        }

    # 6. Pure relative day
    m = re.search(r"\b(tomorrow|tonight|today)\b|(明天|今晚|今天)", text, re.I)
    if m:
        phrase = m.group(0)
        low = phrase.lower()
        base_local = pub_dt.astimezone(default_tz)
        if low in ("tomorrow", "明天"):
            dt = (base_local + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
            note = f"相对时间 '{phrase}' 无具体时刻，按 {default_tz_label} 次日 09:00 估算"
        elif low in ("tonight", "今晚"):
            dt = base_local.replace(hour=21, minute=0, second=0, microsecond=0)
            if dt.astimezone(UTC_TZ) < pub_dt:
                dt = pub_dt + timedelta(hours=4)
            note = f"相对时间 '{phrase}' 无具体时刻，按 {default_tz_label} 当晚 21:00 估算"
        else:
            dt = pub_dt + timedelta(hours=6)
            note = f"相对时间 '{phrase}' 无具体时刻，基于发帖时间向后推算 6 小时"
        return {
            "time_kind": "relative", "is_relative": True, "raw_time_phrase": phrase,
            "announced_reset_at_utc": iso_utc(dt), "original_timezone": default_tz_label,
            "relative_explanation": note,
        }

    # 7. Immediate completion announcements ("just reset", "back to 100%")
    m = re.search(
        r"(?:\b(?:just\s+reset|has\s+been\s+reset|have\s+been\s+reset|resetting\s+now|reset\s+now|live\s+now)\b|\bback\s+to\s+100%)",
        text,
        re.I,
    )
    if m:
        return {
            "time_kind": "immediate", "is_relative": False, "raw_time_phrase": m.group(0),
            "announced_reset_at_utc": iso_utc(pub_dt), "original_timezone": "UTC (post publish time)",
            "relative_explanation": f"即时完成公告 '{m.group(0)}'",
        }

    return {
        "time_kind": "unspecified", "is_relative": False, "raw_time_phrase": None,
        "announced_reset_at_utc": None, "original_timezone": default_tz_label, "relative_explanation": None,
    }


def is_stale_announcement(
    published_at_utc: str | None,
    announced_reset_at_utc: str | None,
    max_post_age_hours: int = 72,
    now: datetime | None = None,
) -> bool:
    ref = now or utc_now()
    pub_dt, _ = parse_timestamp(published_at_utc)
    if pub_dt and (ref - pub_dt) > timedelta(hours=max_post_age_hours):
        return True
    ann_dt, _ = parse_timestamp(announced_reset_at_utc)
    if ann_dt and (ref - ann_dt) > timedelta(hours=24):
        return True
    return False
