"""Replacement fonts: choosing, downloading, shaping and embedding.

PDF fonts are nearly always subset to the letters of the source language, so a
translation needs a look-alike that has the missing glyphs. We pick it by name
first (Arial -> Arimo, Calibri -> Carlito, any Google font -> itself) and by
measured glyph widths otherwise, then correct the residual width difference.
"""
from __future__ import annotations

import io
import logging
import os
import re
import threading
import urllib.parse
import urllib.request
from functools import lru_cache
from pathlib import Path

import pikepdf
import uharfbuzz as hb
from fontTools import subset
from fontTools.ttLib import TTFont
from pikepdf import Array, Dictionary, Name

from .pdffont import PdfFont

log = logging.getLogger(__name__)
logging.getLogger("fontTools").setLevel(logging.ERROR)

ROOT = Path(__file__).resolve().parents[2]
BUNDLED = ROOT / "assets" / "fonts"
CACHE = Path(os.environ.get("FONT_CACHE_DIR") or Path(os.environ.get("DATA_DIR") or ROOT / "data") / "fonts")
ONLINE = os.environ.get("FONT_DOWNLOAD", "1") != "0"

NAME_MAP = [
    (r"arialnarrow|helvetica.*(cond|narrow|cn)\b|frutiger.*cn|univers.*cond", "Roboto Condensed"),
    (r"arial|helvet|liberationsans|nimbussan|arimo|swiss|freesans|heveltica", "Arimo"),
    (r"timesnewroman|^times|nimbusrom|tinos|liberationserif|^tim|termes|freeserif|newtx|txr|mathptm", "Tinos"),
    (r"courier|cousine|liberationmono|nimbusmon|consolas|menlo|lucidaconsole|cmtt|sftt|lmmono|inconsolata|monaco", "Cousine"),
    (r"calibri|carlito", "Carlito"),
    (r"cambria|caladea", "Caladea"),
    (r"georgia|gelasio", "Gelasio"),
    (r"^(cmss|lmsans|sfss)", "CMU Sans"),
    (r"^(cm[a-z]{1,4}\d|sf[a-z]{2}\d|ec[a-z]{2}\d|lmroman|cmu|latinmodern|computermodern)", "CMU Serif"),
    (r"segoeui|opensans|droidsans", "Open Sans"),
    (r"franklin", "Libre Franklin"),
    (r"baskerville", "Libre Baskerville"),
    (r"bodoni", "Libre Bodoni"),
    (r"caslon", "Libre Caslon Text"),
    (r"trebuchet", "Fira Sans"),
    (r"garamond", "EB Garamond"),
    (r"sourcesans", "Source Sans 3"),
    (r"proximanova|gotham|montserrat", "Montserrat"),
    (r"myriad", "PT Sans"),
    (r"minion", "PT Serif"),
    (r"futura|avenir|centurygothic", "Poppins"),
    (r"sfpro|sanfrancisco|^inter", "Inter"),
]
SANS = ["Arimo", "Open Sans", "Roboto", "Carlito", "Noto Sans", "Montserrat", "Roboto Condensed"]
SERIF = ["Tinos", "Caladea", "Gelasio", "Noto Serif", "CMU Serif"]

