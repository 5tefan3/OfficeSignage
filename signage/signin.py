"""Remote sign-in: the admin page shows a live picture of a browser running on
the server and forwards clicks and keys to it. When the person has signed in
(MFA included), the browser's cookies are saved and reused for screenshots."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime

from . import db
from .screenshots import Screenshotter, login_path

log = logging.getLogger("signage.signin")

VIEWPORT = {"width": 1280, "height": 800}
IDLE_TIMEOUT = 15 * 60  # close a forgotten session after 15 minutes


class SignInError(Exception):
    pass


class SignInSession:
    """At most one interactive browser session at a time."""

    def __init__(self, shooter: Screenshotter) -> None:
        self._shooter = shooter
        self._lock = asyncio.Lock()
        self.login_id: int | None = None
        self._context = None
        self._page = None
        self._last_used = 0.0
        self._holding = False
        self._watchdog: asyncio.Task | None = None

    @property
    def active(self) -> bool:
        return self._page is not None

    def info(self) -> dict:
        return {
            "active": self.active,
            "login_id": self.login_id,
            "url": self._page.url if self._page else None,
            "viewport": VIEWPORT,
        }

    # ---- lifecycle -----------------------------------------------------------

    async def start(self, login: dict, url: str | None = None) -> None:
        await self.close()
        async with self._lock:
            self._shooter.holds += 1
            self._holding = True
            self.login_id = login["id"]
            self._shooter.busy_logins.add(login["id"])
            try:
                state = login_path(login["id"])
                self._context = await self._shooter.new_context(
                    VIEWPORT, str(state) if state.exists() else None
                )
                self._context.on("page", self._on_new_page)
                self._page = await self._context.new_page()
                self._touch()
                try:
                    await self._page.goto(url or login["start_url"], wait_until="domcontentloaded", timeout=30000)
                except Exception as exc:
                    log.warning("Sign-in start page did not load: %s", exc)
            except Exception:
                await self._close_locked()
                raise
        if self._watchdog is None or self._watchdog.done():
            self._watchdog = asyncio.create_task(self._close_when_idle())
        log.info("Sign-in session started for '%s'", login["name"])

    async def save(self) -> dict:
        async with self._lock:
            self._require()
            login_id = self.login_id
            target = login_path(login_id)  # type: ignore[arg-type]
            temp = target.with_suffix(".tmp")
            await self._context.storage_state(path=str(temp))
            os.replace(temp, target)
            login = db.update_login(login_id, {"saved_at": datetime.now().isoformat(timespec="seconds")})
            await self._close_locked()
        for item in db.items_using_login(login_id):  # type: ignore[arg-type]
            db.update_item(item["id"], {"shot_error": None})
            self._shooter.forget_state(item["id"])
            self._shooter.capture_now(item["id"])
        log.info("Saved sign-in '%s'", login["name"] if login else login_id)
        return login  # type: ignore[return-value]

    async def close(self) -> None:
        async with self._lock:
            await self._close_locked()

    async def _close_locked(self) -> None:
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
        if self._holding:
            self._shooter.holds = max(0, self._shooter.holds - 1)
            self._holding = False
        if self.login_id is not None:
            self._shooter.busy_logins.discard(self.login_id)
        self._context = None
        self._page = None
        self.login_id = None

    async def _close_when_idle(self) -> None:
        while True:
            await asyncio.sleep(30)
            if self.active and time.monotonic() - self._last_used > IDLE_TIMEOUT:
                log.info("Closing idle sign-in session")
                await self.close()

    def _on_new_page(self, page) -> None:
        # Sign-in flows sometimes open a popup; follow it so the person sees it.
        self._page = page
        page.on("close", lambda _: self._back_to_open_page())

    def _back_to_open_page(self) -> None:
        if self._context is not None:
            pages = [p for p in self._context.pages if not p.is_closed()]
            self._page = pages[-1] if pages else None

    def _touch(self) -> None:
        self._last_used = time.monotonic()

    def _require(self) -> None:
        if not self.active:
            raise SignInError("No sign-in session is open")

    # ---- what the admin page sees and does -------------------------------------

    async def frame(self) -> bytes:
        self._require()
        return await self._page.screenshot(type="jpeg", quality=70)

    async def act(self, action: dict) -> None:
        self._require()
        self._touch()
        page = self._page
        kind = action.get("type")
        if kind == "click":
            x = float(action["x"]) * VIEWPORT["width"]
            y = float(action["y"]) * VIEWPORT["height"]
            await page.mouse.click(x, y)
        elif kind == "type":
            await page.keyboard.type(str(action.get("text", ""))[:1000], delay=20)
        elif kind == "key":
            await page.keyboard.press(str(action["key"])[:40])
        elif kind == "scroll":
            x = float(action.get("x", 0.5)) * VIEWPORT["width"]
            y = float(action.get("y", 0.5)) * VIEWPORT["height"]
            await page.mouse.move(x, y)
            await page.mouse.wheel(0, max(-3000, min(3000, float(action.get("dy", 0)))))
        elif kind == "goto":
            await page.goto(str(action["url"]), wait_until="domcontentloaded", timeout=30000)
        elif kind == "back":
            await page.go_back(wait_until="domcontentloaded", timeout=30000)
        elif kind == "reload":
            await page.reload(wait_until="domcontentloaded", timeout=30000)
        else:
            raise SignInError(f"Unknown action {kind!r}")
