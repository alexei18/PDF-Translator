"""Test documents are drawn on the fly, so every expected position and word is known."""
import os
import sys
from pathlib import Path

import pikepdf
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("FONT_DOWNLOAD", "0")

from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402

PARA = ["The quick brown fox jumps over the lazy dog while the rest of the", "farm sleeps, and nobody notices that the gate was left open for the",
        "whole night until the first light of the morning."]


def draw(path, rotate=0, encrypt=None):
    c = canvas.Canvas(str(path), pagesize=A4, encrypt=encrypt)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(72, 760, "Annual report")
    c.setFont("Helvetica", 11)
    for i, line in enumerate(PARA):
        c.drawString(72, 720 - 14 * i, line)
    # a ruled table
    c.setFillColorRGB(0.85, 0.9, 1)
    c.rect(72, 600, 400, 20, fill=1, stroke=0)
    c.setFillColorRGB(0, 0, 0)
    rows = [("Product", "Quantity", "Total price"), ("Apples", "12", "1,204.50"), ("Oranges", "7", "88.10")]
    for r, row in enumerate(rows):
        for k, cell in enumerate(row):
            c.rect(72 + k * 133.33, 600 - 20 * r, 133.33, 20, fill=0)
            c.setFont("Helvetica-Bold" if r == 0 else "Helvetica", 10)
            c.drawString(78 + k * 133.33, 606 - 20 * r, cell)
    for i, t in enumerate(("Open the box", "Remove the cover", "Press the button")):
        c.setFont("Helvetica", 11)
        c.drawString(72, 520 - 16 * i, "•")
        c.drawString(86, 520 - 16 * i, t)
    c.linkURL("https://example.com", (72, 440, 200, 454))
    c.setFillColorRGB(0, 0, 1)
    c.drawString(72, 443, "Visit our website")
    c.setFillColorRGB(1, 0, 0)
    c.circle(450, 300, 40, fill=1)
    c.showPage()
    c.save()
    if rotate:
        with pikepdf.open(path, allow_overwriting_input=True) as pdf:
            pdf.pages[0].obj["/Rotate"] = rotate
            pdf.save(path)
    return path


@pytest.fixture
def report(tmp_path):
    return draw(tmp_path / "report.pdf")
