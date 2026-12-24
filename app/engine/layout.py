"""Glyphs -> lines -> paragraphs, with styles, alignment and free space around them."""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .interp import Glyph, Mark, PageContent
from .pdffont import PdfFont

BULLETS = set("•◦‣▪▫■□●○◆◇►▶➢➤✓✔✗✘·∙⁃❖★☆→⇒–—*-o§")
BULLET_ONLY = re.compile(r"^[•◦‣▪▫■□●○◆◇►▶➢➤✓✔✗✘·∙⁃❖★☆→⇒–—*\-]+$")
NUMBERING = re.compile(r"^(\(?(\d{1,3}|[a-zA-Z]|[ivxIVX]{1,5})[.)]|\d{1,2}(\.\d{1,2}){1,4}\.?)$")
ROWLABEL = re.compile(r"^(\d{1,3}[a-z]?|\(?[a-z0-9]{1,2}\))$")
TERMINAL = tuple(".:;!?…。！？：")


@dataclass(slots=True, eq=False)
class G:
    """Glyph in the local frame (baseline along +x)."""
    g: Glyph
    x: float
    y: float
    adv: float
    fs: float
    hs: float               # horizontal scale of the font matrix
    atom: bool
    sp: bool = False        # explicit space glyph follows
    rise: float = 0.0
    dup: bool = False
    base: float = 0.0       # baseline of the line it belongs to
    link: int = -1          # index of the link annotation covering it
    under: tuple | None = None  # (Mark, offset, thickness) of its underline
    frac: int = 0           # >0: member of a stacked formula (fraction, root)

    @property
    def x1(self):
        return self.x + self.adv

    @property
    def t(self):
        return self.g.text


@dataclass(frozen=True)
class Style:
    font: PdfFont
    fs: float
    hs: float
    paint: tuple
    bold: bool
    italic: bool
    mono: bool
    serif: bool
    rise: float = 0.0
    link: int = -1
    under: tuple | None = None      # (offset, thickness) below the baseline

    def look(self):
        return (self.bold, self.italic, self.mono, self.serif, self.paint, round(self.fs, 1), round(self.rise, 1),
                self.link, self.under)


@dataclass(eq=False)
class Seg:
    """A stretch of text on one baseline."""
    gs: list[G]
    x0: float = 0
    x1: float = 0
    y: float = 0
    fs: float = 0
    order: int = 0
    siblings: int = 0
    marked: bool = False    # has its own bullet or number to the left
    dom: tuple = ()
    box: tuple | None = None

    def finish(self):
        self.gs.sort(key=lambda g: g.x)
        w = Counter()
        for g in self.gs:
            w[(round(g.fs, 1), round(g.y, 1))] += max(g.adv, 0.1) * (0.02 if g.frac else 0.3 if g.atom else 1) * g.fs
        (fs, y), _ = w.most_common(1)[0]
        self.fs, self.y = fs, y
        self.x0 = min(g.x for g in self.gs)
        self.x1 = max(g.x1 for g in self.gs)
        self.order = min(g.g.order for g in self.gs)
        for g in self.gs:
            r = g.y - y
            g.base = y
            g.rise = r if abs(r) > 0.06 * fs else 0.0
        c = Counter()
        for g in self.gs:
            c[(g.g.font.bold, g.g.paint)] += 1
        self.dom = c.most_common(1)[0][0]
        return self

    @property
    def text(self):
        return "".join(s for s, _ in with_spaces(self.gs))

    @property
    def width(self):
        return self.x1 - self.x0

    @property
    def cx(self):
        return (self.x0 + self.x1) / 2

    def words(self):
        return self.text.split()


@dataclass(eq=False)
class Atom:
    """Glyph group moved verbatim (formula, icon, footnote mark)."""
    glyphs: list[G]
    text: str
    width: float
    fs: float
    bars: list = field(default_factory=list)    # (Mark, local bbox)


@dataclass(eq=False)
class Block:
    lines: list[Seg]
    angle: float
    page: int = 0
    id: int = -1
    align: str = "left"
    lead: float = 0.0
    indent: float = 0.0
    x0: float = 0.0
    x1: float = 0.0
    top: float = 0.0            # first baseline
    fs: float = 0.0
    base: Style | None = None
    items: list = field(default_factory=list)   # (str, Style) | Atom
    source: str = ""            # tagged source text
    tags: dict = field(default_factory=dict)
    limit_l: float = 0.0
    limit_r: float = 0.0
    limit_b: float = 0.0
    notches: list = field(default_factory=list) # (y0, y1, x): things sitting to the right of some lines
    justify: bool = False
    kind: str = "para"
    leader: list = field(default_factory=list)  # dot leader that follows (tables of contents)
    translation: str | None = None
    scan: dict | None = None
    link: int = -1                              # one link annotation covering the whole block
    marks: list = field(default_factory=list)   # citations: (link index, text, occurrence)
    under: list = field(default_factory=list)   # underline marks to erase

    @property
    def plain(self):
        return re.sub(r"</?[sm]\d+>", "", self.source)

    @property
    def order(self):
        return self.lines[0].order

    def width_em(self):
        return (self.x1 - self.x0) / max(self.fs, 0.1)


