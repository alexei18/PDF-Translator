"""Page pictures, the bilingual edition and the visual check."""
from __future__ import annotations

import io
import threading
from pathlib import Path

import numpy as np
import pikepdf
import pypdfium2 as pdfium

_lock = threading.Lock()        # PDFium is not thread safe


def page_image(path, i: int, width: int) -> bytes:
    with _lock:
        doc = pdfium.PdfDocument(str(path))
        try:
            page = doc[i]
            w, h = page.get_size()
            scale = min(width / max(w, 1), 4000 / max(h, 1), 6)
            img = page.render(scale=scale, may_draw_forms=True).to_pil().convert("RGB")
        finally:
            doc.close()
    buf = io.BytesIO()
    img.save(buf, "WEBP", quality=84, method=3)
    return buf.getvalue()


def _big(o) -> bool:
    x0, y0, x1, y1 = o.get_bounds()
    return x1 - x0 > 110 and y1 - y0 > 75


def inspect(path) -> dict:
    """Quick facts about an upload, without the full analysis."""
    with _lock:
        doc = pdfium.PdfDocument(str(path))
        try:
            n = len(doc)
            sizes, chars, empty = [], 0, 0
            step = max(1, n // 60)
            for i in range(n):
                w, h = doc.get_page_size(i)
                sizes.append([round(w, 1), round(h, 1)])
            images = False
            for i in range(0, n, step):
                tp = doc[i].get_textpage()
                c = tp.count_chars()
                chars += c
                empty += c < 40
                if not images and c >= 40:
                    images = any(_big(o) for o in doc[i].get_objects([pdfium.raw.FPDF_PAGEOBJ_IMAGE], max_depth=4))
            seen = len(range(0, n, step))
        finally:
            doc.close()
    return {"pages": n, "sizes": sizes, "chars": int(chars * n / max(seen, 1)), "scanned": empty > 0.5 * seen, "images": images}


def side_by_side(original, translated, out, pages: list[int]) -> None:
    """Original on the left, translation on the right."""
    a, b = pikepdf.open(original), pikepdf.open(translated)
    dst = pikepdf.new()
    for i in pages:
        def dims(pdf):
            p = pdf.pages[i]
            box = [float(v) for v in p.cropbox]
            w, h = abs(box[2] - box[0]), abs(box[3] - box[1])
            return (h, w) if int(p.obj.get("/Rotate", 0) or 0) % 180 else (w, h)
        w, h = dims(a)
        page = dst.add_blank_page(page_size=(2 * w, h))
        page.add_overlay(a.pages[i], pikepdf.Rectangle(0, 0, w, h))
        page.add_overlay(b.pages[i], pikepdf.Rectangle(w, 0, 2 * w, h))
        page.contents_add(pikepdf.Stream(dst, f"q 0.75 G 0.5 w {w:.2f} 0 m {w:.2f} {h:.2f} l S Q".encode()))
    dst.save(out, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)


def untouched(original, translated, boxes: dict[int, list], pages: list[int], limit: int = 24) -> float | None:
    """Share of the area outside the translated text that is pixel-identical to the original."""
    step = max(1, len(pages) // limit)
    same = total = 0
    with _lock:
        a, b = pdfium.PdfDocument(str(original)), pdfium.PdfDocument(str(translated))
        try:
            for i in pages[::step]:
                x, y = (d[i].render(scale=1.0, grayscale=True, may_draw_forms=False).to_numpy().squeeze().astype(np.int16)
                        for d in (a, b))
                if x.shape != y.shape:
                    continue
                h, w = x.shape
                keep = np.ones((h, w), bool)
                for bx, by, bw, bh in boxes.get(i, []):
                    keep[max(0, int(by * h) - 4):int((by + bh) * h) + 5, max(0, int(bx * w) - 4):int((bx + bw) * w) + 5] = False
                same += int((np.abs(x - y)[keep] < 24).sum())
                total += int(keep.sum())
        finally:
            a.close()
            b.close()
    return round(100 * same / total, 2) if total else None
