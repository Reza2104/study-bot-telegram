"""Unit tests for Phase 8.1 (offline): Gemini Vision image extraction and multimodal pipeline."""

from __future__ import annotations

import asyncio
import io
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from app.config import ConfigError, load_settings
from app.llm import GeminiStudyClient, build_multimodal_contents
from app.pipeline import StudyPipeline, format_completion_message
from app.pptx_extract import (
    MAX_VISION_IMAGE_DIMENSION,
    PPTXExtractionError,
    SlideImage,
    extract_pptx,
)
from app.storage import MaterialStorage
from tests.test_phase5 import _make_sample_package_json


def _png_bytes(width: int, height: int, *, color: tuple[int, ...], mode: str = "RGB") -> io.BytesIO:
    buf = io.BytesIO()
    Image.new(mode, (width, height), color=color).save(buf, format="PNG")
    buf.seek(0)
    return buf


def _make_vision_pptx(path: Path) -> Path:
    prs = Presentation()

    # Slide 1: Normal text slide + tiny logo (should be filtered out) + repeated watermark
    s1 = prs.slides.add_slide(prs.slide_layouts[1])
    s1.shapes.title.text = "Pendahuluan Materi"
    s1.placeholders[1].text_frame.text = (
        "Ini adalah slide pembuka dengan teks yang cukup panjang tentang sistem kendali."
    )
    s1.shapes.add_picture(_png_bytes(60, 60, color=(200, 0, 0)), Inches(0.2), Inches(0.2))
    watermark = _png_bytes(300, 200, color=(10, 20, 30)).getvalue()
    s1.shapes.add_picture(io.BytesIO(watermark), Inches(1), Inches(4), width=Inches(2))

    # Slide 2: Low-text slide with huge RGBA diagram (> 1280px) + same watermark (deduped)
    s2 = prs.slides.add_slide(prs.slide_layouts[5])
    s2.shapes.title.text = "Peta Bencana"
    s2.shapes.add_picture(
        _png_bytes(2000, 1000, color=(40, 120, 200, 180), mode="RGBA"),
        Inches(1),
        Inches(1.5),
        width=Inches(7),
    )
    s2.shapes.add_picture(io.BytesIO(watermark), Inches(0.5), Inches(5), width=Inches(1.5))

    # Slide 3: Low-text slide with another diagram
    s3 = prs.slides.add_slide(prs.slide_layouts[6])
    s3.shapes.add_picture(
        _png_bytes(640, 480, color=(30, 180, 90)),
        Inches(1),
        Inches(1),
        width=Inches(6),
    )

    prs.save(str(path))
    return path


class TestVisionImageExtraction:
    def test_extracts_optimizes_deduplicates_and_prioritizes_low_text_images(
        self, tmp_path: Path
    ) -> None:
        pptx_path = _make_vision_pptx(tmp_path / "vision_deck.pptx")
        result = extract_pptx(pptx_path, extract_images=True)

        assert result.total_slides == 3
        # Slide 1: tiny 60x60 logo filtered out, watermark kept (1 image)
        assert len(result.slides[0].images) == 1
        # Slide 2: large RGBA diagram resized & converted to JPEG; duplicate watermark skipped (1 image)
        assert len(result.slides[1].images) == 1
        s2_img = result.slides[1].images[0]
        assert s2_img.mime_type == "image/jpeg"
        assert max(s2_img.width, s2_img.height) <= MAX_VISION_IMAGE_DIMENSION
        assert s2_img.data.startswith(b"\xff\xd8")  # JPEG magic bytes
        # Slide 3: 640x480 diagram kept
        assert len(result.slides[2].images) == 1

        # Prioritization: with max_images=2, must select Slide 2 & Slide 3 (low-text) over Slide 1!
        selected = result.select_vision_images(max_images=2)
        assert [img.slide_number for img in selected] == [2, 3]

        # With max_images=5, gets all 3 sorted by slide number
        selected_all = result.select_vision_images(max_images=5)
        assert [img.slide_number for img in selected_all] == [1, 2, 3]

    def test_extract_images_false_skips_images(self, tmp_path: Path) -> None:
        pptx_path = _make_vision_pptx(tmp_path / "vision_deck.pptx")
        result = extract_pptx(pptx_path, extract_images=False)
        assert result.all_images == ()


