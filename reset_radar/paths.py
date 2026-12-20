"""Portable path resolution with zero hardcoded usernames or machine paths."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent


def resolve_home_dir() -> Path:
    env = os.environ.get("RESET_RADAR_HOME")
    if env:
        return Path(env).expanduser().resolve()
    if (REPO_ROOT / "config.example.json").exists():
        return REPO_ROOT
    return Path.home() / ".config" / "reset-radar"


def resolve_config_path(explicit: Path | str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("RESET_RADAR_CONFIG")
    if env:
        return Path(env).expanduser().resolve()
    base = resolve_home_dir()
    cfg = base / "config.json"
    if cfg.exists():
        return cfg
    example = base / "config.example.json"
    if example.exists():
        return example
    return REPO_ROOT / "config.example.json"


def resolve_state_dir(explicit: Path | str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("RESET_RADAR_STATE")
    if env:
        return Path(env).expanduser().resolve()
    return resolve_home_dir() / "state"


def resolve_db_path(explicit: Path | str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    return resolve_state_dir() / "reset_radar.sqlite3"


def resolve_events_path(explicit: Path | str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    return resolve_state_dir() / "events.jsonl"


def resolve_binary(configured: str | None, name: str) -> str | None:
    """Resolve an optional local CLI binary safely without assuming any username."""
    if configured and configured.strip().lower() not in ("auto", ""):
        p = Path(configured).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
        found = shutil.which(configured)
        return found
    extra_dirs = [
        str(Path.home() / ".local" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        os.environ.get("PATH", ""),
    ]
    return shutil.which(name, path=os.pathsep.join(extra_dirs))
