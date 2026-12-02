"""Local file storage layout manager for Study Bot outputs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
from typing import Literal

from app.pptx_extract import sanitize_name

OutputFormat = Literal["html", "pdf", "both"]


@dataclass(frozen=True)
class HistoryEntry:
    """Summary metadata for one previously processed study material."""

    folder: Path
    course_name: str
    title: str
    timestamp_label: str
    flashcard_count: int | None
    quiz_count: int | None
    formats: tuple[str, ...]


@dataclass(frozen=True)
class MaterialPaths:
    """All local file paths belonging to a single processed presentation."""

    folder: Path
    original_pptx: Path
    extracted_md: Path
    result_json: Path
    summary_html: Path
    summary_pdf: Path
    flashcards_html: Path
    course_name: str
    ppt_name: str


class MaterialStorage:
    """Manages sanitized local folders and informative filenames (FR-17..FR-19).

    Default layout (single-owner mode):
        data/<mata_kuliah>/<YYYYMMDD-HHMM>_<nama_ppt>/
    Optional multi-user layout (`per_user_dir=True`):
        data/<user_id>/<mata_kuliah>/<YYYYMMDD-HHMM>_<nama_ppt>/
    """

    def __init__(self, base_dir: Path, *, per_user_dir: bool = False) -> None:
        self.base_dir = Path(base_dir)
        self.per_user_dir = per_user_dir

    def _course_root(self, course_name: str, *, user_id: int | None = None) -> Path:
        safe_course = sanitize_name(course_name, fallback="Umum", max_length=40)
        if self.per_user_dir and user_id is not None:
            return self.base_dir / str(user_id) / safe_course
        return self.base_dir / safe_course

    def create_session_paths(
        self,
        *,
        course_name: str,
        original_filename: str,
        user_id: int | None = None,
        now: datetime | None = None,
    ) -> MaterialPaths:
        """Create and return a dedicated folder and output paths for one PPTX."""
        cleaned_course = (course_name or "").strip() or "Umum"
        raw_stem = Path(original_filename).stem if original_filename else "materi"

        safe_course = sanitize_name(cleaned_course, fallback="Umum", max_length=35)
        safe_ppt = sanitize_name(raw_stem, fallback="materi", max_length=45)

        ts = (now or datetime.now()).strftime("%Y%m%d-%H%M")
        course_dir = self._course_root(cleaned_course, user_id=user_id)
        course_dir.mkdir(parents=True, exist_ok=True)

        base_folder_name = f"{ts}_{safe_ppt}"
        folder = course_dir / base_folder_name
        suffix = 2
        while folder.exists():
            folder = course_dir / f"{base_folder_name}_{suffix}"
            suffix += 1
        folder.mkdir(parents=True, exist_ok=True)

        # Informative filenames (FR-17), kept concise for Windows path length safety.
        file_prefix = f"{safe_course[:28]}_{safe_ppt[:36]}"

        return MaterialPaths(
            folder=folder,
            original_pptx=folder / f"{safe_ppt}.pptx",
            extracted_md=folder / "extracted.md",
            result_json=folder / "result.json",
            summary_html=folder / f"{file_prefix}_ringkasan.html",
            summary_pdf=folder / f"{file_prefix}_ringkasan.pdf",
            flashcards_html=folder / f"{file_prefix}_flashcard.html",
            course_name=cleaned_course,
            ppt_name=raw_stem or safe_ppt,
        )

    def list_recent_materials(
        self,
        *,
        limit: int = 10,
        user_id: int | None = None,
    ) -> list[Path]:
        """Return the most recent processed material folders (excluding `_tmp`)."""
        root = (
            self.base_dir / str(user_id)
            if (self.per_user_dir and user_id is not None)
            else self.base_dir
        )
        if not root.exists():
            return []

        folders: list[Path] = []
        for result_file in root.rglob("result.json"):
            if "_tmp" in result_file.parts:
                continue
            folders.append(result_file.parent)

        folders.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return folders[:limit]

    def read_history(
        self,
        *,
        limit: int = 10,
        user_id: int | None = None,
    ) -> list[HistoryEntry]:
        """Read metadata for the most recent processed materials safely."""
        entries: list[HistoryEntry] = []
        for folder in self.list_recent_materials(limit=limit, user_id=user_id):
            course_name = folder.parent.name.replace("_", " ")
            title = folder.name
            flashcard_count: int | None = None
            quiz_count: int | None = None

            # Parse timestamp prefix YYYYMMDD-HHMM if present in folder name.
            ts_label = ""
            parts = folder.name.split("_", 1)
            if len(parts[0]) == 13 and parts[0][8] == "-":
                try:
                    dt = datetime.strptime(parts[0], "%Y%m%d-%H%M")
                    ts_label = dt.strftime("%d/%m/%Y %H:%M")
                    if len(parts) > 1 and parts[1]:
                        title = parts[1].replace("_", " ")
                except ValueError:
                    pass

            if not ts_label:
                ts_label = datetime.fromtimestamp(folder.stat().st_mtime).strftime(
                    "%d/%m/%Y %H:%M"
                )

            result_file = folder / "result.json"
            try:
                raw = json.loads(result_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    judul = str(raw.get("judul_materi") or "").strip()
                    if judul:
                        title = judul
                    if isinstance(raw.get("flashcard"), list):
                        flashcard_count = len(raw["flashcard"])
                    if isinstance(raw.get("quiz"), list):
                        quiz_count = len(raw["quiz"])
            except Exception:
                # Corrupt/partial result.json should never break /riwayat.
                pass

            formats: list[str] = []
            if any(folder.glob("*_ringkasan.html")):
                formats.append("HTML")
            if any(folder.glob("*_ringkasan.pdf")):
                formats.append("PDF")

            entries.append(
                HistoryEntry(
                    folder=folder,
                    course_name=course_name,
                    title=title,
                    timestamp_label=ts_label,
                    flashcard_count=flashcard_count,
                    quiz_count=quiz_count,
                    formats=tuple(formats),
                )
            )
        return entries