class TestMultimodalLLMAndConfig:
    def test_build_multimodal_contents_returns_parts_when_images_present(self) -> None:
        assert build_multimodal_contents("Halo", []) == "Halo"

        img = SlideImage(
            slide_number=2,
            index_on_slide=1,
            mime_type="image/jpeg",
            data=b"\xff\xd8\xff\xd9",
            width=400,
            height=300,
        )
        contents = build_multimodal_contents("Analisis slide ini", [img])
        assert isinstance(contents, list)
        assert contents[0] == "Analisis slide ini"
        assert "Slide 2" in str(contents[1])
        assert contents[2].inline_data.mime_type == "image/jpeg"
        assert contents[2].inline_data.data == b"\xff\xd8\xff\xd9"

    def test_llm_client_attaches_vision_addendum_and_passes_images(self) -> None:
        img = SlideImage(
            slide_number=3,
            index_on_slide=1,
            mime_type="image/jpeg",
            data=b"\xff\xd8\xff\xd9",
            width=600,
            height=400,
        )
        captured: dict[str, object] = {}

        def fake_mm(prompt: str, images, schema_cls) -> str:
            captured["prompt"] = prompt
            captured["images"] = list(images)
            return _make_sample_package_json()

        client = GeminiStudyClient(
            api_key="dummy",
            model="gemini-3.5-flash-lite",
            multimodal_generator=fake_mm,
        )
        pkg = client.generate_study_package(
            "## Slide 3\n[slide ini kebanyakan gambar/diagram]",
            course_name="Farmasi Bencana",
            slide_images=[img],
        )

        assert pkg.judul_materi == "Sistem Kendali PID Dasar"
        assert "LAMPIRAN GAMBAR/DIAGRAM SLIDE (VISION)" in str(captured["prompt"])
        assert "Slide 3" in str(captured["prompt"])
        assert len(captured["images"]) == 1  # type: ignore[arg-type]

    def test_config_parses_vision_settings(self) -> None:
        base = {
            "TELEGRAM_BOT_TOKEN": "tok",
            "GEMINI_API_KEY": "key",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
        }
        s_default = load_settings(base)
        assert s_default.enable_vision is True
        assert s_default.max_vision_images == 8

        s_off = load_settings({**base, "ENABLE_VISION": "false", "MAX_VISION_IMAGES": "4"})
        assert s_off.enable_vision is False
        assert s_off.max_vision_images == 4

        with pytest.raises(ConfigError, match="ENABLE_VISION"):
            load_settings({**base, "ENABLE_VISION": "maybe"})


class TestVisionPipelineIntegration:
    def test_image_only_deck_succeeds_when_vision_enabled_and_fails_when_disabled(
        self, tmp_path: Path
    ) -> None:
        # Deck with ZERO text, only a large infographic image on Slide 1
        img_only_pptx = tmp_path / "infografis.pptx"
        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_picture(_png_bytes(800, 600, color=(50, 90, 150)), Inches(1), Inches(1))
        prs.save(str(img_only_pptx))

        received_images: list[SlideImage] = []

        def fake_mm(prompt: str, images, _schema_cls) -> str:
            received_images.extend(images)
            return _make_sample_package_json()

        bot = SimpleNamespace(
            send_document=AsyncMock(),
            send_poll=AsyncMock(),
            send_message=AsyncMock(),
        )
        statuses: list[str] = []

        async def copy_dl(dest: Path) -> None:
            shutil.copyfile(img_only_pptx, dest)

        async def on_status(text: str) -> None:
            statuses.append(text)

        # Enabled -> succeeds via Vision
        pipe_on = StudyPipeline(
            storage=MaterialStorage(tmp_path / "data_on"),
            llm_client=GeminiStudyClient(
                api_key="dummy",
                model="gemini-3.5-flash-lite",
                multimodal_generator=fake_mm,
            ),
            enable_vision=True,
            max_vision_images=8,
            max_quiz_polls=2,
            poll_delay_seconds=0.0,
        )
        res = asyncio.run(
            pipe_on.process(
                bot=bot,
                chat_id=1,
                user_id=1,
                course_name="Farmasi",
                original_filename="infografis.pptx",
                output_format="html",
                download_fn=copy_dl,
                status_callback=on_status,
            )
        )

        assert len(received_images) == 1
        assert res.vision_images_used == 1
        assert res.vision_slides == (1,)
        assert any("1 gambar/diagram" in s for s in statuses)
        msg = format_completion_message(res, base_dir=tmp_path)
        assert "Vision" in msg

        # Disabled -> image-only deck rejected before LLM
        pipe_off = StudyPipeline(
            storage=MaterialStorage(tmp_path / "data_off"),
            llm_client=GeminiStudyClient(
                api_key="dummy",
                model="gemini-3.5-flash-lite",
                multimodal_generator=fake_mm,
            ),
            enable_vision=False,
        )
        with pytest.raises(PPTXExtractionError, match="hampir tidak memiliki teks"):
            asyncio.run(
                pipe_off.process(
                    bot=bot,
                    chat_id=1,
                    user_id=1,
                    course_name="Farmasi",
                    original_filename="infografis.pptx",
                    output_format="html",
                    download_fn=copy_dl,
                )
            )
