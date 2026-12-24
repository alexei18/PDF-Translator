"""HTTP API and static front end."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .jobs import FILES, JOBS, ROOT, Jobs, KEEP_HOURS, folder, new_id, read, write

MAX_MB = int(os.environ.get("MAX_FILE_MB", "100"))
MAX_PAGES = int(os.environ.get("MAX_PAGES", "500"))
JOBS_PER_HOUR = int(os.environ.get("JOBS_PER_HOUR", "0"))       # per address, 0 = unlimited
DIST = ROOT / "web" / "dist"
jobs: Jobs


@asynccontextmanager
async def lifespan(app: FastAPI):
    global jobs
    jobs = Jobs()
    t = asyncio.create_task(jobs.janitor())
    yield
    t.cancel()
    await jobs.close()


app = FastAPI(title="PDF Translator", lifespan=lifespan, docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")


def fail(status: int, code: str):
    raise HTTPException(status, detail=code)


@app.middleware("http")
async def headers(request: Request, call_next):
    r = await call_next(request)
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["X-Frame-Options"] = "DENY"
    return r


def configured() -> bool:
    e = os.environ.get
    return bool(e("GEMINI_API_KEY") or e("GOOGLE_CLOUD_PROJECT") or e("LLM_BASE_URL"))


@app.get("/api/health")
async def health():
    return {"ok": True}


@app.get("/api/config")
async def config():
    from .engine.translate import LANGUAGES
    return {"languages": list(LANGUAGES), "max_mb": MAX_MB, "max_pages": MAX_PAGES, "keep_hours": KEEP_HOURS,
            "configured": configured()}


# -- files --------------------------------------------------------------
def estimate(chars: int, pages: int, scanned: bool) -> dict:
    """Expected price in dollars; calibrated on real runs."""
    from .engine.llm import PRICES
    from .engine.translate import profile
    if scanned:
        chars = max(chars, 2600 * pages)
    out = {}
    for name in ("standard", "precise"):
        p = profile(name)
        a, b = PRICES.get(p.models[0], (0.25, 1.5))
        batches = chars // 5200 + 1
        inp = 0.35 * chars + 0.28 * min(chars, 9000) + 1000 * batches + (1500 * pages if scanned else 0)
        o = chars / 1.7 + 300
        if p.review:
            inp += 0.7 * chars + 1100 * batches
            o *= 1.7
        out[name] = round((inp * a + o * b) / 1e6, 4)
    return out


def _open(src: Path, password: str) -> dict:
    """Validate, remove the password, describe."""
    import pikepdf
    from . import render
    try:
        with pikepdf.open(src, password=password) as pdf:
            if pdf.is_encrypted:
                pdf.save(src.with_name("plain.pdf"))
    except pikepdf.PasswordError:
        return {"error": "password_wrong" if password else "password"}
    except pikepdf.PdfError:
        return {"error": "not_pdf"}
    plain = src.with_name("plain.pdf")
    if plain.exists():
        plain.replace(src)
    try:
        return render.inspect(src)
    except Exception:
        return {"error": "not_pdf"}


@app.post("/api/files")
async def upload(file: UploadFile = File(...), password: str = Form("")):
    i = new_id()
    d = FILES / i
    d.mkdir(parents=True)
    try:
        size = 0
        with open(d / "in.pdf", "wb") as f:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > MAX_MB * 1024 * 1024:
                    fail(413, "too_large")
                await asyncio.to_thread(f.write, chunk)
        with open(d / "in.pdf", "rb") as f:
            if b"%PDF" not in f.read(1024):
                fail(415, "not_pdf")
        info = await asyncio.to_thread(_open, d / "in.pdf", password)
        if e := info.get("error"):
            fail(422 if e.startswith("password") else 415, e)
        if info["pages"] > MAX_PAGES:
            fail(413, "too_many_pages")
        name = Path((file.filename or "document.pdf").replace("\\", "/")).name[:180]
        info |= {"id": i, "name": name, "bytes": size,
                 "estimate": estimate(info["chars"], info["pages"], info["scanned"])}
        write(d / "meta.json", info)
        return info
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)
        raise


CACHE = {"Cache-Control": "private, max-age=86400, immutable"}


async def picture(path: Path, i: int, w: int, pages: int):
    from . import render
    if not 0 <= i < pages:
        fail(404, "no_page")
    w = min(2400, max(80, w))
    try:
        return Response(await asyncio.to_thread(render.page_image, path, i, w), media_type="image/webp", headers=CACHE)
    except Exception:
        fail(500, "render")


@app.get("/api/files/{fid}/page/{i}")
async def file_page(fid: str, i: int, w: int = 900):
    d = folder(FILES, fid) or fail(404, "gone")
    return await picture(d / "in.pdf", i, w, read(d / "meta.json", {}).get("pages", 0))


# -- jobs ---------------------------------------------------------------
class Term(BaseModel):
    s: str = Field(min_length=1, max_length=200)
    t: str = Field(min_length=1, max_length=200)


class JobIn(BaseModel):
    file: str
    lang: str
    source: str = ""
    tier: str = Field("standard", pattern="^(standard|precise)$")
    pages: str = Field("", max_length=400)
    instructions: str = Field("", max_length=2000)
    glossary: list[Term] = Field(default_factory=list, max_length=200)
    bilingual: bool = True
    figures: bool = False


def page_range(text: str, n: int) -> list[int]:
    if not text.strip():
        return list(range(n))
    out = set()
    for part in re.split(r"[,;\s]+", re.sub(r"\s*[-–—]\s*", "-", text.strip())):
        m = re.fullmatch(r"(\d{1,6})(?:-(\d{0,6}))?", part)
        if not m:
            fail(422, "bad_pages")
        a = int(m[1])
        b = a if m[2] is None else int(m[2] or n)
        if a < 1 or a > n or b < a:
            fail(422, "bad_pages")
        out.update(range(a - 1, min(b, n)))
    return sorted(out)


_recent: dict[str, deque] = defaultdict(deque)


@app.post("/api/jobs")
async def create(body: JobIn, request: Request):
    from .engine.translate import LANGUAGES
    src = folder(FILES, body.file) or fail(404, "gone")
    if body.lang not in LANGUAGES or body.source and body.source not in LANGUAGES:
        fail(422, "bad_language")
    if not configured():
        fail(503, "not_configured")
    meta = read(src / "meta.json", {})
    pages = page_range(body.pages, meta["pages"])
    if JOBS_PER_HOUR:
        q = _recent[request.client.host if request.client else ""]
        now = time.time()
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= JOBS_PER_HOUR:
            fail(429, "rate")
        q.append(now)
    i = new_id()
    d = JOBS / i
    d.mkdir(parents=True)
    try:
        os.link(src / "in.pdf", d / "in.pdf")
    except OSError:
        await asyncio.to_thread(shutil.copyfile, src / "in.pdf", d / "in.pdf")
    write(d / "job.json", body.model_dump() | {"pages": pages, "name": meta["name"], "sizes": meta["sizes"],
                                               "count": meta["pages"], "created": time.time()})
    jobs.start(i)
    return {"id": i}


def the_job(i: str):
    return jobs.get(i) or fail(404, "gone")


@app.get("/api/jobs/{i}")
async def job(i: str):
    j = the_job(i)
    m = read(JOBS / i / "job.json", {})
    return j.snapshot() | {"job": {k: m.get(k) for k in ("name", "lang", "tier", "pages", "sizes", "count", "created", "bilingual")}}


@app.get("/api/jobs/{i}/events")
async def events(i: str, request: Request):
    j = the_job(i)

    async def stream():
        q: asyncio.Queue = asyncio.Queue()
        j.subs.add(q)
        try:
            ev = j.snapshot()
            while True:
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                if ev["type"] == "snapshot" and ev["status"] in ("done", "error", "cancelled"):
                    return
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), 15)
                        break
                    except asyncio.TimeoutError:
                        if await request.is_disconnected():
                            return
                        yield ": still here\n\n"
        finally:
            j.subs.discard(q)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/jobs/{i}/page/{n}")
async def job_page(i: str, n: int, w: int = 900, side: str = "translated", v: int = 0):
    the_job(i)
    d = JOBS / i
    f = d / ("in.pdf" if side == "original" else "out.pdf")
    if not f.exists():
        fail(404, "not_ready")
    return await picture(f, n, w, read(d / "job.json", {}).get("count", 0))


@app.get("/api/jobs/{i}/segments")
async def segments(i: str):
    the_job(i)
    return read(JOBS / i / "segments.json", [])


class Edits(BaseModel):
    edits: dict[int, str] = Field(max_length=2000)


@app.post("/api/jobs/{i}/edits")
async def edit(i: str, body: Edits):
    """The reader corrects the translation; the PDF is typeset again without another model call."""
    from .engine.translate import repair_tags
    j = the_job(i)
    d = JOBS / i
    if j.status in ("queued", "running"):
        fail(409, "busy")
    segs = {s["id"]: s for s in read(d / "segments.json", [])}
    old = read(d / "edits.json", {})
    for k, t in body.edits.items():
        t = re.sub(r"\s+", " ", t).strip()[:20000]
        if k in segs and t:
            old[str(k)] = repair_tags(segs[k]["src"], t)
    if not old or not segs:
        fail(422, "nothing")
    write(d / "edits.json", old)
    jobs.start(i)
    return {"id": i}


@app.post("/api/jobs/{i}/cancel")
async def cancel(i: str):
    await jobs.cancel(the_job(i))
    return {"ok": True}


@app.delete("/api/jobs/{i}")
async def delete(i: str):
    await jobs.delete(i)
    return {"ok": True}


@app.get("/api/jobs/{i}/pdf")
async def download(i: str, kind: str = "translated"):
    the_job(i)
    d = JOBS / i
    m = read(d / "job.json", {})
    f = d / ("bi.pdf" if kind == "bilingual" else "out.pdf")
    if not f.exists():
        fail(404, "not_ready")
    stem = re.sub(r"\.pdf$", "", m.get("name", "document"), flags=re.I)
    name = f"{stem} [{m.get('lang')}{' bilingual' if kind == 'bilingual' else ''}].pdf"
    return FileResponse(f, media_type="application/pdf",
                        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


# -- front end ----------------------------------------------------------
@app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE"], include_in_schema=False)
async def nothing(rest: str):
    fail(404, "not_found")


if DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def front(path: str):
        f = (DIST / path).resolve()
        if path and f.is_relative_to(DIST) and f.is_file():
            return FileResponse(f)
        return FileResponse(DIST / "index.html", headers={"Cache-Control": "no-cache"})
