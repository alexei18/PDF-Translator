"""Context-aware translation of the extracted segments, with checks and repairs."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .llm import Client, LLMError

log = logging.getLogger(__name__)

LANGUAGES = {
    "ar": "Arabic", "bg": "Bulgarian", "cs": "Czech", "da": "Danish", "de": "German", "el": "Greek", "en": "English",
    "es": "Spanish", "et": "Estonian", "fi": "Finnish", "fr": "French", "he": "Hebrew", "hi": "Hindi", "hr": "Croatian",
    "hu": "Hungarian", "id": "Indonesian", "it": "Italian", "ja": "Japanese", "ko": "Korean", "lt": "Lithuanian",
    "lv": "Latvian", "nl": "Dutch", "no": "Norwegian", "pl": "Polish", "pt": "Portuguese", "ro": "Romanian",
    "ru": "Russian", "sk": "Slovak", "sl": "Slovenian", "sr": "Serbian (Latin script)", "sv": "Swedish",
    "tr": "Turkish", "uk": "Ukrainian", "vi": "Vietnamese", "zh": "Simplified Chinese", "zh-TW": "Traditional Chinese",
}
CONVENTIONS = {
    "ro": "Use comma-below ș ț (never cedilla ş ţ), „ghilimele” quotes, decimal comma, and full diacritics.",
    "fr": "Use « guillemets », a non-breaking space before : ; ! ? and French number formatting.",
    "de": "Use „deutsche Anführungszeichen“ and the formal register (Sie).",
    "ru": "Use «ёлочки» quotes and the formal register (Вы).",
    "es": "Use neutral international Spanish.", "pt": "Use Brazilian Portuguese unless the source is European.",
}


@dataclass
class Profile:
    """Quality tier."""
    name: str
    models: list[str]
    effort: str
    review: bool


def profile(name: str) -> Profile:
    std = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
    pro = os.environ.get("GEMINI_MODEL_PRECISE", "gemini-3.8-flash")
    alt = os.environ.get("GEMINI_MODEL_FALLBACK", "gemini-3.5-flash-lite")
    if name == "precise":
        return Profile("precise", _uniq([pro, "gemini-3-flash-preview", std]), "low", True)
    return Profile("standard", _uniq([std, alt]), "minimal", False)


def _uniq(xs):
    return list(dict.fromkeys(x for x in xs if x))


ITEMS = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"i": {"type": "integer"}, "t": {"type": "string"}},
        "required": ["i", "t"]}}},
    "required": ["items"],
}
BRIEF = {
    "type": "object",
    "properties": {
        "source_language": {"type": "string", "description": "BCP-47 code"},
        "document": {"type": "string", "description": "type, domain and audience, one sentence"},
        "register": {"type": "string"},
        "glossary": {"type": "array", "items": {
            "type": "object", "properties": {"s": {"type": "string"}, "t": {"type": "string"}}, "required": ["s", "t"]}},
    },
    "required": ["source_language", "document", "register", "glossary"],
}


def system_prompt(lang: str, brief: dict | None) -> str:
    name = LANGUAGES.get(lang, lang)
    p = f"""You are a senior professional translator. Translate document segments into {name}.