def with_spaces(gs: list[G]):
    """Yield (char(s), G) with inferred spaces as (' ', None)."""
    prev = None
    # letter-spaced text has uniform positive gaps; learn them so they are not read as spaces
    gaps = sorted(max(0.0, (b.x - a.x1) / max(a.fs, 0.1)) for a, b in zip(gs, gs[1:]) if not a.sp)
    track = gaps[len(gaps) // 2] if len(gaps) >= 4 else 0.0
    track = track if track < 0.8 else 0.0
    for g in gs:
        if prev is not None:
            gap = (g.x - prev.x1) / max(prev.fs, 0.1)
            if (prev.sp and gap > 0.06) or gap - track > (0.16 if track < 0.05 else 0.25):
                yield " ", None
        yield g.t, g
        prev = g


def is_cjk(ch: str) -> bool:
    o = ord(ch)
    return 0x2E80 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF or 0x20000 <= o <= 0x3FFFF


def _is_atom(g: Glyph) -> bool:
    t = g.text
    if not t:
        return True
    if g.font.is_icon or g.font.is_math:
        return True
    c = t[0]
    o = ord(c)
    if 0xE000 <= o <= 0xF8FF or o == 0xFFFD or o < 32:
        return True
    cat = unicodedata.category(c)
    if cat == "Sm" and c not in "+<>=|~±×÷−":
        return True
    return 0x1D400 <= o <= 0x1D7FF


class PageLayout:
    def __init__(self, content: PageContent, page_no: int, links: list | None = None, labels: bool = False):
        self.labels = labels        # words of a diagram instead of running text
        self.links = links or []
        self.dups: list[tuple[Glyph, Glyph]] = []
        self.c = content
        self.page = page_no
        self.blocks: list[Block] = []
        groups: dict[int, list[Glyph]] = defaultdict(list)
        for g in content.glyphs:
            if g.hidden:
                continue
            ax = math.hypot(g.m[0], g.m[1])
            if ax < 1e-6:
                continue
            ang = round(math.degrees(math.atan2(g.m[1], g.m[0]))) % 360
            groups[ang].append(g)
        for ang, gl in groups.items():
            if sum(1 for g in gl if g.text.strip()) < 2:
                continue
            fine = sorted((math.degrees(math.atan2(g.m[1], g.m[0])) - ang + 180) % 360 - 180 for g in gl)
            fine = fine[len(fine) // 2]
            if abs(fine) > 0.04:        # slightly skewed scan
                ang = ang + fine
            self._direction(ang, gl)
        self.blocks.sort(key=lambda b: b.order)

    # ------------------------------------------------------------------
    def _direction(self, ang, glyphs):
        t = math.radians(ang)
        co, si = math.cos(t), math.sin(t)

        def loc(x, y):
            return x * co + y * si, -x * si + y * co

        gs: list[G] = []
        for g in glyphs:
            m = g.m
            ax = math.hypot(m[0], m[1])
            fs = abs(m[0] * m[3] - m[1] * m[2]) / ax
            if fs < 0.5 or fs > 2000:
                continue
            x, y = loc(m[4], m[5])
            if not g.text.strip() and (g.text or g.w <= 0):
                if gs and abs(gs[-1].y - y) < 0.2 * fs and x >= gs[-1].x:
                    gs[-1].sp = True
                continue
            gs.append(G(g, x, y, g.w * ax, fs, ax / fs, _is_atom(g)))
        if not gs:
            return
        self._dedupe(gs)
        gs = [g for g in gs if not g.dup] or gs

        marks = []
        for mk in self.c.marks:
            b = mk.bbox
            if abs((ang + 45) % 90 - 45) < 3:
                p, q = loc(b[0], b[1]), loc(b[2], b[3])
                b = (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]))
                marks.append(Mark(mk.kind, b, mk.order, mk.filled, mk.opaque, mk.scope, mk.instr))
        mb = self.c.mediabox
        cs = [loc(mb[i], mb[j]) for i in (0, 2) for j in (1, 3)]
        frame = (min(c[0] for c in cs), min(c[1] for c in cs), max(c[0] for c in cs), max(c[1] for c in cs))

        self.vr = [m.bbox for m in marks if m.kind == "rule" and m.bbox[3] - m.bbox[1] > m.bbox[2] - m.bbox[0]][:3000]
        self.hr = [m.bbox for m in marks if m.kind == "rule" and m.bbox[3] - m.bbox[1] <= m.bbox[2] - m.bbox[0]][:3000]
        fa = (frame[2] - frame[0]) * (frame[3] - frame[1])
        self.rects = [m.bbox for m in marks if m.kind in ("rect", "shape") and
                      (m.bbox[2] - m.bbox[0]) * (m.bbox[3] - m.bbox[1]) < 0.9 * fa][:2000]
        self.images = [m.bbox for m in marks if m.kind == "image" and
                       (m.bbox[2] - m.bbox[0]) * (m.bbox[3] - m.bbox[1]) < 0.6 * fa][:500]
        self.frame = frame
        self.small = [r for r in self.rects if r[2] - r[0] < 30 and r[3] - r[1] < 30 and r[2] - r[0] > 3]
        self.bars = [(m, m.bbox) for m in marks if m.kind == "rule" and m.instr >= 0 and
                     m.bbox[3] - m.bbox[1] < 1.5 and 1.5 < m.bbox[2] - m.bbox[0] < 260]
        self.bars = self.bars if len(self.bars) < 400 else []

        for idx, rect in self.links:
            if ang % 90 == 0:
                p, q = loc(rect[0], rect[1]), loc(rect[2], rect[3])
                r = (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]))
                for g in gs:
                    if r[0] <= g.x + g.adv / 2 <= r[2] and r[1] <= g.y + 0.25 * g.fs <= r[3]:
                        g.link = idx
        segs = self._segments(gs)
        segs = self._justified(segs)
        segs = [p for s in segs for q in self._split_marker(s) for p in self._split_leader(q)]
        for s in segs:
            s.box = self._container(s)
        self._siblings(segs)
        blocks = self._absorb(self._paragraphs(segs, ang), segs)
        self._underlines(blocks)
        self._measure(blocks, segs)
        for b in blocks:
            self._compose(b)
        self.blocks += blocks

    def _dedupe(self, gs):
        """Fake bold / shadows: the same letter painted twice almost in place."""
        seen: dict = {}
        for g in gs:
            r = max(0.8, g.fs * 0.08)
            kx, ky = int(g.x / r), int(g.y / r)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    o = seen.get((g.t, kx + dx, ky + dy))
                    if o is not None and abs(o.x - g.x) < r and abs(o.y - g.y) < r and abs(o.fs - g.fs) < 0.5:
                        if not g.dup:
                            self.dups.append((g.g, o.g))
                        g.dup = True
            if not g.dup:
                seen[(g.t, kx, ky)] = g

    def _rule_between(self, xa, xb, y0, y1) -> bool:
        if any(xa - 0.5 <= (r[0] + r[2]) / 2 <= xb + 0.5 and r[1] <= y0 + 1 and r[3] >= y1 - 1 for r in self.vr):
            return True
        # a checkbox drawn between two words separates them
        return any(xa - 0.5 <= r[0] and r[2] <= xb + 0.5 and r[1] < y1 and r[3] > y0 for r in self.small)

    # -- segments ------------------------------------------------------
    def _segments(self, gs: list[G]) -> list[Seg]:
        runs: list[list[G]] = []
        for g in gs:
            if runs:
                p = runs[-1][-1]
                gap = g.x - p.x1
                lim = (1.3 if p.sp else 0.9) * max(p.fs, g.fs)
                if abs(p.y - g.y) < 0.05 * p.fs and abs(p.fs - g.fs) < 0.08 * p.fs and -0.45 * p.fs < gap < lim \
                        and not (gap > 0.3 * p.fs and self._rule_between(p.x1, g.x, g.y, g.y + 0.5 * g.fs)):
                    runs[-1].append(g)
                    continue
            runs.append([g])
        parent = list(range(len(runs)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        self._fractions(runs, find, parent)
        info = [(min(g.x for g in r), max(g.x1 for g in r), r[0].y, max(g.fs for g in r), r[-1].sp) for r in runs]
        solid = [any(c.isalnum() for g in r for c in g.t) for r in runs]
        buckets = defaultdict(list)
        step = 8.0
        for i, (x0, x1, y, fs, _) in enumerate(info):
            buckets[int(y // step)].append(i)
        for i, (x0, x1, y, fs, sp) in enumerate(info):
            reach = int(max(fs, 8) // step) + 1
            for k in range(int(y // step) - reach, int(y // step) + reach + 1):
                for j in buckets.get(k, ()):
                    if j == i:
                        continue
                    X0, X1, Y, F, SP = info[j]
                    if (X0, j) < (x0, i):
                        continue
                    big, small = max(fs, F), min(fs, F)
                    gap = X0 - x1
                    dy = (Y - y) if fs >= F else (y - Y)    # small relative to big
                    if abs(Y - y) <= 0.12 * small:
                        if big > 2.2 * small:
                            continue
                        lim = (1.3 if sp else 0.9) * small if big < 1.25 * small else 0.3 * small
                    elif small <= 0.82 * big and solid[i if fs >= F else j] and -0.38 * big < dy < 0.62 * big:
                        # after an index the main line goes on with a normal word space
                        lim = 0.45 * big if F > fs and _tied(info, buckets, i, step) else 0.22 * big
                    elif big < 1.08 * small and abs(Y - y) < 0.3 * big and gap < 0.05 * big and \
                            min(len(runs[i]), len(runs[j])) <= 2 and X1 > x1:
                        lim = 0.05 * big        # shifted letters, as in the TeX logo
                    else:
                        continue
                    if -0.45 * big < gap < lim or (gap <= 0 and X1 <= x1 + 0.2 * big and small < 0.82 * big):
                        if gap > 0.25 * big and self._rule_between(x1, X0, y, y + 0.5 * fs):
                            continue
                        parent[find(i)] = find(j)
        comp = defaultdict(list)
        for i, r in enumerate(runs):
            comp[find(i)] += r
        return [Seg(v).finish() for v in comp.values()]

    def _fractions(self, runs, find, parent):
        """Tie numerator, denominator and radicand to the line they sit in."""
        self.frac_bars = defaultdict(list)
        if not self.bars:
            return
        ext = [(min(g.x for g in r), max(g.x1 for g in r), r[0].y, r[0].fs) for r in runs]
        root = {i for i, r in enumerate(runs) if any(g.t == "√" for g in r)}
        fid = 0
        for mk, (bx0, by0, bx1, by1) in self.bars:
            by = (by0 + by1) / 2
            above, below, roots = [], [], []
            for i, (x0, x1, y, fs) in enumerate(ext):
                if i in root and abs(x1 - bx0) < 0.25 * fs and abs(y - by) < 1.3 * fs:
                    roots.append(i)
                    continue
                if x0 < bx0 - 0.35 * fs or x1 > bx1 + 0.35 * fs:
                    continue
                if 0 <= y - by < 0.75 * fs:
                    above.append(i)
                elif 0.4 * fs < by - y < 1.5 * fs:
                    below.append(i)
            if not (above and below) and not (roots and below):
                continue
            inner = [ext[i] for i in root if ext[i][0] > bx0 - 0.35 * ext[i][3] and ext[i][1] < bx1 and abs(ext[i][2] - by) < 1.6 * ext[i][3]]
            if not roots and not self._is_fraction([ext[i] for i in above], [ext[i] for i in below] + inner, bx0, bx1):
                continue
            mem = roots + below + (above if not roots or above and any(ext[i][2] - by < 0.3 * ext[i][3] for i in above) else [])
            fid += 1
            ids = {g.frac for i in mem for g in runs[i] if g.frac}
            use = min(ids) if ids else fid
            for r in runs:
                for g in r:
                    if g.frac in ids and g.frac:
                        g.frac = use
            for k in ids - {use}:
                self.frac_bars[use] += self.frac_bars.pop(k, [])
            for i in mem:
                for g in runs[i]:
                    g.frac = use
                    g.atom = True
                parent[find(i)] = find(mem[0])
            self.frac_bars[use].append((mk, (bx0, by0, bx1, by1)))
            # neighbours on the main line
            for i, (x0, x1, y, fs) in enumerate(ext):
                if i in mem or not 0.08 * fs < by - y < 0.95 * fs:
                    continue
                left = min(ext[k][0] for k in mem)
                right = max([bx1] + [ext[k][1] for k in mem])
                if -0.3 * fs < left - x1 < 0.6 * fs or -0.3 * fs < x0 - right < 0.6 * fs:
                    parent[find(i)] = find(mem[0])

    @staticmethod
    def _is_fraction(above, below, bx0, bx1) -> bool:
        """A fraction bar is as wide as its longer side and both sides are centred on it; a table rule is not."""
        wide = 0.0
        for side in (above, below):
            x0, x1, fs = min(e[0] for e in side), max(e[1] for e in side), max(e[3] for e in side)
            if abs((x0 + x1) - (bx0 + bx1)) / 2 > 0.3 * fs + 0.02 * (bx1 - bx0):
                return False
            wide = max(wide, (x1 - x0 + 0.9 * fs) / max(bx1 - bx0, 0.1))
        return wide >= 1

    def _justified(self, segs: list[Seg]) -> list[Seg]:
        """Re-join lines whose justified word gaps are wider than the split threshold."""
        rows = defaultdict(list)
        for s in segs:
            rows[round(s.y)].append(s)
        gone = set()
        for s in sorted(segs, key=lambda s: s.x0):
            if id(s) in gone:
                continue
            while True:
                nxt = None
                for k in (-1, 0, 1):
                    for o in rows.get(round(s.y) + k, ()):
                        if o is not s and id(o) not in gone and abs(o.y - s.y) < 0.12 * s.fs and \
                                abs(o.fs - s.fs) < 0.1 * s.fs and 0 < o.x0 - s.x1 < 2.6 * s.fs:
                            if nxt is None or o.x0 < nxt.x0:
                                nxt = o
                if nxt is None or self._rule_between(s.x1, nxt.x0, s.y, s.y + s.fs * 0.5):
                    break
                span = False
                for o in segs:
                    if id(o) in gone or o is s or o is nxt or abs(o.fs - s.fs) > 0.1 * s.fs:
                        continue
                    if 0.8 * s.fs < abs(o.y - s.y) < 1.7 * s.fs and o.x0 <= s.x0 + 2.5 * s.fs and \
                            o.x0 >= s.x0 - 2.5 * s.fs and abs(o.x1 - nxt.x1) < 1.5 * s.fs and len(o.words()) >= 4:
                        span = True
                        break
                if not span or len(s.words()) + len(nxt.words()) < 3 or BULLET_ONLY.match(s.text.strip()) \
                        or NUMBERING.match(s.text.strip()):
                    break
                s.gs[-1].sp = True
                s.gs += nxt.gs
                s.finish()
                gone.add(id(nxt))
        return [s for s in segs if id(s) not in gone]

    @staticmethod
    def _split_marker(s: Seg) -> list[Seg]:
        """Keep bullets and list numbers exactly where they are."""
        gs = s.gs
        if len(gs) < 3:
            return [s]
        for i in range(1, min(8, len(gs))):
            gap = gs[i].x - gs[i - 1].x1
            if gap > 0.16 * s.fs or (gs[i - 1].sp and gap > 0.06 * s.fs):
                head = "".join(g.t for g in gs[:i])
                b = bool(BULLET_ONLY.match(head)) or (head == "o" and gap > 0.45 * s.fs) or (i == 1 and gs[0].atom and gap > 0.25 * s.fs)
                if (b and gap > 0.2 * s.fs) or (NUMBERING.match(head) and gap > 0.4 * s.fs) or \
                        (ROWLABEL.match(head) and gap > 0.37 * s.fs):
                    if gap > 0.25 * s.fs and all(abs(g.rise) < 0.01 for g in gs[:i]):
                        return [Seg(gs[:i]).finish(), Seg(gs[i:]).finish()]
                break
        return [s]

    def _split_leader(self, s: Seg) -> list[Seg]:
        """'Chapter one ......... 12' -> title, dots, page number."""
        gs = s.gs
        out, i, start = [], 0, 0
        while i < len(gs):
            if gs[i].t in ".…·_":
                j = i
                while j + 1 < len(gs) and gs[j + 1].t == gs[i].t:
                    j += 1
                wide = j == i and i and i == len(gs) - 1 and (gs[i - 1].sp or gs[i].x - gs[i - 1].x1 > 0.3 * s.fs)
                rest = "".join((" " if g.sp else "") + g.t for g in gs[j + 1:])
                if i and 1 <= j - i <= 5 and len(re.findall(r"[^\W\d_]{3,}", rest)) >= 2:
                    i = j + 1       # an ellipsis inside a sentence
                    continue
                if j - i >= 3 or (j > i and gs[i + 1].x - gs[i].x1 > 0.4 * s.fs) or wide:
                    if i > start:
                        out.append(Seg(gs[start:i]).finish())
                    out.append(Seg(gs[i:j + 1]).finish())
                    start = j + 1
                i = j + 1
            else:
                i += 1
        if not out:
            return [s]
        if start < len(gs):
            out.append(Seg(gs[start:]).finish())
        return out

    def _container(self, s: Seg):
        """Smallest filled/stroked rectangle around the segment."""
        best = None
        cy = s.y + 0.3 * s.fs
        for r in self.rects:
            if r[0] - 1 <= s.x0 + 0.5 and r[2] + 1 >= s.x1 - 0.5 and r[1] <= cy <= r[3]:
                if best is None or (r[2] - r[0]) * (r[3] - r[1]) < (best[2] - best[0]) * (best[3] - best[1]):
                    best = r
        if best and best[3] - best[1] < 1.6 * s.fs and best[2] - best[0] < s.width + 1.2 * s.fs:
            return None         # shading behind one line, not a cell
        return best

    @staticmethod
    def _siblings(segs):
        rows = defaultdict(list)
        for s in segs:
            rows[int(s.y // 6)].append(s)
        for s in segs:
            k = int(s.y // 6)
            s.marked = any(0 < s.x0 - o.x1 < 6 * s.fs and abs(o.y - s.y) < 0.3 * s.fs and
                           (o.text.strip() == "o" or BULLET_ONLY.match(o.text.strip()) or NUMBERING.match(o.text.strip()) or
                            ROWLABEL.match(o.text.strip()))
                           for q in (k - 1, k, k + 1) for o in rows.get(q, ()) if o is not s)
            s.siblings = sum(1 for q in (k - 1, k, k + 1) for o in rows.get(q, ())
                             if o is not s and abs(o.y - s.y) < 0.35 * s.fs
                             and not BULLET_ONLY.match(o.text.strip()) and not NUMBERING.match(o.text.strip()))

    # -- paragraphs ----------------------------------------------------
    def _paragraphs(self, segs: list[Seg], ang) -> list[Block]:
        segs = sorted(segs, key=lambda s: (-s.y, s.x0))
        # typical right edge for text starting at the same x with the same size
        right = defaultdict(list)
        for s in segs:
            right[(round(s.x0 / 3), round(s.fs))].append(s.x1)
        self._right = right
        self._row = segs
        blocks: list[Block] = []
        open_: list[Block] = []
        for s in segs:
            best, bd = None, 1e9
            for b in open_:
                a = b.lines[-1]
                d = a.y - s.y
                if d <= 0.3 * s.fs or d > 2.4 * max(s.fs, a.fs):
                    continue
                ov = min(a.x1, s.x1) - max(a.x0, s.x0)
                if ov <= 0:
                    continue
                if (a.text.strip() == "o" or BULLET_ONLY.match(a.text.strip())) and len(b.lines) == 1:
                    continue        # the text beside the bullet goes on, not the bullet
                if d < bd - 0.1:
                    best, bd = b, d
            if best is not None and self._mergeable(best, s, bd):
                best.lines.append(s)
                best.lead = best.lead or bd
            else:
                b = Block([s], ang, self.page)
                blocks.append(b)
                open_.append(b)
            if len(open_) > 200:
                open_ = [b for b in open_ if b.lines[-1].y - s.y < 80]
        return blocks

    def _mergeable(self, b: Block, s: Seg, d: float) -> bool:
        a = b.lines[-1]
        fs = a.fs
        if self.labels:
            return abs(s.fs - fs) < 0.2 * fs and d < 1.38 * fs and len(b.lines) < 4 and \
                (abs(a.cx - s.cx) < 0.35 * fs or abs(a.x0 - s.x0) < 0.2 * fs) and not (a.siblings and a.width > 12 * fs)
        if abs(s.fs - fs) > 0.08 * fs:
            return False
        if d > 2.15 * fs:
            return False
        if b.lead and abs(d - b.lead) > max(0.13 * b.lead, 0.8):
            # lines holding formulas are pushed apart
            mathy = any(g.atom for g in a.gs + s.gs)
            if not mathy or abs(d - b.lead) > 0.45 * b.lead or a.dom != s.dom or abs(a.x0 - s.x0) > 0.4 * fs:
                return False
        at, st = a.text.strip(), s.text.strip()
        if not at or not st:
            return False
        if not any(c.isalnum() for c in st) or not any(c.isalnum() for c in at):
            return False
        if BULLET_ONLY.match(st) or BULLET_ONLY.match(at) or NUMBERING.match(at) or NUMBERING.match(st):
            return False
        first = st.split()[0]
        if first[0] in "•◦‣▪■●►➢✓" or (NUMBERING.match(first) and len(st.split()) > 1 and at.endswith(TERMINAL)):
            return False
        if at.endswith(TERMINAL) and (re.match(r"^[A-Z0-9]{1,2}[—–]", first) or st[0].isdigit() and s.gs[0].fs < 0.8 * s.fs):
            return False
        if a.box != s.box or s.marked:
            return False
        lo, hi = min(a.x0, s.x0), max(a.x1, s.x1)
        for r in self.hr:
            if a.y - r[3] < 0.24 * fs and r[0] > a.x0 - 1 and r[2] < a.x1 + 1 and r[2] - r[0] < 0.97 * a.width:
                continue        # an underlined phrase
            if s.y + 0.75 * fs < r[3] and r[1] < a.y - 0.05 * fs and min(r[2], hi) - max(r[0], lo) > 0.4 * (hi - lo):
                return False
        lower = st[0].islower()
        cont = lower and not at.endswith(TERMINAL)
        same_look = a.dom == s.dom
        letters = sum(ch.isalpha() for ch in st)
        if letters == 0 and len(st) > 2 and not re.search(r"[a-z]{3}", at) or not any(c.isalpha() for c in at):
            return False
        # table rows: short cells with neighbours on both rows are independent
        short = max(a.width, s.width) < 16 * fs
        if short and a.siblings and s.siblings and not cont and len(s.words()) <= 4:
            return False
        if a.siblings >= 2 and s.siblings >= 2 and not cont and short:
            return False
        if not same_look and not (cont and (self._full(b, s) or a.width > 20 * fs and d < 1.6 * fs)):
            return False

        left = abs(a.x0 - s.x0) < 0.4 * fs
        block_left = min(l.x0 for l in b.lines)
        if left or (len(b.lines) == 1 and -5 * fs < s.x0 - a.x0 < 5 * fs and
                    abs(a.cx - s.cx) > 0.5 * fs) or (len(b.lines) > 1 and abs(s.x0 - b.lines[1].x0) < 0.4 * fs):
            if not left and len(b.lines) == 1:
                return self._full(b, s) and (a.x1 - a.x0 > 8 * fs) or cont and d < 1.6 * fs and (a.marked or a.width > 15 * fs)
            if len(b.lines) > 1 and s.x0 > block_left + 0.8 * fs and abs(s.x0 - b.lines[1].x0) > 0.4 * fs:
                return False
            return (self._full(b, s) and not self._loose(a, s)) or cont
        centered = abs(a.cx - s.cx) < 0.5 * fs
        if centered and len(b.lines) > 1:
            centered = max(l.x0 for l in b.lines) - block_left > 0.4 * fs or \
                max(l.width for l in b.lines) - min(l.width for l in b.lines) < 0.4 * fs
        if centered and s.siblings and not cont and a.siblings != s.siblings and abs(a.cx - s.cx) > 0.12 * fs:
            return False        # another cell that happens to sit below
        rightal = abs(a.x1 - s.x1) < 0.3 * fs
        if centered or rightal:
            if d > 1.7 * fs:
                return False
            w = max(l.width for l in b.lines + [s])
            return a.width + 0.25 * fs + self._first_word(s) > w * 0.98 or cont
        return False

    @staticmethod
    def _first_word(s: Seg) -> float:
        x0 = s.gs[0].x
        for p, q in zip(s.gs, s.gs[1:]):
            if p.sp or q.x - p.x1 > 0.16 * p.fs:
                return p.x1 - x0
            if is_cjk((p.t or " ")[0]):
                return p.x1 - x0
        return s.x1 - x0

    def _loose(self, a: Seg, s: Seg) -> bool:
        """Short stacked lines with plenty of free room beside them were broken on purpose."""
        fs = a.fs
        if max(a.width, s.width) > 16 * fs or s.text.strip()[:1].islower():
            return False
        edge = max(q.x1 for q in self._row)
        for q in self._row:
            if q.x0 > max(a.x1, s.x1) - 0.1 * fs and (abs(q.y - a.y) < fs or abs(q.y - s.y) < fs):
                edge = min(edge, q.x0 - fs)
        for r in self.hr:       # a frame or column rule closes the room earlier
            if r[0] - 2 < a.x0 < r[2] and r[1] - 3 * fs < a.y < r[3] + 3 * fs:
                edge = min(edge, r[2])
        return a.x1 + 0.3 * fs + self._first_word(s) < a.x0 + 0.5 * (edge - a.x0)

    def _full(self, b: Block, s: Seg) -> bool:
        """True when the first word of `s` would not have fitted at the end of the previous line."""
        a = b.lines[-1]
        fs = a.fs
        cands = [l.x1 for l in b.lines] + [s.x1]
        for k in (-1, 0, 1):
            for x0 in {round(a.x0 / 3), round(s.x0 / 3)}:
                cands += [v for v in self._right.get((x0 + k, round(fs)), ())]
        edge = max(cands)
        if a.box:
            edge = min(edge, a.box[2])
        if a.x1 + 0.2 * fs + self._first_word(s) > edge - 0.35 * fs:
            return True
        # ragged text: an unfinished sentence on an evenly spaced, nearly full line goes on
        return len(b.lines) > 1 and a.x1 > edge - 5 * fs and abs(a.y - s.y - b.lead) < 0.04 * b.lead and \
            not a.text.rstrip().endswith(TERMINAL) and len(a.words()) > 4

    @staticmethod
    def _absorb(blocks: list[Block], segs: list[Seg]) -> list[Block]:
        """Formula fragments stranded inside a paragraph become part of its line."""
        big = [b for b in blocks if len(b.lines) > 1]
        gone = set()
        for b in big:
            if id(b) in gone:
                continue
            x0, x1 = min(l.x0 for l in b.lines), max(l.x1 for l in b.lines)
            hi, lo = b.lines[0].y, b.lines[-1].y
            fs = b.lines[0].fs
            frags = sorted(blocks, key=lambda o: (bool(re.search(r"[^\W\d_]{3}", o.lines[0].text)), o.lines[0].x0))
            for o in frags:
                if o is b or id(o) in gone or len(o.lines) > 1:
                    continue
                s = o.lines[0]
                if not (lo - 0.6 * fs <= s.y <= hi + 0.9 * fs and x0 - 0.2 * fs <= s.x0 and s.x1 <= x1 + 0.3 * fs):
                    continue
                if s.fs > 1.25 * fs or (s.siblings == 0 and s.fs > 0.95 * fs and not any(g.atom for g in s.gs)):
                    continue
                def dist(l):
                    if abs(l.y - s.y) > 1.1 * fs:
                        return 99.0
                    clash = any(not g.atom and s.x0 + 0.1 * fs < g.x + g.adv / 2 < s.x1 - 0.1 * fs for g in l.gs)
                    return max(0.0, min(max(s.x0 - g.x1, g.x - s.x1) for g in l.gs) / fs) + \
                        0.3 * abs(l.y - s.y) / fs + (3 if clash else 0)
                ln = min(b.lines, key=dist)
                near = min((max(s.x0 - g.x1, g.x - s.x1) for g in ln.gs), default=99)
                if abs(ln.y - s.y) > 1.1 * fs or near > 1.6 * fs:
                    continue
                wordy = bool(re.search(r"[^\W\d_]{3}", s.text))
                if wordy:
                    # running text only continues here when a formula glyph links the two
                    g0 = min(ln.gs, key=lambda g: abs(g.x1 - s.x0))
                    if not (g0.atom or s.gs[0].atom) or abs(ln.y - s.y) > 0.1 * fs or abs(g0.x1 - s.x0) > 1.2 * fs:
                        continue
                elif not any(g.atom for g in s.gs) and s.fs > 0.85 * fs:
                    continue
                if abs(ln.y - s.y) > 0.1 * fs or s.fs < 0.85 * fs or not re.search(r"[^\W\d_]{3}", s.text):
                    for g in s.gs:
                        g.atom = True
                ln.gs += s.gs
                ln.finish()
                gone.add(id(o))
        return [b for b in blocks if id(b) not in gone]

    def _underlines(self, blocks: list[Block]):
        cands = [(m, b) for m, b in self.bars if b[2] - b[0] > 3]
        if not cands:
            return
        used = {id(m) for v in self.frac_bars.values() for m, _ in v}
        for b in blocks:
            for ln in b.lines:
                fs = ln.fs
                for m, r in cands:
                    if id(m) in used or not ln.y - 0.32 * fs < (r[1] + r[3]) / 2 < ln.y + 0.02 * fs:
                        continue
                    if r[0] < ln.x0 - 0.35 * fs or r[2] > ln.x1 + 0.35 * fs:
                        continue
                    hit = [g for g in ln.gs if r[0] - 0.1 * fs <= g.x + g.adv / 2 <= r[2] + 0.1 * fs]
                    if not hit or hit[0].x - r[0] > fs or r[2] - hit[-1].x1 > fs:
                        continue
                    used.add(id(m))
                    b.under.append(m)
                    for g in hit:
                        g.under = (round(ln.y - (r[1] + r[3]) / 2, 1), round(max(r[3] - r[1], 0.4), 1))

    # -- geometry ------------------------------------------------------
    def _measure(self, blocks: list[Block], segs: list[Seg]):
        L, B, R, T = self.frame
        xs0 = sorted(s.x0 for s in segs)
        xs1 = sorted(s.x1 for s in segs)
        self.margin_l = xs0[max(0, len(xs0) // 50)]
        self.margin_r = max(xs1[-1 - len(xs1) // 100], R - (self.margin_l - L)) if len(segs) > 4 else R - (R - L) * 0.05
        self.margin_r = min(self.margin_r, R - 6)
        flows = [b.lines[-1].y - 0.22 * b.lines[-1].fs for b in blocks if len(b.lines) > 1]
        self.margin_b = min(flows) if flows else B
        for b in blocks:
            ls = b.lines
            b.fs = Counter(round(l.fs, 1) for l in ls).most_common(1)[0][0]
            b.x0, b.x1 = min(l.x0 for l in ls), max(l.x1 for l in ls)
            b.top = ls[0].y
            if len(ls) > 1:
                b.lead = (ls[0].y - ls[-1].y) / (len(ls) - 1)
            else:
                b.lead = b.fs * 1.2
            self._align(b, blocks)
        dots = [s for s in segs if len(s.gs) >= 1 and set(s.text.replace(" ", "")) <= set(".…·_") and s.text.strip()]
        edges = [b.x1 for b in blocks if b.justify]
        for b in blocks:
            if len(b.lines) == 2 and b.align == "left" and b.width_em() > 14 and \
                    any(abs(e - b.lines[0].x1) < 0.12 * b.fs for e in edges):
                b.justify = True
        for b in blocks:
            lead = []
            if dots and any(c.isalpha() for c in b.lines[-1].text):
                last = b.lines[-1]
                lead = sorted((d for d in dots if abs(d.y - last.y) < 0.2 * b.fs and d.x0 > last.x1 - 0.2 * b.fs),
                              key=lambda d: d.x0)
                x, keep = last.x1, []
                for d in lead:
                    if d.x0 - x > 3 * b.fs:
                        break
                    keep.append(d)
                    x = d.x1
                lead = keep
            b.leader = [g for d in lead for g in d.gs]
            skip = {id(d) for d in lead}
            self._limits(b, [s for s in segs if id(s) not in skip] if skip else segs)
            if b.leader:
                b.limit_r = max(b.x1, min(b.limit_r, b.leader[-1].x1 - 1.5 * b.fs))
                b.align = "left"

    def _align(self, b: Block, blocks):
        ls, fs = b.lines, b.fs
        tol = 0.35 * fs
        if len(ls) > 1:
            body = ls[1:] if len(ls) > 2 else ls
            dl = max(l.x0 for l in body) - min(l.x0 for l in body)
            dr = max(l.x1 for l in ls[:-1]) - min(l.x1 for l in ls[:-1])
            dra = max(l.x1 for l in ls) - min(l.x1 for l in ls)
            dc = max(l.cx for l in ls) - min(l.cx for l in ls)
            hang = len(ls) == 2 and 0.6 * fs < ls[0].x0 - ls[1].x0 < 4 * fs and ls[0].width > 15 * fs and \
                sum(1 for o in blocks for l in o.lines if abs(l.x0 - ls[1].x0) < 0.5) > 3
            if dl <= tol or hang or (len(ls) == 2 and abs(ls[0].x0 - ls[1].x0) < 5 * fs and dc > 2 * tol and dra > tol):
                b.align = "left"
                b.indent = ls[0].x0 - ls[1].x0
                if abs(b.indent) < 0.25 * fs:
                    b.indent = 0.0
                b.x0 = min(l.x0 for l in ls[1:])
                edges = sorted(l.x1 for l in ls[:-1])
                hi = edges[len(edges) // 2]
                same = sum(1 for e in edges if abs(e - hi) < 0.12 * fs)
                b.justify = len(ls) > 2 and same >= 0.75 * len(edges) and dr < 1.2 * fs and b.x1 - b.x0 > 10 * fs
                if dl <= tol and dc <= tol and dra <= tol and len(ls) == 2:
                    b.justify = False
            elif dc <= 2 * tol:
                b.align = "center"
            elif dra <= tol:
                b.align = "right"
            return
        s = ls[0]
        box = s.box
        if box and box[2] - box[0] > s.width + 0.5 * fs:
            lft, rgt = s.x0 - box[0], box[2] - s.x1
            if abs(lft - rgt) < max(0.12 * (lft + rgt), 0.4 * fs) and lft > 0.5 * fs:
                b.align = "center"
                return
            if rgt < 0.8 * fs and lft > 2 * fs:
                b.align = "right"
                return
        near = [o for o in blocks if o is not b and abs(o.lines[0].y - s.y) < 14 * fs]
        nl = sum(1 for o in near for l in o.lines if abs(l.x0 - s.x0) < 0.8)
        nr = sum(1 for o in near for l in o.lines if abs(l.x1 - s.x1) < 0.8)
        nc = sum(1 for o in near for l in o.lines if abs(l.cx - s.cx) < 0.8 and abs(l.width - s.width) > fs)
        mid = (self.frame[0] + self.frame[2]) / 2
        if abs(s.cx - mid) < 0.6 * fs and s.x0 > self.margin_l + 2 * fs and nl < 3:
            b.align = "center"
        elif nl == 0 and nc >= 1 and nc >= nr:
            b.align = "center"
        elif nr > nl and nr >= 2:
            b.align = "right"
        elif s.x0 > mid and abs(s.x1 - self.margin_r) < 1.0 and nl <= nr and s.width < 0.35 * (self.frame[2] - self.frame[0]):
            b.align = "right"

    def _limits(self, b: Block, segs):
        """Free space around a block: how far text may grow without touching anything."""
        fs = b.fs
        mine = {id(l) for l in b.lines}
        y_top = b.lines[0].y + 0.8 * fs
        y_bot = b.lines[-1].y - 0.2 * fs
        L, _, R, _ = self.frame
        r = self.margin_r if b.x1 <= self.margin_r + 1 else min(R - 4, b.x1 + 1)
        l = min(self.margin_l, b.x0)
        bottom = self.frame[1] + min(18, (self.frame[3] - self.frame[1]) * 0.03)
        pad = 0.55 * fs
        box = b.lines[0].box
        if box:
            r = min(r, box[2] - min(max(0.8, box[2] - b.x1), 0.35 * fs, 3.0)) if box[2] > b.x1 else r
            l = max(l, box[0] + min(3.0, 0.3 * fs)) if box[0] < b.x0 else l
            bottom = max(bottom, box[1] + 0.12 * fs)
        obst = [(s.x0, s.y - 0.22 * s.fs, s.x1, s.y + 0.78 * s.fs, pad) for s in segs if id(s) not in mine]
        obst += [(*v, 0.25 * fs) for v in self.vr]
        obst += [(*v, 0.3 * fs) for v in self.images]
        for q in self.rects:
            inside = q[0] <= b.x0 + 1 and q[2] >= b.x1 - 1 and q[1] <= y_bot + 0.3 * fs and q[3] >= y_top - 0.3 * fs
            if not inside:
                obst.append((*q, 0.3 * fs))
        for x0, y0, x1, y1, pd in obst:
            if y1 > y_bot + 0.02 * fs and y0 < y_top - 0.05 * fs:
                if x0 >= b.x1 - 0.3 * fs:
                    r = min(r, max(b.x1, x0 - pd))
                if x1 <= b.x0 + 0.3 * fs:
                    l = max(l, min(b.x0, x1 + pd))
                elif b.x0 + 2 * fs < x0 < b.x1:
                    b.notches.append((y0, y1, x0 - min(pd, 0.35 * fs)))
        if len(b.lines) > 1:
            col = [s.x1 for s in segs if abs(s.x0 - b.x0) < 1.6 * fs and abs(s.fs - fs) < 0.15 * fs and s.width > 8 * fs]
            if len(col) >= 4:
                r = min(r, max(max(col), b.x1))
        b.limit_l, b.limit_r = min(l, b.x0), max(r, b.x1)
        lo, hi = b.x0, b.x1
        if y_bot > self.margin_b:
            bottom = max(bottom, self.margin_b)
        for x0, y0, x1, y1, pd in obst + [(*v, 0.0) for v in self.hr]:
            if y1 <= y_bot + 0.25 * fs and x1 > lo and x0 < hi:
                # never eat the whole gap: spacing between paragraphs is part of the look
                bottom = max(bottom, y1 + max(0.12 * fs, 0.4 * (y_bot - y1)))
        b.limit_b = min(bottom, y_bot)

    # -- styled text ---------------------------------------------------
    def _compose(self, b: Block):
        seq: list = []     # (char, Style|None, G|None)
        cache = {}
        every = [g for ln in b.lines for g in ln.gs]
        links = {g.link for g in every}
        if len(links) == 1:
            b.link = links.pop()
            word_links = set()
        else:
            word_links = set()
            txt = defaultdict(str)
            for g in every:
                txt[g.link] += g.t
            seen = Counter()
            for g_link in dict.fromkeys(g.link for g in every if g.link >= 0):
                t = txt[g_link]
                if any(c.isalpha() for c in t) and len(t) > 1:
                    word_links.add(g_link)
                else:
                    b.marks.append((g_link, t, seen[t]))
                    seen[t] += 1

        def style(g: G) -> Style:
            f = g.g.font
            rise = round(g.rise, 1)
            lk = g.link if g.link in word_links else -1
            k = (id(f), round(g.fs, 1), round(g.hs, 2), g.g.paint, rise, lk, g.under)
            if k not in cache:
                cache[k] = Style(f, round(g.fs, 2), round(g.hs, 3), g.g.paint, f.bold, f.italic, f.mono, f.serif, rise,
                                 lk, g.under)
            return cache[k]

        for li, ln in enumerate(b.lines):
            if li and seq:
                prev = seq[-1][0]
                nxt = ln.gs[0].t or " "
                if prev.endswith(("-", "\u2010")) and len(seq) > 1 and seq[-2][0].isalpha() and nxt[0].islower():
                    seq.pop()
                elif prev.endswith("-") and len(seq) > 1 and seq[-2][0].isalnum() and nxt[0].isalnum():
                    pass
                elif prev and nxt and is_cjk(prev[-1]) and is_cjk(nxt[0]):
                    pass
                elif prev != " ":
                    seq.append((" ", None, None))
            for ch, g in with_spaces(ln.gs):
                if g is None:
                    if seq and seq[-1][0] != " ":
                        seq.append((" ", None, None))
                    continue
                seq.append((ch, style(g), g))
        self._group_atoms(b, seq)

    def _group_atoms(self, b: Block, seq):
        n = len(seq)
        flag = [False] * n
        for i, (ch, st, g) in enumerate(seq):
            if g is not None and (g.atom or (g.rise and g.fs < 0.85 * b.fs)):
                flag[i] = True
        # raised/lowered words such as "th" or a superscript phrase stay translatable
        i = 0
        while i < n:
            if flag[i] and seq[i][2] is not None and not seq[i][2].atom:
                j = i
                while j < n and (seq[j][2] is None or (seq[j][2].rise and not seq[j][2].atom)):
                    j += 1
                word = "".join(c for c, _, _ in seq[i:j]).strip()
                if len(re.findall(r"[^\W\d_]{3,}", word)) >= 2:
                    for k in range(i, j):
                        flag[k] = False
                i = max(j, i + 1)
            else:
                i += 1
        # bridge formula parts:  x = 3
        i = 0
        while i < n:
            if flag[i]:
                j = i + 1
                k = j
                while k < n and k - j < 6 and not flag[k] and (seq[k][0] in "=+-−×/()[]{}<>|,.: ±" or seq[k][0].isdigit()):
                    k += 1
                if k < n and k > j and flag[k] and any(c in "=+-−×/<>()|" for c, _, _ in seq[j:k]):
                    for q in range(j, k):
                        flag[q] = True
                    i = k
                    continue
            i += 1

        count = Counter()
        for (ch, st, g), f in zip(seq, flag):
            if g is not None and not f:
                count[st.look()] += len(ch)
        looks = {}
        for ch, st, g in seq:
            if g is not None:
                looks.setdefault(st.look(), st)
        if not count:
            b.kind = "formula"
            b.source = "".join(c for c, _, _ in seq)
            b.base = next(iter(looks.values()), None)
            return
        base_look = count.most_common(1)[0][0]
        b.base = looks[base_look]

        items: list = []
        i = 0
        while i < n:
            ch, st, g = seq[i]
            if flag[i]:
                j = i
                gl = []
                while j < n and (flag[j] or (seq[j][2] is None and j + 1 < n and flag[j + 1])):
                    if seq[j][2] is not None:
                        if gl and seq[j][2].x < gl[-1].x - 3 * b.fs:   # wrapped to next line
                            break
                        gl.append(seq[j][2])
                    j += 1
                x0 = min(q.x for q in gl)
                bars = [v for f in {q.frac for q in gl if q.frac} for v in self.frac_bars.get(f, ())]
                x1 = max([q.x1 for q in gl] + [v[1][2] for v in bars])
                items.append(Atom(gl, "".join(q.t for q in gl), x1 - x0, b.fs, bars))
                i = j
                continue
            if g is None:
                st = items[-1][1] if items and isinstance(items[-1], tuple) else b.base
                # a space between two styles belongs to the base
            look = st.look() if st else base_look
            st = looks.get(look, b.base)
            if items and isinstance(items[-1], tuple) and items[-1][1].look() == st.look():
                items[-1] = (items[-1][0] + ch, items[-1][1])
            else:
                items.append((ch, st))
            i += 1
        # drop style changes that carry no information (punctuation, spaces)
        out: list = []
        styled = sum(1 for it in items if isinstance(it, tuple) and it[1].look() != base_look)
        for it in items:
            if isinstance(it, tuple):
                t, st = it
                if st.look() != base_look and (not any(c.isalnum() for c in t) or
                                               (styled > 14 and st.look()[:2] == base_look[:2])):
                    st = b.base
                if out and isinstance(out[-1], tuple) and out[-1][1].look() == st.look():
                    out[-1] = (out[-1][0] + t, out[-1][1])
                else:
                    out.append((t, st))
            else:
                out.append(it)
        b.items = out
        src, tags = [], {}
        k = 0
        for it in out:
            if isinstance(it, Atom):
                k += 1
                tags[f"m{k}"] = it
                src.append(f"<m{k}>{_esc(it.text.strip()) or '?'}</m{k}>")
            elif it[1].look() == base_look:
                src.append(_esc(it[0]))
            else:
                k += 1
                tags[f"s{k}"] = it[1]
                t = it[0]
                lead = t[: len(t) - len(t.lstrip())]
                tail = t[len(t.rstrip()):]
                src.append(f"{lead}<s{k}>{_esc(t.strip())}</s{k}>{tail}")
        b.source = re.sub(r" {2,}", " ", "".join(src)).strip()
        b.tags = tags
        text_len = sum(len(it[0].strip()) for it in out if isinstance(it, tuple))
        atom_len = sum(len(it.glyphs) for it in out if isinstance(it, Atom))
        words = re.findall(r"[^\W\d_]{2,}", "".join(it[0] for it in out if isinstance(it, tuple)))
        plain = "".join(it[0] for it in out if isinstance(it, tuple))
        if (atom_len > 1.5 * text_len and len(words) < 4) or \
                (atom_len and "=" in plain and len(words) < 4 and len(b.lines) == 1):
            b.kind = "formula"


def _tied(info, buckets, i, step) -> bool:
    """Is run `i` an index sitting right behind a larger glyph?"""
    x0, x1, y, fs, _ = info[i]
    for k in range(int(y // step) - 2, int(y // step) + 3):
        for j in buckets.get(k, ()):
            X0, X1, Y, F, _ = info[j]
            if F > 1.2 * fs and abs(Y - y) < 0.62 * F and -0.2 * F < x0 - X1 < 0.12 * F:
                return True
    return False


def _esc(t: str) -> str:
    return t.replace("<", "‹").replace(">", "›")


URLISH = re.compile(r"^(https?://|www\.|[\w.+-]+@[\w-]+\.)\S*$|^\S+\.(com|org|net|edu|gov|io|eu|ro|md|ru)(/\S*)?$", re.I)


def needs_translation(b: Block) -> bool:
    if b.kind == "formula" or b.base is None:
        return False
    t = re.sub(r"<m\d+>.*?</m\d+>", " ", b.source)
    t = re.sub(r"</?s\d+>", "", t).strip()
    if not any(c.isalpha() for c in t):
        return False
    if len(t) <= 1:
        return False
    if all(URLISH.match(w) for w in t.split()):
        return False
    letters = sum(c.isalpha() for c in t)
    if letters <= 2 and any(c.isdigit() for c in t):
        return False
    if b.base.font.mono and len(re.findall(r"[{}\[\]\\;=<>|&$‹›]|\w\(", t)) > max(1, 0.05 * len(t)):
        return False        # source code
    # code-like identifiers: AB-1234, X200i
    if " " not in t and any(c.isdigit() for c in t) and letters <= 4:
        return False
    if re.fullmatch(r"[ivxlc]{1,6}|[IVXLC]{2,6}", t):
        return False
    if re.fullmatch(r"[A-Za-z]\.?|\(?[a-zA-Z]\)", t):
        return False
    return True
