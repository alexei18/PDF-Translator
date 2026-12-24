import re

import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pytest

from app import render
from app.engine import ocr
from app.engine.pipeline import Document, EncryptedPDF, pseudo_translate
from app.engine.translate import problems, repair_tags, strip_tags
from app.engine.typeset import _strong
from app.main import page_range

from .conftest import PARA, draw


def text_of(path, page=0):
    d = pdfium.PdfDocument(str(path))
    try:
        return d[page].get_textpage().get_text_bounded()
    finally:
        d.close()


def translate(src, dst, words=None, lang="ro", **kw):
    doc = Document(src, lang)
    segs = doc.extract(**kw)
    if words:
        for s in segs:
            s.out = words.get(strip_tags(s.text), s.text)
    else:
        pseudo_translate(segs)
    return doc, segs, doc.build(dst)


def test_paragraph_is_one_unit_and_cells_stay_apart(report):
    texts = [strip_tags(s.text) for s in Document(report, "ro").extract()]
    assert " ".join(PARA) in texts
    for t in ("Annual report", "Product", "Total price", "Open the box", "Remove the cover", "Visit our website"):
        assert t in texts
    assert not any(re.fullmatch(r"[\d.,]+", t) for t in texts), "bare numbers need no translation"


def test_only_text_changes(report, tmp_path):
    out = tmp_path / "out.pdf"
    doc, segs, st = translate(report, out)
    assert st.failed_pages == [] if hasattr(st, "failed_pages") else True
    t = text_of(out)
    assert "quick" not in t and "1,204.50" in t and "Ănnuăl" in t
    boxes = {0: [b for i, b in doc.boxes.items()] + [b for i, b in doc.placed.items()]}
    a, b = (pdfium.PdfDocument(str(p))[0].render(scale=1).to_numpy().astype(int) for p in (report, out))
    H, W = a.shape[:2]
    mask = np.ones((H, W), bool)
    for x, y, w, h in boxes[0]:
        mask[max(0, int(y * H) - 2):int((y + h) * H) + 3, max(0, int(x * W) - 2):int((x + w) * W) + 3] = False
    assert (np.abs(a - b).max(axis=2)[mask] < 8).mean() > 0.9999


def test_long_translation_stays_in_its_cell(report, tmp_path):
    out = tmp_path / "out.pdf"
    doc, segs, _ = translate(report, out, {"Quantity": "Cantitatea totală livrată clientului"})
    s = next(s for s in segs if strip_tags(s.text) == "Quantity")
    x, y, w, h = doc.placed[s.id]
    assert x * 595.3 >= 72 + 133 and (x + w) * 595.3 <= 72 + 2 * 133.4


def test_links_survive(report, tmp_path):
    out = tmp_path / "out.pdf"
    translate(report, out)
    with pikepdf.open(out) as pdf:
        assert any(str(a.get("/A", {}).get("/URI", "")) == "https://example.com" for a in pdf.pages[0].Annots)


@pytest.mark.parametrize("angle", [90, 180, 270])
def test_rotated_pages(tmp_path, angle):
    src, out = draw(tmp_path / "r.pdf", rotate=angle), tmp_path / "out.pdf"
    _, segs, _ = translate(src, out)
    assert " ".join(PARA) in [strip_tags(s.text) for s in segs]
    with pikepdf.open(out) as pdf:
        assert int(pdf.pages[0].obj.get("/Rotate", 0)) == angle


def test_encrypted_is_reported(tmp_path):
    with pytest.raises(EncryptedPDF):
        Document(draw(tmp_path / "e.pdf", encrypt="secret"), "ro").extract()


def test_unchanged_text_leaves_the_page_alone(report, tmp_path):
    out = tmp_path / "out.pdf"
    doc = Document(report, "ro")
    for s in doc.extract():
        s.out = s.text
    doc.build(out)
    a, b = (pdfium.PdfDocument(str(p))[0].render(scale=1).to_numpy() for p in (report, out))
    assert (a == b).all()


def test_bilingual_edition(report, tmp_path):
    out, bi = tmp_path / "out.pdf", tmp_path / "bi.pdf"
    translate(report, out)
    render.side_by_side(report, out, bi, [0])
    t = text_of(bi)
    assert "Annual report" in t and "Ănnuăl" in t


@pytest.mark.skipif(not ocr.available(), reason="tesseract is not installed")
def test_scan(report, tmp_path):
    from PIL import Image
    im = pdfium.PdfDocument(str(report))[0].render(scale=200 / 72).to_pil().convert("RGB")
    scan, out = tmp_path / "scan.pdf", tmp_path / "out.pdf"
    im.rotate(0.8, Image.BICUBIC, fillcolor="white").save(scan, resolution=200)
    doc = Document(scan, "ro")
    segs = doc.extract(ocr=ocr.make_ocr("en"))
    assert " ".join(PARA) in [strip_tags(s.text) for s in segs]
    pseudo_translate(segs)
    doc.build(out)
    assert "Ănnuăl" in text_of(out)


# -- checks on the model's answers ---------------------------------------
@pytest.mark.parametrize("src,out,lang,bad", [
    ("Total 1,204.50", "Total 1.204,50", "ro", []),
    ("Total 1,204.50", "Total 1.240,50", "ro", ["numbers"]),
    ("A rate of 3.5%", "O rată de 35%", "ro", ["numbers"]),
    ("On 01/25/2016 we paid 10000", "Pe 25.01.2016 am plătit 10 000", "ro", []),
    ("In 2016 100 people", "100 de oameni în 2016", "ro", []),
    ("Pay within 30 days", "Plătiți în termen", "ro", ["numbers"]),
    ("Article 12", "第十二条", "zh", []),
    ("Article 12", "第十三条", "zh", ["numbers"]),
    ("It happened twice", "S-a întâmplat de 2 ori", "ro", []),
    ("<s1>Note</s1> this", "Notă aceasta", "ro", ["tags"]),
    ("Hello", "", "ro", ["empty"]),
])
def test_problems(src, out, lang, bad):
    assert problems(src, out, lang, "en") == bad


def test_repair_tags_restores_a_formula():
    out = repair_tags("where <m1>x²</m1> is <s1>small</s1>", "unde <s1>este mic")
    assert "<m1>x²</m1>" in out and "<s1>" not in out


def test_direction():
    assert (_strong("(مادة"), _strong("(NIST"), _strong("...")) == (1, 2, 0)


def test_page_range():
    assert page_range("1-3, 5", 9) == [0, 1, 2, 4]
    assert page_range("", 2) == [0, 1]
    assert page_range("8-", 9) == [7, 8]


def test_repair_tags_restores_a_bold_lead_in():
    src = "<s1>Status in the U.S. for chapter 3.</s1> Payments made to <s2>foreign</s2> persons may be taxed."
    out = repair_tags(src, "Statutul în S.U.A. pentru capitolul 3. Plățile către persoane <s2>străine</s2> pot fi impozitate.")
    assert out.startswith("<s1>Statutul în S.U.A. pentru capitolul 3.</s1> Plățile") and problems(src, out, "ro", "en") == []
