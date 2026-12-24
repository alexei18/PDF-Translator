"""End-to-end: PDF in, translated PDF out."""
from __future__ import annotations

import logging
import math
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pikepdf
from pikepdf import Array, Dictionary, Name

from . import geom
from .fonts import Matcher
from .interp import FontCache, Interpreter, hidden_ocgs, remove_glyphs
from .layout import Block, PageLayout, needs_translation
from .typeset import PageWriter, Typesetter, parse_tags

log = logging.getLogger(__name__)


@dataclass
class Segment:
    """One translatable unit."""
    id: int
    page: int
    text: str               # tagged source
    kind: str = "para"      # para | head | label | outline
    max_chars: int = 0      # soft limit, 0 = none
    out: str | None = None
    scan: bool = False      # recognised from an image


@dataclass
class Stats:
    pages: int = 0
    segments: int = 0
    translated: int = 0
    kept: int = 0
    shrunk: int = 0
    min_scale: float = 1.0
    scales: list = field(default_factory=list)
    scanned_pages: list = field(default_factory=list)
    chars: int = 0


class EncryptedPDF(ValueError):
    pass


def open_pdf(path) -> pikepdf.Pdf:
    try:
        return pikepdf.open(path)
    except pikepdf.PasswordError as e:
        raise EncryptedPDF("password") from e


def page_links(page) -> list:
    out = []
    try:
        for i, a in enumerate(page.obj.get("/Annots", [])):
            if a.get("/Subtype") == "/Link" and "/Rect" in a:
                r = [float(v) for v in a["/Rect"]]
                out.append((i, (min(r[0], r[2]), min(r[1], r[3]), max(r[0], r[2]), max(r[1], r[3]))))
    except Exception as e:
        log.debug("links: %s", e)
    return out


