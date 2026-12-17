"""Office Signage web server: admin API, player playlist, media files and live push."""
from __future__ import annotations

import asyncio
import logging
import secrets
import shutil
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db
from .config import MEDIA_DIR, STATIC_DIR, load_config
from .schedule import describe as describe_schedule
from .schedule import has_schedule, is_active
from .screenshots import Screenshotter, login_path, shot_path
from .signin import SignInError, SignInSession
from .slides import SLIDE_EXT, find_soffice, slide_url, slides_dir
from .video import TEST_CLIPS, VideoConverter, test_clip, upload_path

log = logging.getLogger("signage")
cfg = load_config()

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
VIDEO_EXT = {".mp4", ".webm", ".m4v"}
SCHEDULE_CHECK = 20  # seconds between checks for items starting/stopping


def screen_key(name: str | None, ip: str) -> str:
    """Screens are named in their address (?name=Reception); unnamed ones by IP."""
    name = (name or "").strip().replace("/", "-")[:60]
    return name or ip


# ---- live connections to the screens --------------------------------------

def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Hub:
    """Tracks connected players and pushes messages to them."""

    def __init__(self) -> None:
        self.players: dict[WebSocket, dict] = {}

    async def broadcast(self, message: dict) -> None:
        for ws in list(self.players):
            try:
                await ws.send_json(message)
            except Exception:
                self.players.pop(ws, None)

    async def send_to(self, key: str, message: dict) -> int:
        """Sends to the players of one screen; returns how many got it."""
        sent = 0
        for ws, info in list(self.players.items()):
            if info.get("key") != key:
                continue
            try:
                await ws.send_json(message)
                sent += 1
            except Exception:
                self.players.pop(ws, None)
        return sent


hub = Hub()


async def playlist_changed() -> None:
    version = db.bump_version()
    await hub.broadcast({"type": "version", "version": version})


shooter = Screenshotter(on_new_item=playlist_changed)
signer = SignInSession(shooter)
converter = VideoConverter(on_ready=playlist_changed)


# ---- app -------------------------------------------------------------------

async def watch_schedules() -> None:
    """Tells the screens to refresh when a scheduled item starts or stops."""
    last = None
    while True:
        try:
            active = tuple(sorted(i["id"] for i in db.list_items(enabled_only=True)
                                  if has_schedule(i) and is_active(i)))
            if last is not None and active != last:
                log.info("Schedule change: active scheduled items now %s", list(active))
                await playlist_changed()
            last = active
        except Exception:
            log.exception("Schedule check failed")
        await asyncio.sleep(SCHEDULE_CHECK)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.connect()
    shooter.start()
    converter.start()
    watcher = asyncio.create_task(watch_schedules())
    log.info("Office Signage started, media in %s", MEDIA_DIR)
    yield
    watcher.cancel()
    await converter.stop()
    await signer.close()
    await shooter.stop()


app = FastAPI(title="Office Signage", lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/media", StaticFiles(directory=MEDIA_DIR), name="media")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def cache_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/media/"):
        # Media files get unique names, so they never change once uploaded.
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        response.headers["Cache-Control"] = "no-cache"
    return response


security = HTTPBasic(realm="Office Signage")


def require_admin(creds: HTTPBasicCredentials = Depends(security)) -> None:
    user_ok = secrets.compare_digest(creds.username.encode(), str(cfg["admin_user"]).encode())
    pass_ok = secrets.compare_digest(creds.password.encode(), str(cfg["admin_password"]).encode())
    if not (user_ok and pass_ok):
        raise HTTPException(401, "Wrong user name or password", headers={"WWW-Authenticate": "Basic"})


admin = [Depends(require_admin)]


def public(item: dict) -> dict:
    """Item as sent to the browser, with a playable URL."""
    out = dict(item)
    if item["kind"] == "web":
        out["url"] = item["src"]
    elif item["kind"] == "slides":
        out["url"] = slide_url(item["src"], 0) if item["slide_count"] else None
    else:
        out["url"] = f"/media/{item['src']}"
    out["shot_url"] = f"/shots/{item['id']}.jpg" if item["shot_at"] else None
    out["schedule_text"] = describe_schedule(item)
    out["active_now"] = is_active(item)
    return out


def is_screenshot(item: dict) -> bool:
    return item["kind"] == "web" and item["mode"] == "screenshot"


def check_url(url: str) -> str:
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(422, "The address must start with http:// or https://")
    return url


