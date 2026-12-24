"""Decoding of the fonts found inside a PDF: code -> (unicode, width)."""
from __future__ import annotations

import io
import logging
import re
import unicodedata
from dataclasses import dataclass
from functools import cached_property

import pikepdf
from pdfminer.cmapdb import CMapDB
from pdfminer.encodingdb import EncodingDB, name2unicode
from pdfminer.fontmetrics import FONT_METRICS

from .cmap import CMap

logging.getLogger("pdfminer").setLevel(logging.ERROR)
log = logging.getLogger(__name__)

_STD_ALIAS = {
    "arial": "Helvetica", "helvetica": "Helvetica", "timesnewroman": "Times-Roman",
    "times": "Times-Roman", "couriernew": "Courier", "courier": "Courier",
    "symbol": "Symbol", "zapfdingbats": "ZapfDingbats",
}

MATH_FONT = re.compile(
    r"(CMMI|CMSY|CMEX|CMBSY|CMMIB|MSAM|MSBM|EUFM|EUSM|EUEX|RSFS|LASY|STMARY|WASY|"
    r"MathematicalPi|MathPi|Math|MTMI|MTSY|MTEX|MT2SY|MTExtra|TXSY|TXMI|TXEX|PXSY|PXMI|PXEX|NewTXMI|"
    r"XITSMath|STIXMath|STIXSize|Symbol(?!a)|SymbolMT|Euclid.?(Extra|Math|Symbol)|esint|bbm|dsrom)",
    re.I,
)
ICON_FONT = re.compile(r"(Dingbats|Wingdings|Webdings|FontAwesome|Material.?Icons|icomoon|Marlett|Glyphicons|Bookshelf)", re.I)


@dataclass(slots=True)
class Code:
    code: int
    raw: bytes
    text: str
    width: float  # text-space units (1.0 == 1 em)


def _num(x, default=0.0) -> float:
    try:
        return float(x)
    except Exception:
        return default


def _clean_unicode(s: str) -> str:
    if not s:
        return ""
    s = s.replace("\x00", "")
    if len(s) == 1 and 0xFB00 <= ord(s) <= 0xFB06:
        s = unicodedata.normalize("NFKC", s)
    if s == "\u00ad":
        s = "-"
    if s == "\u00a0":
        s = " "
    return s


