"""Fits translated text into the space of the original paragraph and emits PDF operators."""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

import pikepdf
from pikepdf import Array, Dictionary, Name, Operator

from .fonts import Embedder, Face, Matcher, OriginalFace, script_of
from .interp import PageContent, Scope, own_resources
from .layout import Atom, Block, Style, is_cjk

TAG = re.compile(r"<(/?)([sm])(\d+)>")
NO_START = set("、。，．：；！？）］｝」』】〉》〕…ー々ぁぃぅぇぉっゃゅょァィゥェォッャュョ%,.!?:;)]}")
NO_END = set("（［｛「『【〈《〔([{")
RTL_LANGS = ("ar", "he", "fa", "ur")


@dataclass(slots=True)
class Piece:
    """Shaped glyphs of one style, or an atom."""
    glyphs: list | None
    face: object
    style: Style
    w: float
    tz: float
    fs: float
    text: str = ""
    atom: Atom | None = None
    rtl: bool = False


@dataclass(slots=True)
class Word:
    pieces: list
    w: float
    space: float            # space width before the word (0 = glued)
    glue: bool = False      # may break before, but no visible space (CJK, hyphen)
    text: str = ""
    space_piece: Piece | None = None


@dataclass
class Fit:
    lines: list             # list[list[Word]]
    scale: float
    lead: float
    width: float
    penalty: float
    squeeze: float = 1.0


@lru_cache(maxsize=16)
def _hyphenator(lang: str):
    try:
        import pyphen
        code = lang.replace("-", "_")
        if code not in pyphen.LANGUAGES:
            code = pyphen.language_fallback(code)
        return pyphen.Pyphen(lang=code, left=3, right=3) if code else None
    except Exception:
        return None


def parse_tags(text: str, tags: dict):
    """Tagged translation -> [(str, tagname|None)] with atoms as ('', 'm3')."""
    out, cur, pos = [], None, 0
    skip = None
    for m in TAG.finditer(text):
        chunk = text[pos:m.start()]
        if chunk and skip is None:
            out.append((chunk, cur))
        pos = m.end()
        name = m.group(2) + m.group(3)
        if name not in tags:
            continue
        if m.group(2) == "m":
            if m.group(1):
                skip = None
            else:
                out.append(("", name))
                skip = name
        else:
            cur = None if m.group(1) else name
    if pos < len(text) and skip is None:
        out.append((text[pos:], cur))
    return out