# ---- pages -----------------------------------------------------------------

@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/admin")


@app.get("/player", include_in_schema=False)
def player_page():
    return FileResponse(STATIC_DIR / "player.html")


@app.get("/admin", include_in_schema=False, dependencies=admin)
def admin_page():
    return FileResponse(STATIC_DIR / "admin.html")


# ---- player API (no login: the TV must be able to read it) -----------------

def screen_items(playlist_id: int) -> list[dict]:
    """What a screen on this playlist shows right now (schedule applied)."""
    active = [i for i in db.list_items(enabled_only=True, playlist_id=playlist_id)
              if not i["processing"] and is_active(i)]
    # "Only this while active": while any such item is active, show only those.
    exclusive = [i for i in active if i["exclusive"]]
    entries = []
    for item in exclusive or active:
        base = {k: item[k] for k in ("id", "kind", "title", "duration", "mode")}
        if is_screenshot(item):
            if not item["shot_at"]:
                continue  # nothing to show until the first screenshot exists
            entries.append({**base, "key": str(item["id"]), "url": f"/shots/{item['id']}.jpg"})
        elif item["kind"] == "slides":
            count = item["slide_count"] or 0
            for i in range(count):
                entries.append({**base, "kind": "image", "key": f"{item['id']}:{i}",
                                "title": f"{item['title']} ({i + 1}/{count})",
                                "url": slide_url(item["src"], i)})
        elif item["kind"] == "video":
            # Sound plays unless switched off, or the converter found no sound track.
            sound = item["sound"] and item["has_audio"] is not False
            entries.append({**base, "key": str(item["id"]), "url": public(item)["url"], "sound": sound})
        else:
            entries.append({**base, "key": str(item["id"]), "url": public(item)["url"]})
    return entries


@app.get("/api/playlist")
def playlist(request: Request, screen: str = ""):
    ip = request.client.host if request.client else "?"
    info = db.touch_screen(screen_key(screen, ip), ip, _now())
    playlist_id = info["playlist_id"] or db.MAIN_PLAYLIST
    if not db.get_playlist(playlist_id):
        playlist_id = db.MAIN_PLAYLIST
    return {
        "version": db.get_version(),
        "settings": db.get_settings(),
        "screen": info["key"],
        "present": bool(info.get("present")),
        "playlist_id": playlist_id,
        "items": screen_items(playlist_id),
    }


@app.get("/videotest", include_in_schema=False)
def video_test_page():
    return FileResponse(STATIC_DIR / "videotest.html")


@app.get("/diag/{filename}", include_in_schema=False)
async def diag_clip(filename: str):
    name, _, ext = filename.rpartition(".")
    if name not in TEST_CLIPS or ext != TEST_CLIPS[name].get("ext", "mp4"):
        raise HTTPException(404, "Unknown test clip")
    try:
        return FileResponse(await test_clip(name), media_type=f"video/{ext}")
    except Exception as exc:
        raise HTTPException(503, str(exc)[:200]) from exc


@app.post("/api/diag", include_in_schema=False)
async def diag_report(request: Request):
    """Results from the TV video test page, written to the log."""
    body = (await request.body())[:4000].decode(errors="replace")
    log.warning("Video test from %s: %s", request.client.host if request.client else "?", body)
    return {"ok": True}


@app.get("/shots/{item_id}.jpg", include_in_schema=False)
def screenshot(item_id: int):
    path = shot_path(item_id)
    if not path.exists():
        raise HTTPException(404, "No screenshot yet")
    return FileResponse(path, media_type="image/jpeg")


@app.websocket("/ws")
async def player_socket(ws: WebSocket):
    await ws.accept()
    info = {
        "ip": ws.client.host if ws.client else "?",
        "name": "",
        "connected": _now(),
        "playing": None,
        "since": None,
        "problem": None,
        "key": None,
    }
    hub.players[ws] = info
    try:
        await ws.send_json({"type": "version", "version": db.get_version()})
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            if kind == "hello":
                info["name"] = str(msg.get("name") or "")[:60]
                info["ua"] = str(msg.get("ua") or "")[:300]
                info["key"] = screen_key(info["name"], info["ip"])
                db.touch_screen(info["key"], info["ip"], _now())
            elif kind == "playing":
                info["playing"] = {"id": msg.get("id"), "title": str(msg.get("title") or "")[:200]}
                info["since"] = _now()
            elif kind == "problem":
                info["problem"] = {
                    "title": str(msg.get("title") or "")[:200],
                    "message": str(msg.get("message") or "")[:300],
                    "at": _now(),
                }
                log.warning("Screen %s: %s: %s", info["name"] or info["ip"],
                            info["problem"]["title"], info["problem"]["message"])
    except Exception:
        pass  # disconnects and malformed messages both end the connection
    finally:
        hub.players.pop(ws, None)