SCRIPT_FAMILIES = {
    "arab": ["Noto Naskh Arabic", "Noto Sans Arabic"], "hebr": ["Noto Sans Hebrew", "Noto Serif Hebrew"],
    "deva": ["Noto Sans Devanagari"], "beng": ["Noto Sans Bengali"], "taml": ["Noto Sans Tamil"],
    "thai": ["Noto Sans Thai"], "geor": ["Noto Sans Georgian"], "armn": ["Noto Sans Armenian"],
    "hans": ["Noto Sans SC", "Noto Serif SC"], "hant": ["Noto Sans TC", "Noto Serif TC"],
    "jpan": ["Noto Sans JP", "Noto Serif JP"], "kore": ["Noto Sans KR", "Noto Serif KR"],
    "sym": ["Noto Sans Symbols", "Noto Sans Symbols 2", "Noto Sans Math"],
}
_RANGES = [
    (0x0590, 0x05FF, "hebr"), (0xFB1D, 0xFB4F, "hebr"), (0x0600, 0x06FF, "arab"), (0x0750, 0x077F, "arab"),
    (0xFB50, 0xFDFF, "arab"), (0xFE70, 0xFEFF, "arab"), (0x0900, 0x097F, "deva"), (0x0980, 0x09FF, "beng"),
    (0x0B80, 0x0BFF, "taml"), (0x0E00, 0x0E7F, "thai"), (0x10A0, 0x10FF, "geor"), (0x0530, 0x058F, "armn"),
    (0x1100, 0x11FF, "kore"), (0xAC00, 0xD7AF, "kore"), (0x3130, 0x318F, "kore"), (0x3040, 0x30FF, "jpan"),
    (0x2E80, 0x303F, "han"), (0x3400, 0x9FFF, "han"), (0xF900, 0xFAFF, "han"), (0xFF00, 0xFFEF, "han"),
    (0x20000, 0x3FFFF, "han"),
]


def script_of(ch: str) -> str:
    o = ord(ch)
    if o < 0x0530:
        return "latn"
    for a, b, s in _RANGES:
        if a <= o <= b:
            return s
    return "latn" if 0x1E00 <= o <= 0x20CF else "sym"