class Document:
    def __init__(self, path, lang: str, pages: list[int] | None = None):
        self.path = Path(path)
        self.pdf = open_pdf(path)
        self.lang = lang
        self.fonts = FontCache()
        self.off = hidden_ocgs(self.pdf)
        self.pages = pages if pages is not None else list(range(len(self.pdf.pages)))
        self.segments: list[Segment] = []
        self.by_block: dict[tuple[int, int], int] = {}
        self.outline: list = []
        self.stats = Stats(pages=len(self.pages))
        self.matcher = Matcher(lambda: [f for f in self.fonts._by_id.values() if f])
        self.figures: dict[int, object] = {}    # page -> text found in its pictures
        self.scans: dict[int, object] = {}      # page -> OCR layout
        self.placed: dict[int, tuple] = {}      # the same for the translation
        self.boxes: dict[int, tuple] = {}       # segment -> (x, y, w, h), fractions of the page as displayed

    # -- phase 1 -------------------------------------------------------
    def analyse(self, i: int):
        page = self.pdf.pages[i]
        content = Interpreter(self.fonts, self.off).run(page)
        return page, content, PageLayout(content, i, page_links(page))

    def extract(self, progress: Callable[[int, int], None] | None = None, ocr=None, figures=None) -> list[Segment]:
        n = 0
        for k, i in enumerate(self.pages):
            try:
                page, content, lay = self.analyse(i)
            except Exception:
                log.exception("page %d could not be analysed; it is kept as is", i + 1)
                continue
            blocks = lay.blocks
            if ocr is not None:
                scan = ocr(self, i, content, lay)
                if scan is not None:
                    self.scans[i] = scan
                    self.stats.scanned_pages.append(i + 1)
                    blocks = scan.blocks
            numbered = list(enumerate(blocks))
            if figures is not None and i not in self.scans:
                try:
                    fig = figures(self, i, content, lay)
                except Exception:
                    log.exception("pictures of page %d", i + 1)
                    fig = None
                if fig is not None:
                    self.figures[i] = fig
                    numbered += [(fig.offset + j, b) for j, b in enumerate(fig.blocks)]
            sizes = defaultdict(float)
            for b in blocks:
                sizes[round(b.fs)] += len(b.source)
            body = max(sizes, key=sizes.get) if sizes else 10
            for j, b in numbered:
                if not needs_translation(b):
                    continue
                kind = "para"
                if len(b.lines) == 1:
                    kind = "head" if b.fs > 1.12 * body or (b.base and b.base.bold) else "label"
                self.segments.append(Segment(n, i, b.source, kind, self._budget(b), scan=i in self.scans or j >= 100_000))
                self.by_block[(i, j)] = n
                self.boxes[n] = _display_box(b, content.mediabox, content.rotate)
                n += 1
            if progress:
                progress(k + 1, len(self.pages))
        self._outline(n)
        self.stats.segments = len(self.segments)
        self.stats.chars = sum(len(s.text) for s in self.segments)
        return self.segments

    @staticmethod
    def _budget(b: Block) -> int:
        """Characters that fit without visible shrinking, for tight places only."""
        if len(b.lines) > 1:
            return 0
        w = b.x1 - b.x0
        room = b.limit_r - b.x0 if b.align == "left" else (b.limit_r - b.limit_l if b.align == "center" else b.x1 - b.limit_l)
        n = len(b.plain)
        fit = int(n * room / max(w, 1) / 0.9)
        return fit if fit < 1.45 * n + 4 else 0

    def _outline(self, n: int):
        try:
            with self.pdf.open_outline() as ol:
                def walk(items):
                    for it in items:
                        if it.title and any(c.isalpha() for c in it.title):
                            self.outline.append(it.title)
                        walk(it.children)
                walk(ol.root)
        except Exception as e:
            log.debug("outline: %s", e)
            self.outline = []
        for t in self.outline:
            self.segments.append(Segment(n, -1, t.replace("<", "‹").replace(">", "›"), "outline"))
            n += 1

    # -- phase 2 -------------------------------------------------------
    def prepare(self) -> None:
        """Decide fonts once every translation is known."""
        self.tr = {s.id: s.out for s in self.segments if s.out}
        self.src = {s.id: s.text for s in self.segments}
        self.ts = Typesetter(self.pdf, self.matcher, self.lang)
        self.layouts = getattr(self, "layouts", {})
        small = len(self.pages) <= 40
        need: dict = defaultdict(set)
        fobj: dict = {}
        for i in self.pages:
            if not any(k[0] == i for k in self.by_block):
                continue
            if i in self.scans:
                self.layouts[i] = (None, None, self.scans[i])
                continue
            a = self.layouts.get(i) or self.analyse(i)
            if small:
                self.layouts[i] = a
            for j, b in enumerate(a[2].blocks):
                t = self.tr.get(self.by_block.get((i, j), -1))
                if not t:
                    continue
                for chunk, tag in parse_tags(t, b.tags):
                    if tag and tag[0] == "m":
                        continue
                    f = (b.tags[tag] if tag else b.base).font
                    fobj[id(f)] = f
                    need[id(f)].update(chunk)
        self.ts.decide_fonts({fobj[k]: v for k, v in need.items()})

    def tight(self, below: float = 0.8, limit: int = 60) -> list[tuple[int, str, str, int]]:
        """Segments that would need visible shrinking: (id, source, translation, characters that fit)."""
        out = []
        for i in self.pages:
            a = self.layouts.get(i)
            if a is None:
                continue
            for j, b in enumerate(a[2].blocks):
                sid = self.by_block.get((i, j))
                t = self.tr.get(sid)
                if not t or _same(t, self.src[sid]):
                    continue
                w = self.ts.words(b, t)
                f = self.ts.fit(b, w) if w else None
                if f and f.scale < below:
                    n = len(re.sub(r"</?[sm]\d+>", "", t))
                    room = f.scale * f.squeeze / 0.9
                    fit = int(n * min(0.95, room if len(f.lines) == 1 else room ** 1.6))
                    if fit >= 3:
                        out.append((sid, self.src[sid], t, fit))
        out.sort(key=lambda x: x[3] / max(1, len(x[2])))
        return out[:limit]

    def build(self, out_path, progress: Callable[[int, int], None] | None = None) -> Stats:
        self.prepare()
        ts, tr, src = self.ts, self.tr, self.src
        for k, i in enumerate(self.pages):
            try:
                if i in self.scans:
                    self.scans[i].build(self, i, tr, src, ts)
                else:
                    a = self.layouts.pop(i, None) or self.analyse(i)
                    self._page(i, *a, tr, src, ts)
                    if i in self.figures:
                        self.figures[i].build(self, i, tr, src, ts)
            except Exception:
                log.exception("page %d could not be rebuilt; the original is kept", i + 1)
                self.stats.kept += 1
            if progress:
                progress(k + 1, len(self.pages))
        ts.emb.finish()
        self._finish_doc(tr)
        self.pdf.remove_unreferenced_resources()
        self.pdf.save(out_path, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
        return self.stats

    def _page(self, i, page, content, lay: PageLayout, tr, src, ts: Typesetter):
        todo = []
        for j, b in enumerate(lay.blocks):
            sid = self.by_block.get((i, j))
            if sid is None:
                continue
            t = tr.get(sid)
            if not t or _same(t, src[sid]):
                self.stats.kept += 1
                continue
            w = ts.words(b, t)
            if w:
                todo.append((b, w, ts.fit(b, w)))
        if not todo:
            return
        todo = harmonise(ts, todo)
        doomed, bars, spaces = set(), [], set()
        for b, w, f in todo:
            for ln in b.lines:
                for g in ln.gs:
                    doomed.add(id(g.g))
                    spaces.add((id(g.g.scope), g.g.instr))
                    if g.frac:
                        bars += [m for m, _ in lay.frac_bars.get(g.frac, ())] if hasattr(lay, "frac_bars") else []
            bars += b.under
            for it in b.tags.values():
                if hasattr(it, "bars"):
                    bars += [m for m, _ in it.bars]
        for d, o in lay.dups:
            if id(o) in doomed:
                doomed.add(id(d))
        for g in content.glyphs:
            if (id(g.scope), g.instr) in spaces and g.text and not g.text.strip():
                doomed.add(id(g))
        wr = PageWriter(ts, page, content)
        wr.columns = lay.blocks
        placed_all = []
        b_index = {id(b): j for j, b in enumerate(lay.blocks)}
        for b, w, f in todo:
            placed = wr.draw(b, f)
            self._leader(wr, b, placed, doomed)
            placed_all.append((b, placed, f))
            if placed:
                self.placed[self.by_block[(i, b_index[id(b)])]] = _display_box(b, content.mediabox, content.rotate, placed)
            self.stats.translated += 1
            self.stats.scales.append(round(f.scale, 3))
            if f.scale < 0.9:
                self.stats.shrunk += 1
            self.stats.min_scale = min(self.stats.min_scale, f.scale)
        remove_glyphs(self.pdf, page, content, doomed, bars)
        wr.commit()
        self._move_links(page, placed_all)

    @staticmethod
    def _leader(wr: PageWriter, b: Block, placed, doomed):
        """Trim or extend the dot leader so it still meets the title."""
        if not b.leader or not placed:
            return
        last = max(d["line"] for d in placed)
        end = max(d["x"] + d["w"] for d in placed if d["line"] == last)
        dots = b.leader
        for g in dots:
            if g.x < end + 0.35 * b.fs:
                doomed.add(id(g.g))
        if len(dots) > 2 and len(dots[0].t) == 1:
            pitch = (dots[-1].x - dots[0].x) / (len(dots) - 1)
            x = dots[0].x - pitch
            t = math.radians(b.angle)
            co, si = math.cos(t), math.sin(t)
            extra = []
            while pitch > 0.5 and x > end + 0.35 * b.fs and len(extra) < 200:
                extra.append(x)
                x -= pitch
            if extra:
                g = dots[0]
                wr.op("BT")
                wr.set_paint(g.g.paint)
                nm = wr._resource("/Font", "TrO", g.g.font.obj, ("orig", id(g.g.font)))
                wr.op("Tf", nm, 1)
                for x in extra:
                    m = g.g.m
                    wr.op("Tm", *(float(v) for v in m[:4]), float(x * co - g.y * si), float(x * si + g.y * co))
                    wr.ops.append(([Array([pikepdf.String(g.g.raw)])], pikepdf.Operator("TJ")))
                wr.op("ET")

    @staticmethod
    def _move_links(page, placed_all):
        annots = page.obj.get("/Annots")
        if annots is None:
            return
        for b, placed, f in placed_all:
            rects: dict[int, list] = defaultdict(list)
            for d in placed:
                box = (d["x"], d["y"] - 0.22 * b.fs * f.scale, d["x"] + d["w"], d["y"] + 0.78 * b.fs * f.scale, d["line"])
                if b.link >= 0:
                    rects[b.link].append(box)
                elif d["p"].style.link >= 0:
                    rects[d["p"].style.link].append(box)
            for idx, text, occ in b.marks:
                n = 0
                for d in placed:
                    p = d["p"]
                    if p.atom is not None and p.atom.text == text:
                        if n == occ:
                            rects[idx].append((d["x"], d["y"] - 0.1 * b.fs, d["x"] + d["w"], d["y"] + 0.9 * b.fs, d["line"]))
                            break
                        n += 1
                        continue
                    if not d["text"] or not text:
                        continue
                    for m in re.finditer(rf"(?<![0-9]){re.escape(text)}(?![0-9])", d["text"]):
                        if n == occ:
                            tot = max(1, len(d["text"]))
                            x0 = d["x"] + d["w"] * m.start() / tot
                            x1 = d["x"] + d["w"] * m.end() / tot
                            rects[idx].append((x0 - 0.5, d["y"] - 0.2 * b.fs, x1 + 0.5, d["y"] + 0.75 * b.fs, d["line"]))
                        n += 1
            t = math.radians(b.angle)
            rot = (math.cos(t), math.sin(t), -math.sin(t), math.cos(t), 0, 0)
            for idx, boxes in rects.items():
                if idx < 0:
                    continue
                first = min(bx[4] for bx in boxes)
                lines = {bx[4] for bx in boxes}
                if len(lines) == 2 and b.link < 0:       # wrapped: keep the longer half clickable
                    best = max(lines, key=lambda l: sum(bx[2] - bx[0] for bx in boxes if bx[4] == l))
                    boxes = [bx for bx in boxes if bx[4] == best]
                r = (min(bx[0] for bx in boxes), min(bx[1] for bx in boxes),
                     max(bx[2] for bx in boxes), max(bx[3] for bx in boxes))
                a = annots[idx]
                a["/Rect"] = Array([round(v, 2) for v in geom.rect_bbox(rot, *r)])
                if "/QuadPoints" in a:
                    del a["/QuadPoints"]

    def _finish_doc(self, tr):
        outs = [s for s in self.segments if s.kind == "outline"]
        if outs and any(s.out for s in outs):
            try:
                it = iter(outs)
                with self.pdf.open_outline() as ol:
                    def walk(items):
                        for o in items:
                            if o.title and any(c.isalpha() for c in o.title):
                                s = next(it, None)
                                if s and s.out:
                                    o.title = re.sub(r"</?[sm]\d+>", "", s.out)
                            walk(o.children)
                    walk(ol.root)
            except Exception as e:
                log.warning("outline not translated: %s", e)
        try:
            self.pdf.Root["/Lang"] = pikepdf.String(self.lang)
        except Exception:
            pass


def _display_box(b: Block, media, rotate, placed=None) -> tuple:
    """Where a block (or its translation) sits on the page as displayed, in fractions."""
    t = math.radians(b.angle)
    rot = (math.cos(t), math.sin(t), -math.sin(t), math.cos(t), 0, 0)
    if placed:
        r = (min(d["x"] for d in placed), min(d["y"] for d in placed) - 0.24 * b.fs,
             max(d["x"] + d["w"] for d in placed), max(d["y"] for d in placed) + 0.85 * b.fs)
    else:
        r = (min(l.x0 for l in b.lines), min(l.y - 0.24 * l.fs for l in b.lines),
             max(l.x1 for l in b.lines), max(l.y + 0.8 * l.fs for l in b.lines))
    x0, y0, x1, y1 = geom.rect_bbox(rot, *r)
    mx0, my0, mx1, my1 = media
    w, h = max(mx1 - mx0, 1), max(my1 - my0, 1)
    u0, u1, v0, v1 = (x0 - mx0) / w, (x1 - mx0) / w, (my1 - y1) / h, (my1 - y0) / h     # y grows downwards
    if rotate == 90:
        u0, u1, v0, v1 = 1 - v1, 1 - v0, u0, u1
    elif rotate == 180:
        u0, u1, v0, v1 = 1 - u1, 1 - u0, 1 - v1, 1 - v0
    elif rotate == 270:
        u0, u1, v0, v1 = v0, v1, 1 - u1, 1 - u0
    u0, u1, v0, v1 = (min(1.0, max(0.0, v)) for v in (u0, u1, v0, v1))
    return tuple(round(v, 4) for v in (u0, v0, u1 - u0, v1 - v0))


def _same(a: str, b: str) -> bool:
    return re.sub(r"\s+", " ", a).strip() == re.sub(r"\s+", " ", b).strip()


def harmonise(ts: Typesetter, todo):
    """Paragraphs that looked alike must still look alike after shrinking."""
    groups = defaultdict(list)
    for k, (b, w, f) in enumerate(todo):
        st = b.base
        long = len(b.lines) > 1 or b.lines[0].width > 25 * b.fs
        groups[(round(b.fs, 1), id(st.font), st.paint, long)].append(k)
    out = list(todo)
    for key, ks in groups.items():
        if len(ks) < 2:
            continue
        sc = sorted(todo[k][2].scale for k in ks)
        multi = key[-1]
        target = sc[len(sc) // 6] if multi else sc[len(sc) // 2]
        target = max(target, 0.88)
        if target >= 0.999:
            continue
        for k in ks:
            b, w, f = todo[k]
            if f.scale > target + 0.001:
                out[k] = (b, w, ts.fit(b, w, cap=target))
    return out


async def tighten(doc: Document, tr) -> int:
    """Ask for shorter wording where the page would otherwise need small print."""
    doc.prepare()
    todo = doc.tight()
    if not todo:
        return 0
    got = await tr.shorten([(s, o, m) for _, s, o, m in todo])
    n = 0
    for sid, s, o, m in todo:
        if s in got:
            for seg in doc.segments:
                if seg.id == sid:
                    seg.out = got[s]
                    n += 1
    return n


# ----------------------------------------------------------------------
def pseudo_translate(segments: list[Segment], grow: float = 1.15) -> None:
    """Offline stand-in: accented, ~15% longer text with the tags intact."""
    table = str.maketrans("aistAIST", "ăîșțĂÎȘȚ")

    def conv(t):
        ws = t.split(" ")
        out, acc = [], 0.0
        for w in ws:
            out.append(w.translate(table) if not any(c.isdigit() for c in w) else w)
            acc += len(w) * (grow - 1)
            if acc >= 5 and w and w[-1].isalpha():
                out.append("precum"[: int(acc)])
                acc = 0
        return " ".join(out)

    for s in segments:
        parts = re.split(r"(<m\d+>.*?</m\d+>|</?[sm]\d+>)", s.text)
        s.out = "".join(p if p.startswith("<") else conv(p) for p in parts)


def translate_file(src, dst, lang="ro", translate=pseudo_translate, pages=None, ocr=None) -> Stats:
    t = time.time()
    doc = Document(src, lang, pages)
    segs = doc.extract(ocr=ocr)
    translate(segs)
    st = doc.build(dst)
    log.info("%s: %d segments in %.1fs", src, len(segs), time.time() - t)
    return st
