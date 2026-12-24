"""Files and jobs on disk, workers as child processes."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("DATA_DIR") or ROOT / "data")
FILES, JOBS = DATA / "files", DATA / "jobs"
KEEP_HOURS = float(os.environ.get("KEEP_HOURS", "24"))
WORKERS = int(os.environ.get("WORKERS", "2"))
_ID = re.compile(r"[0-9a-f]{32}")


def new_id() -> str:
    return uuid.uuid4().hex


def folder(base: Path, i: str) -> Path | None:
    p = base / i
    return p if _ID.fullmatch(i) and p.is_dir() else None


def read(p: Path, default=None):
    try:
        return json.loads(p.read_text("utf-8"))
    except (OSError, ValueError):
        return default


def write(p: Path, data) -> None:
    t = p.with_name(p.name + ".tmp")
    t.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
    t.replace(p)


@dataclass
class Live:
    """What a connected browser needs to draw the current state."""
    id: str
    status: str = "queued"          # queued | running | done | error | cancelled
    stage: str = ""
    done: int = 0
    total: int = 0
    blocks: list = field(default_factory=list)
    scanned: list = field(default_factory=list)
    ready: list = field(default_factory=list)
    report: dict | None = None
    error: str = ""
    version: int = 0
    proc: asyncio.subprocess.Process | None = None
    subs: set = field(default_factory=set)

    def snapshot(self) -> dict:
        return {"type": "snapshot", "id": self.id, "status": self.status, "stage": self.stage, "done": self.done,
                "total": self.total, "blocks": self.blocks, "scanned": self.scanned, "ready": self.ready,
                "report": self.report, "error": self.error, "version": self.version}

    def push(self, ev: dict) -> None:
        for q in list(self.subs):
            q.put_nowait(ev)


class Jobs:
    def __init__(self):
        for d in (FILES, JOBS):
            d.mkdir(parents=True, exist_ok=True)
        self.live: dict[str, Live] = {}
        self.sem = asyncio.Semaphore(WORKERS)
        self.tasks: set = set()

    def get(self, i: str) -> Live | None:
        j = self.live.get(i)
        if j or not folder(JOBS, i):
            return j
        # after a restart: rebuild from disk
        st = read(JOBS / i / "state.json", {})
        j = Live(i, st.get("status", "error"), error=st.get("error", ""), version=st.get("version", 0))
        if j.status in ("queued", "running"):
            j.status, j.error = "error", "restart"
        j.report = read(JOBS / i / "report.json")
        self.live[i] = j
        return j

    def start(self, i: str) -> Live:
        j = self.live.get(i) or Live(i)
        self.live[i] = j
        j.status, j.stage, j.done, j.total, j.error = "queued", "", 0, 0, ""
        t = asyncio.create_task(self._run(j))
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return j

    def _save(self, j: Live):
        d = JOBS / j.id
        if d.is_dir():
            write(d / "state.json", {"status": j.status, "error": j.error, "version": j.version, "time": time.time()})

    async def _run(self, j: Live):
        self._save(j)
        async with self.sem:
            if j.status == "cancelled":
                return
            j.status = "running"
            j.push(j.snapshot())
            try:
                j.proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "app.worker", str(JOBS / j.id), cwd=ROOT, stdout=asyncio.subprocess.PIPE,
                    limit=64 * 1024 * 1024)
                async for line in j.proc.stdout:
                    try:
                        self._event(j, json.loads(line))
                    except ValueError:
                        log.warning("worker said: %r", line[:200])
                await j.proc.wait()
            except Exception:
                log.exception("job %s", j.id)
            finally:
                j.proc = None
            if j.status == "running":
                j.status, j.error = "error", "internal"
            self._save(j)
            j.push(j.snapshot())

    def _event(self, j: Live, ev: dict):
        k = ev.get("type")
        if k == "stage":
            j.stage, j.done, j.total = ev["stage"], 0, 0
        elif k == "progress":
            j.stage, j.done, j.total = ev["stage"], ev["done"], ev["total"]
        elif k == "blocks":
            j.blocks, j.scanned, j.ready = ev["items"], ev["scanned"], []
        elif k == "segments":
            j.ready += ev["ids"]
        elif k == "error":
            j.status, j.error = "error", ev["code"]
            return
        elif k == "done":
            j.report = ev["report"]
            j.version += 1
            j.status = "done"
            return
        j.push(ev)

    async def cancel(self, j: Live):
        if j.status in ("queued", "running"):
            j.status = "cancelled"
            if j.proc:
                j.proc.kill()
            self._save(j)
            j.push(j.snapshot())

    async def delete(self, i: str):
        j = self.live.get(i)
        if j:
            await self.cancel(j)
            self.live.pop(i, None)
        d = folder(JOBS, i)
        if d:
            shutil.rmtree(d, ignore_errors=True)

    async def janitor(self):
        while True:
            now = time.time()
            for base in (FILES, JOBS):
                for d in base.iterdir():
                    try:
                        if d.is_dir() and now - d.stat().st_mtime > KEEP_HOURS * 3600:
                            j = self.live.get(d.name)
                            if j and j.status in ("queued", "running"):
                                continue
                            self.live.pop(d.name, None)
                            await asyncio.to_thread(shutil.rmtree, d, True)
                    except OSError:
                        pass
            await asyncio.sleep(900)

    async def close(self):
        for j in list(self.live.values()):
            if j.proc:
                j.proc.kill()
