"""Paths and server configuration (data/config.json)."""
from __future__ import annotations

import json
import logging
import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
DATA_DIR = Path(os.environ.get("SIGNAGE_DATA", BASE_DIR / "data")).resolve()
MEDIA_DIR = DATA_DIR / "media"
SHOTS_DIR = DATA_DIR / "shots"
LOGINS_DIR = DATA_DIR / "logins"   # saved browser cookies: as sensitive as passwords
CONFIG_FILE = DATA_DIR / "config.json"

# The installer puts Chromium in <install>\browsers so the service account can
# find it. In a dev checkout Playwright's per-user default location is used.
if (BASE_DIR / "browsers").is_dir():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(BASE_DIR / "browsers"))

DEFAULTS = {
    "host": "0.0.0.0",
    "port": 8080,
    "admin_user": "admin",
    "admin_password": "",
    "max_upload_mb": 2048,
}

log = logging.getLogger("signage")


def load_config() -> dict:
    """Load config.json, creating it (with a random admin password) on first run."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    LOGINS_DIR.mkdir(parents=True, exist_ok=True)

    cfg = dict(DEFAULTS)
    if CONFIG_FILE.exists():
        # utf-8-sig: tolerate a BOM written by Windows PowerShell 5.1
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig")))

    if not cfg["admin_password"]:
        cfg["admin_password"] = secrets.token_urlsafe(12)
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        log.warning("Generated a new admin password in %s", CONFIG_FILE)

    return cfg
