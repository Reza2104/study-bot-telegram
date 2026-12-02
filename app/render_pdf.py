"""HTML-to-PDF renderer using Microsoft Edge (or Chrome) headless on Windows.

Requires zero extra browser downloads because Microsoft Edge is pre-installed
on Windows and renders the exact same Chromium print layout (`@page` A4) as Playwright.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.render_html import TEMPLATES_DIR, render_summary_html
from app.schemas import StudyPackage

logger = logging.getLogger(__name__)

DEFAULT_PDF_TIMEOUT_SECONDS = 60


class PDFRenderError(Exception):
    """Raised when HTML-to-PDF conversion fails."""


def find_browser_executable() -> Path:
    """Locate Microsoft Edge or Google Chrome executable on the system."""
    candidates: list[Path] = []

    env_browser = (os.getenv("PDF_BROWSER_PATH") or "").strip()
    if env_browser:
        candidates.append(Path(env_browser))

    for binary in ("msedge", "msedge.exe", "chrome", "chrome.exe", "chromium"):
        found = shutil.which(binary)
        if found:
            candidates.append(Path(found))

    program_files_x86 = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    program_files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
    local_app_data = Path(os.environ.get("LOCALAPPDATA", ""))

    candidates.extend(
        [
            program_files_x86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            program_files / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            program_files / "Google" / "Chrome" / "Application" / "chrome.exe",
            program_files_x86 / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
    )
    if str(local_app_data):
        candidates.extend(
            [
                local_app_data / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                local_app_data / "Google" / "Chrome" / "Application" / "chrome.exe",
            ]
        )

    for path in candidates:
        if path.exists() and path.is_file():
            return path

    raise PDFRenderError(
        "Browser Microsoft Edge atau Google Chrome tidak ditemukan untuk membuat PDF. "
        "Pastikan Microsoft Edge terpasang di Windows."
    )


def render_html_file_to_pdf(
    html_path: Path,
    output_pdf_path: Path,
    *,
    browser_path: Path | None = None,
    timeout_seconds: int = DEFAULT_PDF_TIMEOUT_SECONDS,
) -> Path:
    """Convert an existing local HTML file into an A4 PDF file."""
    src_html = Path(html_path).resolve()
    if not src_html.exists() or not src_html.is_file():
        raise PDFRenderError(f"File HTML sumber tidak ditemukan: {src_html}")

    out_pdf = Path(output_pdf_path).resolve()
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    if out_pdf.exists():
        out_pdf.unlink()

    browser = browser_path if browser_path is not None else find_browser_executable()

    with tempfile.TemporaryDirectory(prefix="studybot_pdf_") as profile_dir:
        cmd = [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--allow-file-access-from-files",
            "--no-pdf-header-footer",
            f"--user-data-dir={profile_dir}",
            f"--print-to-pdf={out_pdf}",
            src_html.as_uri(),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise PDFRenderError(
                f"Proses pembuatan PDF melebihi batas waktu ({timeout_seconds} detik)."
            ) from exc
        except OSError as exc:
            raise PDFRenderError(
                f"Gagal menjalankan browser untuk membuat PDF: {exc}"
            ) from exc

    if not out_pdf.exists() or out_pdf.stat().st_size < 100:
        stderr_snippet = (proc.stderr or "").strip()[:300]
        logger.error(
            "Edge/Chrome gagal menghasilkan PDF (code=%s): %s",
            proc.returncode,
            stderr_snippet,
        )
        raise PDFRenderError(
            "Gagal menghasilkan file PDF dari ringkasan HTML. Detail error dicatat di log."
        )

    header = out_pdf.read_bytes()[:5]
    if header != b"%PDF-":
        raise PDFRenderError("File keluaran bukan dokumen PDF yang valid.")

    return out_pdf


def render_html_to_pdf(
    html_content: str,
    output_pdf_path: Path,
    *,
    browser_path: Path | None = None,
    timeout_seconds: int = DEFAULT_PDF_TIMEOUT_SECONDS,
) -> Path:
    """Convert an in-memory HTML string into an A4 PDF file."""
    with tempfile.TemporaryDirectory(prefix="studybot_html_") as temp_dir:
        temp_html = Path(temp_dir) / "summary.html"
        temp_html.write_text(html_content, encoding="utf-8")
        return render_html_file_to_pdf(
            temp_html,
            output_pdf_path,
            browser_path=browser_path,
            timeout_seconds=timeout_seconds,
        )


def render_summary_pdf(
    package: StudyPackage,
    output_pdf_path: Path,
    *,
    course_name: str = "Umum",
    source_filename: str = "",
    low_text_slides: list[int] | None = None,
    generated_at: str | None = None,
    templates_dir: Path = TEMPLATES_DIR,
    browser_path: Path | None = None,
    timeout_seconds: int = DEFAULT_PDF_TIMEOUT_SECONDS,
) -> Path:
    """Render a `StudyPackage` directly to an A4 PDF via the summary HTML template."""
    html_content = render_summary_html(
        package,
        course_name=course_name,
        source_filename=source_filename,
        low_text_slides=low_text_slides,
        generated_at=generated_at,
        templates_dir=templates_dir,
    )
    return render_html_to_pdf(
        html_content,
        output_pdf_path,
        browser_path=browser_path,
        timeout_seconds=timeout_seconds,
    )