class Typesetter:
    def __init__(self, pdf: pikepdf.Pdf, matcher: Matcher, lang: str):
        self.pdf = pdf
        self.matcher = matcher
        self.lang = lang
        self.rtl = lang.split("-")[0] in RTL_LANGS
        self.emb = Embedder(pdf)
        self.orig_ok: dict = {}
        self._orig_faces: dict = {}
        self._fallback: dict = {}

    # -- which fonts can stay ------------------------------------------
    def decide_fonts(self, texts: dict) -> None:
        """texts: PdfFont -> all characters needed in that font."""
        for font, chars in texts.items():
            need = {c for c in chars if not c.isspace()}
            self.orig_ok[id(font)] = not getattr(font, "synthetic", None) and bool(need) and need <= set(font.seen) and not self.rtl and \
                not any(script_of(c) != "latn" for c in need)

    def face_for(self, st: Style):
        if self.orig_ok.get(id(st.font)):
            f = self._orig_faces.get(id(st.font))
            if f is None:
                f = self._orig_faces[id(st.font)] = OriginalFace(st.font)
            return f, st.hs, 1.0
        face, hz, size = self.matcher.match(st.font)
        return face, hz * st.hs, size

    # -- shaping -------------------------------------------------------
    def _pieces(self, text: str, st: Style) -> list[Piece]:
        face, tz, size = self.face_for(st)
        runs: list = []
        arab = self.rtl and (_strong(text) != 2)     # neutral signs follow the paragraph, or their word
        way = tail = 0
        if self.rtl and _strong(text) == 2:
            tail = len(text) - len(text.rstrip(".,;:!?…"))
        for n, ch in enumerate(text):
            f, t, z = face, tz, size
            k = _strong(ch)
            turn = self.rtl and (k and way and k != way or tail and n == len(text) - tail)
            way = k or way
            if unicodedata.combining(ch) and runs:
                runs[-1][1] += ch
                continue
            if not face.has(ch) and ch not in "\u200b\u200e\u200f\u00ad":
                k = (ch, face.key)
                fb = self._fallback.get(k)
                if fb is None:
                    base = face if isinstance(face, Face) else self.matcher.match(st.font)[0]
                    fb = base if base.has(ch) else self.matcher.fallback(ch, base, st.bold, st.serif, self.lang)
                    self._fallback[k] = fb or False
                if fb:
                    f, t, z = fb, st.hs, 1.0
            if runs and runs[-1][0] is f and not turn:
                runs[-1][1] += ch
            else:
                runs.append([f, ch, t, z])
        out = []
        for f, s, t, z in runs:
            rtl = _strong(s) == 1 or (arab and _strong(s) == 0)
            gl = f.shape(s, self.lang, rtl)
            fs = st.fs * z
            out.append(Piece(gl, f, st, sum(g[1] for g in gl) * fs * t, t, fs, s, None, rtl))
        return out

    def words(self, b: Block, text: str) -> list[Word]:
        words: list[Word] = []
        cur: list[Piece] = []
        ctext = ""
        pend = 0.0
        pend_piece = None
        glue = False

        def close():
            nonlocal cur, pend, glue, ctext, pend_piece
            if cur:
                words.append(Word(cur, sum(p.w for p in cur), pend, glue, ctext, pend_piece))
                cur, pend, glue, ctext, pend_piece = [], 0.0, False, "", None

        for chunk, tag in parse_tags(text, b.tags):
            if tag and tag[0] == "m":
                a: Atom = b.tags[tag]
                cur.append(Piece(None, None, b.base, a.width, 1.0, b.base.fs, "", a))
                ctext += "\ufffc"
                continue
            st = b.tags[tag] if tag else b.base
            for part in re.findall(r"\s+|[^\s]+", chunk):
                if part.isspace():
                    close()
                    sp = self._pieces(" ", st)
                    pend = sp[0].w if sp else st.fs * 0.25
                    pend_piece = sp[0] if sp else None
                    continue
                for j, bit in enumerate(_breaks(part)):
                    if j or (cur and ctext and is_cjk(ctext[-1]) and is_cjk(bit[0]) and bit[0] not in NO_START
                             and ctext[-1] not in NO_END):
                        close()
                        glue = True
                    cur += self._pieces(bit, st)
                    ctext += bit
        close()
        return words

    # -- line breaking -------------------------------------------------
    def _break(self, words, width, scale, indent=0.0, tz=1.0, hyph=None, min_fill=0.0, room=None):
        full = width
        if room:
            width = room(0, full)
        lines, cur, x = [], [], indent
        k = scale * tz
        i = 0
        words = list(words)
        while i < len(words):
            w = words[i]
            need = (w.space * k if cur else 0) + w.w * k
            if cur and x + need > width + 0.01:
                if hyph and width - x > min_fill * width:
                    parts = self._hyphenate(w, (width - x - w.space * k) / k, hyph)
                    if parts:
                        cur.append(parts[0])
                        words[i] = parts[1]
                lines.append(cur)
                cur, x = [], 0.0
                if room:
                    width = room(len(lines), full)
                continue
            cur.append(w)
            x += need
            i += 1
        if cur:
            lines.append(cur)
        return lines

    def _hyphenate(self, w: Word, room: float, hyph):
        if len(w.pieces) != 1 or w.pieces[0].atom or len(w.text) < 7:
            return None
        p = w.pieces[0]
        m = re.match(r"^\W*([^\W\d_]+)", w.text)
        if not m or not isinstance(p.face, (Face, OriginalFace)) or (w.text[:1].isupper() and w.text.isupper()):
            return None
        core, off = m.group(1), m.start(1)
        best = None
        for pos in hyph.positions(core):
            head = w.text[:off + pos] + "-"
            hp = self._pieces(head, p.style)
            if sum(q.w for q in hp) <= room:
                best = (off + pos, hp)
        if not best:
            return None
        tail = w.text[best[0]:]
        tp = self._pieces(tail, p.style)
        return (Word(best[1], sum(q.w for q in best[1]), w.space, w.glue, w.text[:best[0]] + "-", w.space_piece),
                Word(tp, sum(q.w for q in tp), 0.0, True, tail, None))

    # -- fitting -------------------------------------------------------
    def fit(self, b: Block, words: list[Word], cap: float = 1.0) -> Fit:
        n0 = len(b.lines)
        fs = b.fs
        total = sum(w.w + w.space for w in words)
        longest = max((w.w for w in words), default=0)
        w0 = b.x1 - b.x0
        if b.align == "center":
            cx = (b.lines[0].cx if n0 == 1 else (b.x0 + b.x1) / 2)
            wide = 2 * min(cx - b.limit_l, b.limit_r - cx)
        elif b.align == "right":
            wide = b.x1 - b.limit_l
        else:
            wide = b.limit_r - b.x0
        wide = max(wide, w0)
        if n0 == 1:
            widths = [wide]
        else:
            # the true column is often a little wider than the ragged lines suggest
            widths = [w0] if b.justify or wide < w0 * 1.01 else [w0 + min(0.4 * fs, wide - w0), min(wide, w0 * 1.2 + fs)]
        y_last = b.top - (n0 - 1) * b.lead
        slack = max(0.0, y_last - 0.22 * fs - b.limit_b)
        avail = (n0 - 1) * b.lead + slack
        lead1 = b.lead if n0 > 1 else min(b.lead, fs * 1.18)
        room = None
        if b.notches and b.align == "left":
            def room(i, w):
                y = b.top - i * lead1
                for y0, y1, x in b.notches:
                    if y1 > y - 0.15 * fs and y0 < y + 0.7 * fs:
                        w = min(w, max(x - b.x0, 2 * fs))
                return w
        hyph = None
        cjk = any(is_cjk(c) for w in words for c in w.text[:1])
        head = b.base.bold and n0 < 4
        if not cjk and not self.rtl and n0 > 1 and (b.justify or (w0 < 14 * fs and not head) or longest > w0):
            hyph = _hyphenator(self.lang)
        min_scale = max(0.42, min(0.95, 4.2 / fs))
        best: Fit | None = None
        s = cap
        while s >= min_scale - 1e-6:
            for wi, W in enumerate(widths):
                for tz in (1.0, 0.965):
                    base_pen = 5.0 * (1 - s) + 2.2 * (1 - tz) + 0.12 * wi
                    if best and base_pen >= best.penalty:
                        continue
                    if longest * s * tz > W * 1.002 and s > min_scale + 0.03 and not hyph:
                        continue
                    ind = b.indent if b.align == "left" and n0 > 1 and not self.rtl else 0.0
                    if n0 == 1 and total * s * tz <= W * 1.002:
                        lines = [list(words)]
                    else:
                        lines = self._break(words, W, s, ind, tz, hyph, 0.12, room)
                    n = len(lines)
                    over = max((self._line_w(l, s * tz) for l in lines), default=0) > W * 1.004 + (0 if n > 1 else 0.5)
                    if over and s > min_scale + 0.03:
                        continue
                    for lr in (1.0, 0.96, 0.92, 0.88):
                        ld = max(lead1 * lr * (1 if s > 0.97 else (0.5 + 0.5 * s)), fs * s * 1.0)
                        need = (n - 1) * ld
                        if need > avail + 0.02 * fs:
                            continue
                        extra = max(0.0, need - (n0 - 1) * b.lead) / max(b.lead, 1)
                        pen = base_pen + 2.5 * (1 - lr) + (0.42 * extra / max(1, n0 ** 0.6))
                        if n0 == 1 and n > 1:
                            pen += 0.35
                        if best is None or pen < best.penalty:
                            best = Fit(lines, s, ld, W, pen, tz)
                        break
            if best and 5.0 * (1 - s) > best.penalty:
                break
            s -= 0.02
        if best is None:
            s = min_scale
            W = widths[-1]
            lines = self._break(words, W, s, 0, 0.9, None, 0, room) if n0 > 1 or slack > b.lead else [list(words)]
            need = max(1, len(lines) - 1)
            ld = min(b.lead, max(avail / need, fs * s * 0.95))
            m = max((self._line_w(l, s) for l in lines), default=1)
            tz = min(1.0, max(0.6, W / m)) if m > 0 else 1
            best = Fit(lines, s, ld, W, 9.0, tz)
        return best

    @staticmethod
    def _line_w(line, k):
        return sum(w.w * k + (w.space * k if i else 0) for i, w in enumerate(line))


