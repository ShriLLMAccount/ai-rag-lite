"""Bounded Linux benchmark. The disposable Waitress child only binds loopback."""
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from statistics import mean

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app
from app.auth import create_or_reset_owner
from app.config import AppConfig
from app.database import connect_db, init_db
from app.services.conversations import create_conversation, add_message
from app.services.documents import ingest_document
from app.services.retrieval import retrieve_chunks
from scripts.benchmark import _make_synthetic_doc


def rss(pid):
    values = Path(f"/proc/{pid}/status").read_text().splitlines()
    return {s.split(":")[0]: int(s.split()[1]) for s in values if s.startswith(("VmRSS:", "VmHWM:"))}


def serve(root):
    from waitress import create_server
    cfg = AppConfig(data_dir=root, db_path=root/"bench.db", secret_key="benchmark-only"*4)
    app = create_app(cfg)
    server = create_server(app, host="127.0.0.1", port=0, threads=4,
                           max_request_body_size=app.config["MAX_CONTENT_LENGTH"])
    print(server.effective_port, flush=True)
    server.run()


def run(root):
    path = root/"bench.db"
    init_db(path)
    db = connect_db(path)
    create_or_reset_owner(db, "bench", "Synthetic-only!123")
    cid = create_conversation(db, 1).id
    for i in range(605):
        add_message(db, user_id=1, conversation_id=cid, role="user", mode="question", content=f"Query {i}")
    start = time.perf_counter()
    with subprocess.Popen([sys.executable, __file__, "--child", str(root)],
                          stdout=subprocess.PIPE, text=True) as child:
        try:
            port = int(child.stdout.readline())
            print("Startup ms", round(1000*(time.perf_counter()-start), 2), "idle KiB", rss(child.pid))
            client = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            client.request("POST", "/login", "username=bench&password=Synthetic-only%21123",
                         {"Content-Type": "application/x-www-form-urlencoded"})
            resp = client.getresponse()
            resp.read()
            headers = {"Cookie": resp.getheader("Set-Cookie").split(";")[0], "Content-Type": "application/json"}

            def call(url, body=None):
                client.request("POST" if body else "GET", url, body, headers)
                response = client.getresponse()
                raw = response.read()
                assert response.status == 200, (url, response.status)
                return raw

            headers["X-CSRF-Token"] = re.search(b'name="csrf-token" content="([^"]+)"', call("/"))[1].decode()
            previous = 0
            for size in (10, 100, 500, 1000):
                start = time.perf_counter()
                for i in range(previous, size):
                    ingest_document(db, filename=f"test{i}.txt", raw_bytes=_make_synthetic_doc(i, 2048))
                ingest = 1000*(time.perf_counter()-start)/(size-previous)
                previous = size
                timings = []
                for i in range(20):
                    query = f"project beacon-{i:02d} bay"
                    t = time.perf_counter()
                    assert retrieve_chunks(db, query)
                    timings.append(1000*(time.perf_counter()-t))
                    call("/api/search", json.dumps(dict(question=query, conversation_id=cid)))
                    call(f"/api/documents?limit=20&page={i+1}")
                before = ""
                for _ in range(4):
                    page = json.loads(call(f"/api/conversations/{cid}{before}"))
                    before = "?before=" + str(page["messages"][0]["id"])
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                print(size, "ingest ms/doc", round(ingest, 3), "retrieval ms", round(mean(timings), 3),
                      "db bytes", path.stat().st_size, "server KiB", rss(child.pid))
            client.close()
        finally:
            child.terminate()
            child.wait(timeout=5)
            db.close()
    print("driver KiB", rss(os.getpid()))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        serve(Path(sys.argv[2]))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            run(Path(tmp))
