"""Content-stream interpreter.

Walks a page (and nested form XObjects), yielding every glyph with its exact
matrix, font and colour *and* a back-reference to the operator that painted it.
That back-reference is what lets us delete just the glyphs we retypeset and
leave every other byte of the page as the author made it.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import pikepdf
from pikepdf import Array, Dictionary, Name, Object, Operator, Stream

from . import geom
from .pdffont import PdfFont

log = logging.getLogger(__name__)
MAX_DEPTH = 8


@dataclass(slots=True, eq=False)
class Glyph:
    text: str
    raw: bytes
    font: PdfFont
    size: float          # Tf operand
    m: tuple             # glyph space (1 em, unscaled by size) -> page space
    w: float             # advance in em (without spacing)
    paint: tuple         # hashable paint key: see Paint.key
    order: int
    scope: "Scope"
    instr: int
    sub: int
    idx: int             # glyph index inside the string
    adj: float           # TJ number equivalent to this glyph's displacement
    hidden: bool = False
    clip: tuple | None = None

    @property
    def x(self):
        return self.m[4]

    @property
    def y(self):
        return self.m[5]


class Paint:
    """Graphics attributes needed to repaint text identically."""
    __slots__ = ("fill", "stroke", "rmode", "lw", "alpha", "salpha", "key")

    def __init__(self, fill, stroke, rmode, lw, alpha, salpha):
        self.fill, self.stroke, self.rmode, self.lw = fill, stroke, rmode, lw
        self.alpha, self.salpha = alpha, salpha
        k = [fill[0], round(alpha, 3), rmode]
        if rmode in (1, 2, 5, 6):
            k += [stroke[0], round(lw, 3)]
        self.key = tuple(k)


@dataclass(eq=False)
class Scope:
    """One execution of a content stream."""
    owner: Object
    instructions: list
    resources: Object
    parent: "Scope | None" = None
    parent_instr: int = -1
    children: list = field(default_factory=list)


@dataclass(slots=True)
class Mark:
    kind: str       # "rule" | "rect" | "image" | "shape"
    bbox: tuple
    order: int
    filled: bool = False
    opaque: bool = True
    scope: "Scope | None" = None
    instr: int = -1         # painting operator, set when the path holds this mark alone


@dataclass
class PageContent:
    glyphs: list[Glyph]
    marks: list[Mark]
    paints: dict[tuple, Paint]
    root: Scope
    mediabox: tuple
    rotate: int


class _GS:
    __slots__ = ("ctm", "fill", "stroke", "font", "size", "tc", "tw", "th", "tl", "rise", "rmode",
                 "lw", "alpha", "salpha", "clip")

    def __init__(self):
        self.ctm = geom.IDENT
        self.fill = (("g", (0.0,)), None)
        self.stroke = (("G", (0.0,)), None)
        self.font = None
        self.size = 0.0
        self.tc = self.tw = self.tl = self.rise = 0.0
        self.th = 1.0
        self.rmode = 0
        self.lw = 1.0
        self.alpha = self.salpha = 1.0
        self.clip = None

    def copy(self):
        n = _GS.__new__(_GS)
        for s in _GS.__slots__:
            setattr(n, s, getattr(self, s))
        return n


class FontCache:
    def __init__(self):
        self._by_id: dict = {}

    def get(self, obj: Object) -> PdfFont | None:
        key = obj.objgen if obj.is_indirect else id(obj)
        f = self._by_id.get(key)
        if f is None:
            try:
                f = PdfFont(obj)
            except Exception as e:
                log.warning("unreadable font: %s", e)
                f = False
            self._by_id[key] = f
        return f or None


def hidden_ocgs(pdf: pikepdf.Pdf) -> set:
    off = set()
    try:
        d = pdf.Root.OCProperties.D
        if str(d.get("/BaseState", "/ON")) == "/OFF":
            off |= {o.objgen for o in pdf.Root.OCProperties.OCGs}
            off -= {o.objgen for o in d.get("/ON", [])}
        off |= {o.objgen for o in d.get("/OFF", [])}
    except Exception:
        pass
    return off


class Interpreter:
    def __init__(self, fonts: FontCache, off: set | None = None):
        self.fonts = fonts
        self.off = off or set()

    def run(self, page: pikepdf.Page) -> PageContent:
        self.glyphs: list[Glyph] = []
        self.marks: list[Mark] = []
        self.paints: dict = {}
        self.order = 0
        box = [float(v) for v in page.cropbox]
        box = (min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3]))
        rot = int(page.obj.get("/Rotate", 0) or 0) % 360
        res = page.obj.get("/Resources", Dictionary())
        instr = list(pikepdf.parse_content_stream(page))
        root = Scope(page.obj, instr, res)
        gs = _GS()
        gs.clip = box
        self._exec(root, gs, 0, set())
        self._occlusion(box)
        return PageContent(self.glyphs, self.marks, self.paints, root, box, rot)

    # ------------------------------------------------------------------
    def _paint_key(self, gs) -> tuple:
        p = Paint(gs.fill, gs.stroke, gs.rmode, gs.lw * abs(gs.ctm[0] * gs.ctm[3] - gs.ctm[1] * gs.ctm[2]) ** 0.5,
                  gs.alpha, gs.salpha)
        if p.key not in self.paints:
            self.paints[p.key] = p
        return p.key

    def _occluded_ocg(self, res, operand) -> bool:
        try:
            o = res.Properties[str(operand)] if isinstance(operand, Name) else operand
            return self._ocg_off(o)
        except Exception:
            return False

    def _ocg_off(self, o) -> bool:
        if o is None or not self.off:
            return False
        if o.objgen in self.off:
            return True
        if str(o.get("/Type", "")) == "/OCMD":
            g = o.get("/OCGs")
            if g is None:
                return False
            gl = list(g) if isinstance(g, Array) else [g]
            return bool(gl) and all(x.objgen in self.off for x in gl)
        return False

    def _exec(self, scope: Scope, gs: _GS, depth: int, active: set, hidden0: bool = False) -> None:
        res = scope.resources
        stack: list[_GS] = []
        tm = tlm = geom.IDENT
        path: list = []         # list of ("re"/"line"/"curve", bbox-ish)
        cur = (0.0, 0.0)
        start = cur
        pending_clip = False
        mc: list[bool] = []
        hidden = hidden0
        f = float

        def flush_path(fill: bool, stroke: bool):
            nonlocal path, pending_clip
            if path and (fill or stroke) and not hidden:
                self._add_marks(path, gs, fill, stroke, scope, i)
            if pending_clip and path:
                xs = [p for it in path for p in (it[1][0], it[1][2])]
                ys = [p for it in path for p in (it[1][1], it[1][3])]
                bb = (min(xs), min(ys), max(xs), max(ys))
                gs.clip = geom.intersect(gs.clip, bb) or (bb[0], bb[1], bb[0], bb[1])
            pending_clip = False
            path = []

        for i, ins in enumerate(scope.instructions):
            op = str(ins.operator)
            a = ins.operands
            try:
                if op in ("Tj", "TJ", "'", '"'):
                    if op == '"':
                        gs.tw, gs.tc = f(a[0]), f(a[1])
                    if op in ("'", '"'):
                        tlm = geom.mul((1, 0, 0, 1, 0, -gs.tl), tlm)
                        tm = tlm
                    items = a[0] if op == "TJ" else [a[-1]]
                    tm = self._show(scope, i, items, gs, tm, hidden)
                elif op == "Td":
                    tlm = tm = geom.mul((1, 0, 0, 1, f(a[0]), f(a[1])), tlm)
                elif op == "TD":
                    gs.tl = -f(a[1])
                    tlm = tm = geom.mul((1, 0, 0, 1, f(a[0]), f(a[1])), tlm)
                elif op == "Tm":
                    tlm = tm = tuple(f(v) for v in a)
                elif op == "T*":
                    tlm = tm = geom.mul((1, 0, 0, 1, 0, -gs.tl), tlm)
                elif op == "Tf":
                    gs.size = f(a[1])
                    gs.font = None
                    try:
                        gs.font = self.fonts.get(res.Font[str(a[0])])
                    except Exception:
                        pass
                elif op == "Tc":
                    gs.tc = f(a[0])
                elif op == "Tw":
                    gs.tw = f(a[0])
                elif op == "Tz":
                    gs.th = f(a[0]) / 100
                elif op == "TL":
                    gs.tl = f(a[0])
                elif op == "Ts":
                    gs.rise = f(a[0])
                elif op == "Tr":
                    gs.rmode = int(a[0])
                elif op == "BT":
                    tm = tlm = geom.IDENT
                elif op == "q":
                    stack.append(gs)
                    gs = gs.copy()
                elif op == "Q":
                    if stack:
                        gs = stack.pop()
                elif op == "cm":
                    gs.ctm = geom.mul(tuple(f(v) for v in a), gs.ctm)
                elif op == "re":
                    x, y, w, h = (f(v) for v in a)
                    path.append(("re", geom.rect_bbox(gs.ctm, x, y, x + w, y + h)))
                    cur = start = (x, y)
                elif op == "m":
                    cur = start = (f(a[0]), f(a[1]))
                elif op == "l":
                    n = (f(a[0]), f(a[1]))
                    path.append(("line", geom.rect_bbox(gs.ctm, *cur, *n)))
                    cur = n
                elif op in ("c", "v", "y"):
                    pts = [cur] + [(f(a[k]), f(a[k + 1])) for k in range(0, len(a), 2)]
                    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                    path.append(("curve", geom.rect_bbox(gs.ctm, min(xs), min(ys), max(xs), max(ys))))
                    cur = pts[-1]
                elif op == "h":
                    if cur != start:
                        path.append(("line", geom.rect_bbox(gs.ctm, *cur, *start)))
                    cur = start
                elif op in ("f", "F", "f*"):
                    flush_path(True, False)
                elif op in ("S", "s"):
                    flush_path(False, True)
                elif op in ("B", "B*", "b", "b*"):
                    flush_path(True, True)
                elif op == "n":
                    flush_path(False, False)
                elif op in ("W", "W*"):
                    pending_clip = True
                elif op == "w":
                    gs.lw = f(a[0])
                elif op in ("g", "rg", "k"):
                    gs.fill = ((op, tuple(round(f(v), 4) for v in a)), None)
                elif op in ("G", "RG", "K"):
                    gs.stroke = ((op, tuple(round(f(v), 4) for v in a)), None)
                elif op in ("cs", "CS"):
                    cs = self._colorspace(res, a[0])
                    n = 4 if str(a[0]) == "/DeviceCMYK" else 1
                    init = {"/DeviceRGB": (0.0,) * 3, "/DeviceCMYK": (0.0, 0.0, 0.0, 1.0)}.get(str(a[0]), None)
                    val = ((op, self._cs_id(a[0], cs), init), (cs, None))
                    if op == "cs":
                        gs.fill = val
                    else:
                        gs.stroke = val
                elif op in ("sc", "scn", "SC", "SCN"):
                    prev = gs.fill if op[0] == "s" else gs.stroke
                    csid = prev[0][1] if prev[0][0] in ("cs", "CS") else None
                    cs = prev[1][0] if prev[1] else None
                    pat = None
                    comps = []
                    for v in a:
                        if isinstance(v, Name):
                            try:
                                pat = res.Pattern[str(v)]
                            except Exception:
                                pat = None
                            comps.append(("P", pat.objgen if pat is not None else str(v)))
                        else:
                            comps.append(round(f(v), 4))
                    val = (("cs" if op[0] == "s" else "CS", csid, tuple(comps)), (cs, pat))
                    if op[0] == "s":
                        gs.fill = val
                    else:
                        gs.stroke = val
                elif op == "gs":
                    d = res.ExtGState[str(a[0])]
                    if "/ca" in d:
                        gs.alpha = f(d["/ca"])
                    if "/CA" in d:
                        gs.salpha = f(d["/CA"])
                    if "/LW" in d:
                        gs.lw = f(d["/LW"])
                    if "/Font" in d:
                        gs.font = self.fonts.get(d["/Font"][0])
                        gs.size = f(d["/Font"][1])
                elif op == "Do":
                    self._xobject(scope, i, str(a[0]), gs, depth, active, hidden)
                elif op == "INLINE IMAGE" or op == "BI":
                    self._mark_image(gs, None)
                elif op == "sh":
                    self.order += 1
                    if gs.clip and not hidden:
                        self.marks.append(Mark("shape", gs.clip, self.order, True, False))
                elif op in ("BDC", "BMC"):
                    mc.append(hidden)
                    if op == "BDC" and str(a[0]) == "/OC" and self._occluded_ocg(res, a[1]):
                        hidden = True
                elif op == "EMC":
                    if mc:
                        hidden = mc.pop()
            except Exception as e:
                log.debug("op %s failed: %s", op, e)

    # ------------------------------------------------------------------
    @staticmethod
    def _colorspace(res, name):
        s = str(name)
        if s in ("/DeviceGray", "/DeviceRGB", "/DeviceCMYK", "/Pattern"):
            return None
        try:
            return res.ColorSpace[s]
        except Exception:
            return None

    @staticmethod
    def _cs_id(name, cs):
        if cs is None:
            return str(name)
        if cs.is_indirect:
            return cs.objgen
        try:
            return cs.unparse()
        except Exception:
            return str(name)

    def _xobject(self, scope, i, name, gs, depth, active, hidden):
        xo = scope.resources.XObject[name]
        sub = str(xo.get("/Subtype", ""))
        if "/OC" in xo and self._ocg_off(xo["/OC"]):
            hidden = True
        if sub == "/Image":
            if not hidden:
                self._mark_image(gs, xo)
            return
        if sub != "/Form" or depth >= MAX_DEPTH or xo.objgen in active:
            return
        g = gs.copy()
        if "/Matrix" in xo:
            g.ctm = geom.mul(tuple(float(v) for v in xo["/Matrix"]), g.ctm)
        if "/BBox" in xo:
            b = [float(v) for v in xo["/BBox"]]
            g.clip = geom.intersect(g.clip, geom.rect_bbox(g.ctm, *b)) or (0, 0, 0, 0)
        child = Scope(xo, list(pikepdf.parse_content_stream(xo)), xo.get("/Resources", scope.resources), scope, i)
        scope.children.append(child)
        self._exec(child, g, depth + 1, active | {xo.objgen}, hidden)

    def _mark_image(self, gs, xo):
        self.order += 1
        bb = geom.rect_bbox(gs.ctm, 0, 0, 1, 1)
        bb = geom.intersect(bb, gs.clip)
        if bb:
            opaque = gs.alpha >= 0.99 and not (
                xo is not None and ("/SMask" in xo or "/Mask" in xo or xo.get("/ImageMask", False)))
            self.marks.append(Mark("image", bb, self.order, True, opaque))

    def _add_marks(self, path, gs, fill, stroke, scope=None, instr=-1):
        self.order += 1
        opaque = fill and gs.alpha >= 0.99
        if len(path) > 400:
            xs = [p for it in path for p in (it[1][0], it[1][2])]
            ys = [p for it in path for p in (it[1][1], it[1][3])]
            bb = geom.intersect((min(xs), min(ys), max(xs), max(ys)), gs.clip)
            if bb:
                self.marks.append(Mark("shape", bb, self.order, fill, False))
            return
        kinds = {k for k, _ in path}
        if kinds == {"line"} and fill and not stroke:
            bb = self._union(path)
            axis = all(b[2] - b[0] < 0.05 or b[3] - b[1] < 0.05 for _, b in path)
            path = [("re" if axis and len(path) <= 5 else "curve", bb)]
        elif "curve" in kinds:
            path = [("curve", self._union(path))]
        solo = len(path) == 1
        for k, b in path:
            thin = min(b[2] - b[0], b[3] - b[1]) < 2.6
            clip = gs.clip
            if thin:
                c = (max(b[0], clip[0]), max(b[1], clip[1]), min(b[2], clip[2]), min(b[3], clip[3]))
                if c[2] < c[0] or c[3] < c[1] or max(c[2] - c[0], c[3] - c[1]) < 1:
                    continue
                self.marks.append(Mark("rule", c, self.order, fill, opaque, scope, instr if solo else -1))
                continue
            c = geom.intersect(b, clip)
            if not c:
                continue
            self.marks.append(Mark("rect" if k == "re" else "shape", c, self.order, fill, bool(opaque and k == "re")))

    @staticmethod
    def _union(path):
        return (min(b[0] for _, b in path), min(b[1] for _, b in path),
                max(b[2] for _, b in path), max(b[3] for _, b in path))

    def _show(self, scope, i, items, gs, tm, hidden):
        font = gs.font
        size = gs.size
        if font is None:
            return tm
        th, ctm = gs.th, gs.ctm
        pk = self._paint_key(gs)
        vertical = font.vertical
        self.order += 1
        order = self.order
        for sub, it in enumerate(items):
            if not isinstance(it, pikepdf.String):
                try:
                    n = float(it)
                except (TypeError, ValueError):
                    continue
                d = -n / 1000 * size
                tm = geom.mul((1, 0, 0, 1, 0, d) if vertical else (1, 0, 0, 1, d * th, 0), tm)
                continue
            for k, c in enumerate(font.decode(bytes(it))):
                space = len(c.raw) == 1 and c.raw == b" "
                # glyph space: 1 unit == 1 em, already including size, Tz and rise
                m = geom.mul((size * th, 0, 0, size, 0, gs.rise), geom.mul(tm, ctm))
                disp = c.width * size + gs.tc + (gs.tw if space else 0)
                hid = hidden or gs.rmode in (3, 7) or vertical
                self.glyphs.append(Glyph(c.text, c.raw, font, size, m, c.width, pk, order, scope, i, sub, k,
                                         -(disp / size * 1000) if size else 0.0, hid, gs.clip))
                if c.text and not hid and c.text not in font.seen:
                    font.seen[c.text] = c
                tm = geom.mul((1, 0, 0, 1, 0, -size - gs.tc) if vertical else (1, 0, 0, 1, disp * th, 0), tm)
        return tm

    def _occlusion(self, box):
        """Flag text painted over by later opaque shapes, clipped away or off the page."""
        covers = [m for m in self.marks if m.opaque and m.filled and m.kind in ("rect", "image")
                  and geom.area(m.bbox) > 20]
        covers = covers[-400:]
        for g in self.glyphs:
            if g.hidden:
                continue
            m = g.m
            cx = m[4] + m[0] * g.w * 0.5 + m[2] * 0.3
            cy = m[5] + m[1] * g.w * 0.5 + m[3] * 0.3
            c = g.clip
            if not (c[0] - 1 <= cx <= c[2] + 1 and c[1] - 1 <= cy <= c[3] + 1):
                g.hidden = True
                continue
            for mk in covers:
                if mk.order > g.order:
                    b = mk.bbox
                    if b[0] <= cx <= b[2] and b[1] <= cy <= b[3]:
                        g.hidden = True
                        break


# ----------------------------------------------------------------------
# Removal
# ----------------------------------------------------------------------
def remove_glyphs(pdf: pikepdf.Pdf, page: pikepdf.Page, content: PageContent, doomed: set[int],
                  bars: list[Mark] = ()) -> None:
    """Delete glyphs (by id()) from the page; every other operator is preserved.

    `bars` are fraction/root bars that travel with a relocated formula.
    """
    dead_paths = {(id(b.scope), b.instr) for b in bars if b.instr >= 0}
    by_op: dict[int, dict[int, list[Glyph]]] = {}
    for g in content.glyphs:
        by_op.setdefault(id(g.scope), {}).setdefault(g.instr, []).append(g)

    def rebuild(scope: Scope) -> list | None:
        """Return the new instruction list, or None when untouched."""
        repl: dict[int, list] = {}
        for ch in scope.children:
            new = rebuild(ch)
            if new is not None:
                form = _clone_form(pdf, ch.owner, new, ch)
                nm = _add_xobject(pdf, page, scope, form)
                repl[ch.parent_instr] = [([Name(nm)], Operator("Do"))]
        for i, gl in by_op.get(id(scope), {}).items():
            if any(id(g) in doomed for g in gl):
                repl[i] = _rewrite_show(scope.instructions[i], gl, doomed)
        for sid, i in dead_paths:
            if sid == id(scope):
                repl[i] = [([], Operator("n"))]
        if not repl:
            return None
        out = []
        for i, ins in enumerate(scope.instructions):
            out.extend(repl[i]) if i in repl else out.append(ins)
        return out

    new = rebuild(content.root)
    if new is not None:
        page.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new))


def _rewrite_show(ins, glyphs, doomed) -> list:
    op = str(ins.operator)
    a = ins.operands
    pre = []
    if op == '"':
        pre = [([a[0]], Operator("Tw")), ([a[1]], Operator("Tc"))]
    if op in ("'", '"'):
        pre.append(([], Operator("T*")))
    items = list(a[0]) if op == "TJ" else [a[-1]]
    by_sub: dict[int, list[Glyph]] = {}
    for g in glyphs:
        by_sub.setdefault(g.sub, []).append(g)
    out: list = []

    def num(v):
        if out and isinstance(out[-1], float):
            out[-1] += v
        else:
            out.append(float(v))

    for sub, it in enumerate(items):
        if not isinstance(it, pikepdf.String):
            try:
                num(float(it))
            except (TypeError, ValueError):
                pass
            continue
        buf = b""
        for g in by_sub.get(sub, []):
            if id(g) in doomed:
                if buf:
                    out.append(pikepdf.String(buf))
                    buf = b""
                num(g.adj)
            else:
                buf += g.raw
        if buf:
            out.append(pikepdf.String(buf))
    arr = Array([round(v, 3) if isinstance(v, float) else v for v in out])
    return pre + [([arr], Operator("TJ"))]


def _clone_form(pdf, form: Stream, instructions, scope: Scope):
    new = pdf.make_stream(pikepdf.unparse_content_stream(instructions))
    for k, v in form.items():
        if k not in ("/Length", "/Filter", "/DecodeParms", "/F", "/FFilter", "/FDecodeParms", "/PieceInfo"):
            new[k] = v
    if getattr(scope, "own_res", None) is not None:
        new["/Resources"] = scope.own_res
    return new


def own_resources(pdf, page, scope: Scope):
    """Private, writable copy of the resources used by a scope."""
    r = getattr(scope, "own_res", None)
    if r is None:
        r = Dictionary()
        for k, v in scope.resources.items():
            r[k] = Dictionary(dict(v.items())) if isinstance(v, Dictionary) else v
        scope.own_res = r
        if scope.parent is None:
            page.obj["/Resources"] = r
            scope.own_res = r = page.obj["/Resources"]
    return r


def _add_xobject(pdf, page, scope, form) -> str:
    r = own_resources(pdf, page, scope)
    if "/XObject" not in r:
        r["/XObject"] = Dictionary()
    i = len(r["/XObject"].keys())
    while f"/TrX{i}" in r["/XObject"]:
        i += 1
    r["/XObject"][f"/TrX{i}"] = form
    return f"/TrX{i}"
