"""The whole road: upload, job in a child process, events, pages, corrections. The model is a local stand-in."""
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from .conftest import ROOT, draw


class FakeModel(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        user = body["messages"][1]["content"]
        props = body["response_format"]["json_schema"]["schema"]["properties"]
        if "glossary" in props:
            out = {"source_language": "en", "document": "", "register": "", "glossary": []}
        else:
            items = json.loads(user[user.index("[{"):])
            out = {"items": [{"i": x["i"], "t": x["t"].replace("Annual", "Anual").replace("the", "le")} for x in items]}
        data = json.dumps({"choices": [{"message": {"content": json.dumps(out)}, "finish_reason": "stop"}],
                           "usage": {"prompt_tokens": 100, "completion_tokens": 100, "total_tokens": 200}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def api(tmp_path_factory):
    model = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    env |= {"DATA_DIR": str(tmp_path_factory.mktemp("data")), "LLM_BASE_URL": f"http://127.0.0.1:{model.server_port}",
            "LLM_API_KEY": "test", "FONT_DOWNLOAD": "0", "TM_PATH": ""}
    port = 18000 + os.getpid() % 2000
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env)
    c = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=20, trust_env=False)
    for _ in range(100):
        try:
            c.get("/api/health")
            break
        except httpx.TransportError:
            time.sleep(0.1)
    yield c
    p.terminate()
    p.wait(10)
    model.shutdown()


def upload(api, path, **data):
    with open(path, "rb") as f:
        return api.post("/api/files", files={"file": (path.name, f, "application/pdf")}, data=data)


def finish(api, i):
    for _ in range(300):
        j = api.get(f"/api/jobs/{i}").json()
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.1)
    raise AssertionError("the job did not finish")


def test_translate_and_correct(api, tmp_path):
    info = upload(api, draw(tmp_path / "report.pdf")).json()
    assert info["pages"] == 1 and not info["scanned"] and 0 < info["estimate"]["standard"] < info["estimate"]["precise"]
    i = api.post("/api/jobs", json={"file": info["id"], "lang": "ro"}).json()["id"]
    j = finish(api, i)
    assert j["status"] == "done", j
    assert j["report"]["cost"] > 0 and j["report"]["untouched"] > 99.9
    assert api.get(f"/api/jobs/{i}/page/0?w=800&side=translated").headers["content-type"] == "image/webp"
    for kind in ("translated", "bilingual"):
        assert api.get(f"/api/jobs/{i}/pdf?kind={kind}").content[:5] == b"%PDF-"

    segs = api.get(f"/api/jobs/{i}/segments").json()
    s = next(s for s in segs if s["out"] == "Anual report")
    assert api.post(f"/api/jobs/{i}/edits", json={"edits": {s["id"]: "Raport anual"}}).status_code == 200
    assert finish(api, i)["status"] == "done"
    assert "Raport anual" in [s["out"] for s in api.get(f"/api/jobs/{i}/segments").json()]

    assert api.delete(f"/api/jobs/{i}").status_code < 300
    assert api.get(f"/api/jobs/{i}").status_code == 404


def test_bad_uploads(api, tmp_path):
    (tmp_path / "x.pdf").write_text("not a pdf")
    r = upload(api, tmp_path / "x.pdf")
    assert (r.status_code, r.json()["detail"]) == (415, "not_pdf")
    locked = draw(tmp_path / "locked.pdf", encrypt="secret")
    assert upload(api, locked).json()["detail"] == "password"
    assert upload(api, locked, password="no").json()["detail"] == "password_wrong"
    assert upload(api, locked, password="secret").json()["pages"] == 1


def test_bad_requests(api, tmp_path):
    f = upload(api, draw(tmp_path / "r.pdf")).json()["id"]
    assert api.post("/api/jobs", json={"file": f, "lang": "xx"}).status_code in (400, 422)
    assert api.post("/api/jobs", json={"file": f, "lang": "ro", "pages": "7"}).status_code in (400, 422)
    assert api.get("/api/jobs/..%2f..%2fetc").status_code == 404
    assert api.get("/../../etc/passwd").text.count("root:") == 0
