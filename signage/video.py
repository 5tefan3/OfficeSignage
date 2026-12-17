"""Converts uploaded videos to fragmented H.264 MP4 with AAC sound (max 1920 px wide).

H.264 is the one codec every browser and TV decodes; phone and camera videos are
often HEVC/H.265 or 10-bit, which browsers show as a still frame. Fragmented MP4
plays normally everywhere and can also be fed through Media Source Extensions,
which Samsung TV browsers need (they show no frames for plain <video src>)."""
from __future__ import annotations

import asyncio
import logging
import os
import re
from pathlib import Path
from typing import Awaitable, Callable

from . import db
from .config import MEDIA_DIR

log = logging.getLogger("signage.video")

MAX_WIDTH = 1920
FRAGMENTED = ["-movflags", "+frag_keyframe+empty_moov+default_base_moof"]


def ffmpeg_path() -> str | None:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def upload_path(item: dict) -> Path:
    """Where the original upload waits while it is converted."""
    return MEDIA_DIR / f"{Path(item['src']).stem}.upload"


async def _run(*args: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
    )
    _, err = await proc.communicate()
    return proc.returncode or 0, err.decode(errors="replace")


async def probe(ffmpeg: str, path: Path) -> dict:
    """Video codec, pixel format and size, read from ffmpeg's description of the file."""
    _, info = await _run(ffmpeg, "-hide_banner", "-i", str(path))
    match = re.search(r"Stream #\S+.*?: Video: (\w+)[^,]*, (\w+)", info)
    size = re.search(r"Video: .*?, (\d{2,5})x(\d{2,5})", info)
    audio = re.search(r"Stream #\S+.*?: Audio: (\w+)", info)
    if not match:
        raise RuntimeError("No video found in the file")
    return {
        "codec": match.group(1),
        "pix_fmt": match.group(2),
        "width": int(size.group(1)) if size else 0,
        "audio": audio.group(1) if audio else None,
    }


# Short clips for the TV video test page (/videotest), made on first request.
_SRC = ["-f", "lavfi", "-i", "testsrc2=duration=8:size={size}:rate=30"]
_SILENCE = ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-shortest", "-c:a", "aac", "-b:a", "64k"]
TEST_CLIPS = {
    "h264-noaudio": {"size": "1920x1080", "audio": False, "extra": []},
    "h264-audio": {"size": "1920x1080", "audio": True, "extra": []},
    "baseline720-audio": {"size": "1280x720", "audio": True,
                          "extra": ["-profile:v", "baseline", "-level", "3.1"]},
    "frag-noaudio": {"size": "1920x1080", "audio": False, "frag": True,
                     "extra": ["-force_key_frames", "expr:gte(t,n_forced*2)"]},
    "frag-audio": {"size": "1920x1080", "audio": True, "frag": True,
                   "extra": ["-force_key_frames", "expr:gte(t,n_forced*2)"]},
    # ~0.5 Mbit/s: plays even over a very slow connection
    "lowrate480": {"size": "854x480", "audio": False,
                   "extra": ["-b:v", "500k", "-maxrate", "600k", "-bufsize", "1200k"]},
    # Different codec and container entirely
    "webm-vp9": {"size": "1280x720", "audio": False, "ext": "webm",
                 "codec": ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8",
                           "-b:v", "1500k", "-pix_fmt", "yuv420p"]},
}
_clip_lock = asyncio.Lock()


async def test_clip(name: str) -> Path:
    spec = TEST_CLIPS[name]
    target = MEDIA_DIR.parent / "diag" / f"{name}.{spec.get('ext', 'mp4')}"
    async with _clip_lock:
        if target.exists():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg = ffmpeg_path()
        if ffmpeg is None:
            raise RuntimeError("ffmpeg is not installed")
        args = [ffmpeg, "-y", "-hide_banner", *[a.format(size=spec["size"]) for a in _SRC]]
        if spec["audio"]:
            args += _SILENCE
        if spec.get("codec"):
            args += [*spec["codec"], str(target)]
        else:
            movflags = FRAGMENTED if spec.get("frag") else ["-movflags", "+faststart"]
            args += ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", *spec["extra"],
                     *movflags, str(target)]
        code, err = await _run(*args)
        if code != 0:
            target.unlink(missing_ok=True)
            raise RuntimeError(err.strip().splitlines()[-1] if err.strip() else f"ffmpeg exit {code}")
        return target