# ----------------------------------------------------------------------
# files
# ----------------------------------------------------------------------
def _slug(family: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", family.lower()).strip("-")


def _find(family, weight, italic) -> Path | None:
    name = f"{_slug(family)}-{weight}{'i' if italic else ''}"
    for d in (BUNDLED, CACHE):
        for ext in (".ttf", ".otf"):
            p = d / (name + ext)
            if p.exists():
                return p
    return None


_failed: set = set()
_lock = threading.Lock()


@lru_cache(maxsize=1)
def _google_names() -> dict[str, str]:
    p = ROOT / "assets" / "google_fonts.txt"
    if not p.exists():
        return {}
    return {re.sub(r"[^a-z0-9]", "", n.lower()): n for n in p.read_text().splitlines() if n}


def download(family: str, weight: int, italic: bool, dest: Path | None = None) -> Path | None:
    p = _find(family, weight, italic)
    if p or not ONLINE:
        return p
    key = (family, weight, italic)
    with _lock:
        if key in _failed:
            return None
        p = _find(family, weight, italic)
        if p:
            return p
        spec = f"ital,wght@{int(italic)},{weight}" if italic else f"wght@{weight}"
        url = f"https://fonts.googleapis.com/css2?family={urllib.parse.quote_plus(family)}:{spec}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "font-fetch/1.0"})
            css = urllib.request.urlopen(req, timeout=8).read().decode()
            m = re.search(r"url\((https://fonts\.gstatic\.com/[^)]+)\)", css)
            data = urllib.request.urlopen(m.group(1), timeout=60).read()
            d = dest or CACHE
            d.mkdir(parents=True, exist_ok=True)
            out = d / f"{_slug(family)}-{weight}{'i' if italic else ''}.ttf"
            tmp = out.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_bytes(data)
            tmp.replace(out)
            return out
        except Exception as e:
            log.info("font %s not available: %s", key, e)
            _failed.add(key)
            return None


# ----------------------------------------------------------------------
# faces
# ----------------------------------------------------------------------
class Face:
    """A replacement font program."""

    def __init__(self, path: Path, synthetic_italic=False, synthetic_bold=False):
        self.path = path
        self.slant = synthetic_italic
        self.embolden = synthetic_bold
        self.tt = TTFont(path, lazy=True)
        self.upem = self.tt["head"].unitsPerEm
        self.cmap = self.tt.getBestCmap()
        blob = hb.Blob.from_file_path(str(path))
        self.hbfont = hb.Font(hb.Face(blob))
        self.order = {n: i for i, n in enumerate(self.tt.getGlyphOrder())}
        self.hmtx = self.tt["hmtx"]
        os2 = self.tt["OS/2"] if "OS/2" in self.tt else None
        self.xheight = (getattr(os2, "sxHeight", 0) or 0) / self.upem
        self._cache: dict = {}
        self.key = (str(path), synthetic_italic, synthetic_bold)
        self._l = threading.Lock()

    def has(self, ch: str) -> bool:
        return ord(ch) in self.cmap

    def width(self, ch: str) -> float | None:
        g = self.cmap.get(ord(ch))
        return self.hmtx[g][0] / self.upem if g else None

    def shape(self, text: str, lang: str = "en", rtl: bool = False):
        """-> [(gid, advance, dx, dy, source_text)], widths in em."""
        k = (text, rtl)
        r = self._cache.get(k)
        if r is not None:
            return r
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        buf.direction = "rtl" if rtl else "ltr"
        buf.language = lang
        with self._l:
            hb.shape(self.hbfont, buf, {"liga": script_of(text[0]) != "latn", "kern": True})
        u = self.upem
        infos, pos = buf.glyph_infos, buf.glyph_positions
        starts = sorted({i.cluster for i in infos}) + [len(text)]
        nxt = dict(zip(starts, starts[1:]))
        out, used = [], set()
        for i, p in zip(infos, pos):
            src = "" if i.cluster in used else text[i.cluster:nxt[i.cluster]]
            used.add(i.cluster)
            out.append((i.codepoint, p.x_advance / u, p.x_offset / u, p.y_offset / u, src))
        if len(self._cache) > 50000:
            self._cache.clear()
        self._cache[k] = out
        return out


class OriginalFace:
    """The document's own font, usable when every needed letter is known to exist in it."""
    slant = embolden = False

    def __init__(self, font: PdfFont):
        self.font = font
        self.key = ("orig", id(font))

    def has(self, ch: str) -> bool:
        return ch in self.font.seen or (ch == " ")

    def width(self, ch):
        c = self.font.seen.get(ch)
        return c.width if c else (0.25 if ch == " " else None)

    def shape(self, text, lang="en", rtl=False):
        out = []
        for ch in text:
            c = self.font.seen.get(ch)
            out.append((c.raw if c else None, c.width if c else 0.25, 0.0, 0.0, ch))
        return out


@lru_cache(maxsize=256)
def _face(path: str, si: bool, sb: bool) -> Face:
    return Face(Path(path), si, sb)


def get_face(family: str, weight: int = 400, italic: bool = False) -> Face | None:
    if family.startswith("CMU") or weight in (400, 700):
        weights = [700 if weight >= 600 else 400]
    else:
        weights = [weight, 700 if weight >= 600 else 400]
    for it in ([True, False] if italic else [False]):
        for w in weights:
            p = _find(family, w, it)
            if p is None and not family.startswith("CMU"):
                p = download(family, w, it)
            if p:
                return _face(str(p), italic and not it, False)
    if weights[-1] == 700:
        f = get_face(family, 400, italic)
        return _face(str(f.path), f.slant, True) if f else None
    return None


# ----------------------------------------------------------------------
# matching
# ----------------------------------------------------------------------
_LETTERS = "etaoinsrhldcumfpgwybvkETAOINSRHLDCUMFPGWYBVK0123456789"
_FREQ = {c: (3 if c in "etaoinsr" else 1.5 if c.islower() else 0.5) for c in _LETTERS}


def _compare(font: PdfFont, face: Face, hs: float = 1.0):
    """(shape distance, overall width ratio original/candidate)."""
    pairs = []
    for ch, c in font.seen.items():
        if len(ch) == 1 and (ch in _FREQ or ch.isalpha()) and c.width > 0:
            w = face.width(ch)
            if w:
                pairs.append((c.width, w, _FREQ.get(ch, 1)))
    if len(pairs) < 4:
        return 0.5, 1.0
    ratio = sum(a * f for a, _, f in pairs) / sum(b * f for _, b, f in pairs)
    dist = sum(abs(a - b * ratio) * f for a, b, f in pairs) / sum(a * f for a, _, f in pairs)
    return dist, ratio


class Matcher:
    """Per-document choice of a look-alike for each PDF font."""

    def __init__(self, pool=None):
        self._memo: dict = {}
        self._fam: dict = {}
        self.pool = pool        # callable returning every font of the document

    def family(self, font: PdfFont) -> str:
        """Members of one PDF family (regular, bold...) must map to one replacement family."""
        stem = re.split(r"[-,]", font.name)[0].lower()
        if stem not in self._fam:
            kin = [f for f in (self.pool() if self.pool else []) if re.split(r"[-,]", f.name)[0].lower() == stem]
            lead = max(kin or [font], key=lambda f: (not f.italic, len(f.seen)))
            self._fam[stem] = self._pick(lead)
        return self._fam[stem]

    def _pick(self, font: PdfFont) -> str:
        n = re.sub(r"[^a-z0-9]", "", re.split(r"[-,]", font.name)[0].lower())
        g = _google_names()
        base = re.sub(r"(regular|roman|book|medium|semibold|bold|light|black|italic|thin|extra|semi|mt|ps|std|pro|lt)+$", "", n)
        for cand in (n, base):
            if cand in g and len(cand) > 2:
                f = g[cand]
                if get_face(f, 400, False):
                    return f
        full = re.sub(r"[^a-z0-9]", "", font.name.lower())
        for pat, fam in NAME_MAP:
            if re.search(pat, n) or (fam == "Roboto Condensed" and re.search(pat, full)):
                if get_face(fam, 400, False):
                    return fam
        if font.mono:
            return "Cousine"
        best = ("Tinos" if font.serif else "Arimo", 9.0)
        for fam in (SERIF if font.serif else SANS):
            face = get_face(fam, font.weight, font.italic)
            if face:
                d, r = _compare(font, face)
                d += 0.6 * abs(1 - r)
                if d < best[1] - 0.004:
                    best = (fam, d)
        return best[0]

    def match(self, font: PdfFont) -> tuple[Face, float, float]:
        """-> (face, horizontal scale, size scale) to imitate `font`."""
        k = id(font)
        if k not in self._memo and getattr(font, "synthetic", None):
            fam, hz = font.synthetic
            self._memo[k] = (get_face(fam, font.weight, font.italic) or get_face("Arimo", font.weight, font.italic), hz, 1.0)
        if k not in self._memo:
            fam = self.family(font)
            face = get_face(fam, font.weight, font.italic) or get_face("Arimo", 700 if font.bold else 400, font.italic)
            d, r = _compare(font, face)
            size = 1.0
            xh = 0.0
            if font.desc is not None:
                try:
                    xh = float(font.desc.get("/XHeight", 0)) / 1000
                except Exception:
                    xh = 0
            if 0.35 < xh < 0.65 and face.xheight:
                size = min(1.06, max(0.94, xh / face.xheight))
            hz = min(1.08, max(0.80, r / size)) if d < 0.3 else 1.0
            if 0.985 < hz < 1.015:
                hz = 1.0
            self._memo[k] = (face, hz, size)
        return self._memo[k]

    def fallback(self, ch: str, face: Face, bold: bool, serif: bool, lang: str) -> Face | None:
        s = script_of(ch)
        if s in ("han", "jpan") or (s == "kore"):
            v = {"zh-tw": "hant", "zh-hant": "hant", "ja": "jpan", "ko": "kore"}.get(lang.lower(), "hans")
            s = "kore" if s == "kore" else v
        fams = SCRIPT_FAMILIES.get(s, [])
        if s == "latn":
            fams = ["Noto Serif", "Tinos"] if serif else ["Noto Sans", "Arimo"]
            fams += SCRIPT_FAMILIES["sym"]
        elif serif and len(fams) > 1 and s in ("hans", "hant", "jpan", "kore", "hebr"):
            fams = fams[::-1]
        elif s == "arab" and not serif:
            fams = fams[::-1]
        for fam in fams:
            f = get_face(fam, 700 if bold else 400, False)
            if f and f.has(ch):
                return f
        return None


# ----------------------------------------------------------------------
# embedding
# ----------------------------------------------------------------------
class Embedder:
    """Collects used glyphs across the document and writes subset fonts at the end."""

    def __init__(self, pdf: pikepdf.Pdf):
        self.pdf = pdf
        self.fonts: dict = {}

    def ref(self, face: Face):
        e = self.fonts.get(face.path)
        if e is None:
            e = self.fonts[face.path] = {"obj": self.pdf.make_indirect(Dictionary(Type=Name.Font)), "used": {}, "face": face}
        return e

    def finish(self) -> None:
        for n, e in enumerate(self.fonts.values()):
            face, used = e["face"], e["used"]
            tt = TTFont(face.path)
            cff = "CFF " in tt
            opt = subset.Options(retain_gids=True, notdef_outline=True, glyph_names=False, layout_features=[],
                                 hinting=False, drop_tables=["GSUB", "GPOS", "GDEF", "kern", "DSIG", "meta", "STAT", "fvar",
                                                             "avar", "MVAR", "HVAR", "gvar", "BASE", "name"])
            ps = re.sub(r"[^A-Za-z0-9-]", "", (tt["name"].getDebugName(6) or face.path.stem)) if "name" in tt else face.path.stem
            s = subset.Subsetter(opt)
            s.populate(gids=[g for g in used])
            s.subset(tt)
            tag = "".join(chr(65 + (n // 26 ** i) % 26) for i in range(5, -1, -1))
            base = Name(f"/{tag}+{ps}")
            u = face.upem
            if cff:
                data = tt.getTableData("CFF ")
                ff = self.pdf.make_stream(data)
                ff["/Subtype"] = Name("/CIDFontType0C")
            else:
                buf = io.BytesIO()
                tt.save(buf)
                ff = self.pdf.make_stream(buf.getvalue())
                ff["/Length1"] = len(buf.getvalue())
            src = face.tt
            head, hhea = src["head"], src["hhea"]
            d = Dictionary(
                Type=Name.FontDescriptor, FontName=base, Flags=4,
                FontBBox=Array([round(v * 1000 / u) for v in (head.xMin, head.yMin, head.xMax, head.yMax)]),
                ItalicAngle=round(src["post"].italicAngle) if "post" in src else 0,
                Ascent=round(hhea.ascent * 1000 / u), Descent=round(hhea.descent * 1000 / u),
                CapHeight=700, StemV=80)
            d["/FontFile3" if cff else "/FontFile2"] = ff
            order = src.getGlyphOrder()
            w = Array()
            for g in sorted(used):
                w.append(g)
                w.append(Array([round(src["hmtx"][order[g]][0] * 1000 / u, 2)]))
            cid = Dictionary(Type=Name.Font, Subtype=Name("/CIDFontType0" if cff else "/CIDFontType2"), BaseFont=base,
                             CIDSystemInfo=Dictionary(Registry=pikepdf.String("Adobe"), Ordering=pikepdf.String("Identity"),
                                                      Supplement=0),
                             FontDescriptor=self.pdf.make_indirect(d), W=w, DW=1000)
            if not cff:
                cid["/CIDToGIDMap"] = Name.Identity
            o = e["obj"]
            o["/Subtype"] = Name.Type0
            o["/BaseFont"] = base
            o["/Encoding"] = Name("/Identity-H")
            o["/DescendantFonts"] = Array([self.pdf.make_indirect(cid)])
            o["/ToUnicode"] = self.pdf.make_stream(_tounicode(used))


def _tounicode(used: dict[int, str]) -> bytes:
    rows = [f"<{g:04X}> <{t.encode('utf-16-be').hex().upper()}>" for g, t in sorted(used.items()) if t]
    out = ["/CIDInit /ProcSet findresource begin", "12 dict begin", "begincmap",
           "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
           "/CMapName /Adobe-Identity-UCS def", "/CMapType 2 def",
           "1 begincodespacerange", "<0000> <FFFF>", "endcodespacerange"]
    for i in range(0, len(rows), 100):
        part = rows[i:i + 100]
        out += [f"{len(part)} beginbfchar", *part, "endbfchar"]
    out += ["endcmap", "CMapName currentdict /CMap defineresource pop", "end", "end"]
    return "\n".join(out).encode()