# ---- admin API -------------------------------------------------------------

class WebItemIn(BaseModel):
    url: str = Field(max_length=2000)
    title: str = Field("", max_length=200)
    duration: int | None = Field(None, ge=1, le=86400)
    mode: Literal["live", "screenshot"] = "live"
    refresh: int | None = Field(None, ge=30, le=86400)
    wait_ms: int | None = Field(None, ge=0, le=60000)
    playlists: list[int] | None = None


TIME = r"^([01]\d|2[0-3]):[0-5]\d$"
DATE = r"^\d{4}-\d{2}-\d{2}$"


class ItemPatch(BaseModel):
    title: str | None = Field(None, max_length=200)
    url: str | None = Field(None, max_length=2000)
    duration: int | None = Field(None, ge=1, le=86400)  # null = use default
    enabled: bool | None = None
    mode: Literal["live", "screenshot"] | None = None
    refresh: int | None = Field(None, ge=30, le=86400)   # null = default
    wait_ms: int | None = Field(None, ge=0, le=60000)    # null = default
    login_id: int | None = None                          # null = no sign-in
    playlists: list[int] | None = None                   # playlists the item appears on
    # Schedule; null/empty = no restriction
    days: str | None = Field(None, pattern=r"^[1-7]{0,7}$")
    time_from: str | None = Field(None, pattern=TIME)
    time_to: str | None = Field(None, pattern=TIME)
    date_from: str | None = Field(None, pattern=DATE)
    date_to: str | None = Field(None, pattern=DATE)
    exclusive: bool | None = None
    sound: bool | None = None   # videos: play the sound track


class NameIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class ScreenPlaylistIn(BaseModel):
    playlist_id: int


class ScreenIn(BaseModel):
    playlist_id: int | None = None
    present: bool | None = None   # presenter mode: next item on a remote press


class LoginIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    start_url: str = Field(max_length=2000)


class SignInAction(BaseModel):
    type: Literal["click", "type", "key", "scroll", "goto", "back", "reload"]
    x: float | None = Field(None, ge=0, le=1)
    y: float | None = Field(None, ge=0, le=1)
    text: str | None = Field(None, max_length=1000)
    key: str | None = Field(None, max_length=40)
    dy: float | None = None
    url: str | None = Field(None, max_length=2000)


class OrderIn(BaseModel):
    ids: list[int]


class SettingsIn(BaseModel):
    image_seconds: int = Field(ge=1, le=3600)
    web_seconds: int = Field(ge=1, le=86400)
    transition_ms: int = Field(ge=0, le=5000)
    fit: Literal["contain", "cover"]
    reload_hours: int = Field(ge=0, le=168)


@app.get("/api/items", dependencies=admin)
def items():
    return [public(i) for i in db.list_items()]


def valid_playlists(ids: list[int] | None) -> list[int]:
    known = {p["id"] for p in db.list_playlists()}
    chosen = [i for i in (ids or []) if i in known]
    return chosen or [db.MAIN_PLAYLIST]


@app.post("/api/items/upload", dependencies=admin)
async def upload(file: UploadFile = File(...), title: str = Form(""), playlists: str = Form("")):
    original = Path(file.filename or "file")
    ext = original.suffix.lower()
    if ext in IMAGE_EXT:
        kind = "image"
    elif ext in VIDEO_EXT:
        kind = "video"
    elif ext in SLIDE_EXT:
        kind = "slides"
    else:
        raise HTTPException(415, f"{original.name}: unsupported file type. "
                                 f"Use {', '.join(sorted(IMAGE_EXT | VIDEO_EXT | SLIDE_EXT))}.")

    # Videos and presentations are converted in the background; the upload waits in a side file.
    if kind == "slides":
        name = uuid.uuid4().hex  # folder with one image per slide
        dest = MEDIA_DIR / f"{name}.upload{ext}"
    elif kind == "video":
        name = f"{uuid.uuid4().hex}.mp4"
        dest = upload_path({"src": name})
    else:
        name = f"{uuid.uuid4().hex}{ext}"
        dest = MEDIA_DIR / name
    limit = int(cfg["max_upload_mb"]) * 1024 * 1024
    size = 0
    try:
        with dest.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"{original.name} is larger than {cfg['max_upload_mb']} MB")
                out.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise

    extra = {"processing": 1} if kind in ("video", "slides") else {}
    item = db.add_item(kind, title.strip() or original.stem, name, None, size, **extra)
    ids = [int(p) for p in playlists.split(",") if p.strip().isdigit()]
    db.set_item_playlists(item["id"], valid_playlists(ids))
    log.info("Uploaded %s %s (%s bytes) as item %s", kind, original.name, size, item["id"])
    if kind in ("video", "slides"):
        converter.add(item["id"])
    await playlist_changed()
    return public(db.get_item(item["id"]))


