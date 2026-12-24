"""Scanned pages: recognise, erase the ink, typeset the translation in place."""
from __future__ import annotations

import base64
import logging
import math
import os
import re
import subprocess
from collections import Counter
from functools import lru_cache

import cv2
import numpy as np
import pikepdf
import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFont
from pikepdf import Name

from . import geom
from .fonts import get_face
from .interp import Glyph, Mark, PageContent, Paint, Scope, remove_glyphs
from .layout import PageLayout
from .typeset import PageWriter

log = logging.getLogger(__name__)
DPI = 300
MAX_PX = 4200

STOP = {
    "eng": "the of and to in is that for with was are this be on by from not have".split(),
    "ron": "și de în la cu care este pentru din că nu mai sau prin fi au sunt această".split(),
    "fra": "le la les des et est une pour dans que qui par sur avec pas sont cette".split(),
    "deu": "der die und das ist nicht mit den von zu ein eine für auf werden dem".split(),
    "spa": "el la los de que y en una por con para las del es como más esta".split(),
    "ita": "il di che la per un una sono con non del della gli è nel anche".split(),
    "por": "o de que e do da em um para com não uma os no se na por".split(),
    "nld": "de het een van en in is dat op te zijn met voor niet aan".split(),
    "pol": "w i na z do się nie jest że to o jak przez od dla".split(),
}
CYR = ["rus", "ukr", "bul", "srp"]
HINT = {"en": "eng", "ro": "ron", "ru": "rus", "uk": "ukr", "fr": "fra", "de": "deu", "es": "spa", "it": "ita",
        "pt": "por", "nl": "nld", "pl": "pol", "bg": "bul", "ar": "ara", "zh": "chi_sim", "zh-TW": "chi_tra",
        "ja": "jpn", "ko": "kor", "he": "heb", "hi": "hin", "tr": "tur", "el": "ell", "cs": "ces", "hu": "hun"}


@lru_cache(maxsize=1)
def languages() -> set[str]:
    try:
        r = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=20)
        return {l.strip() for l in r.stdout.splitlines()[1:] if l.strip()}
    except Exception:
        return set()


def available() -> bool:
    return bool(languages() - {"osd"})


class SynthFont:
    """Stands in for the unknown font of a scan."""
    is_math = is_icon = vertical = False
    desc = obj = None
    ascent, descent = 0.9, -0.22

    def __init__(self, family, bold, serif, mono, hz):
        self.name = self.base = f"{family}{'-Bold' if bold else ''}"
        self.bold, self.italic, self.mono, self.serif = bold, False, mono, serif
        self.weight = 700 if bold else 400
        self.seen: dict = {}
        self.synthetic = (family, hz)


def _tesseract(png: bytes, langs: str, psm: int = 3) -> list[dict]:
    env = dict(os.environ, OMP_THREAD_LIMIT="1")
    r = subprocess.run(["tesseract", "stdin", "stdout", "-l", langs, "--psm", str(psm), "--dpi", str(DPI), "tsv"],
                       input=png, capture_output=True, timeout=180, env=env)
    rows = r.stdout.decode("utf-8", "ignore").splitlines()
    out = []
    for line in rows[1:]:
        c = line.split("\t")
        if len(c) >= 12 and c[0] == "5" and c[11].strip():
            out.append({"line": (int(c[2]), int(c[3]), int(c[4])), "x": int(c[6]), "y": int(c[7]), "w": int(c[8]),
                        "h": int(c[9]), "conf": float(c[10]), "t": c[11].strip()})
    return out


def _pick_language(words) -> str | None:
    toks = Counter(re.findall(r"[^\W\d_]+", " ".join(w["t"] for w in words).lower()))
    best = max(STOP, key=lambda l: sum(toks[s] for s in STOP[l]))
    n = sum(toks[s] for s in STOP[best])
    return best if n >= 3 else None


def recognise(gray: np.ndarray, hint: str = "") -> tuple[list[dict], str]:
    have = languages()
    png = cv2.imencode(".png", gray)[1].tobytes()
    want = HINT.get(hint)
    if want in have:
        return _tesseract(png, want), want
    first = "eng" if "eng" in have else sorted(have - {"osd"})[0]
    h, w = gray.shape
    words = _tesseract(png, first)
    good = [x for x in words if x["conf"] > 70 and re.search(r"\w{2}", x["t"])]
    if len(words) and len(good) < 0.55 * len(words):
        # probably another script: compare on the same page
        best = (sum(x["conf"] for x in words) / len(words), words, first)
        for alt in [l for l in ["rus", "ara", "chi_sim", "jpn", "kor", "ell", "heb", "hin"] if l in have]:
            ws = _tesseract(png, alt)
            if ws:
                c = sum(x["conf"] for x in ws) / len(ws)
                if c > best[0] + 5:
                    best = (c, ws, alt)
        if best[2] != first:
            return best[1], best[2]
    lang = _pick_language(words)
    if lang and lang != first and lang in have:
        return _tesseract(png, lang), lang
    return words, first