def _breaks(part: str) -> list[str]:
    """Break opportunities inside a space-free chunk."""
    out, cur = [], ""
    for i, ch in enumerate(part):
        if cur:
            p = cur[-1]
            if (is_cjk(ch) or is_cjk(p)) and ch not in NO_START and p not in NO_END:
                out.append(cur)
                cur = ""
            elif p in "-–—/" and len(cur) > 2 and ch.isalpha() and cur[-2].isalpha():
                out.append(cur)
                cur = ""
        cur += ch
    if cur:
        out.append(cur)
    return out


# ----------------------------------------------------------------------
class PageWriter:
    """Accumulates operators that paint the translated text of one page."""

    def __init__(self, ts: Typesetter, page: pikepdf.Page, content: PageContent):
        self.ts = ts
        self.page = page
        self.content = content
        self.ops: list = []
        self.res = None
        self._names: dict = {}
        self._paint = None
        self.rects_after: list = []
        self.columns: list = []     # all blocks of the page

    def _resource(self, kind: str, prefix: str, obj, key) -> Name:
        k = (kind, key)
        if k in self._names:
            return self._names[k]
        r = own_resources(self.ts.pdf, self.page, self.content.root)
        if kind not in r:
            r[kind] = Dictionary()
        i = len(self._names)
        while f"/{prefix}{i}" in r[kind]:
            i += 1
        r[kind][f"/{prefix}{i}"] = obj
        n = self._names[k] = Name(f"/{prefix}{i}")
        return n

    def op(self, name, *args):
        self.ops.append(([round(a, 4) if isinstance(a, float) else a for a in args], Operator(name)))

    def set_paint(self, key, embolden=0.0):
        if self._paint == (key, embolden):
            return
        self._paint = (key, embolden)
        p = self.content.paints[key]
        self._color(p.fill, False)
        if p.rmode in (1, 2):
            self._color(p.stroke, True)
            self.op("w", float(p.lw))
        elif embolden:
            self._color(p.fill, True)
            self.op("w", float(embolden))
        self.op("Tr", p.rmode if p.rmode in (1, 2) else 2 if embolden else 0)
        gs = Dictionary(Type=Name.ExtGState, ca=round(p.alpha, 3), CA=round(p.salpha if not embolden else p.alpha, 3))
        self.op("gs", self._resource("/ExtGState", "TrG", gs, (round(p.alpha, 3), round(p.salpha, 3))))

    def _color(self, c, stroke):
        (spec, objs) = c
        kind = spec[0].lower()
        if kind in ("g", "rg", "k"):
            self.op(kind.upper() if stroke else kind, *spec[1])
            return
        cs, pat = (objs or (None, None)) if isinstance(objs, tuple) else (None, None)
        if cs is not None:
            nm = self._resource("/ColorSpace", "TrC", cs, spec[1])
        elif isinstance(spec[1], str):
            nm = Name(spec[1])
        else:
            self.op("G" if stroke else "g", 0.0)
            return
        self.op("CS" if stroke else "cs", nm)
        comps = spec[2]
        if comps is None:
            return
        args = []
        for v in comps:
            if isinstance(v, tuple):
                if pat is None:
                    return
                args.append(self._resource("/Pattern", "TrP", pat, v[1]))
            else:
                args.append(float(v))
        self.op("SCN" if stroke else "scn", *args)

    # ------------------------------------------------------------------
    def draw(self, b: Block, f: Fit) -> list[dict]:
        """Paint a block; returns the placed pieces (for links, underlines, checks)."""
        t = math.radians(b.angle)
        co, si = math.cos(t), math.sin(t)
        if b.angle % 90 == 0:
            co, si = round(co), round(si)
        placed = []
        n = len(f.lines)
        k = f.scale * f.squeeze
        rtl = self.ts.rtl
        y = b.top
        if len(b.lines) == 1 and n > 1 and b.scan is None:
            y = b.top
        for i, line in enumerate(f.lines):
            lw = self.ts._line_w(line, k)
            last = i == n - 1
            ind = b.indent if (i == 0 and b.align == "left" and len(b.lines) > 1) else 0.0
            stretch = 0.0
            align = b.align
            if rtl and align == "left":
                align = "rtl"
            if align == "center":
                cx = b.lines[0].cx if len(b.lines) == 1 else (b.x0 + b.x1) / 2
                x = cx - lw / 2
                x = max(b.limit_l, min(x, b.limit_r - lw)) if lw <= b.limit_r - b.limit_l else x
            elif align == "right":
                x = b.x1 - lw
            elif align == "rtl":
                right = b.x1 if len(b.lines) > 1 or lw <= b.x1 - b.x0 else min(b.limit_r, b.x0 + lw)
                right = max(right, min(b.limit_r, self.column_right(b)))
                x = right - lw - ind
            else:
                x = b.x0 + ind
            if b.justify and not last:
                gaps = sum(1 for j, w in enumerate(line) if j and w.space)
                rw = f.width
                for y0, y1, nx in b.notches:
                    if y1 > y - 0.15 * b.fs and y0 < y + 0.7 * b.fs:
                        rw = min(rw, nx - b.x0)
                room = rw - (ind if align in ("left", "rtl") else 0) - lw
                if gaps and 0 < room < gaps * 0.95 * b.fs:
                    stretch = room / gaps
                    if align == "rtl":
                        x -= room
                elif not gaps and 0 < room < 0.06 * f.width and len(line) > 6:
                    stretch = 0.0
            seq = line
            if rtl or any(p.rtl for w in line for p in w.pieces):
                seq = _bidi(line, rtl)
            after = {id(p): q for p, q in zip(line, line[1:])} if rtl else {}
            prev = None
            for j, w in enumerate(seq):
                if j:
                    g = max(w.space, prev.space) if rtl and not (w.glue and prev.glue) else w.space
                    if g:
                        gap = g * k + stretch
                        sp = w.space_piece or prev.space_piece
                        if sp is not None:
                            placed.append({"p": sp, "x": x, "y": y, "w": gap, "space": True, "text": " ", "line": i})
                        x += gap
                for p in (_pieces_in_order(w, after.get(id(w))) if rtl else w.pieces):
                    placed.append({"p": p, "x": x, "y": y, "w": p.w * k, "space": False, "text": p.text, "line": i})
                    x += p.w * k
                prev = w
            y -= f.lead
        self._emit(placed, f, co, si)
        self._underline(placed, f.scale, co, si)
        return placed

    def column_right(self, b: Block) -> float:
        """Right edge of the column a block starts in, where right-to-left text begins."""
        same = [o for o in self.columns if o.angle == b.angle and abs(o.x0 - b.x0) < 3 and o.align == "left" and o.fs < 1.6 * b.fs]
        lo, hi, edge = b.lines[-1].y, b.top, b.x1
        grown = True
        while grown:        # neighbours above and below, until a real gap
            grown = False
            for o in same:
                a, c = o.lines[-1].y, o.top
                if (a < lo or c > hi) and a - hi < 3.2 * b.fs and lo - c < 3.2 * b.fs:
                    lo, hi, edge, grown = min(lo, a), max(hi, c), max(edge, o.x1), True
        return edge

    def _underline(self, placed, s, co, si):
        run = None
        for d in placed + [None]:
            st = d["p"].style if d else None
            u = st.under if st else None
            if run and (u is None or d["line"] != run[4] or u != run[3]):
                (off, th) = run[3]
                self.rects_after.append((run[0], run[1] - off * s - th * s / 2, run[2] - run[0], th * s, co, si, run[5]))
                run = None
            if u:
                if run:
                    run[2] = d["x"] + d["w"]
                elif not d["space"]:
                    run = [d["x"], d["y"], d["x"] + d["w"], u, d["line"], st.paint]

    def _emit(self, placed, f: Fit, co, si):
        self.op("BT")
        run = None      # [face, fs, tz, x0, y, items, xcur]
        s, sq = f.scale, f.squeeze

        def flush():
            nonlocal run
            if not run:
                return
            face, st, fs, tz, x0, yy, arr, _ = run
            emb = fs * 0.03 if getattr(face, "embolden", False) else 0.0
            self.set_paint(st.paint, emb)
            if isinstance(face, OriginalFace):
                nm = self._resource("/Font", "TrO", face.font.obj, face.key)
            else:
                nm = self._resource("/Font", "TrF", self.ts.emb.ref(face)["obj"], face.path)
            self.op("Tf", nm, float(fs))
            sl = 0.21 if getattr(face, "slant", False) else 0.0
            X, Y = x0 * co - yy * si, x0 * si + yy * co
            self.op("Tm", float(co * tz), float(si * tz), float(-si + sl * co), float(co + sl * si), float(X), float(Y))
            out, buf = [], b""
            for it in arr:
                if isinstance(it, bytes):
                    buf += it
                elif abs(it) > 0.05:
                    if buf:
                        out.append(pikepdf.String(buf))
                        buf = b""
                    out.append(round(it, 2))
            if buf:
                out.append(pikepdf.String(buf))
            self.ops.append(([Array(out)], Operator("TJ")))
            run = None

        for d in placed:
            p: Piece = d["p"]
            if p.atom is not None:
                flush()
                self._atom(p.atom, d["x"], d["y"], s, sq, co, si)
                continue
            fs, tz = p.fs * s, p.tz * sq
            yy = d["y"] + p.style.rise * s
            if run and not (run[0] is p.face and run[1].paint == p.style.paint and abs(run[2] - fs) < 1e-3
                            and abs(run[3] - tz) < 1e-4 and abs(run[5] - yy) < 1e-3):
                flush()
            if run is None:
                run = [p.face, p.style, fs, tz, d["x"], yy, [], d["x"]]
            unit = fs * tz / 1000
            arr = run[6]
            delta = d["x"] - run[7]
            if abs(delta) > 0.001:
                arr.append(-delta / unit)
            orig = isinstance(p.face, OriginalFace)
            used = None if orig else self.ts.emb.ref(p.face)["used"]
            x = d["x"]
            if d["space"] and orig and not p.face.font.seen.get(" "):
                run[7] = d["x"]
                continue
            for gid, adv, dx, dy, src in p.glyphs:
                if orig:
                    if gid is None:
                        arr.append(-adv * 1000)
                    else:
                        arr.append(gid)
                    x += adv * fs * tz
                    continue
                if src or gid not in used:
                    used[gid] = used.get(gid) or src
                nat = p.face.hmtx[p.face.tt.getGlyphOrder()[gid]][0] / p.face.upem
                if abs(dy) > 0.001:
                    # marks need vertical placement: use text rise
                    x_here = x
                    flush()
                    self.op("Ts", float(dy * fs))
                    run = [p.face, p.style, fs, tz, x_here + dx * fs * tz, yy, [gid.to_bytes(2, "big")], 0.0]
                    flush()
                    self.op("Ts", 0.0)
                    x += adv * fs * tz
                    run = [p.face, p.style, fs, tz, x, yy, [], x]
                    arr = run[6]
                    continue
                if dx:
                    arr.append(-dx * 1000)
                arr.append(gid.to_bytes(2, "big"))
                rest = adv - nat - dx
                if abs(rest) > 0.0005:
                    arr.append(-rest * 1000)
                x += adv * fs * tz
            run[7] = x
            if d["space"]:
                # the space was stretched: account for it on the next piece
                pass
        flush()
        self.op("ET")

    def _atom(self, a: Atom, x, y, s, sq, co, si):
        g0 = min(a.glyphs, key=lambda g: g.x)
        for g in a.glyphs:
            gl = g.g
            lx = x + (g.x - g0.x) * s * sq
            ly = y + (g.y - g.base) * s
            self.set_paint(gl.paint)
            nm = self._resource("/Font", "TrO", gl.font.obj, ("orig", id(gl.font)))
            m = gl.m
            self.op("Tf", nm, 1)
            self.op("Tm", float(m[0] * s * sq), float(m[1] * s * sq), float(m[2] * s), float(m[3] * s),
                    float(lx * co - ly * si), float(lx * si + ly * co))
            self.ops.append(([Array([pikepdf.String(gl.raw)])], Operator("TJ")))
        for mk, (bx0, by0, bx1, by1) in a.bars:
            x0 = x + (bx0 - g0.x) * s * sq
            w = (bx1 - bx0) * s * sq
            y0 = y + (by0 - g0.base) * s
            h = max(by1 - by0, 0.4) * s
            self.rects_after.append((x0, y0, w, h, co, si, a.glyphs[0].g.paint))

    def rect(self, x, y, w, h, co, si, paint):
        p = self.content.paints[paint]
        self._color(p.fill, False)
        self._paint = None
        pts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
        pts = [(px * co - py * si, px * si + py * co) for px, py in pts]
        self.op("m", float(pts[0][0]), float(pts[0][1]))
        for q in pts[1:]:
            self.op("l", float(q[0]), float(q[1]))
        self.op("f")

    def commit(self):
        """Append our operators after the (balanced) original content."""
        for r in self.rects_after:
            self.rect(*r)
        if not self.ops:
            return
        body = pikepdf.unparse_content_stream(self.ops)
        old = self.page.obj.get("/Contents")
        if isinstance(old, Array):
            data = b"\n".join(c.read_bytes() for c in old)
        elif old is not None:
            data = old.read_bytes()
        else:
            data = b""
        bal = _balance(self.content.root)
        self.page.obj.Contents = self.ts.pdf.make_stream(
            b"q\n" + data + b"\n" + b"Q\n" * (1 + bal) + b"q\n" + body + b"\nQ\n")