@app.post("/api/items/web", dependencies=admin)
async def add_web(body: WebItemIn):
    url = check_url(body.url)
    title = body.title.strip() or urlparse(url).netloc
    item = db.add_item("web", title, url, body.duration, None,
                       mode=body.mode, refresh=body.refresh, wait_ms=body.wait_ms)
    db.set_item_playlists(item["id"], valid_playlists(body.playlists))
    if is_screenshot(item):
        shooter.capture_now(item["id"])
    await playlist_changed()
    return public(db.get_item(item["id"]))


@app.post("/api/items/{item_id}/convert", dependencies=admin)
async def convert_video(item_id: int):
    """Converts a video uploaded before automatic conversion existed."""
    item = db.get_item(item_id)
    if not item or item["kind"] != "video":
        raise HTTPException(404, "Not a video")
    if item["processing"]:
        return {"ok": True}
    current = MEDIA_DIR / item["src"]
    if not current.exists():
        raise HTTPException(409, "The video file is missing; upload it again")
    new_src = f"{uuid.uuid4().hex}.mp4"
    current.replace(upload_path({"src": new_src}))
    db.update_item(item_id, {"src": new_src, "processing": 1, "problem": None})
    converter.add(item_id)
    await playlist_changed()
    return {"ok": True}


@app.post("/api/items/{item_id}/setup", dependencies=admin)
async def setup_page(item_id: int):
    """Opens the remote browser on a screenshot item's page, so cookie banners and
    pop-ups can be clicked away; the result is saved like a sign-in."""
    item = db.get_item(item_id)
    if not item or not is_screenshot(item):
        raise HTTPException(404, "Not a screenshot item")
    login = db.get_login(item["login_id"]) if item["login_id"] else None
    if login is None:
        login = db.add_login(f"Page: {item['title']}"[:100], item["src"])
        db.update_item(item_id, {"login_id": login["id"]})
    try:
        await signer.start(login, url=item["src"])
    except Exception as exc:
        raise HTTPException(503, f"Could not start the browser: {exc}") from exc
    return {"login": login, **signer.info()}


@app.post("/api/items/{item_id}/capture", dependencies=admin)
async def capture(item_id: int):
    item = db.get_item(item_id)
    if not item or not is_screenshot(item):
        raise HTTPException(404, "Not a screenshot item")
    if not item["enabled"]:
        raise HTTPException(409, "Turn on Show first")
    shooter.capture_now(item_id)
    return {"ok": True}


@app.patch("/api/items/{item_id}", dependencies=admin)
async def patch_item(item_id: int, body: ItemPatch):
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "Item not found")
    fields = body.model_dump(exclude_unset=True)
    if item["kind"] != "web" and fields.keys() & {"url", "mode", "refresh", "wait_ms", "login_id"}:
        raise HTTPException(422, "Only websites have an address and screenshot settings")
    if fields.get("login_id") is not None and not db.get_login(fields["login_id"]):
        raise HTTPException(422, "That saved sign-in does not exist")
    if "login_id" in fields:
        fields["shot_error"] = None
    if "url" in fields:
        fields["src"] = check_url(fields.pop("url") or "")
    if "mode" in fields and fields["mode"] is None:
        fields.pop("mode")
    if "title" in fields:
        fields["title"] = (fields["title"] or "").strip()
    if "playlists" in fields:
        db.set_item_playlists(item_id, valid_playlists(fields.pop("playlists")))
    for key in ("days", "time_from", "time_to", "date_from", "date_to"):
        if key in fields and not fields[key]:
            fields[key] = None  # empty = no restriction
    if "exclusive" in fields:
        fields["exclusive"] = 1 if fields["exclusive"] else 0
    if "sound" in fields:
        if fields["sound"] is None:
            fields.pop("sound")
        else:
            fields["sound"] = 1 if fields["sound"] else 0
    if "src" in fields and fields["src"] != item["src"]:
        # The old picture shows a different page; hide the item until a new one exists.
        shooter.forget(item_id)
        fields.update(shot_at=None, shot_error=None)
    updated = db.update_item(item_id, fields)
    if is_screenshot(updated) and fields.keys() & {"src", "mode", "wait_ms", "enabled", "login_id"}:  # type: ignore[arg-type]
        shooter.capture_now(item_id)
    await playlist_changed()
    return public(updated)  # type: ignore[arg-type]


