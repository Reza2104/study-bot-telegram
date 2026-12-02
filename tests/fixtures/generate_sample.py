"""Generator for a realistic sample `.pptx` test fixture."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches


def create_sample_pptx(output_path: Path) -> Path:
    """Create a 5-slide sample `.pptx` with text, table, grouped shapes, notes,
    an empty slide, and an image-only slide.
    """
    prs = Presentation()

    # Slide 1: Title, bullets (nested levels), and speaker notes
    slide1 = prs.slides.add_slide(prs.slide_layouts[1])
    slide1.shapes.title.text = "Pengantar Sistem Kendali PID"
    tf = slide1.placeholders[1].text_frame
    tf.text = "PID terdiri dari tiga komponen utama:"
    p1 = tf.add_paragraph()
    p1.text = "Proportional (P) merespons error saat ini"
    p1.level = 1
    p2 = tf.add_paragraph()
    p2.text = "Integral (I) menghilangkan steady-state error"
    p2.level = 1
    p3 = tf.add_paragraph()
    p3.text = "Derivative (D) meredam overshoot"
    p3.level = 1
    slide1.notes_slide.notes_text_frame.text = (
        "Tekankan ke mahasiswa bahwa tuning PID sangat memengaruhi stabilitas sistem."
    )

    # Slide 2: Table + notes
    slide2 = prs.slides.add_slide(prs.slide_layouts[5])
    slide2.shapes.title.text = "Pengaruh Parameter PID"
    table_shape = slide2.shapes.add_table(
        rows=4,
        cols=3,
        left=Inches(0.5),
        top=Inches(1.5),
        width=Inches(9.0),
        height=Inches(3.0),
    )
    table = table_shape.table
    rows_data = [
        ["Parameter", "Rise Time", "Steady-State Error"],
        ["Kp naik", "Menurun", "Menurun"],
        ["Ki naik", "Menurun", "Hilang"],
        ["Kd naik", "Perubahan kecil", "Tidak berubah"],
    ]
    for r_idx, row in enumerate(rows_data):
        for c_idx, val in enumerate(row):
            table.cell(r_idx, c_idx).text = val
    slide2.notes_slide.notes_text_frame.text = (
        "Tabel ini sering keluar di UTS, hafalkan tren tiap parameter."
    )

    # Slide 3: Grouped shapes (including nested group)
    slide3 = prs.slides.add_slide(prs.slide_layouts[5])
    slide3.shapes.title.text = "Blok Diagram Sensor dan Aktuator"
    group = slide3.shapes.add_group_shape()
    box_a = group.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(1), Inches(2), Inches(2.5), Inches(1)
    )
    box_a.text_frame.text = "Sensor Suhu Thermocouple"
    box_b = group.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(4), Inches(2), Inches(2.5), Inches(1)
    )
    box_b.text_frame.text = "Mikrokontroler STM32"

    nested_group = group.shapes.add_group_shape()
    box_c = nested_group.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(7), Inches(2), Inches(2.5), Inches(1)
    )
    box_c.text_frame.text = "Aktuator Pemanas PWM"

    # Slide 4: Completely empty slide (should be marked low-text)
    prs.slides.add_slide(prs.slide_layouts[6])

    # Slide 5: Title + image only, no body text (should be marked low-text)
    slide5 = prs.slides.add_slide(prs.slide_layouts[5])
    slide5.shapes.title.text = "Diagram Rangkaian Kontrol Tertutup"
    img_buf = io.BytesIO()
    Image.new("RGB", (120, 80), color=(40, 120, 200)).save(img_buf, format="PNG")
    img_buf.seek(0)
    slide5.shapes.add_picture(img_buf, Inches(2), Inches(2), width=Inches(5))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(output_path))
    return output_path


if __name__ == "__main__":
    target = Path(__file__).resolve().parent / "sample_lecture.pptx"
    create_sample_pptx(target)
    print(f"Generated fixture: {target}")