def _balance(scope: Scope) -> int:
    d = 0
    for ins in scope.instructions:
        o = str(ins.operator)
        if o == "q":
            d += 1
        elif o == "Q":
            d = max(0, d - 1)
    return d


def _strong(s: str) -> int:
    """Direction of the first directional character: 1 right-to-left, 2 left-to-right, 0 none."""
    for c in s:
        b = unicodedata.bidirectional(c)
        if b in ("R", "AL"):
            return 1
        if b in ("L", "EN", "AN"):
            return 2
    return 0


def _pieces_in_order(w: Word, after: Word | None) -> list[Piece]:
    """Pieces of one word from left to right on a right-to-left line."""
    ps = w.pieces
    if len(ps) < 2:
        return ps
    if _strong(w.text) != 2 or any(p.rtl for p in ps):
        return ps[::-1]
    # Latin word or number: closing punctuation belongs to the sentence around it
    if after is None or _strong(after.text) != 2:
        k = len(ps)
        while k > 1 and not ps[k - 1].atom and not ps[k - 1].text.strip(".,;:!?…"):
            k -= 1
        return ps[k:][::-1] + ps[:k]
    return ps


def _bidi(line: list[Word], rtl: bool) -> list[Word]:
    """Word-level reordering (rule L2) with a right-to-left or left-to-right base."""
    base = 1 if rtl else 0
    lv = []
    for w in line:
        d = None
        for ch in w.text:
            b = unicodedata.bidirectional(ch)
            if b in ("R", "AL"):
                d = 1
                break
            if b in ("L", "EN", "AN"):
                d = 2 if rtl else 0
                break
        lv.append(d)
    for i, v in enumerate(lv):
        if v is None:
            p = next((x for x in reversed(lv[:i]) if x is not None), base)
            q = next((x for x in lv[i + 1:] if x is not None), base)
            lv[i] = p if p == q else base
    out = list(line)
    idx = list(range(len(line)))
    for level in range(max(lv, default=0), 0, -1):
        i = 0
        while i < len(idx):
            if lv[idx[i]] >= level:
                j = i
                while j < len(idx) and lv[idx[j]] >= level:
                    j += 1
                idx[i:j] = idx[i:j][::-1]
                i = j
            else:
                i += 1
    return [out[i] for i in idx]