def _skew(gray: np.ndarray) -> float:
    """Text slope in degrees (positive = rising to the right), searched by projection profile."""
    s = 1000 / max(gray.shape)
    small = cv2.resize(gray, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    ink = (small < min(170, np.percentile(small, 50) - 25)).astype(np.float32)
    if ink.mean() < 0.002 or ink.mean() > 0.4:
        return 0.0
    h, w = ink.shape

    def score(a):
        m = cv2.getRotationMatrix2D((w / 2, h / 2), -a, 1)
        p = cv2.warpAffine(ink, m, (w, h)).sum(1)
        return float(((p[1:] - p[:-1]) ** 2).sum())

    grid = np.arange(-6, 6.01, 0.5)
    a = max(grid, key=score)
    a = max(np.arange(a - 0.5, a + 0.51, 0.1), key=score)
    if score(a) < 1.08 * score(0.0) or abs(a) < 0.15:
        return 0.0
    return float(a)


def is_scan(content: PageContent, layout: PageLayout) -> bool:
    box = content.mediabox
    page = geom.area(box) or 1
    big = [geom.area(m.bbox) for m in content.marks if m.kind == "image"]
    if not big or max(big) < 0.45 * page and sum(big) < 0.7 * page:
        return False
    visible = sum(1 for g in content.glyphs if not g.hidden and g.text.strip())
    return visible < 60


class ScanPage:
    """Layout of one recognised page, in the interface the pipeline expects."""
    _weight = None
    snug = False        # erase exactly the words, for text inside figures
    offset = 0          # where this page's blocks start in the pipeline's numbering

    def __init__(self, path: str, i: int, content: PageContent, hint: str = ""):
        self.page_no = i
        self.old = content
        doc = pdfium.PdfDocument(path)
        try:
            pg = doc[i]
            w, h = pg.get_size()
            self.s = min(DPI / 72, MAX_PX / max(w, h))
            img = pg.render(scale=self.s, may_draw_forms=False).to_numpy()
        finally:
            doc.close()
        img = img[:, :, :3] if img.ndim == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        self.skew = _skew(gray)
        self.shape = gray.shape
        if self.skew:
            H, W = gray.shape
            self.M = cv2.getRotationMatrix2D((W / 2, H / 2), -self.skew, 1)
            fill = [int(v) for v in np.median(img.reshape(-1, 3)[::97], axis=0)]
            img = cv2.warpAffine(img, self.M, (W, H), flags=cv2.INTER_CUBIC, borderValue=fill)
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        self.words, self.lang = recognise(gray, hint)
        self.words = self._plausible(self.words, gray.shape[0])
        self._missed(gray)
        self._basis(content)
        self.png = cv2.imencode(".png", img)[1].tobytes()
        self.blocks = []
        if self.words:
            self.content = self._content(img, gray, content)
            lay = PageLayout(self.content, i)
            self.blocks = lay.blocks
            self.confidence = sum(w["conf"] for w in self.words) / len(self.words)
        else:
            self.confidence = 0.0

    def _missed(self, gray):
        """Words Tesseract skipped inside a paragraph: look again at the inked gaps."""
        dark = gray < np.median(gray[::7, ::7]) - 60
        paras: dict = {}
        for w in self.words:
            paras.setdefault(w["line"][:2], {}).setdefault(w["line"], []).append(w)
        # Tesseract may also start a new paragraph there, so work on whole blocks
        budget = 12
        for lines in paras.values():
            if len(lines) < 3:
                continue
            left = min(w["x"] for ws in lines.values() for w in ws)
            for n, (key, ws) in enumerate(sorted(lines.items())):
                ws.sort(key=lambda w: w["x"])
                y0, y1 = min(w["y"] for w in ws), max(w["y"] + w["h"] for w in ws)
                h = float(np.median([w["h"] for w in ws]))
                gaps = [(left - 2, ws[0]["x"])] + [(a["x"] + a["w"], b["x"]) for a, b in zip(ws, ws[1:])]
                for a, b in gaps:
                    if b - a < 1.6 * h or budget <= 0:
                        continue
                    a, b = max(0, int(a) + 1), int(b) - 1
                    cols = dark[y0:y1, a:b].any(axis=0)
                    if cols.mean() < 0.35:
                        continue
                    budget -= 1
                    crop = cv2.copyMakeBorder(gray[y0:y1, a:b], 20, 20, 20, 20, cv2.BORDER_REPLICATE)
                    for w in _tesseract(cv2.imencode(".png", crop)[1].tobytes(), self.lang, 7):
                        if w["conf"] > 30 and re.search(r"\w", w["t"]) and w["h"] > 6:
                            w.update(line=key, x=w["x"] + a - 20, y=w["y"] + y0 - 20)
                            self.words.append(w)

    @staticmethod
    def _plausible(words, H):
        by: dict = {}
        for w in words:
            by.setdefault(w["line"], []).append(w)
        out = []
        for ws in by.values():
            sure = sum(len(w["t"]) for w in ws if w["conf"] > 70) > 0.6 * sum(len(w["t"]) for w in ws)
            for w in ws:
                if not 6 < w["h"] < 0.2 * H:
                    continue
                real = w["conf"] > 55 or w["conf"] > 25 and re.search(r"[^\W\d_]{2}", w["t"])
                # a doubtful word inside a well-read line is still a word
                inside = sure and w["conf"] > 0 and re.search(r"\w", w["t"]) and w is not ws[0] and w is not ws[-1]
                edge = sure and w["conf"] > 0 and re.search(r"[^\W\d_]{2}", w["t"])
                if real or inside or edge:
                    out.append(w)
        return out

    # pixel (deskewed) -> user space -----------------------------------
    def _basis(self, content):
        x0, y0, x1, y1 = content.mediabox
        r = content.rotate
        t = math.radians(r)
        R = (math.cos(t), math.sin(t))
        D = (math.sin(t), -math.cos(t))
        O = {0: (x0, y1), 90: (x0, y0), 180: (x1, y0), 270: (x1, y1)}.get(r, (x0, y1))
        k = 1 / self.s
        pm = (R[0] * k, R[1] * k, D[0] * k, D[1] * k, O[0], O[1])     # original pixel -> user
        if self.skew:
            a, b, c = self.M[0]
            d, e, f = self.M[1]
            pm = geom.mul(geom.invert((a, d, b, e, c, f)), pm)
        self.pm = pm

    def _content(self, img, gray, old: PageContent) -> PageContent:
        paper = float(np.median(gray[::7, ::7]))
        lines: dict = {}
        for w in self.words:
            lines.setdefault(w["line"], []).append(w)
        # font size from the box height, by the kind of letters it holds
        def est(w):
            t = w["t"]
            up = bool(re.search(r"[A-ZÀ-ÝА-ЯȘȚĂÎbdfhklt\d]", t))
            dn = bool(re.search(r"[gjpqyșțруф,;()]", t))
            return w["h"] / (0.94 if up and dn else 0.72 if up else 0.70 if dn else 0.50)
        rows = []
        for ws in lines.values():
            ws.sort(key=lambda w: w["x"])
            tall = re.compile(r"[A-ZÀ-ÝА-ЯȘȚĂÎbdfhklt\dgjpqyșțруф]")
            v = sorted(est(w) for w in ws if tall.search(w["t"]) for _ in w["t"]) or \
                sorted(est(w) for w in ws if re.search(r"\w", w["t"]))
            if not v:
                continue
            fs = v[len(v) // 2]
            base = sorted(w["y"] + w["h"] - (0.22 * fs if re.search(r"[gjpqyșțруф,;()]", w["t"]) else 0) for w in ws)
            # a straight baseline fitted to the words
            rows.append({"ws": ws, "fs": fs, "y": base[len(base) // 2]})
        # snap sizes to the most common ones
        left = list(rows)
        while left:
            def near(r):
                return [q for q in left if abs(q["fs"] / r["fs"] - 1) < 0.075]
            top = max(left, key=lambda r: sum(len(w["t"]) for q in near(r) for w in q["ws"]))
            grp = near(top)
            v = sorted(q["fs"] for q in grp for w in q["ws"] for _ in w["t"])
            f = v[len(v) // 2]
            left = [q for q in left if not any(q is g for g in grp)]
            for q in grp:
                q["fs"] = f

        # stroke weight relative to size
        ink = (gray < paper - 60).astype(np.uint8) if paper > 120 else (gray > paper + 60).astype(np.uint8)
        self._local_ink(gray, ink, paper, lines.values())
        self.ink = ink
        fam, serif, mono, hz, weight = self._family(rows, ink)
        edge = cv2.morphologyEx(ink, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8), borderValue=0)
        for r in rows:
            first = r["ws"][0]
            box = ink[first["y"]:first["y"] + first["h"], first["x"]:first["x"] + first["w"]]
            if len(first["t"]) == 1 and len(r["ws"]) > 1 and first["w"] < 0.62 * r["fs"] and box.mean() > 0.68 \
                    and 0.75 < first["w"] / first["h"] < 1.33 and first["t"] not in "■▪":
                first["t"] = "•"
            for w in r["ws"]:
                sl = np.s_[w["y"]:w["y"] + w["h"], w["x"]:w["x"] + w["w"]]
                per = int(edge[sl].sum())
                w["stroke"] = float(ink[sl].sum()) / per if per > 20 and re.search(r"\w", w["t"]) else 0.0
        # part of the thickness is ink spread, the same at every size
        thick = [w["stroke"] for r in rows for w in r["ws"] if w["stroke"] for _ in w["t"]]
        spread = 0.4 * float(np.median(thick)) if thick else 0.0
        for r in rows:
            for w in r["ws"]:
                w["stroke"] = max(0.0, w["stroke"] - spread) / r["fs"]
        med = [w["stroke"] for r in rows for w in r["ws"] if w["stroke"] for _ in w["t"]]
        norm = float(np.median(med)) if med else 0.04
        fonts = {b: SynthFont(fam, b, serif, mono, hz) for b in (False, True)}

        para: dict = {}
        for r in rows:
            r["bold"] = self._bold(r, norm, weight, fam, ink)
            para.setdefault(r["ws"][0]["line"][:2], []).append(r)
        for rs in para.values() if not self.snug else ():
            if weight == 400 and not all(r["bold"] for r in rs):      # one line inside a normal paragraph is noise
                for r in rs:
                    r["bold"] = r["heavy"] > 1.5
        glyphs, paints = [], {}
        pm = self.pm
        scope = Scope(old.root.owner, [], old.root.resources)
        order = 0
        for r in sorted(rows, key=lambda r: r["ws"][0]["line"]):
            bold = r["bold"]
            face = get_face(fam, 700 if bold else 400)
            key = self._paint(img, ink, r["ws"], paints)
            order += 1
            for w in r["ws"]:
                adv = [face.width(c) or 0.5 for c in w["t"]]
                k = w["w"] / max(sum(adv), 0.01)
                x = float(w["x"])
                fs = r["fs"]
                for c, a in zip(w["t"], adv):
                    # em box: +x right, +y up (pixels grow downwards)
                    m = geom.mul((fs, 0, 0, -fs, x, r["y"]), pm)
                    glyphs.append(Glyph(c, b"", fonts[bold], 1.0, m, a * k / fs, key, order, scope, -1, 0, 0, 0.0,
                                        False, old.mediabox))
                    x += a * k
                glyphs.append(Glyph(" ", b"", fonts[bold], 1.0, geom.mul((fs, 0, 0, -fs, x, r["y"]), pm), 0.25, key,
                                    order, scope, -1, 0, 0, 0.0, False, old.mediabox))
        return PageContent(glyphs, self._marks(ink), paints, scope, old.mediabox, old.rotate)

    def _bold(self, r, norm, weight, fam, ink) -> bool:
        heavy = self._heavy(r, norm)
        if not self.snug:
            return heavy or weight == 700
        if self._weight is None:        # one figure is normally lettered in one weight
            self._weight = self._black(self.words, fam, ink)
        q = self._black(r["ws"], fam, ink)
        return q > (0.25 if self._weight > 0.5 else 0.9)

    @staticmethod
    def _black(ws, fam, ink) -> float:
        """Amount of ink between the regular (0) and the bold (1) cut of the design."""
        a, b = (sum(_cover(w, get_face(fam, k)) for w in ws) for k in (400, 700))
        c = sum(int((ink[w["y"]:w["y"] + w["h"], w["x"]:w["x"] + w["w"]] > 0).sum()) for w in ws)
        return (c - a) / max(1.0, b - a)

    @staticmethod
    def _heavy(r, norm):
        v = [w["stroke"] for w in r["ws"] if w["stroke"] for _ in w["t"]]
        r["heavy"] = float(np.median(v)) / norm if v else 0.0
        return r["heavy"] > 1.24

    @staticmethod
    def _local_ink(gray, ink, paper, lines):
        """Text on a coloured or dark patch: separate it from that patch, not from the paper."""
        H, W = gray.shape
        for ws in lines:
            h = max(w["h"] for w in ws)
            x0, x1 = max(0, min(w["x"] for w in ws) - h // 4), min(W, max(w["x"] + w["w"] for w in ws) + h // 4)
            y0, y1 = max(0, min(w["y"] for w in ws) - h // 5), min(H, max(w["y"] + w["h"] for w in ws) + h // 5)
            roi = gray[y0:y1, x0:x1].astype(np.int16)
            if roi.size < 50:
                continue
            bg = float(np.median(np.concatenate([roi[0], roi[-1], roi[:, 0], roi[:, -1]])))
            if abs(bg - paper) > 25:
                d = np.abs(roi - bg)
                ink[y0:y1, x0:x1] = d > max(30, 0.45 * np.percentile(d, 98))

    def _family(self, rows, ink):
        """Set sample words in a few designs and keep the one that covers the printed letters best."""
        ws = [(w, r["fs"]) for r in rows for w in r["ws"] if w["conf"] > 80 and w["t"].isalpha() and len(w["t"]) >= 4]
        ws = sorted(ws, key=lambda q: -len(q[0]["t"]) * (q[0]["h"] ** 0.5))[:200:max(1, min(len(ws), 200) // 14)]
        if len(ws) < 3:
            return "Arimo", False, False, 1.0, 400
        best = None
        for fam, serif, mono in (("Tinos", True, False), ("Arimo", False, False), ("Carlito", False, False),
                                 ("Cousine", False, True), ("Caladea", True, False), ("Open Sans", False, False)):
            for weight in (400, 700):
                face = get_face(fam, weight)
                sc = float(np.mean([_overlap(w, face, ink) for w, _ in ws]))
                if best is None or sc > best[0]:
                    best = (sc, fam, serif, mono, weight, face)
        _, fam, serif, mono, weight, face = best
        q = float(np.median([w["w"] / fs / sum(face.width(c) or 0.5 for c in w["t"]) for w, fs in ws]))
        # printed ink spreads, so on scans boldness is only judged against the rest of the page
        return fam, serif, mono, min(1.12, max(0.85, q)), weight if self.snug else 400

    def _paint(self, img, ink, ws, paints):
        px = []
        for w in ws[:12]:
            sl = np.s_[w["y"]:w["y"] + w["h"], w["x"]:w["x"] + w["w"]]
            core = cv2.erode(ink[sl], np.ones((2, 2), np.uint8)) > 0
            v = img[sl][core]
            if len(v):
                px.append(np.median(v, axis=0))
        c = np.median(np.array(px), axis=0)[::-1] / 255 if px else np.zeros(3)
        if c.max() < 0.22:
            c = np.zeros(3)
        c = tuple(float(round(round(float(v) * 16) / 16, 3)) for v in c)
        p = Paint((("rg", c), None), (("RG", c), None), 0, 1.0, 1.0, 1.0)
        paints.setdefault(p.key, p)
        return p.key

    def _marks(self, ink):
        """Ruling lines and pictures, so text does not grow over them."""
        marks = []
        free = ink.copy()
        for w in self.words:
            free[max(0, w["y"] - 2):w["y"] + w["h"] + 3, max(0, w["x"] - 2):w["x"] + w["w"] + 3] = 0
        L = int(self.s * 40)

        def add(kind, x, y, w, h):
            bb = geom.rect_bbox(self.pm, x, y, x + w, y + h)
            if kind == "rule":
                cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
                bb = (bb[0], cy - 0.3, bb[2], cy + 0.3) if bb[2] - bb[0] > bb[3] - bb[1] else (cx - 0.3, bb[1], cx + 0.3, bb[3])
            marks.append(Mark(kind, bb, 0, True, False))

        for k in ((L, 1), (1, L)):
            m = cv2.morphologyEx(free, cv2.MORPH_OPEN, np.ones((k[1], k[0]), np.uint8))
            n, _, st, _ = cv2.connectedComponentsWithStats(m)
            for x, y, w, h, a in st[1:200]:
                if min(w, h) < 3 * self.s:
                    add("rule", x, y, w, h)
        blob = cv2.morphologyEx(cv2.morphologyEx(free, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)),
                                cv2.MORPH_CLOSE, np.ones((int(3 * self.s),) * 2, np.uint8))
        n, _, st, _ = cv2.connectedComponentsWithStats(blob)
        H, W = ink.shape
        for x, y, w, h, a in st[1:400]:
            if w > 6 * self.s and h > 6 * self.s and w * h < 0.5 * W * H:
                add("image", x, y, w, h)
        return marks

    # ------------------------------------------------------------------
    def jpeg(self, size: int = 1500) -> str:
        """Page picture for the translator, base64."""
        im = cv2.imdecode(np.frombuffer(self.png, np.uint8), cv2.IMREAD_COLOR)
        k = size / max(im.shape[:2])
        if k < 1:
            im = cv2.resize(im, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        return base64.b64encode(cv2.imencode(".jpg", im, [cv2.IMWRITE_JPEG_QUALITY, 72])[1].tobytes()).decode()

    def build(self, doc, i, tr, src, ts):
        from .pipeline import _display_box, _same, harmonise
        page = doc.pdf.pages[i]
        todo = []
        for j, b in enumerate(self.blocks):
            sid = doc.by_block.get((i, j + self.offset))
            t = tr.get(sid) if sid is not None else None
            if not t or _same(t, src[sid]):
                continue
            w = ts.words(b, t)
            if w:
                todo.append((b, w, ts.fit(b, w)))
        if not todo:
            return
        todo = harmonise(ts, todo)
        ghosts = {id(g) for g in self.old.glyphs if g.hidden and self.old.paints[g.paint].rmode == 3} if not self.snug else ()
        self.content.root = self.old.root
        if self.snug:       # the page has been rewritten since: start from its current resources
            self.content.root = Scope(self.old.root.owner, [], page.obj.get("/Resources", self.old.root.resources))
        wr = PageWriter(ts, page, self.content)
        wr.columns = self.blocks
        self._erase(doc.pdf, wr, [b for b, _, _ in todo])
        index = {id(b): j for j, b in enumerate(self.blocks)}
        for b, w, f in todo:
            placed = wr.draw(b, f)
            if placed:
                doc.placed[doc.by_block[(i, index[id(b)] + self.offset)]] = _display_box(b, self.old.mediabox, self.old.rotate, placed)
            doc.stats.translated += 1
            doc.stats.scales.append(round(f.scale, 3))
            doc.stats.min_scale = min(doc.stats.min_scale, f.scale)
            doc.stats.shrunk += f.scale < 0.9
        if ghosts:
            remove_glyphs(doc.pdf, page, self.old, ghosts)
        wr.commit()

    def _erase(self, pdf, wr: PageWriter, blocks):
        img = cv2.imdecode(np.frombuffer(self.png, np.uint8), cv2.IMREAD_COLOR)
        inv = geom.invert(self.pm)
        H, W = img.shape[:2]
        ink = self.ink
        for b in blocks:
            t = math.radians(b.angle)
            co, si = math.cos(t), math.sin(t)
            for ln in b.lines:
                fs = ln.fs
                quad = [(ln.x0 - 0.12 * fs, ln.y - 0.3 * fs), (ln.x1 + 0.12 * fs, ln.y + 0.98 * fs)]
                pts = [geom.apply(inv, x * co - y * si, x * si + y * co) for x, y in quad]
                x0, x1 = sorted((pts[0][0], pts[1][0]))
                y0, y1 = sorted((pts[0][1], pts[1][1]))
                x0, y0, x1, y1 = max(0, int(x0)), max(0, int(y0)), min(W, int(x1) + 1), min(H, int(y1) + 1)
                if x1 - x0 < 2 or y1 - y0 < 2:
                    continue
                if self.snug:
                    ws = [w for w in self.words if x0 <= w["x"] + w["w"] / 2 <= x1 and y0 <= w["y"] + w["h"] / 2 <= y1]
                    if ws:
                        x0, x1 = max(0, min(w["x"] for w in ws) - 2), min(W, max(w["x"] + w["w"] for w in ws) + 3)
                        y0, y1 = max(0, min(w["y"] for w in ws) - 2), min(H, max(w["y"] + w["h"] for w in ws) + 3)
                else:
                    y0, y1 = self._trim(ln, inv, co, si, ink, x0, y0, x1, y1)
                roi = img[y0:y1, x0:x1]
                mask = cv2.dilate(ink[y0:y1, x0:x1], np.ones((5, 5), np.uint8))
                bg = roi[mask == 0]
                if len(bg) < 20:
                    bg = roi.reshape(-1, 3)
                med = np.median(bg, axis=0)
                if np.percentile(np.abs(bg.astype(np.int16) - med).max(axis=1), 90) < 14:
                    c = tuple(float(round(v / 255, 3)) for v in med[::-1])
                    wr.op("rg", *c)
                    q = [geom.apply(self.pm, *p) for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
                    wr.op("m", *map(float, q[0]))
                    for p in q[1:]:
                        wr.op("l", *map(float, p))
                    wr.op("f")
                else:       # textured background: fill the letters from their surroundings
                    clean = cv2.inpaint(roi, mask, 4, cv2.INPAINT_TELEA)
                    data = cv2.imencode(".jpg", clean, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes()
                    im = pdf.make_stream(data)
                    im["/Type"], im["/Subtype"] = Name.XObject, Name.Image
                    im["/Width"], im["/Height"] = x1 - x0, y1 - y0
                    im["/ColorSpace"], im["/BitsPerComponent"], im["/Filter"] = Name.DeviceRGB, 8, Name.DCTDecode
                    nm = wr._resource("/XObject", "TrI", im, (x0, y0, b.id, id(ln)))
                    m = geom.mul((x1 - x0, 0, 0, -(y1 - y0), x0, y1), self.pm)
                    wr.op("q")
                    wr.op("cm", *map(float, m))
                    wr.op("Do", nm)
                    wr.op("Q")
        wr._paint = None

    def _trim(self, ln, inv, co, si, ink, x0, y0, x1, y1):
        """Avoid clipping neighbours: pull the box edges to the nearest blank rows."""
        base = geom.apply(inv, ln.x0 * co - ln.y * si, ln.x0 * si + ln.y * co)[1]
        px = abs(ln.fs * self.s)
        prof = ink[y0:y1, x0:x1].sum(axis=1)
        top, bot = y0, y1
        hi = int(base - 0.68 * px)
        for y in range(min(hi, y1 - 1), y0 - 1, -1):
            if prof[y - y0] == 0:
                top = y
                break
        lo = int(base + 0.06 * px)
        for y in range(max(lo, y0), y1):
            if prof[y - y0] == 0:
                bot = y + 1
                break
        return max(0, top - 2), min(ink.shape[0], bot + 2)


def _set(w: dict, face) -> np.ndarray | None:
    """The word set in `face`, stretched to its printed box."""
    f = _pil(str(face.path))
    x0, y0, x1, y1 = f.getbbox(w["t"])
    if x1 <= x0 or y1 <= y0:
        return None
    im = Image.new("L", (x1 - x0, y1 - y0))
    ImageDraw.Draw(im).text((-x0, -y0), w["t"], 255, font=f)
    return np.asarray(im.resize((w["w"], w["h"]), Image.BOX)) > 127


def _cover(w: dict, face) -> int:
    a = _set(w, face)
    return 0 if a is None else int(a.sum())


def _overlap(w: dict, face, ink: np.ndarray) -> float:
    """Dice score between a printed word and the same word set in `face`."""
    a = _set(w, face)
    b = ink[w["y"]:w["y"] + w["h"], w["x"]:w["x"] + w["w"]] > 0
    if a is None or a.shape != b.shape:
        return 0.0
    return 2 * float((a & b).sum()) / max(1, int(a.sum()) + int(b.sum()))


@lru_cache(maxsize=16)
def _pil(path: str):
    return ImageFont.truetype(path, 80)


def _flatten(c: np.ndarray) -> np.ndarray:
    """Even out coloured patches and take away frames, so only the lettering is left."""
    bg = cv2.GaussianBlur(cv2.morphologyEx(c, cv2.MORPH_CLOSE, np.ones((31, 31), np.uint8)), (0, 0), 8)
    c = np.clip(c.astype(np.float32) / np.maximum(bg, 1) * 255, 0, 255).astype(np.uint8)
    ink = (c < 200).astype(np.uint8)
    lines = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((1, 90), np.uint8)) | \
        cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((90, 1), np.uint8))
    c[cv2.dilate(lines, np.ones((5, 5), np.uint8)) > 0] = 255
    return c


def _shrink(w: dict, c: np.ndarray) -> None:
    """Pull a word box to the rows that hold its letters."""
    rows = (c[w["y"]:w["y"] + w["h"], w["x"]:w["x"] + w["w"]] < 170).sum(axis=1)
    if not rows.any():
        return
    a = b = int(rows.argmax())
    gap = max(2, int(0.16 * w["h"]))
    while a > 0 and rows[max(0, a - gap):a].any():
        a -= 1
    while b < len(rows) - 1 and rows[b + 1:b + 1 + gap].any():
        b += 1
    w["y"], w["h"] = w["y"] + a, b - a + 1


class FigureText(ScanPage):
    """Words inside the pictures of an ordinary page."""
    snug = True
    offset = 100_000

    def __init__(self, path: str, i: int, content: PageContent, regions, hint: str = ""):
        self.page_no, self.old, self.skew = i, content, 0.0
        self.blocks, self.confidence = [], 0.0
        doc = pdfium.PdfDocument(path)
        try:
            pg = doc[i]
            w, h = pg.get_size()
            self.s = min(DPI / 72, MAX_PX / max(w, h))
            img = pg.render(scale=self.s, may_draw_forms=False).to_numpy()
        finally:
            doc.close()
        img = img[:, :, :3] if img.ndim == 3 else cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        self.shape = gray.shape
        self._basis(content)
        inv = geom.invert(self.pm)
        self.lang = HINT.get(hint) if HINT.get(hint) in languages() else "eng"
        real = [g for g in content.glyphs if not g.hidden and g.text.strip()]
        taken = np.zeros(gray.shape, bool)
        for g in real:
            x, y = geom.apply(inv, g.m[4], g.m[5])
            k = abs(g.m[3]) * self.s or 8
            taken[max(0, int(y - k)):int(y + 1), max(0, int(x)):int(x + k / 2) + 1] = True
        self.words = []
        for n, r in enumerate(regions):
            x0, y0, x1, y1 = (int(v) for v in geom.rect_bbox(inv, *r))
            x0, y0, x1, y1 = max(0, x0), max(0, y0), min(gray.shape[1], x1), min(gray.shape[0], y1)
            if x1 - x0 < 40 or y1 - y0 < 25:
                continue
            crop = _flatten(gray[y0:y1, x0:x1])
            got = [w for w in _tesseract(cv2.imencode(".png", crop)[1].tobytes(), self.lang, 11) if re.search(r"[\w&+]", w["t"])]
            for w in got:
                _shrink(w, crop)
            by: dict = {}
            for w in got:
                w.update(x=w["x"] + x0, y=w["y"] + y0, line=(1000 + n, *w["line"]))
                by.setdefault(w["line"], []).append(w)
            keep, lost = [], 0
            for ws in by.values():
                if sum(c.isalpha() for w in ws for c in w["t"]) < 3:
                    continue
                ln = self._sure(ws)
                if ln and self._flat(gray, ln) and \
                        max(taken[w["y"]:w["y"] + w["h"], w["x"]:w["x"] + w["w"]].mean() for w in ln) < 0.1:
                    keep.append(ln)
                else:
                    lost += 1
            if lost <= 0.35 * (len(keep) + lost):      # a half-translated picture is worse than an untouched one
                self.words += [w for ln in keep for w in ln]
        if not self.words:
            return
        self.png = cv2.imencode(".png", img)[1].tobytes()
        self.content = self._content(img, gray, content)
        self.blocks = PageLayout(self.content, i, labels=True).blocks
        self.confidence = sum(w["conf"] for w in self.words) / len(self.words)
        for b in self.blocks:
            self._room(b, gray, inv)

    @staticmethod
    def _sure(ws) -> list:
        """The words of a label without the arrows and borders read as letters; empty when the label itself is unclear."""
        good = [w for w in ws if w["conf"] > 78 and re.search(r"[^\W\d_]{2}|\d", w["t"])]
        if not good:
            return []
        h = float(np.median([w["h"] for w in good]))
        a, b = min(w["x"] for w in good), max(w["x"] + w["w"] for w in good)
        out = []
        for w in ws:
            inside = a <= w["x"] and w["x"] + w["w"] <= b
            fits = 0.4 * h < w["h"] < 1.75 * h
            if inside and fits and w["conf"] > 70:
                out.append(w)
            elif inside or w["t"] == "&" or sum(c.isalpha() for c in w["t"]) >= 3:
                return []
        letters = sum(c.isalpha() for w in out for c in w["t"])
        if len(out) == 1 and letters < 4 and out[0]["t"].islower():
            return []       # the tail of a word cut by a line
        return out if letters >= 3 and all(9 < w["h"] < 400 for w in out) else []

    @staticmethod
    def _flat(gray, ws) -> bool:
        """Lettering on an even ground (a diagram), as opposed to a sign in a photograph."""
        h = max(w["h"] for w in ws)
        x0, x1 = max(0, min(w["x"] for w in ws) - h // 4), max(w["x"] + w["w"] for w in ws) + h // 4
        y0, y1 = max(0, min(w["y"] for w in ws) - h // 6), max(w["y"] + w["h"] for w in ws) + h // 6
        roi = gray[y0:y1, x0:x1].astype(np.int16)
        near = np.abs(roi - np.median(roi))
        ground = near[near < 60]
        return ground.size > 0.5 * roi.size and float(np.percentile(ground, 75)) < 12

    def _room(self, b, gray, inv):
        """Free width around a label: up to the next edge or drawing."""
        if b.angle:
            return
        a = geom.apply(inv, b.x0, max(l.y for l in b.lines) + 0.5 * b.fs)
        c = geom.apply(inv, max(l.x1 for l in b.lines), min(l.y for l in b.lines))
        x0, x1 = sorted((int(a[0]), int(c[0])))
        y0, y1 = sorted((int(a[1]), int(c[1])))
        band = gray[max(0, y0):y1 + 1].astype(np.int16)
        if not band.size:
            return
        bg = np.median(band[:, max(0, x0 - 6):x0 - 1]) if x0 > 6 else 255
        busy = (np.abs(band - bg) > 28).any(axis=0)
        l, r = x0 - 3, x1 + 3
        while l > 0 and not busy[l]:
            l -= 1
        while r < len(busy) - 1 and not busy[r]:
            r += 1
        pad = 0.25 * b.fs
        u0, u1 = geom.apply(self.pm, l, y0)[0] + pad, geom.apply(self.pm, r, y0)[0] - pad
        lft, rgt = b.x0 - u0, u1 - max(l.x1 for l in b.lines)
        b.limit_l, b.limit_r = min(b.x0, u0), max(b.x1, u1)
        if lft > 0 and rgt > 0 and abs(lft - rgt) < max(0.6 * b.fs, 0.15 * (lft + rgt)):
            b.align = "center"


def figures(doc, i, content, layout, hint=""):
    """Recognise text in the pictures of page `i`; None when there is nothing."""
    if not available():
        return None
    page = geom.area(content.mediabox) or 1
    # small pictures are logos and buttons: they stay as they are
    regions = [m.bbox for m in content.marks if m.kind == "image" and m.bbox[2] - m.bbox[0] > 110 and m.bbox[3] - m.bbox[1] > 75
               and geom.area(m.bbox) < 0.95 * page]
    if not regions:
        return None
    f = FigureText(str(doc.path), i, content, regions[:12], hint)
    return f if f.blocks else None


def make_ocr(hint: str = ""):
    """OCR hook for Document.extract."""
    state = {"hint": hint}

    def run(doc, i, content, layout):
        if not available() or not is_scan(content, layout):
            return None
        sp = ScanPage(str(doc.path), i, content, state["hint"])
        if not sp.blocks:
            return None
        back = {v: k for k, v in HINT.items()}
        if sp.confidence > 80 and not state["hint"]:
            state["hint"] = back.get(sp.lang, "")
        return sp
    return run