class VideoConverter:
    def __init__(self, on_ready: Callable[[], Awaitable[None]]) -> None:
        self._on_ready = on_ready
        self._queue: asyncio.Queue[int] = asyncio.Queue()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        # Conversions interrupted by a restart start again.
        for item in db.list_items():
            if item["processing"]:
                self._queue.put_nowait(item["id"])
        self._task = asyncio.create_task(self._worker(), name="video-converter")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def add(self, item_id: int) -> None:
        self._queue.put_nowait(item_id)

    async def _worker(self) -> None:
        while True:
            item_id = await self._queue.get()
            try:
                await self._convert(item_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Converting item %s failed", item_id)

    async def _convert_slides(self, item: dict) -> None:
        from . import slides
        from .config import load_config

        uploads = sorted(MEDIA_DIR.glob(f"{item['src']}.upload.*"))
        problem = None
        count = None
        try:
            if not uploads:
                raise RuntimeError("The uploaded file is missing; upload it again")
            count = await slides.convert(uploads[0], item["src"], load_config().get("soffice_path"))
            log.info("Item %s: %s slides ready", item["id"], count)
        except Exception as exc:
            problem = f"Could not convert the presentation: {str(exc)[:300]}"
            log.warning("Item %s: %s", item["id"], problem)
        for f in uploads:
            f.unlink(missing_ok=True)
        db.update_item(item["id"], {"processing": 0, "problem": problem, "slide_count": count})
        await self._on_ready()

    async def _convert(self, item_id: int) -> None:
        item = db.get_item(item_id)
        if not item or not item["processing"]:
            return
        if item["kind"] == "slides":
            await self._convert_slides(item)
            return
        source = upload_path(item)
        target = MEDIA_DIR / item["src"]
        if not source.exists():
            db.update_item(item_id, {"processing": 0, "problem": "The uploaded file is missing; upload it again"})
            await self._on_ready()
            return

        ffmpeg = ffmpeg_path()
        problem = None
        has_audio = None
        try:
            if ffmpeg is None:
                raise RuntimeError("ffmpeg is not installed (pip install imageio-ffmpeg)")
            info = await probe(ffmpeg, source)
            has_audio = info["audio"] is not None
            temp = target.with_suffix(".converting.mp4")
            # The first sound track, as stereo AAC (what every browser and TV plays);
            # AAC is copied as it is.
            if not has_audio:
                audio = ["-an"]
            elif info["audio"] == "aac":
                audio = ["-map", "0:a:0", "-c:a", "copy"]
            else:
                audio = ["-map", "0:a:0", "-c:a", "aac", "-b:a", "160k", "-ac", "2", "-ar", "48000"]
            # Keyframe every 2 s keeps the fragments small for Media Source playback.
            common = ["-map", "0:v:0", *audio, *FRAGMENTED, "-f", "mp4", str(temp)]
            ready = info["codec"] == "h264" and info["pix_fmt"] == "yuv420p" and info["width"] <= MAX_WIDTH
            if ready:
                # Already playable: just move the index to the front so playback starts at once.
                args = [ffmpeg, "-y", "-hide_banner", "-i", str(source), "-c:v", "copy", *common]
            else:
                log.info("Item %s: converting %s %s %spx to H.264", item_id,
                         info["codec"], info["pix_fmt"], info["width"])
                args = [ffmpeg, "-y", "-hide_banner", "-i", str(source),
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                        "-pix_fmt", "yuv420p", "-vf", f"scale='min({MAX_WIDTH},iw)':-2",
                        "-force_key_frames", "expr:gte(t,n_forced*2)", *common]
            code, err = await _run(*args)
            if code != 0 or not temp.exists():
                temp.unlink(missing_ok=True)
                raise RuntimeError(err.strip().splitlines()[-1] if err.strip() else f"ffmpeg exit {code}")
            os.replace(temp, target)
            source.unlink(missing_ok=True)
        except Exception as exc:
            # Fall back to the original file; it may still play in some browsers.
            problem = f"Could not convert the video ({str(exc)[:200]}); playing the original file"
            log.warning("Item %s: %s", item_id, problem)
            os.replace(source, target)

        db.update_item(item_id, {"processing": 0, "problem": problem, "size": target.stat().st_size,
                                 "has_audio": None if has_audio is None else int(has_audio)})
        log.info("Item %s: video ready (%s bytes)", item_id, target.stat().st_size)
        await self._on_ready()