@app.delete("/api/items/{item_id}", dependencies=admin, status_code=204)
async def delete_item(item_id: int):
    item = db.delete_item(item_id)
    if not item:
        raise HTTPException(404, "Item not found")
    if item["kind"] == "slides":
        shutil.rmtree(slides_dir(item["src"]), ignore_errors=True)
        for f in MEDIA_DIR.glob(f"{item['src']}.upload.*"):
            f.unlink(missing_ok=True)
    elif item["kind"] != "web":
        (MEDIA_DIR / item["src"]).unlink(missing_ok=True)
        upload_path(item).unlink(missing_ok=True)
    shooter.forget(item_id)
    log.info("Deleted item %s (%s)", item_id, item["title"])
    await playlist_changed()
    return Response(status_code=204)


@app.put("/api/items/order", dependencies=admin)
async def set_order(body: OrderIn):
    db.reorder(body.ids)
    await playlist_changed()
    return {"ok": True}


@app.post("/api/items/{item_id}/play", dependencies=admin)
async def play_now(item_id: int):
    item = db.get_item(item_id)
    if not item:
        raise HTTPException(404, "Item not found")
    if not item["enabled"]:
        raise HTTPException(409, "Enable the item before playing it")
    await hub.broadcast({"type": "jump", "id": item_id})
    return {"ok": True, "screens": len(hub.players)}


@app.get("/api/settings", dependencies=admin)
def get_settings():
    return db.get_settings()


@app.put("/api/settings", dependencies=admin)
async def put_settings(body: SettingsIn):
    settings = db.save_settings(body.model_dump())
    await playlist_changed()
    return settings


@app.get("/api/status", dependencies=admin)
def status():
    shots = [
        {"id": i["id"], "shot_at": i["shot_at"], "shot_error": i["shot_error"]}
        for i in db.list_items() if is_screenshot(i)
    ]
    states = [
        {"id": i["id"], "processing": i["processing"], "problem": i["problem"]}
        for i in db.list_items() if i["processing"] or i["problem"]
    ]
    return {"version": db.get_version(), "players": list(hub.players.values()), "shots": shots,
            "states": states}


@app.post("/api/players/reload", dependencies=admin)
async def reload_players():
    await hub.broadcast({"type": "reload"})
    return {"ok": True, "screens": len(hub.players)}


@app.get("/api/system", dependencies=admin)
def system_info():
    return {"libreoffice": find_soffice(cfg.get("soffice_path")) is not None}


# ---- playlists and screens ---------------------------------------------------

@app.get("/api/playlists", dependencies=admin)
def playlists():
    return db.list_playlists()


@app.post("/api/playlists", dependencies=admin)
def add_playlist(body: NameIn):
    return db.add_playlist(body.name.strip())


@app.patch("/api/playlists/{playlist_id}", dependencies=admin)
def rename_playlist(playlist_id: int, body: NameIn):
    if not db.get_playlist(playlist_id):
        raise HTTPException(404, "Playlist not found")
    return db.rename_playlist(playlist_id, body.name.strip())


@app.delete("/api/playlists/{playlist_id}", dependencies=admin, status_code=204)
async def delete_playlist(playlist_id: int):
    if playlist_id == db.MAIN_PLAYLIST:
        raise HTTPException(409, "The Main playlist can't be deleted")
    if not db.get_playlist(playlist_id):
        raise HTTPException(404, "Playlist not found")
    db.delete_playlist(playlist_id)
    await playlist_changed()
    return Response(status_code=204)