class PdfFont:
    def __init__(self, obj: pikepdf.Object):
        self.obj = obj
        self.subtype = str(obj.get("/Subtype", "/Type1"))
        self.is_type0 = self.subtype == "/Type0"
        self.is_type3 = self.subtype == "/Type3"
        self.base = str(obj.get("/BaseFont", obj.get("/Name", "/Unknown"))).lstrip("/")
        self.name = re.sub(r"^[A-Z]{6}\+", "", self.base)
        self.vertical = False
        self._cache: dict[tuple[int, int], Code] = {}
        self.desc = None
        self.descendant = None
        # characters proven to render with this font: unicode -> Code
        self.seen: dict[str, Code] = {}

        self.tounicode = None
        try:
            tu = obj.get("/ToUnicode")
            if isinstance(tu, pikepdf.Stream):
                self.tounicode = CMap.parse(tu.read_bytes())
        except Exception as e:
            log.debug("bad ToUnicode in %s: %s", self.base, e)

        self.matrix_scale = 0.001
        if self.is_type0:
            self._init_type0()
        else:
            self._init_simple()

        d = self.desc
        self.flags = int(_num(d.get("/Flags", 0))) if d is not None else 0
        self.ascent = _num(d.get("/Ascent", 0)) / 1000 if d is not None else 0
        self.descent = _num(d.get("/Descent", 0)) / 1000 if d is not None else 0
        if not 0.4 < self.ascent < 1.3:
            self.ascent = 0.9
        if self.descent > 0:
            self.descent = -self.descent
        if not -0.6 < self.descent < -0.05:
            self.descent = -0.22

    # -- construction -----------------------------------------------------
    def _init_type0(self) -> None:
        self.descendant = self.obj["/DescendantFonts"][0]
        self.desc = self.descendant.get("/FontDescriptor")
        enc = self.obj.get("/Encoding")
        self.enc_cmap: CMap | None = None
        self.pre_cmap = None
        if isinstance(enc, pikepdf.Stream):
            self.enc_cmap = CMap.parse(enc.read_bytes())
            self.vertical = self.enc_cmap.vertical or int(_num(enc.get("/WMode", 0))) == 1
        else:
            name = str(enc).lstrip("/")
            self.vertical = name.endswith("-V")
            if not name.startswith("Identity"):
                try:
                    self.pre_cmap = CMapDB.get_cmap(name)
                except Exception:
                    log.debug("unknown predefined cmap %s", name)
        self.dw = _num(self.descendant.get("/DW", 1000), 1000.0)
        self.w: dict[int, float] = {}
        arr = list(self.descendant.get("/W", []))
        i = 0
        while i + 1 < len(arr):
            first = int(_num(arr[i]))
            nxt = arr[i + 1]
            if isinstance(nxt, pikepdf.Array):
                for k, v in enumerate(nxt):
                    self.w[first + k] = _num(v)
                i += 2
            elif i + 2 < len(arr):
                v = _num(arr[i + 2])
                for c in range(first, min(int(_num(nxt)), first + 70000) + 1):
                    self.w[c] = v
                i += 3
            else:
                break
        self.ucs_map = None
        info = self.descendant.get("/CIDSystemInfo")
        if info is not None and self.tounicode is None:
            order = f"{info.get('/Registry', '')}-{info.get('/Ordering', '')}"
            if order.startswith("Adobe-") and "Identity" not in order:
                try:
                    self.ucs_map = CMapDB.get_unicode_map(order, self.vertical)
                except Exception:
                    pass

    def _init_simple(self) -> None:
        self.desc = self.obj.get("/FontDescriptor")
        if self.is_type3:
            fm = self.obj.get("/FontMatrix")
            self.matrix_scale = abs(_num(fm[0], 0.001)) if fm is not None else 0.001
        self.first = int(_num(self.obj.get("/FirstChar", 0)))
        ws = self.obj.get("/Widths")
        self.widths = [_num(x) for x in ws] if ws is not None else None
        self.missing = _num(self.desc.get("/MissingWidth", 0)) if self.desc is not None else 0.0
        self.std = None
        if self.widths is None:
            key = re.sub(r"[^a-z]", "", re.split(r"[,\-]", self.name.lower())[0])
            key = re.sub(r"(ps)?mt$", "", key)
            std = _STD_ALIAS.get(key, "Helvetica")
            low = self.name.lower()
            bold, ital = "bold" in low, ("italic" in low or "oblique" in low)
            if std == "Times-Roman":
                std = {(0, 0): "Times-Roman", (1, 0): "Times-Bold", (0, 1): "Times-Italic",
                       (1, 1): "Times-BoldItalic"}[(int(bold), int(ital))]
            elif std in ("Helvetica", "Courier") and (bold or ital):
                std += "-" + ("Bold" if bold else "") + ("Oblique" if ital else "")
            self.std = FONT_METRICS.get(std, FONT_METRICS["Helvetica"])[1]

        enc = self.obj.get("/Encoding")
        self.names: dict[int, str] = {}
        base = None
        if isinstance(enc, pikepdf.Name):
            base = str(enc)
        elif isinstance(enc, pikepdf.Dictionary):
            if "/BaseEncoding" in enc:
                base = str(enc["/BaseEncoding"])
            code = 0
            for item in enc.get("/Differences", []):
                if isinstance(item, pikepdf.Name):
                    self.names[code] = str(item).lstrip("/")
                    code += 1
                else:
                    code = int(_num(item))
        self.base_enc: dict[int, str] = {}
        table = {"/WinAnsiEncoding": "WinAnsiEncoding", "/MacRomanEncoding": "MacRomanEncoding"}.get(base or "")
        if table:
            self.base_enc = EncodingDB.encodings[table]
        else:
            self.base_enc = self._builtin_encoding() or EncodingDB.encodings["StandardEncoding"]

    def _builtin_encoding(self) -> dict[int, str] | None:
        """Encoding stored in the embedded font program (code -> unicode)."""
        d = self.desc
        if d is None or self.tounicode is not None:
            return None
        try:
            if "/FontFile2" in d:
                cm = self.program["cmap"]
                sym = cm.getcmap(3, 0)
                if sym:
                    rev = {c & 0xFF: g for c, g in sym.cmap.items()}
                elif cm.getcmap(1, 0):
                    rev = dict(cm.getcmap(1, 0).cmap)
                else:
                    return None
                out = {}
                for c, g in rev.items():
                    try:
                        out[c] = name2unicode(g)
                    except Exception:
                        pass
                return out or None
            if "/FontFile3" in d:
                from fontTools.cffLib import CFFFontSet
                cff = CFFFontSet()
                cff.decompile(io.BytesIO(d["/FontFile3"].read_bytes()), None)
                top = cff[0]
                enc = top.Encoding
                if isinstance(enc, str):
                    return None
                return self._names_to_uni({i: n for i, n in enumerate(enc) if n and n != ".notdef"})
            if "/FontFile" in d:
                data = d["/FontFile"].read_bytes()
                pairs = re.findall(rb"dup\s+(\d+)\s*/([^\s/]+)\s+put", data[:200000])
                if pairs:
                    return self._names_to_uni({int(a): b.decode("latin1") for a, b in pairs})
        except Exception as e:
            log.debug("builtin encoding failed for %s: %s", self.base, e)
        return None

    @staticmethod
    def _names_to_uni(names: dict[int, str]) -> dict[int, str] | None:
        out = {}
        for c, n in names.items():
            try:
                out[c] = name2unicode(n)
            except Exception:
                pass
        return out or None

    @cached_property
    def program(self):
        from fontTools.ttLib import TTFont
        return TTFont(io.BytesIO(self.desc["/FontFile2"].read_bytes()), lazy=True)

    @cached_property
    def _gid_unicode(self) -> dict[int, str]:
        """For Identity fonts without ToUnicode: invert the cmap of the embedded program."""
        try:
            if self.desc is not None and "/FontFile2" in self.desc:
                f = self.program
                order = {n: i for i, n in enumerate(f.getGlyphOrder())}
                return {order[g]: chr(c) for c, g in sorted(f.getBestCmap().items(), reverse=True) if g in order}
        except Exception:
            pass
        return {}

    # -- decoding ---------------------------------------------------------
    def decode(self, data: bytes) -> list[Code]:
        out = []
        cache = self._cache
        if not self.is_type0:
            for b in data:
                c = cache.get((1, b))
                if c is None:
                    c = cache[(1, b)] = self._simple(b)
                out.append(c)
            return out
        i = 0
        for code, n in self._split(data):
            c = cache.get((n, code))
            if c is None:
                c = cache[(n, code)] = self._cid(code, n, data[i:i + n])
            i += n
            out.append(c)
        return out

    def _split(self, data: bytes):
        if self.enc_cmap is not None:
            yield from self.enc_cmap.split(data)
        elif self.pre_cmap is not None and getattr(self.pre_cmap, "code2cid", None):
            i, n = 0, len(data)
            while i < n:
                d, k = self.pre_cmap.code2cid, 0
                while i + k < n and isinstance(d, dict) and data[i + k] in d:
                    d = d[data[i + k]]
                    k += 1
                    if not isinstance(d, dict):
                        break
                if isinstance(d, dict):
                    k = max(1, min(2, n - i))
                yield int.from_bytes(data[i:i + k], "big"), k
                i += k
        else:
            for i in range(0, len(data) - 1, 2):
                yield (data[i] << 8) | data[i + 1], 2

    def _cid(self, code: int, n: int, raw: bytes) -> Code:
        if self.enc_cmap is not None:
            cid = self.enc_cmap.to_cid(code, n)
        elif self.pre_cmap is not None and getattr(self.pre_cmap, "code2cid", None):
            d = self.pre_cmap.code2cid
            for b in raw:
                d = d.get(b) if isinstance(d, dict) else None
            cid = d if isinstance(d, int) else 0
        else:
            cid = code
        text = None
        if self.tounicode is not None:
            text = self.tounicode.uni.get((n, code)) or self.tounicode.uni_any.get(code)
        if text is None and self.ucs_map is not None:
            try:
                text = self.ucs_map.get_unichr(cid)
            except KeyError:
                pass
        if text is None and self.tounicode is None:
            text = self._gid_unicode.get(cid)
        return Code(code, bytes(raw), _clean_unicode(text or ""), self.w.get(cid, self.dw) / 1000)

    def _simple(self, b: int) -> Code:
        text = None
        if self.tounicode is not None:
            text = self.tounicode.uni.get((1, b)) or self.tounicode.uni_any.get(b)
        name = self.names.get(b)
        if not text and name:
            try:
                text = name2unicode(name)
            except Exception:
                text = None
        if not text and (name is None):
            text = self.base_enc.get(b)
        text = _clean_unicode(text or "")
        if self.widths is not None:
            i = b - self.first
            w = self.widths[i] if 0 <= i < len(self.widths) else self.missing
        else:
            w = self.std.get(text, self.std.get(" ", 278)) if text else 0
        return Code(b, bytes([b]), text, w * (self.matrix_scale if self.is_type3 else 0.001))

    # -- classification ---------------------------------------------------
    @cached_property
    def is_math(self) -> bool:
        return bool(MATH_FONT.search(self.name)) and "TimesNewRoman" not in self.name

    @cached_property
    def is_icon(self) -> bool:
        return bool(ICON_FONT.search(self.name))

    @cached_property
    def bold(self) -> bool:
        low = self.name.lower()
        if re.search(r"(semi|demi)?bold|black|heavy|demi\b|[-_,](bd|dm|hv|blk?|sb|dmcn|bdcn|blkcn)(it|cn|ou)?\b|medi\b|cmbx|sfbx|ecbx", low):
            return True
        if self.desc is not None:
            if _num(self.desc.get("/FontWeight", 0)) >= 600:
                return True
            if self.flags & (1 << 18):
                return True
            if _num(self.desc.get("/StemV", 0)) >= 130:
                return True
        return False

    @cached_property
    def weight(self) -> int:
        low = self.name.lower()
        for pat, w in ((r"thin|hairline", 100), (r"extralight|ultralight", 200), (r"semilight", 350),
                       (r"light", 300), (r"extrabold|ultrabold", 800), (r"semi-?bold|demi", 600),
                       (r"black|heavy", 900), (r"bold", 700), (r"medium", 500)):
            if re.search(pat, low):
                return w
        if re.search(r"[-_,]dm(it|cn)?\b", low):
            return 600
        if re.search(r"[-_,]md(it|cn)?\b", low):
            return 500
        if re.search(r"[-_,]lt(it|cn)?\b", low):
            return 300
        return 700 if self.bold else 400

    @cached_property
    def italic(self) -> bool:
        low = self.name.lower()
        if re.search(r"ital|obli|[-_,]it\b|slant|cmti|cmsl|kursiv|reguital|-i\b", low):
            return True
        if self.desc is not None:
            if abs(_num(self.desc.get("/ItalicAngle", 0))) > 3:
                return True
            return bool(self.flags & 64)
        return False

    @cached_property
    def mono(self) -> bool:
        low = self.name.lower()
        if re.search(r"mono|courier|consol|cmtt|sftt|typewriter|menlo|inconsolata", low):
            return True
        return bool(self.flags & 1) and not re.search(r"arial|times|helvet|calibri|cambria", low)

    @cached_property
    def serif(self) -> bool:
        low = self.name.lower()
        if re.search(r"sans|arial|helvet|calibri|verdana|tahoma|segoe|roboto|inter|lato|gothic|futura|frutiger|"
                     r"myriad|univers|open ?sans|montserrat|poppins|trebuchet|avenir|gill|din", low):
            return False
        if re.search(r"serif|times|roman|roma|nimbusrom|garamond|georgia|cambria|minion|palat|bookman|century|"
                     r"^cm|^sf[rtb]|lmroman|caslon|baskerville|didot|bodoni|charter|utopia|merriweather|playfair", low):
            return True
        return bool(self.flags & 2)
