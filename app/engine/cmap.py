"""Minimal CMap reader for embedded CMaps and ToUnicode streams."""
from __future__ import annotations

import re

_TOKEN = re.compile(
    rb"%[^\r\n]*|<<|>>|<([0-9A-Fa-f\s]*)>|(\[)|(\])|/([^\s<>\[\]()/%]+)|([^\s<>\[\]()/%]+)|\((?:\\.|[^\\)])*\)"
)


def _tokens(data: bytes):
    for m in _TOKEN.finditer(data):
        if m.group(1) is not None:
            h = re.sub(rb"\s", b"", m.group(1))
            if len(h) % 2:
                h += b"0"
            yield ("hex", bytes.fromhex(h.decode("ascii")))
        elif m.group(2):
            yield ("[", None)
        elif m.group(3):
            yield ("]", None)
        elif m.group(4) is not None:
            yield ("name", m.group(4))
        elif m.group(5) is not None:
            yield ("word", m.group(5))


def _u16(b: bytes) -> str:
    if len(b) == 1:
        return chr(b[0])
    return b.decode("utf-16-be", "ignore")


class CMap:
    def __init__(self) -> None:
        self.codespaces: list[tuple[int, bytes, bytes]] = []
        self.cid: dict[tuple[int, int], int] = {}
        self.cid_ranges: list[tuple[int, int, int, int]] = []  # nbytes, lo, hi, cid
        self.uni: dict[tuple[int, int], str] = {}
        self.uni_any: dict[int, str] = {}
        self.vertical = False

    @classmethod
    def parse(cls, data: bytes) -> "CMap":
        cm = cls()
        stack: list = []
        mode = None
        for kind, val in _tokens(data):
            if kind == "word":
                if val in (b"begincodespacerange", b"beginbfchar", b"beginbfrange",
                           b"begincidchar", b"begincidrange"):
                    mode, stack = val[5:], []
                    continue
                if val.startswith(b"end") and mode:
                    try:
                        cm._flush(mode, stack)
                    except Exception:
                        pass
                    mode, stack = None, []
                    continue
                if val == b"def" and len(stack) >= 2 and stack[-2] == ("name", b"WMode"):
                    cm.vertical = stack[-1] == ("word", b"1")
            stack.append((kind, val))
        return cm

    def _set_uni(self, n: int, code: int, s: str) -> None:
        self.uni[(n, code)] = s
        self.uni_any.setdefault(code, s)

    def _flush(self, mode: bytes, st: list) -> None:
        i = 0
        if mode == b"codespacerange":
            for a, b in zip(st[::2], st[1::2]):
                self.codespaces.append((len(a[1]), a[1], b[1]))
        elif mode == b"bfchar":
            for a, b in zip(st[::2], st[1::2]):
                if b[0] == "hex":
                    self._set_uni(len(a[1]), int.from_bytes(a[1], "big"), _u16(b[1]))
        elif mode == b"cidchar":
            for a, b in zip(st[::2], st[1::2]):
                self.cid[(len(a[1]), int.from_bytes(a[1], "big"))] = int(b[1])
        elif mode == b"cidrange":
            for a, b, c in zip(st[::3], st[1::3], st[2::3]):
                self.cid_ranges.append((len(a[1]), int.from_bytes(a[1], "big"),
                                        int.from_bytes(b[1], "big"), int(c[1])))
        elif mode == b"bfrange":
            while i + 2 < len(st):
                n = len(st[i][1])
                lo = int.from_bytes(st[i][1], "big")
                hi = min(int.from_bytes(st[i + 1][1], "big"), lo + 0xFFFF)
                if st[i + 2][0] == "[":
                    i += 3
                    k = 0
                    while i < len(st) and st[i][0] != "]":
                        if lo + k <= hi and st[i][0] == "hex":
                            self._set_uni(n, lo + k, _u16(st[i][1]))
                        k += 1
                        i += 1
                    i += 1
                else:
                    base = st[i + 2][1]
                    for k in range(hi - lo + 1):
                        if len(base) >= 2:
                            last = int.from_bytes(base[-2:], "big") + k
                            s = _u16(base[:-2] + (last & 0xFFFF).to_bytes(2, "big"))
                        else:
                            s = chr((base[0] if base else 0) + k)
                        self._set_uni(n, lo + k, s)
                    i += 3

    def split(self, data: bytes):
        """Yield (code, nbytes) following the declared codespaces."""
        i, n = 0, len(data)
        spaces = sorted(self.codespaces) or [(2, b"\0\0", b"\xff\xff")]
        shortest = spaces[0][0]
        while i < n:
            for ln, lo, hi in spaces:
                seg = data[i:i + ln]
                if len(seg) == ln and all(l <= s <= h for l, s, h in zip(lo, seg, hi)):
                    yield int.from_bytes(seg, "big"), ln
                    i += ln
                    break
            else:
                seg = data[i:i + shortest]
                yield int.from_bytes(seg, "big"), len(seg)
                i += shortest

    def to_cid(self, code: int, n: int) -> int:
        c = self.cid.get((n, code))
        if c is not None:
            return c
        for ln, lo, hi, cid in self.cid_ranges:
            if ln == n and lo <= code <= hi:
                return cid + code - lo
        return 0
