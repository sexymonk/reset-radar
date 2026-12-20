"""Privacy masking, secret scrubbing, and configurable keyword exclusion.

Security guarantees:
- Never reads or logs passwords, cookies, tokens, API keys, or raw session files.
- Redacts home directory paths and raw emails before writing to SQLite or JSONL logs.
- Supports optional user-configured `excluded_keywords` and `account_aliases` in config.json.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

SECRET_KEY_RE = re.compile(
    r"(?:password|passwd|secret|cookie|api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"id[_-]?token|session[_-]?token|bearer|authorization|credential|private[_-]?key|"
    r"control\.token|auth[_-]?header|oauth)",
    re.I,
)
SECRET_VAL_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|"
    r"eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}|"
    r"Bearer\s+[A-Za-z0-9._-]{16,}|AIza[0-9A-Za-z_-]{25,})",
    re.I,
)
HOME_PATH_RE = re.compile(r"(?:/Users/[^/\s\"']+|/home/[^/\s\"']+)")
RAW_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")

_EXCLUDED_RE: re.Pattern[str] | None = None
_ACCOUNT_ALIASES: dict[str, str] = {}


def configure_security(
    excluded_keywords: list[str] | None = None,
    account_aliases: dict[str, str] | None = None,
) -> None:
    """Apply runtime exclusion keywords and optional friendly aliases from config.json."""
    global _EXCLUDED_RE, _ACCOUNT_ALIASES
    terms = [re.escape(str(t).strip()) for t in (excluded_keywords or []) if str(t).strip()]
    _EXCLUDED_RE = re.compile("|".join(terms), re.I) if terms else None
    _ACCOUNT_ALIASES = {str(k).strip().lower(): str(v).strip() for k, v in (account_aliases or {}).items() if str(k).strip()}


def is_excluded_text(value: Any) -> bool:
    if value is None or _EXCLUDED_RE is None:
        return False
    return bool(_EXCLUDED_RE.search(str(value)))


def is_excluded_obj(obj: Any) -> bool:
    if obj is None or _EXCLUDED_RE is None:
        return False
    if isinstance(obj, str):
        return is_excluded_text(obj)
    if isinstance(obj, dict):
        return any(is_excluded_text(k) or is_excluded_obj(v) for k, v in obj.items())
    if isinstance(obj, (list, tuple, set)):
        return any(is_excluded_obj(x) for x in obj)
    return False


def account_stable_id(agent: str, raw_account: str) -> str:
    norm = (raw_account or "default").strip().lower()
    digest = hashlib.sha256(f"{agent.lower()}:{norm}".encode("utf-8")).hexdigest()[:10]
    alias = _ACCOUNT_ALIASES.get(norm)
    if alias:
        slug = re.sub(r"[^a-z0-9_-]+", "-", alias.lower()).strip("-")
        if slug:
            return f"{agent.lower()}-{slug}-{digest[:6]}"
    return f"{agent.lower()}-{digest}"


def mask_email(email: str) -> str:
    s = (email or "").strip()
    if "@" not in s:
        if len(s) <= 4:
            return s or "default"
        return f"{s[:2]}***{s[-2:]}"
    local, domain = s.split("@", 1)
    if len(local) <= 2:
        mlocal = local[:1] + "***"
    elif len(local) <= 5:
        mlocal = f"{local[:2]}***{local[-1:]}"
    else:
        mlocal = f"{local[:2]}***{local[-2:]}"
    return f"{mlocal}@{domain}"


def mask_account(raw_account: str, alias: str | None = None) -> str:
    s = (raw_account or "").strip()
    if not s or s.lower() in ("unknown", "signed in", "default"):
        return alias or (s if s else "default")
    norm = s.lower()
    resolved_alias = alias or _ACCOUNT_ALIASES.get(norm)
    masked = mask_email(s)
    if resolved_alias and f"({resolved_alias.lower()})" not in masked.lower():
        return f"{masked} ({resolved_alias})"
    return masked


def scrub_string(text: str, mask_emails: bool = True) -> str:
    if not text:
        return text
    out = HOME_PATH_RE.sub("~", text)
    out = SECRET_VAL_RE.sub("<REDACTED_SECRET>", out)
    if mask_emails:
        out = RAW_EMAIL_RE.sub(lambda m: mask_email(m.group(0)), out)
    return out


def scrub_obj(obj: Any, mask_emails: bool = True) -> Any:
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return scrub_string(obj, mask_emails=mask_emails)
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if is_excluded_text(ks):
                continue
            if SECRET_KEY_RE.search(ks):
                cleaned[ks] = "<REDACTED>"
                continue
            if isinstance(v, str) and is_excluded_text(v):
                continue
            cleaned[ks] = scrub_obj(v, mask_emails=mask_emails)
        return cleaned
    if isinstance(obj, list):
        return [scrub_obj(item, mask_emails=mask_emails) for item in obj if not is_excluded_obj(item)]
    return scrub_string(str(obj), mask_emails=mask_emails)