Accuracy comes first: convey the complete meaning, nothing added, nothing dropped, nothing softened.
- Write what a native specialist of the field would write: idiomatic, correct grammar, established terminology. Never translate word for word.
- Segments are consecutive pieces of one document (headings, paragraphs, table cells, labels). Use neighbouring segments as context. A segment may begin or end mid-sentence because the page broke there: translate it as the matching fragment, do not complete it.
- Watch what flips the meaning: not, no, except, unless, only, and prefixes such as non-, un-, ex-, sub-. "Nonresident" is never "resident".
- Tags: <s1>…</s1> marks styled text; wrap the corresponding words of the translation in the same tag. <m1>…</m1> is a formula or symbol: copy it unchanged, content included, at the grammatically right place. Every tag of the source appears exactly once in the translation; invent none.
- Keep numbers, dates' values, units, currency amounts, references, codes, URLs, e-mails and variable names exact. Adapt only the notation (decimal separator, month names) to {name}.
- Source code, commands and file names stay unchanged; translate only comments and prose.
- Keep names of people, companies, products and software. Translate names of public institutions, laws and forms only when an accepted {name} form exists.
- Text already in {name}, or that must not be translated, is returned unchanged.
- Keep the capitalisation style: an ALL-CAPS heading stays ALL-CAPS.
- "max" is the number of characters that fit in that place; stay within it using natural shorter wording or a standard abbreviation, but never lose meaning.
- Repair obvious extraction glitches (split or joined words) silently.
"""
    c = CONVENTIONS.get(lang)
    if c:
        p += f"- {c}\n"
    if brief:
        p += f"\nDocument: {brief.get('document', '')} Register: {brief.get('register', '')}\n"
        gl = [g for g in brief.get("glossary", []) if g.get("s") and g.get("t")][:60]
        if gl:
            p += "Use this terminology consistently (inflect as needed). An entry covers only that exact term, not its opposite or a "\
                 "longer term containing it (\"resident\" is not \"nonresident\"):\n" + "\n".join(f"{g['s']} = {g['t']}" for g in gl) + "\n"
    return p + '\nInput: JSON list of {"i": id, "t": text, "max"?: limit}. Return every id exactly once.'


SCAN_NOTE = ("The segments were recognised by OCR from the attached page and may contain misread characters, digits or bullets. "
             "The image is the truth: translate what is printed there, keeping one translation per segment.")


class Memory:
    """Persistent translation memory: identical text is never paid for twice."""

    def __init__(self, path: str | None = None):
        p = Path(path or os.environ.get("TM_PATH") or Path(os.environ.get("DATA_DIR") or Path(__file__).resolve().parents[2] / "data") / "memory.sqlite")
        p.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(p, check_same_thread=False, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS tm (k TEXT PRIMARY KEY, t TEXT, at INTEGER DEFAULT (unixepoch()))")
        self.db.commit()
        self.lock = threading.Lock()

    @staticmethod
    def key(*parts) -> str:
        return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()

    def get(self, k: str) -> str | None:
        with self.lock:
            r = self.db.execute("SELECT t FROM tm WHERE k=?", (k,)).fetchone()
        return r[0] if r else None

    def put(self, items: list[tuple[str, str]]) -> None:
        with self.lock:
            self.db.executemany("INSERT OR REPLACE INTO tm (k, t) VALUES (?, ?)", items)
            self.db.commit()


@dataclass
class Issue:
    id: int
    page: int
    kind: str               # tags | numbers | untranslated | empty
    source: str
    target: str


@dataclass
class Report:
    source_language: str = ""
    document: str = ""
    glossary: list = field(default_factory=list)
    unique: int = 0
    cached: int = 0
    repaired: int = 0
    reviewed: int = 0
    issues: list = field(default_factory=list)
    cost: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    calls: int = 0
    models: dict = field(default_factory=dict)


# ----------------------------------------------------------------------
# checks
# ----------------------------------------------------------------------
_TAG = re.compile(r"</?[sm]\d+>")


def strip_tags(t: str) -> str:
    return _TAG.sub("", t)


_NUMBER = re.compile(r"\d+(?:[.,'’]\d+|[\u00a0\u202f ]\d{3}(?!\d))*")


def _plain(t: str) -> str:
    return _TAG.sub("", re.sub(r"<m\d+>.*?</m\d+>", " ", t))


def _digits(t: str) -> Counter:
    """Numbers by value: 1,234.5 = 1.234,5 = 1 234,5, but 3.5 is not 35."""
    out = Counter()
    for m in _NUMBER.findall(_plain(t)):
        *head, last = re.split(r"\D+", m)
        out["".join(head) + ("" if len(last) == 3 or not head else ".") + last] += 1
    return out


def _regrouped(src: str, out: str) -> bool:
    """The same figures, only grouped or separated in another way (10000 / 10 000, 25/01 / 25.01)."""
    a, b = (re.findall(r"\d+", _plain(t)) for t in (src, out))
    for x in list(a):
        if x in b:
            a.remove(x)
            b.remove(x)
    if len(a) > len(b):
        a, b = b, a
    return "".join(a) == "".join(b) and all(len(x) == 3 for x in b if not any(y.startswith(x) for y in a))


_CJK_NUM = re.compile(r"[一二三四五六七八九十]+")


def _cjk_number(s: str) -> int:
    d = {c: i for i, c in enumerate("一二三四五六七八九", 1)}
    if "十" in s:
        a, _, b = s.partition("十")
        return d.get(a, 1) * 10 + d.get(b, 0)
    return int("".join(str(d[c]) for c in s))


def problems(src: str, out: str | None, lang: str, src_lang: str) -> list[str]:
    if not out or not strip_tags(out).strip():
        return ["empty"]
    bad = []
    if Counter(_TAG.findall(src)) != Counter(_TAG.findall(out)):
        bad.append("tags")
    a, b = _digits(src), _digits(out)
    if a != b and not _regrouped(src, out):
        miss, extra = a - b, b - a
        if _CJK_NUM.search(out):
            miss -= Counter(str(_cjk_number(m)) for m in _CJK_NUM.findall(out))
        myriad = re.search(r"\d[万億萬亿만억조兆]", out)            # 1.2 million is written 120万
        spelled = all(x.isdigit() and 0 < int(x) <= 10 for x in extra)           # "twice" may become "de 2 ori"
        if (miss or not spelled) and not myriad:
            bad.append("numbers")
    if src_lang.split("-")[0] != lang.split("-")[0]:
        s, o = strip_tags(src).strip().lower(), strip_tags(out).strip().lower()
        words = re.findall(r"[^\W\d_]{3,}", s)
        if s == o and len(words) >= 6:
            bad.append("untranslated")
    return bad


def repair_tags(src: str, out: str) -> str:
    """Last resort: drop unknown tags, restore missing formulas, unwrap broken styles."""
    # a bold lead-in ("Example. ...") is easy to put back
    m = re.match(r"\s*<(s\d+)>([^<]*[.?!:])</\1>\s+(?=[^\W\d_])", src)
    if m and f"<{m[1]}>" not in out:
        lead = re.match(r"[^<]{2,}?" + re.escape(m[2][-1]) + r"(?=\s+[^\W\d_a-zà-ÿа-я])", out)
        if lead and 0.4 < len(lead[0]) / len(m[2]) < 2.5:
            out = f"<{m[1]}>{lead[0]}</{m[1]}>" + out[lead.end():]
    want = set(_TAG.findall(src))
    out = _TAG.sub(lambda m: m.group(0) if m.group(0) in want else "", out)
    for n in dict.fromkeys(re.findall(r"<(s\d+)>", src)):
        o, c = out.count(f"<{n}>"), out.count(f"</{n}>")
        if o != c or o > 1:
            out = out.replace(f"<{n}>", "").replace(f"</{n}>", "")
    for n in dict.fromkeys(re.findall(r"<(m\d+)>", src)):
        whole = re.search(rf"<{n}>.*?</{n}>", src)
        if whole and not re.search(rf"<{n}>.*?</{n}>", out):
            out = re.sub(rf"</?{n}>", "", out)
            before = src[:whole.start()].strip()
            out = whole.group(0) + " " + out if not strip_tags(before) else out + " " + whole.group(0)
        else:
            parts = re.findall(rf"<{n}>.*?</{n}>", out)
            for extra in parts[1:]:
                i = out.rfind(extra)
                out = out[:i] + out[i + len(extra):]
    return out


# ----------------------------------------------------------------------
class Translator:
    def __init__(self, lang: str, tier: str = "standard", client: Client | None = None, memory: Memory | None = None,
                 instructions: str = "", glossary: list | None = None):
        self.lang = lang
        self.p = profile(tier)
        self.client = client or Client()
        self.tm = memory or Memory()
        self.extra = instructions.strip()[:2000]
        self.user_glossary = glossary or []
        self.report = Report()
        self.src_lang = ""

    async def run(self, segments, progress: Callable[[int, int], None] | None = None, image=None,
                  on_done: Callable[[list[int]], None] | None = None) -> Report:
        """`image(page)` returns a base64 JPEG of a scanned page, so recognition errors can be put right."""
        uniq: dict[str, list] = {}
        for s in segments:
            uniq.setdefault(s.text, []).append(s)
        limit = {t: min((s.max_chars for s in g if s.max_chars), default=0) for t, g in uniq.items()}
        self.report.unique = len(uniq)
        texts = list(uniq)
        total = sum(len(t) for t in texts) or 1
        done = 0
        brief = await self._brief(segments) if total > 1500 else None
        self.src_lang = (brief or {}).get("source_language", "")
        self.sys = system_prompt(self.lang, brief)
        if self.extra:
            self.sys += f"\n\nThe client also asks: {self.extra}"
        scope = Memory.key("v2", self.lang, self.p.name, self.p.models[0], self.extra, json.dumps(self.user_glossary),
                           (brief or {}).get("document", ""))
        result: dict[str, str] = {}
        todo = []
        for t in texts:
            hit = self.tm.get(Memory.key(scope, t))
            if hit is not None:
                result[t] = hit
                self.report.cached += 1
                done += len(t)
            else:
                todo.append(t)
        if progress:
            progress(done, total)
        if on_done and result:
            on_done([s.id for t in result for s in uniq[t]])

        batches, cur, size = [], [], 0
        page = {t: g[0].page if g[0].scan and image else -1 for t, g in uniq.items()}
        for t in todo:
            if cur and (size + len(t) > 5200 or len(cur) >= 70 or page[t] != page[cur[0]]):
                batches.append(cur)
                cur, size = [], 0
            cur.append(t)
            size += len(t) + 20
        if cur:
            batches.append(cur)
        index = {t: i for i, t in enumerate(texts)}
        errors: list[Exception] = []

        async def work(batch):
            nonlocal done
            try:
                pic = await asyncio.to_thread(image, page[batch[0]]) if page[batch[0]] >= 0 else None
                got = await self._batch(batch, limit, texts[max(0, index[batch[0]] - 3):index[batch[0]]], pic)
            except LLMError as e:
                errors.append(e)
                return
            result.update(got)
            self.tm.put([(Memory.key(scope, t), o) for t, o in got.items() if not problems(t, o, self.lang, self.src_lang)])
            done += sum(len(t) for t in batch)
            if progress:
                progress(min(done, total), total)
            if on_done:
                on_done([s.id for t in batch for s in uniq[t]])

        await asyncio.gather(*(work(b) for b in batches))
        if errors and (not result or len(errors) > len(batches) * 0.34):
            raise errors[0]

        for t, group in uniq.items():
            o = result.get(t)
            bad = problems(t, o, self.lang, self.src_lang)
            if o and "tags" in bad:
                o = repair_tags(t, o)
                bad = problems(t, o, self.lang, self.src_lang)
            for s in group:
                s.out = o
            if bad:
                g = group[0]
                self.report.issues += [Issue(g.id, g.page + 1, k, strip_tags(t)[:160], strip_tags(o or "")[:160]) for k in bad]
        self._usage()
        return self.report

    def _usage(self):
        u, r = self.client.usage, self.report
        r.cost, r.tokens_in, r.tokens_out, r.calls, r.models = u.cost, u.input, u.output, u.calls, dict(u.models)

    async def _brief(self, segments) -> dict | None:
        """One cheap look at the whole document: domain, register, terminology."""
        body = [s for s in segments if s.kind != "outline"]
        step = max(1, len(body) // 90)
        sample, size = [], 0
        for s in body[:25] + body[25::step]:
            t = strip_tags(s.text)
            sample.append(t[:400])
            size += min(len(t), 400)
            if size > 9000:
                break
        words = Counter(w for s in body for w in re.findall(r"\b[A-Z][\w-]+(?: [A-Z][\w-]+)+\b", strip_tags(s.text)))
        freq = [w for w, n in words.most_common(40) if n > 2]
        key = Memory.key("brief5", self.lang, self.p.models[0], json.dumps(sample), json.dumps(self.user_glossary))
        hit = self.tm.get(key)
        if hit:
            b = json.loads(hit)
        else:
            sys = (f"You prepare a translation of a document into {LANGUAGES.get(self.lang, self.lang)}. From the excerpts, "
                   "identify the source language, the document, the register to use, and up to 40 recurring domain terms with "
                   "the single best established translation each. When a term has an opposite or a near twin in the text "
                   "(resident / nonresident, buyer / seller), list both, with clearly different translations. Skip trivial words and names that stay unchanged.")
            try:
                b = await self.client.json(self.p.models, sys, json.dumps({"excerpts": sample, "frequent": freq},
                                                                          ensure_ascii=False), BRIEF, "low")
                self.tm.put([(key, json.dumps(b, ensure_ascii=False))])
            except LLMError as e:
                if "quota" in str(e).lower() or "configured" in str(e):
                    raise
                log.warning("brief failed: %s", e)
                b = {"source_language": "", "document": "", "register": "", "glossary": []}
        if self.user_glossary:
            mine = {g["s"].lower() for g in self.user_glossary}
            b["glossary"] = self.user_glossary + [g for g in b["glossary"] if g["s"].lower() not in mine]
        self.report.source_language = b.get("source_language", "")
        self.report.document = b.get("document", "")
        self.report.glossary = b.get("glossary", [])[:60]
        return b

    async def _ask(self, items: list[dict], system: str, note: str = "", models=None, pic=None, effort=None) -> dict[int, str]:
        user = (note + "\n" if note else "") + json.dumps(items, ensure_ascii=False)
        if pic:
            user = [{"type": "text", "text": SCAN_NOTE + "\n" + user},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + pic}}]
        d = await self.client.json(models or self.p.models, system, user, ITEMS, effort or self.p.effort)
        return {int(x["i"]): x["t"] for x in d.get("items", []) if isinstance(x.get("t"), str)}

    async def _batch(self, texts: list[str], limit: dict, before: list[str], pic=None) -> dict[str, str]:
        items = []
        for i, t in enumerate(texts):
            it: dict = {"i": i, "t": t}
            if limit.get(t):
                it["max"] = limit[t]
            items.append(it)
        note = ""
        if before:
            note = "Preceding text, for context only (do not translate): " + \
                json.dumps([strip_tags(b)[-300:] for b in before], ensure_ascii=False)
        try:
            got = await self._ask(items, self.sys, note, pic=pic)
        except LLMError as e:
            if len(texts) > 1 and ("truncated" in str(e) or "JSON" in str(e)):
                h = len(texts) // 2
                a, b = await asyncio.gather(self._batch(texts[:h], limit, before, pic),
                                            self._batch(texts[h:], limit, texts[max(0, h - 3):h], pic))
                return a | b
            raise
        out = {t: got.get(i, "") for i, t in enumerate(texts)}

        # one focused second attempt for anything that fails a mechanical check
        bad = {i: problems(t, out[t], self.lang, self.src_lang) for i, t in enumerate(texts)}
        bad = {i: b for i, b in bad.items() if b}
        if bad:
            why = {"tags": "tags were lost or duplicated", "numbers": "a number was changed or dropped",
                   "untranslated": "it was left untranslated", "empty": "it was missing"}
            again = [{"i": i, "t": texts[i], "previous": out[texts[i]], "problem": "; ".join(why[k] for k in b)}
                     for i, b in bad.items()]
            try:
                fix = await self._ask(again, self.sys, "A previous attempt had the stated problems. Translate these again correctly. "
                                                       "If the previous version is in fact right, return it.",
                                      models=self.p.models[1:] + self.p.models[:1], pic=pic, effort="low")
                for i, t in fix.items():
                    if i in bad and len(problems(texts[i], t, self.lang, self.src_lang)) < len(bad[i]):
                        out[texts[i]] = t
                        self.report.repaired += 1
            except LLMError as e:
                log.warning("repair failed: %s", e)
        if self.p.review:
            await self._review(texts, out)
        return out

    async def _review(self, texts, out):
        """Second pair of eyes: returns only the segments that need a correction."""
        sys = self.sys + ("\n\nYou now REVIEW a finished translation. Input items carry the source \"t\" and the translation \"o\". "
                          "Return only the items whose translation has a real error (meaning, omission, terminology, grammar, "
                          "number, tag), with \"t\" set to the full corrected translation. Return an empty list if all are right. "
                          "Do not make purely stylistic changes. The rule about returning every id does not apply here.")
        items = [{"i": i, "t": t, "o": out[t]} for i, t in enumerate(texts) if len(strip_tags(t)) > 12]
        if not items:
            return
        try:
            for i, t in (await self._ask(items, sys)).items():
                if 0 <= i < len(texts) and t and t != out[texts[i]] and \
                        len(problems(texts[i], t, self.lang, self.src_lang)) <= len(problems(texts[i], out[texts[i]], self.lang, self.src_lang)):
                    out[texts[i]] = t
                    self.report.reviewed += 1
        except LLMError as e:
            log.warning("review failed: %s", e)

    async def shorten(self, items: list[tuple[str, str, int]]) -> dict[str, str]:
        """(source, translation, max chars) -> tighter wording, for text that had to be shrunk too much."""
        if not items:
            return {}
        sys = self.sys + ("\n\nThese translations are too long for their place on the page. Rewrite each one (\"o\") to at most "
                          "\"max\" characters: keep the full meaning and the tags, use concise wording and usual abbreviations.")
        q = [{"i": i, "t": s, "o": o, "max": m} for i, (s, o, m) in enumerate(items)]
        try:
            got = await self._ask(q, sys)
        except LLMError as e:
            log.warning("shorten failed: %s", e)
            return {}
        res = {}
        for i, t in got.items():
            if 0 <= i < len(items):
                s, o, m = items[i]
                if t and len(strip_tags(t)) < len(strip_tags(o)) and not problems(s, t, self.lang, self.src_lang):
                    res[s] = t
        self._usage()
        return res
