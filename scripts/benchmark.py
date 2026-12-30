"""Repeatable lightweight performance benchmark for ai-rag-lite."""

from __future__ import annotations

import json
import os
import platform
import resource
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PEAK_RAM_BUDGET_BYTES = 512_000_000


def _current_rss_bytes() -> int | None:
    """Read current resident set size (RSS) on Linux via /proc/self/statm."""
    statm = Path("/proc/self/statm")
    if statm.is_file():
        try:
            fields = statm.read_text(encoding="ascii").split()
            page_size = os.sysconf("SC_PAGE_SIZE")
            return int(fields[1]) * page_size
        except (OSError, ValueError, IndexError):
            pass
    return None


def _peak_rss_bytes() -> int | None:
    """Return peak RSS (bytes). Prefer /proc/self/status VmHWM on Linux to avoid inherited ru_maxrss."""
    status = Path("/proc/self/status")
    if status.is_file():
        try:
            for line in status.read_text(encoding="ascii").splitlines():
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
        except (OSError, ValueError, IndexError):
            pass
    try:
        ru_maxrss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux reports KiB; macOS reports bytes.
        if sys.platform == "darwin":
            return int(ru_maxrss)
        return int(ru_maxrss) * 1024
    except (AttributeError, OSError):
        return None


def _make_synthetic_doc(index: int, target_bytes: int = 50 * 1024) -> bytes:
    topics = (
        "maritime logistics", "dock assignments", "inventory schedules",
        "sensor calibration", "thermal regulation", "battery maintenance",
        "optical alignment", "backup generators", "cooling towers", "valve inspection",
    )
    topic = topics[index % len(topics)]
    paragraph = (
        f"Report section for synthetic document {index:02d} covering {topic}. "
        f"Project beacon-{index:02d} tracks equipment batch alpha-{index * 7} at bay {10 + index}. "
        f"Standard inspection procedures verify temperature stability, pressure margins, "
        f"and documentation accuracy across sequential maintenance windows. "
    )
    blocks = []
    size = 0
    counter = 0
    while size < target_bytes:
        line = f"Paragraph {counter:03d}: {paragraph}\n\n"
        blocks.append(line)
        size += len(line.encode("utf-8"))
        counter += 1
    return "".join(blocks).encode("utf-8")


def run_benchmark() -> dict:
    from app import create_app
    from app.auth import create_or_reset_owner
    from app.config import AppConfig
    from app.database import connect_db, init_db
    from app.providers.base import InferenceRequest
    from app.providers.mock import MockProvider
    from app.services.context_builder import build_rag_context
    from app.services.documents import ingest_document
    from app.services.retrieval import retrieve_chunks

    with tempfile.TemporaryDirectory(prefix="ai_rag_lite_bench_") as tmp:
        tmp_path = Path(tmp)

        t0 = time.perf_counter()
        config = AppConfig.from_env(data_dir=tmp_path, load_dotenv=False, testing=True)
        init_db(config.db_path)
        conn = connect_db(config.db_path)
        create_or_reset_owner(conn, "benchowner", "BenchPass!23456")
        conn.close()
        _app = create_app(config)
        startup_ms = (time.perf_counter() - t0) * 1000.0
        idle_rss = _current_rss_bytes()

        conn = connect_db(config.db_path)
        docs = [(_make_synthetic_doc(i), f"synthetic_{i:02d}.txt") for i in range(20)]

        t_ing_start = time.perf_counter()
        for raw, name in docs:
            ingest_document(conn, filename=name, raw_bytes=raw)
        ingest_ms = (time.perf_counter() - t_ing_start) * 1000.0

        provider = MockProvider()
        retrieval_latencies_ms: list[float] = []
        inference_latencies_ms: list[float] = []
        for q_idx in range(30):
            target = q_idx % 20
            question = f"What bay is used for project beacon-{target:02d}?"
            t_q0 = time.perf_counter()
            chunks = retrieve_chunks(conn, question, top_k=4)
            retrieval_latencies_ms.append((time.perf_counter() - t_q0) * 1000.0)

            t_m0 = time.perf_counter()
            ctx = build_rag_context(question, chunks)
            _resp = provider.generate(InferenceRequest(context=ctx))
            inference_latencies_ms.append((time.perf_counter() - t_m0) * 1000.0)

        conn.close()
        db_size_bytes = sum(
            p.stat().st_size for p in tmp_path.glob("ai_rag_lite.sqlite3*") if p.is_file()
        )
        peak_rss = _peak_rss_bytes()
        current_rss = _current_rss_bytes()

    avg_retrieval = sum(retrieval_latencies_ms) / len(retrieval_latencies_ms)
    sorted_ret = sorted(retrieval_latencies_ms)
    p95_retrieval = sorted_ret[int(len(sorted_ret) * 0.95) - 1]
    avg_mock_inf = sum(inference_latencies_ms) / len(inference_latencies_ms)

    return {
        "os": platform.platform(),
        "python": platform.python_version(),
        "measurement_method": "POSIX /proc/self/statm (current RSS) and /proc/self/status VmHWM (peak RSS; falls back to ru_maxrss); single-process app + benchmark driver, excluding browser.",
        "document_count": 20,
        "approx_doc_bytes": 50 * 1024,
        "question_count": 30,
        "startup_time_ms": round(startup_ms, 2),
        "ingestion_total_ms": round(ingest_ms, 2),
        "ingestion_per_doc_ms": round(ingest_ms / 20.0, 2),
        "retrieval_avg_ms": round(avg_retrieval, 3),
        "retrieval_p95_ms": round(p95_retrieval, 3),
        "mock_inference_avg_ms": round(avg_mock_inf, 3),
        "db_total_bytes": db_size_bytes,
        "idle_rss_bytes": idle_rss,
        "current_rss_bytes": current_rss,
        "peak_rss_bytes": peak_rss,
        "peak_rss_budget_bytes": PEAK_RAM_BUDGET_BYTES,
        "within_512mb_budget": (peak_rss is not None and peak_rss < PEAK_RAM_BUDGET_BYTES),
    }


def main() -> int:
    results = run_benchmark()
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