@app.get("/api/screens", dependencies=admin)
def screens():
    online = {p["key"]: p for p in hub.players.values() if p.get("key")}
    out = []
    for s in db.list_screens():
        live = online.get(s["key"])
        out.append({**s, "playlist_id": s["playlist_id"] or db.MAIN_PLAYLIST, "present": bool(s.get("present")),
                    "online": live is not None,
                    "playing": live and live["playing"], "problem": live and live["problem"],
                    "ua": live and live.get("ua")})
    return out


@app.put("/api/screens/{key}", dependencies=admin)
async def update_screen(key: str, body: ScreenIn):
    if not db.get_screen(key):
        raise HTTPException(404, "Screen not found")
    if body.playlist_id is not None:
        if not db.get_playlist(body.playlist_id):
            raise HTTPException(422, "Playlist not found")
        db.set_screen_playlist(key, body.playlist_id)
        log.info("Screen %s now shows playlist %s", key, body.playlist_id)
    if body.present is not None:
        db.set_screen_present(key, body.present)
        log.info("Screen %s: presenter mode %s", key, "on" if body.present else "off")
    await playlist_changed()
    return {"ok": True}


class StepIn(BaseModel):
    step: Literal[-1, 1]


@app.post("/api/screens/{key}/step", dependencies=admin)
async def step_screen(key: str, body: StepIn):
    """Next/previous item on a screen, like the remote in presenter mode."""
    if await hub.send_to(key, {"type": "step", "step": body.step}) == 0:
        raise HTTPException(409, "That screen is not online")
    return {"ok": True}


@app.post("/api/screens/all", dependencies=admin)
async def set_all_screens(body: ScreenPlaylistIn):
    if not db.get_playlist(body.playlist_id):
        raise HTTPException(422, "Playlist not found")
    db.set_all_screens_playlist(body.playlist_id)
    log.info("All screens now show playlist %s", body.playlist_id)
    await playlist_changed()
    return {"ok": True}


@app.delete("/api/screens/{key}", dependencies=admin, status_code=204)
def delete_screen(key: str):
    """Forgets a screen (it comes back on Main if it connects again)."""
    db.delete_screen(key)
    return Response(status_code=204)


# ---- saved sign-ins ----------------------------------------------------------

@app.get("/api/logins", dependencies=admin)
def logins():
    return db.list_logins()


@app.post("/api/logins", dependencies=admin)
def add_login(body: LoginIn):
    return db.add_login(body.name.strip(), check_url(body.start_url))


@app.delete("/api/logins/{login_id}", dependencies=admin, status_code=204)
async def delete_login(login_id: int):
    if signer.login_id == login_id:
        await signer.close()
    users = db.items_using_login(login_id)
    if not db.delete_login(login_id):
        raise HTTPException(404, "Saved sign-in not found")
    login_path(login_id).unlink(missing_ok=True)
    for item in users:
        shooter.capture_now(item["id"])
    log.info("Deleted saved sign-in %s", login_id)
    return Response(status_code=204)


@app.post("/api/logins/{login_id}/session", dependencies=admin)
async def start_sign_in(login_id: int):
    login = db.get_login(login_id)
    if not login:
        raise HTTPException(404, "Saved sign-in not found")
    try:
        await signer.start(login)
    except Exception as exc:
        raise HTTPException(503, f"Could not start the browser: {exc}") from exc
    return signer.info()


@app.get("/api/signin", dependencies=admin)
def sign_in_info():
    return signer.info()


@app.get("/api/signin/frame.jpg", dependencies=admin, include_in_schema=False)
async def sign_in_frame():
    try:
        data = await signer.frame()
    except SignInError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        # The page may be navigating; the admin page simply asks again.
        raise HTTPException(503, str(exc)[:200]) from exc
    return Response(data, media_type="image/jpeg", headers={"X-Page-Url": signer.info()["url"] or ""})


@app.post("/api/signin/action", dependencies=admin)
async def sign_in_action(body: SignInAction):
    action = body.model_dump(exclude_none=True)
    if body.type == "goto":
        action["url"] = check_url(body.url or "")
    try:
        await signer.act(action)
    except SignInError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, str(exc).splitlines()[0][:200] if str(exc) else "Action failed") from exc
    return {"ok": True}


@app.post("/api/signin/save", dependencies=admin)
async def sign_in_save():
    try:
        return await signer.save()
    except SignInError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/signin/cancel", dependencies=admin)
async def sign_in_cancel():
    await signer.close()
    return {"ok": True}
