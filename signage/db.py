"""SQLite storage for playlist items, settings and the playlist version counter."""
from __future__ import annotations

import json
import sqlite3
import threading

from .config import DATA_DIR

DB_FILE = DATA_DIR / "signage.db"

SETTING_DEFAULTS = {
    "image_seconds": 10,
    "web_seconds": 30,
    "transition_ms": 800,
    "fit": "contain",
    "reload_hours": 6,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    kind      TEXT    NOT NULL CHECK (kind IN ('image', 'video', 'web', 'slides')),
    title     TEXT    NOT NULL DEFAULT '',
    src       TEXT    NOT NULL,            -- media file name, or URL for web items
    duration  INTEGER,                     -- seconds; NULL = default (video: full length)
    position  INTEGER NOT NULL DEFAULT 0,
    enabled   INTEGER NOT NULL DEFAULT 1,
    size      INTEGER,
    created   TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS logins (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL,
    start_url TEXT NOT NULL,
    saved_at  TEXT,                        -- when the sign-in was last saved
    created   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS playlists (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT (datetime('now'))
);
-- Which playlists an item appears on (an item can be on several).
CREATE TABLE IF NOT EXISTS item_playlists (
    item_id     INTEGER NOT NULL,
    playlist_id INTEGER NOT NULL,
    PRIMARY KEY (item_id, playlist_id)
);
-- Screens are known by the name in their player address (?name=...) or their IP.
CREATE TABLE IF NOT EXISTS screens (
    key         TEXT PRIMARY KEY,
    playlist_id INTEGER,
    last_seen   TEXT,
    ip          TEXT
);
"""

MAIN_PLAYLIST = 1

# Columns added after the first release; added to existing databases on start.
ADDED_COLUMNS = {
    "mode": "TEXT NOT NULL DEFAULT 'live'",  # web items: 'live' (iframe) or 'screenshot'
    "refresh": "INTEGER",                    # screenshot interval, seconds; NULL = default
    "wait_ms": "INTEGER",                    # wait after page load before capturing
    "shot_at": "TEXT",                       # time of the last good screenshot
    "shot_error": "TEXT",                    # last capture error, NULL when OK
    "login_id": "INTEGER",                   # saved sign-in used for screenshots
    "processing": "INTEGER NOT NULL DEFAULT 0",  # 1 while an uploaded video is converted
    "problem": "TEXT",                       # conversion note/error shown in the admin page
    "slide_count": "INTEGER",                # slides: number of slide images
    # Schedule (all optional): weekdays as ISO digits "12345" = Mon-Fri,
    # daily time window "HH:MM" (may cross midnight), date range "YYYY-MM-DD".
    "days": "TEXT",
    "time_from": "TEXT",
    "time_to": "TEXT",
    "date_from": "TEXT",
    "date_to": "TEXT",
    "exclusive": "INTEGER NOT NULL DEFAULT 0",  # while active, the only thing shown
    "sound": "INTEGER NOT NULL DEFAULT 1",      # videos: play the sound track
    "has_audio": "INTEGER",                     # videos: 1/0 once converted, NULL = unknown
}

ITEM_FIELDS = {"title", "src", "duration", "enabled", "mode", "refresh", "wait_ms", "shot_at", "shot_error",
               "login_id", "processing", "problem", "size", "slide_count",
               "days", "time_from", "time_to", "date_from", "date_to", "exclusive",
               "sound", "has_audio"}


def _allow_slides_kind(conn: sqlite3.Connection) -> None:
    """Databases from before PowerPoint support only allow image/video/web."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='items'").fetchone()
    old_check = "CHECK (kind IN ('image', 'video', 'web'))"
    if not row or old_check not in row["sql"]:
        return
    new_sql = row["sql"].replace(old_check, "CHECK (kind IN ('image', 'video', 'web', 'slides'))")
    new_sql = new_sql.replace("CREATE TABLE items", "CREATE TABLE items_new", 1)
    conn.execute(new_sql)
    conn.execute("INSERT INTO items_new SELECT * FROM items")
    conn.execute("DROP TABLE items")
    conn.execute("ALTER TABLE items_new RENAME TO items")

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None


def connect() -> None:
    global _conn
    _conn = sqlite3.connect(DB_FILE, check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.executescript(SCHEMA)
    existing = {row["name"] for row in _conn.execute("PRAGMA table_info(items)")}
    for name, ddl in ADDED_COLUMNS.items():
        if name not in existing:
            _conn.execute(f"ALTER TABLE items ADD COLUMN {name} {ddl}")
    screen_columns = {row["name"] for row in _conn.execute("PRAGMA table_info(screens)")}
    if "present" not in screen_columns:
        # Presenter mode: the remote moves to the next item instead of a timer.
        _conn.execute("ALTER TABLE screens ADD COLUMN present INTEGER NOT NULL DEFAULT 0")
    _allow_slides_kind(_conn)
    # A "Main" playlist always exists; items from before playlists existed go on it.
    if not _conn.execute("SELECT 1 FROM playlists WHERE id = ?", (MAIN_PLAYLIST,)).fetchone():
        _conn.execute("INSERT INTO playlists (id, name) VALUES (?, 'Main')", (MAIN_PLAYLIST,))
        _conn.execute("INSERT OR IGNORE INTO item_playlists (item_id, playlist_id) "
                      "SELECT id, ? FROM items", (MAIN_PLAYLIST,))
    _conn.commit()


def _run(sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    assert _conn is not None, "db.connect() not called"
    with _lock:
        cur = _conn.execute(sql, args)
        rows = cur.fetchall()
        _conn.commit()
        return rows


def _row(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["enabled"] = bool(d["enabled"])
    d["processing"] = bool(d.get("processing"))
    d["exclusive"] = bool(d.get("exclusive"))
    d["sound"] = bool(d.get("sound", 1))
    d["has_audio"] = None if d.get("has_audio") is None else bool(d["has_audio"])
    return d


def _with_playlists(items: list[dict]) -> list[dict]:
    links: dict[int, list[int]] = {}
    for r in _run("SELECT item_id, playlist_id FROM item_playlists ORDER BY playlist_id"):
        links.setdefault(r["item_id"], []).append(r["playlist_id"])
    for item in items:
        item["playlists"] = links.get(item["id"], [])
    return items


# ---- items -----------------------------------------------------------------

def list_items(enabled_only: bool = False, playlist_id: int | None = None) -> list[dict]:
    where, args = [], []
    if enabled_only:
        where.append("enabled = 1")
    if playlist_id is not None:
        where.append("id IN (SELECT item_id FROM item_playlists WHERE playlist_id = ?)")
        args.append(playlist_id)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    rows = _run(f"SELECT * FROM items {clause} ORDER BY position, id", tuple(args))
    return _with_playlists([_row(r) for r in rows])


def get_item(item_id: int) -> dict | None:
    rows = _run("SELECT * FROM items WHERE id = ?", (item_id,))
    return _with_playlists([_row(rows[0])])[0] if rows else None


def set_item_playlists(item_id: int, playlist_ids: list[int]) -> None:
    assert _conn is not None
    with _lock:
        _conn.execute("DELETE FROM item_playlists WHERE item_id = ?", (item_id,))
        _conn.executemany("INSERT OR IGNORE INTO item_playlists (item_id, playlist_id) VALUES (?, ?)",
                          [(item_id, p) for p in playlist_ids])
        _conn.commit()


def add_item(kind: str, title: str, src: str, duration: int | None, size: int | None, **extra) -> dict:
    rows = _run(
        """INSERT INTO items (kind, title, src, duration, size, position)
           VALUES (?, ?, ?, ?, ?, (SELECT COALESCE(MAX(position), 0) + 1 FROM items))
           RETURNING id""",
        (kind, title, src, duration, size),
    )
    item_id = rows[0]["id"]
    if extra:
        update_item(item_id, extra)
    return get_item(item_id)  # type: ignore[return-value]


def update_item(item_id: int, fields: dict) -> dict | None:
    fields = {k: v for k, v in fields.items() if k in ITEM_FIELDS}
    if fields:
        cols = ", ".join(f"{k} = ?" for k in fields)
        _run(f"UPDATE items SET {cols} WHERE id = ?", (*fields.values(), item_id))
    return get_item(item_id)


def delete_item(item_id: int) -> dict | None:
    item = get_item(item_id)
    if item:
        _run("DELETE FROM item_playlists WHERE item_id = ?", (item_id,))
        _run("DELETE FROM items WHERE id = ?", (item_id,))
    return item


def reorder(ids: list[int]) -> None:
    assert _conn is not None
    with _lock:
        for pos, item_id in enumerate(ids, start=1):
            _conn.execute("UPDATE items SET position = ? WHERE id = ?", (pos, item_id))
        _conn.commit()


# ---- playlists and screens -----------------------------------------------------

def list_playlists() -> list[dict]:
    return [dict(r) for r in _run(
        "SELECT p.*, "
        "(SELECT COUNT(*) FROM item_playlists ip WHERE ip.playlist_id = p.id) AS item_count, "
        "(SELECT COUNT(*) FROM screens s WHERE COALESCE(s.playlist_id, ?) = p.id) AS screen_count "
        "FROM playlists p ORDER BY p.id", (MAIN_PLAYLIST,)
    )]


def get_playlist(playlist_id: int) -> dict | None:
    rows = _run("SELECT * FROM playlists WHERE id = ?", (playlist_id,))
    return dict(rows[0]) if rows else None


def add_playlist(name: str) -> dict:
    rows = _run("INSERT INTO playlists (name) VALUES (?) RETURNING id", (name,))
    return get_playlist(rows[0]["id"])  # type: ignore[return-value]


def rename_playlist(playlist_id: int, name: str) -> dict | None:
    _run("UPDATE playlists SET name = ? WHERE id = ?", (name, playlist_id))
    return get_playlist(playlist_id)


def delete_playlist(playlist_id: int) -> None:
    """Screens on the deleted playlist go back to Main; items stay on their other playlists."""
    _run("UPDATE screens SET playlist_id = ? WHERE playlist_id = ?", (MAIN_PLAYLIST, playlist_id))
    _run("DELETE FROM item_playlists WHERE playlist_id = ?", (playlist_id,))
    _run("DELETE FROM playlists WHERE id = ?", (playlist_id,))


def list_screens() -> list[dict]:
    return [dict(r) for r in _run("SELECT * FROM screens ORDER BY key")]


def get_screen(key: str) -> dict | None:
    rows = _run("SELECT * FROM screens WHERE key = ?", (key,))
    return dict(rows[0]) if rows else None


def touch_screen(key: str, ip: str, seen: str) -> dict:
    """Registers a screen the first time it connects (on the Main playlist)."""
    _run("INSERT INTO screens (key, playlist_id, last_seen, ip) VALUES (?, ?, ?, ?) "
         "ON CONFLICT(key) DO UPDATE SET last_seen = excluded.last_seen, ip = excluded.ip",
         (key, MAIN_PLAYLIST, seen, ip))
    return get_screen(key)  # type: ignore[return-value]


def set_screen_playlist(key: str, playlist_id: int) -> None:
    _run("UPDATE screens SET playlist_id = ? WHERE key = ?", (playlist_id, key))


def set_screen_present(key: str, present: bool) -> None:
    _run("UPDATE screens SET present = ? WHERE key = ?", (1 if present else 0, key))


def set_all_screens_playlist(playlist_id: int) -> None:
    _run("UPDATE screens SET playlist_id = ?", (playlist_id,))


def delete_screen(key: str) -> None:
    _run("DELETE FROM screens WHERE key = ?", (key,))


# ---- saved sign-ins ----------------------------------------------------------

def list_logins() -> list[dict]:
    return [dict(r) for r in _run(
        "SELECT l.*, (SELECT COUNT(*) FROM items i WHERE i.login_id = l.id) AS used_by "
        "FROM logins l ORDER BY l.name"
    )]


def get_login(login_id: int) -> dict | None:
    rows = _run("SELECT * FROM logins WHERE id = ?", (login_id,))
    return dict(rows[0]) if rows else None


def add_login(name: str, start_url: str) -> dict:
    rows = _run("INSERT INTO logins (name, start_url) VALUES (?, ?) RETURNING id", (name, start_url))
    return get_login(rows[0]["id"])  # type: ignore[return-value]


def update_login(login_id: int, fields: dict) -> dict | None:
    fields = {k: v for k, v in fields.items() if k in {"name", "start_url", "saved_at"}}
    if fields:
        cols = ", ".join(f"{k} = ?" for k in fields)
        _run(f"UPDATE logins SET {cols} WHERE id = ?", (*fields.values(), login_id))
    return get_login(login_id)


def delete_login(login_id: int) -> dict | None:
    login = get_login(login_id)
    if login:
        _run("UPDATE items SET login_id = NULL WHERE login_id = ?", (login_id,))
        _run("DELETE FROM logins WHERE id = ?", (login_id,))
    return login


def items_using_login(login_id: int) -> list[dict]:
    return [_row(r) for r in _run("SELECT * FROM items WHERE login_id = ?", (login_id,))]


# ---- settings / version ----------------------------------------------------

def _get_meta(key: str) -> str | None:
    rows = _run("SELECT value FROM meta WHERE key = ?", (key,))
    return rows[0]["value"] if rows else None


def _set_meta(key: str, value: str) -> None:
    _run(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_settings() -> dict:
    stored = _get_meta("settings")
    settings = dict(SETTING_DEFAULTS)
    if stored:
        settings.update(json.loads(stored))
    return settings


def save_settings(settings: dict) -> dict:
    merged = {**get_settings(), **settings}
    _set_meta("settings", json.dumps(merged))
    return merged


def get_version() -> int:
    return int(_get_meta("version") or 0)


def bump_version() -> int:
    assert _conn is not None
    with _lock:
        _conn.execute(
            "INSERT INTO meta (key, value) VALUES ('version', '1') "
            "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"
        )
        _conn.commit()
    return get_version()
