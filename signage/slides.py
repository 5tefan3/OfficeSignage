"""Turns PowerPoint (.pptx/.ppt/.odp) and PDF files into one JPEG per slide.

PowerPoint -> PDF uses LibreOffice (soffice) in headless mode; PDF -> images
uses pdfium (pip package pypdfium2). PDFs therefore work without LibreOffice,
and a PDF exported from PowerPoint keeps the exact fonts and layout."""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

from .config import DATA_DIR, MEDIA_DIR

SLIDES_DIR = MEDIA_DIR / "slides"
SLIDE_EXT = {".pptx", ".ppt", ".pps", ".ppsx", ".odp", ".pdf"}
SLIDE_WIDTH = 1920
CONVERT_TIMEOUT = 300  # seconds


def slides_dir(src: str) -> Path:
    return SLIDES_DIR / src


def slide_url(src: str, index: int) -> str:
    return f"/media/slides/{src}/{index + 1:03d}.jpg"


def find_soffice(configured: str | None = None) -> str | None:
    candidates = [configured] if configured else []
    candidates += [
        shutil.which("soffice"),
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "LibreOffice", "program", "soffice.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                     "LibreOffice", "program", "soffice.exe"),
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    return None


async def _to_pdf(soffice: str, source: Path, workdir: Path) -> Path:
    # A private LibreOffice profile: the service account has no normal one, and
    # it avoids clashing with a LibreOffice someone has open on the server.
    profile = (DATA_DIR / "libreoffice-profile").resolve().as_uri()
    proc = await asyncio.create_subprocess_exec(
        soffice, f"-env:UserInstallation={profile}", "--headless", "--norestore",
        "--convert-to", "pdf", "--outdir", str(workdir), str(source),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), CONVERT_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError(f"LibreOffice took more than {CONVERT_TIMEOUT // 60} minutes")
    pdfs = list(workdir.glob("*.pdf"))
    if not pdfs:
        text = (err or out).decode(errors="replace").strip()
        raise RuntimeError(f"LibreOffice could not convert the file{': ' + text[-200:] if text else ''}")
    return pdfs[0]


def _render(pdf: Path, target: Path) -> int:
    import pypdfium2 as pdfium

    target.mkdir(parents=True, exist_ok=True)
    doc = pdfium.PdfDocument(str(pdf))
    try:
        count = len(doc)
        for i in range(count):
            page = doc[i]
            width, _ = page.get_size()
            image = page.render(scale=SLIDE_WIDTH / width).to_pil().convert("RGB")
            image.save(target / f"{i + 1:03d}.jpg", quality=90)
            page.close()
        return count
    finally:
        doc.close()


async def convert(source: Path, src: str, soffice_path: str | None) -> int:
    """Converts `source` into slide images in slides_dir(src); returns the slide count."""
    target = slides_dir(src)
    with tempfile.TemporaryDirectory(dir=DATA_DIR) as tmp:
        work = Path(tmp)
        if source.suffix.lower() == ".pdf":
            pdf = source
        else:
            soffice = find_soffice(soffice_path)
            if soffice is None:
                raise RuntimeError(
                    "PowerPoint files need LibreOffice on the server (libreoffice.org). "
                    "Or export the presentation to PDF and upload that."
                )
            # LibreOffice names its output after the input, so give it a clean name.
            named = work / f"presentation{source.suffix.lower()}"
            shutil.copyfile(source, named)
            pdf = await _to_pdf(soffice, named, work)
        if target.exists():
            shutil.rmtree(target)
        count = await asyncio.to_thread(_render, pdf, target)
    if count == 0:
        raise RuntimeError("The file has no pages")
    return count
