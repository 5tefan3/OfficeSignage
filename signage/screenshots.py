"""Screenshot mode: a headless Chromium on the server photographs web items
that refuse to be shown in a frame, and the TV shows the latest picture."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime
from typing import Awaitable, Callable

from urllib.parse import urlparse

from . import db
from .config import LOGINS_DIR, SHOTS_DIR

log = logging.getLogger("signage.screenshots")

VIEWPORT = {"width": 1920, "height": 1080}
DEFAULT_REFRESH = 300      # seconds between screenshots of one item
DEFAULT_WAIT_MS = 2000     # extra time after loading finished, for chart animations
LOAD_TIMEOUT_MS = 30000
NETWORK_IDLE_MS = 15000    # max wait for the page's data requests to settle
LOADING_GONE_MS = 45000    # max wait for loading placeholders to disappear

# Visible elements that mean "data still loading": Fluent UI shimmers (Microsoft
# portals), generic skeletons, spinners and busy regions.
LOADING_CHECK_JS = """() => {
    const sel = '[class*="shimmer" i], [class*="skeleton" i], [class*="spinner" i], '
              + '[role="progressbar"], [aria-busy="true"]';
    const visible = (el) => {
        const r = el.getBoundingClientRect();
        if (r.width < 4 || r.height < 4 || r.bottom < 0 || r.top > innerHeight) return false;
        const s = getComputedStyle(el);
        return s.visibility !== 'hidden' && s.display !== 'none' && Number(s.opacity) > 0.05;
    };
    const roots = [document];
    for (const f of document.querySelectorAll('iframe')) {
        try { if (f.contentDocument) roots.push(f.contentDocument); } catch (e) {}
    }
    return roots.reduce((n, d) => n + [...d.querySelectorAll(sel)].filter(visible).length, 0);
}"""


class StillLoading(Exception):
    pass


async def wait_until_loaded(page) -> int:
    """Wait for data requests to settle and loading placeholders to vanish.

    Returns how many placeholders are still visible (0 = fully loaded)."""
    try:
        await page.wait_for_load_state("networkidle", timeout=NETWORK_IDLE_MS)
    except Exception:
        pass  # portals that poll forever never go idle; the placeholder check decides
    deadline = time.monotonic() + LOADING_GONE_MS / 1000
    remaining = 0
    calm = 0
    while time.monotonic() < deadline:
        try:
            remaining = await page.evaluate(LOADING_CHECK_JS)
        except Exception:
            remaining = 0  # page navigated mid-check; look again
            calm = 0
        if remaining == 0:
            calm += 1
            if calm >= 2:  # no placeholders twice in a row, a second apart
                return 0
        else:
            calm = 0
        await page.wait_for_timeout(1000)
    return remaining
RETRY_AFTER_ERROR = 60     # seconds
CHECK_EVERY = 5            # seconds between checks for due items


def shot_path(item_id: int):
    return SHOTS_DIR / f"{item_id}.jpg"


def login_path(login_id: int):
    return LOGINS_DIR / f"{login_id}.json"


# Hosts and paths that mean "you are being asked to sign in".
SIGN_IN_HOSTS = ("login.microsoftonline.com", "login.live.com", "accounts.google.com", "login.windows.net")
SIGN_IN_WORDS = ("/login", "/signin", "/sign-in", "/oauth2/", "/saml", "/sso")


def looks_like_sign_in(requested: str, final: str) -> bool:
    req, fin = urlparse(requested), urlparse(final)
    if fin.hostname in SIGN_IN_HOSTS and req.hostname != fin.hostname:
        return True
    path = fin.path.lower()
    return any(word in path for word in SIGN_IN_WORDS) and not any(w in req.path.lower() for w in SIGN_IN_WORDS)


def _short_error(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return text[:300]


class Screenshotter:
    """Background task that keeps screenshots of 'screenshot' web items fresh."""

    def __init__(self, on_new_item: Callable[[], Awaitable[None]]) -> None:
        # Called when an item gets its first good screenshot, so the
        # playlist (which hides items without one) is pushed to the screens.
        self._on_new_item = on_new_item
        self._wake = asyncio.Event()
        self._last: dict[int, float] = {}
        self._task: asyncio.Task | None = None
        self._playwright = None
        self._browser = None
        self._user_agent: str | None = None
        self.holds = 0  # >0 while a sign-in session uses the browser
        self.busy_logins: set[int] = set()  # sign-ins being edited right now
        self._still_loading: dict[int, int] = {}  # item id -> captures in a row skipped

    # ---- control -------------------------------------------------------------

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="screenshots")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self._close_browser()
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None

    def capture_now(self, item_id: int) -> None:
        self._last.pop(item_id, None)
        self._wake.set()

    def forget_state(self, item_id: int) -> None:
        """Start over after a new sign-in: retry soon and allow a fresh picture."""
        self._last.pop(item_id, None)
        self._still_loading.pop(item_id, None)

    def forget(self, item_id: int) -> None:
        self._last.pop(item_id, None)
        shot_path(item_id).unlink(missing_ok=True)

    # ---- loop ----------------------------------------------------------------

    async def _run(self) -> None:
        while True:
            try:
                await self._capture_due()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Screenshot loop failed")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=CHECK_EVERY)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def _capture_due(self) -> None:
        items = [i for i in db.list_items(enabled_only=True)
                 if i["kind"] == "web" and i["mode"] == "screenshot"]
        if not items:
            if self.holds == 0:
                await self._close_browser()  # don't keep Chromium in memory for nothing
            return

        for item in items:
            refresh = item["refresh"] or DEFAULT_REFRESH
            last = self._last.get(item["id"])
            if last is not None and time.monotonic() - last < refresh:
                continue
            self._last[item["id"]] = time.monotonic()
            ok = await self._capture(item)
            if not ok and refresh > RETRY_AFTER_ERROR:
                self._last[item["id"]] = time.monotonic() - refresh + RETRY_AFTER_ERROR

    # ---- capturing -----------------------------------------------------------

    async def new_context(self, viewport: dict, storage_state: str | None = None):
        """A fresh browser context that looks like a normal desktop Chrome.

        Some sign-in pages refuse the default "HeadlessChrome" user agent."""
        browser = await self._get_browser()
        if self._user_agent is None:
            self._user_agent = (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                f"(KHTML, like Gecko) Chrome/{browser.version} Safari/537.36"
            )
        return await browser.new_context(
            viewport=viewport,
            ignore_https_errors=True,
            user_agent=self._user_agent,
            locale="en-US",
            storage_state=storage_state,
        )

    async def _get_browser(self):
        if self._browser is not None and self._browser.is_connected():
            return self._browser
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError("Screenshot engine missing: run pip install playwright") from exc

        if self._playwright is None:
            self._playwright = await async_playwright().start()
        try:
            self._browser = await self._playwright.chromium.launch()
        except Exception as exc:
            if "Executable doesn't exist" in str(exc):
                raise RuntimeError(
                    "Chromium for screenshots is not installed: run python -m playwright install chromium"
                ) from exc
            raise
        log.info("Started headless Chromium for screenshots")
        return self._browser

    async def _close_browser(self) -> None:
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None
            log.info("Closed headless Chromium (no screenshot items)")

    async def _capture(self, item: dict) -> bool:
        from_scratch = item["shot_at"] is None
        target = shot_path(item["id"])
        temp = target.with_suffix(".tmp.jpg")
        wait_ms = item["wait_ms"] if item["wait_ms"] is not None else DEFAULT_WAIT_MS
        started = time.monotonic()
        login_id = item["login_id"]
        state_file = login_path(login_id) if login_id else None
        try:
            if state_file is not None and not state_file.exists():
                raise RuntimeError("Not signed in yet: use Sign in under Saved sign-ins")
            context = await self.new_context(VIEWPORT, str(state_file) if state_file else None)
            try:
                page = await context.new_page()
                try:
                    await page.goto(item["src"], wait_until="load", timeout=LOAD_TIMEOUT_MS)
                except Exception as exc:
                    # Pages that keep loading forever still have something to show.
                    if "Timeout" not in type(exc).__name__:
                        raise
                    log.warning("Item %s: page load timed out, capturing anyway", item["id"])
                still_loading = await wait_until_loaded(page)
                await page.wait_for_timeout(wait_ms)  # extra time for charts to animate in
                # Single-page apps often redirect to sign-in only after their scripts run.
                if looks_like_sign_in(item["src"], page.url):
                    raise RuntimeError(
                        f"Signed out: the page went to a sign-in page ({urlparse(page.url).hostname}). "
                        "Sign in again under Saved sign-ins." if login_id else
                        f"The page asks for a sign-in ({urlparse(page.url).hostname}). "
                        "Add a saved sign-in and choose it for this item."
                    )
                skipped = self._still_loading.get(item["id"], 0)
                if still_loading and not from_scratch and skipped < 2:
                    # Better to keep showing the last complete picture than a half-loaded page,
                    # but give up after 3 tries in case the "placeholder" never goes away.
                    self._still_loading[item["id"]] = skipped + 1
                    raise StillLoading(
                        f"Page still loading after {LOADING_GONE_MS // 1000} s "
                        f"({still_loading} placeholders visible); kept the previous screenshot"
                    )
                self._still_loading.pop(item["id"], None)
                if still_loading:
                    log.warning("Item %s: %s placeholders still visible, capturing anyway",
                                item["id"], still_loading)
                await page.screenshot(path=str(temp), type="jpeg", quality=85)
                if state_file is not None and login_id not in self.busy_logins:
                    # Keep the cookies the site refreshed, so the sign-in lasts.
                    state_temp = state_file.with_suffix(".tmp")
                    await context.storage_state(path=str(state_temp))
                    os.replace(state_temp, state_file)
            finally:
                await context.close()
            os.replace(temp, target)
        except Exception as exc:
            temp.unlink(missing_ok=True)
            message = _short_error(exc)
            log.warning("Screenshot of item %s (%s) failed: %s", item["id"], item["src"], message)
            db.update_item(item["id"], {"shot_error": message})
            return False

        if db.get_item(item["id"]) is None:  # deleted while we were capturing
            target.unlink(missing_ok=True)
            return True

        db.update_item(item["id"], {
            "shot_at": datetime.now().isoformat(timespec="seconds"),
            "shot_error": None,
        })
        log.info("Screenshot of item %s took %.1f s", item["id"], time.monotonic() - started)
        if from_scratch:
            await self._on_new_item()
        return True
