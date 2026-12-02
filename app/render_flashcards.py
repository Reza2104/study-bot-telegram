"""Self-contained interactive HTML flashcard renderer using Jinja2."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from app.render_html import TEMPLATES_DIR, _create_jinja_env
from app.schemas import StudyPackage


def _safe_script_json(data: object) -> str:
    """Serialize JSON safely for embedding inside an HTML `<script>` block."""
    raw = json.dumps(data, ensure_ascii=False)
    return (
        raw.replace("</", "<\\/")
        .replace("<!--", "<\\!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _make_storage_key(course_name: str, package: StudyPackage) -> str:
    """Create a deterministic localStorage key unique to this study deck."""
    fingerprint_source = "|".join(
        [
            course_name.strip().casefold(),
            package.judul_materi.strip().casefold(),
            *(c.pertanyaan.strip() for c in package.flashcard[:5]),
        ]
    )
    digest = hashlib.sha256(fingerprint_source.encode("utf-8")).hexdigest()[:12]
    return f"studybot_fc_{digest}"


def render_flashcards_html(
    package: StudyPackage,
    *,
    course_name: str = "Umum",
    output_path: Path | None = None,
    templates_dir: Path = TEMPLATES_DIR,
) -> str:
    """Render a standalone interactive flip-card HTML file.

    Features: click/tap & Space flip, prev/next & arrow-key navigation,
    shuffle, 'Sudah Hafal' progress persisted in `localStorage`, and filter.
    """
    env = _create_jinja_env(templates_dir)
    template = env.get_template("flashcards.html.j2")

    cleaned_course = (course_name or "Umum").strip() or "Umum"
    cards_data = [
        {"pertanyaan": card.pertanyaan, "jawaban": card.jawaban}
        for card in package.flashcard
    ]
    storage_key = _make_storage_key(cleaned_course, package)

    html_content = template.render(
        package=package,
        course_name=cleaned_course,
        cards_json=_safe_script_json(cards_data),
        storage_key_json=_safe_script_json(storage_key),
    )

    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html_content, encoding="utf-8")

    return html_content
