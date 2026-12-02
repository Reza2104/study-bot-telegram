"""Self-contained HTML summary renderer using Jinja2."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.config import BASE_DIR
from app.schemas import StudyPackage

TEMPLATES_DIR = BASE_DIR / "templates"


def _create_jinja_env(templates_dir: Path = TEMPLATES_DIR) -> Environment:
    return Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=select_autoescape(["html", "j2", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )


def render_summary_html(
    package: StudyPackage,
    *,
    course_name: str = "Umum",
    source_filename: str = "",
    low_text_slides: list[int] | None = None,
    generated_at: str | None = None,
    output_path: Path | None = None,
    templates_dir: Path = TEMPLATES_DIR,
) -> str:
    """Render a standalone, responsive, print-friendly HTML summary.

    Args:
        package: Validated `StudyPackage` from Gemini.
        course_name: Subject/course label.
        source_filename: Original `.pptx` filename for metadata header.
        low_text_slides: Optional list of 1-based slide numbers flagged as low-text.
        generated_at: Optional formatted timestamp string.
        output_path: Optional file path to save the rendered HTML (UTF-8).
        templates_dir: Directory containing `summary.html.j2`.

    Returns:
        Rendered HTML string.
    """
    env = _create_jinja_env(templates_dir)
    template = env.get_template("summary.html.j2")

    slides_list = list(low_text_slides or [])
    timestamp = generated_at or datetime.now().strftime("%d/%m/%Y %H:%M")

    html_content = template.render(
        package=package,
        course_name=(course_name or "Umum").strip() or "Umum",
        source_filename=source_filename.strip(),
        low_text_slides=slides_list,
        low_text_count=len(slides_list),
        generated_at=timestamp,
    )

    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(html_content, encoding="utf-8")

    return html_content
