"""One translation job in its own process: `python -m app.worker <job dir>`; events go to stdout as JSON lines."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

log = logging.getLogger("worker")


def emit(**ev) -> None:
    sys.stdout.write(json.dumps(ev, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def progress(stage: str):
    last = [0.0]

    def f(done, total):
        t = time.time()
        if done >= total or t - last[0] > 0.15:
            last[0] = t
            emit(type="progress", stage=stage, done=done, total=total)
    return f


def _write(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    tmp.replace(path)


async def _translate(doc, job, segs):
    from .engine.pipeline import tighten
    from .engine.translate import Translator
    tr = Translator(job["lang"], job["tier"], instructions=job.get("instructions", ""), glossary=job.get("glossary") or [])
    try:
        rep = await tr.run(segs, progress("translate"), image=lambda p: (doc.scans.get(p) or doc.figures[p]).jpeg(),
                           on_done=lambda ids: emit(type="segments", ids=ids))
        emit(type="stage", stage="polish")
        try:        # a nicety: never keep the reader waiting for it
            await asyncio.wait_for(tighten(doc, tr), 45)
        except asyncio.TimeoutError:
            logging.warning("shortening long lines took too long, skipped")
        tr._usage()
        return rep
    finally:
        await tr.client.close()


def run(d: Path) -> None:
    from .engine.ocr import figures, make_ocr
    from .engine.pipeline import Document
    from . import render
    t0 = time.time()
    job = json.loads((d / "job.json").read_text("utf-8"))
    src, out = d / "in.pdf", d / "out.pdf"
    pages = job["pages"]
    edits = {int(k): v for k, v in json.loads((d / "edits.json").read_text("utf-8")).items()} if (d / "edits.json").exists() else {}
    redo = edits and (d / "segments.json").exists()

    emit(type="stage", stage="read")
    doc = Document(src, job["lang"], pages)
    hint = job.get("source", "")
    segs = doc.extract(progress("read"), make_ocr(hint),
                       (lambda *a: figures(*a, hint)) if job.get("figures") else None)
    if not any(s.kind != "outline" for s in segs):
        emit(type="error", code="no_text")
        return
    if redo:
        old = json.loads((d / "segments.json").read_text("utf-8"))
        prev = {s["id"]: s for s in old}
        for s in segs:
            p = prev.get(s.id)
            if p and p["src"] == s.text:
                s.out = edits.get(s.id, p["out"])
        report = json.loads((d / "report.json").read_text("utf-8"))
    else:
        emit(type="blocks", items=[[s.id, s.page, *doc.boxes[s.id]] for s in segs if s.id in doc.boxes],
             scanned=doc.stats.scanned_pages)
        emit(type="stage", stage="translate")
        rep = asyncio.run(_translate(doc, job, segs))
        report = {"cost": round(rep.cost, 6), "tokens_in": rep.tokens_in, "tokens_out": rep.tokens_out,
                  "source_language": rep.source_language, "document": rep.document, "glossary": rep.glossary,
                  "cached": rep.cached, "unique": rep.unique, "repaired": rep.repaired, "reviewed": rep.reviewed,
                  "issues": [i.__dict__ for i in rep.issues]}
    emit(type="stage", stage="build")
    tmp = d / "out.tmp.pdf"
    st = doc.build(tmp, progress("build"))
    os.replace(tmp, out)
    by_page: dict[int, list] = {}
    for s in segs:
        if s.id in doc.boxes:
            by_page.setdefault(s.page, []).extend(b for b in (doc.boxes[s.id], doc.placed.get(s.id)) if b)
    try:
        report["untouched"] = render.untouched(src, out, by_page, pages)
    except Exception:
        log.exception("visual check")
    if job.get("bilingual"):
        render.side_by_side(src, out, d / "bi.tmp.pdf", pages)
        os.replace(d / "bi.tmp.pdf", d / "bi.pdf")
    changed = set(report.get("edited", [])) | set(edits)
    report.update(segments=st.segments, chars=st.chars, pages=len(pages), scanned=st.scanned_pages, shrunk=st.shrunk,
                  min_scale=round(st.min_scale, 3), edited=sorted(changed),
                  issues=[i for i in report["issues"] if i["id"] not in changed])
    report["seconds"] = report.get("seconds") or round(time.time() - t0, 1)
    _write(d / "segments.json", [{"id": s.id, "page": s.page, "src": s.text, "out": s.out or s.text, "kind": s.kind,
                                  "box": doc.placed.get(s.id) or doc.boxes.get(s.id)} for s in segs])
    _write(d / "report.json", report)
    emit(type="done", report=report)


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "WARNING"), stream=sys.stderr)
    from .engine.llm import LLMError, QuotaError
    from .engine.pipeline import EncryptedPDF
    try:
        run(Path(sys.argv[1]))
    except EncryptedPDF:
        emit(type="error", code="password")
    except QuotaError as e:
        log.error("%s", e)
        emit(type="error", code="quota")
    except LLMError as e:
        log.error("%s", e)
        emit(type="error", code="llm")
    except Exception:
        log.exception("job failed")
        emit(type="error", code="internal")


if __name__ == "__main__":
    main()
