#!/usr/bin/env python3
"""Benchmark local documents in isolated, timed subprocesses; emit no text.

Run with PYTHONPATH=src python scripts/benchmark_native.py PATH [PATH ...].
Input paths remain local; results contain hashes, metrics and error types only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import resource
import subprocess
import sys
import time
from collections import Counter


def worker(path: pathlib.Path, *, first_section: bool = False) -> dict:
    import openhanji

    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    result = {"sha256": digest.hexdigest(), "input_bytes": path.stat().st_size}
    started = time.perf_counter()
    try:
        if first_section:
            with openhanji.iter_sections(path) as stream:
                event = next(stream, None)
                result["first_section_seconds"] = time.perf_counter() - started
                result["first_section_index"] = event.section.index if event else None
                result["sections_materialized"] = int(event is not None)
        else:
            doc = openhanji.open(path)
            result["parse_seconds"] = time.perf_counter() - started
            result["occurrences"] = dict(
                Counter(type(visit.node).__name__ for visit in doc.walk())
            )
            result["sections"] = len(doc.sections)
            result["export_seconds"] = {}
            result["export_utf8_bytes"] = {}
            for name, export in (
                ("text", doc.to_text),
                ("markdown", doc.to_markdown),
                ("json_v2", lambda: doc.to_json(schema_version=2)),
            ):
                started = time.perf_counter()
                rendered = export()
                result["export_seconds"][name] = time.perf_counter() - started
                result["export_utf8_bytes"][name] = len(rendered.encode("utf-8"))
                del rendered
        result["status"] = "ok"
    except Exception as exc:
        # Never emit exception messages: they may contain source document text.
        result.update(status="error", error_type=type(exc).__name__)
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    result["peak_rss_bytes"] = rss if sys.platform == "darwin" else rss * 1024
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=pathlib.Path)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument(
        "--first-section",
        action="store_true",
        help="Measure first-section latency in a separate worker, then close it.",
    )
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be finite and positive")
    if args.worker:
        try:
            result = worker(args.paths[0], first_section=args.first_section)
        except Exception as exc:
            result = {"status": "error", "error_type": type(exc).__name__}
        print(json.dumps(result))
        return
    root = pathlib.Path(__file__).resolve().parents[1]
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    dirty = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    results = []
    for index, path in enumerate(args.paths):
        started = time.perf_counter()
        try:
            run = subprocess.run(
                [
                    sys.executable,
                    str(pathlib.Path(__file__).resolve()),
                    "--worker",
                    *(["--first-section"] if args.first_section else []),
                    "--",
                    str(path.resolve()),
                ],
                capture_output=True,
                text=True,
                timeout=args.timeout,
                check=False,
            )
            result = (
                json.loads(run.stdout)
                if run.returncode == 0
                else {
                    "status": "worker_failed",
                    "returncode": run.returncode,
                }
            )
        except subprocess.TimeoutExpired:
            result = {"status": "timeout"}
        except json.JSONDecodeError:
            result = {"status": "invalid_worker_output"}
        result.update(input_index=index, wall_seconds=time.perf_counter() - started)
        results.append(result)
    print(
        json.dumps(
            {
                "code_revision": revision.stdout.strip()
                if revision.returncode == 0
                else None,
                "working_tree_dirty": bool(dirty.stdout)
                if dirty.returncode == 0
                else None,
                "python_version": sys.version.split()[0],
                "timeout_seconds": args.timeout,
                "results": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
