"""Measure M6 API latency and correlate runs with structured telemetry."""

import argparse
import asyncio
import json
import os
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import median
from time import perf_counter
from uuid import UUID

import httpx

FACTS = {"workflow": "research", "query": "What was Apple's revenue in FY2024?"}
SEARCH = {
    "query": "operational risk",
    "mode": "dense",
    "filters": {"document_type": "sec_10k"},
}
REPORT = {
    "query": "Compare Apple and Microsoft revenue growth, profitability and major business risks "
    "between FY2022 and FY2024; generate a report with evidence."
}


def distribution(samples: list[float]) -> dict:
    if not samples:
        return {"n": 0}
    ordered = sorted(samples)
    return {
        "n": len(samples),
        "p50_ms": round(median(samples), 2),
        "p95_ms": round(ordered[ceil(len(ordered) * 0.95) - 1], 2),
    }


async def read_requests(
    client, base: str, credentials: dict, samples: int
) -> tuple[dict, set[str], dict]:
    durations: dict[str, list[float]] = {"financial": [], "document_search": []}
    outputs = {}
    ids = set()
    for route, label, payload in (
        ("query", "financial", FACTS),
        ("documents/search", "document_search", SEARCH),
    ):
        for _ in range(samples):
            started = perf_counter()
            reply = await client.post(
                f"{base}/{route}", headers=credentials, json=payload
            )
            durations[label].append((perf_counter() - started) * 1000)
            reply.raise_for_status()
            body = reply.json()
            if outputs.setdefault(label, body) != body:
                raise RuntimeError(f"{label} responses changed during measurement")
            ids.add(reply.headers["X-Request-ID"])
    return (
        {name: distribution(values) for name, values in durations.items()},
        ids,
        outputs,
    )


async def report_requests(
    client, base: str, credentials: dict, samples: int, concurrency: int
):
    capacity = asyncio.Semaphore(concurrency)

    async def measure():
        async with capacity:
            start = perf_counter()
            reply = await client.post(
                f"{base}/research", headers=credentials, json=REPORT
            )
            admission_ms = (perf_counter() - start) * 1000
            if reply.status_code != 202:
                return admission_ms, None, "http_" + str(reply.status_code)
            run_id = reply.json()["run_id"]
            try:
                async with asyncio.timeout(930):
                    while True:
                        status = await client.get(
                            reply.headers["Location"], headers=credentials
                        )
                        status.raise_for_status()
                        state = status.json()["status"]
                        if state in {"completed", "failed"}:
                            return admission_ms, run_id, state
                        await asyncio.sleep(0.2)
            except (TimeoutError, httpx.HTTPError):
                return admission_ms, run_id, "status_unavailable"

    results = await asyncio.gather(*(measure() for _ in range(samples)))
    return {
        "admission": distribution([item[0] for item in results]),
        "outcomes": dict(Counter(item[2] for item in results)),
        "concurrency": concurrency,
    }, {item[1] for item in results if item[1] is not None}


def telemetry_summary(events, requests: set[str], runs: set[str]) -> dict:
    counters: Counter = Counter()
    queue, run = [], []
    for item in events:
        if item.get("request_id") in requests:
            if item["event"] == "phase":
                counters[item["phase"]] += 1
            if item["event"] == "cache_read":
                counters[f"{item['phase']}_{item['cache']}"] += 1
        if item.get("run_id") in runs:
            if item["event"] == "research_claimed":
                queue.append(item["queue_ms"])
            if item["event"] == "research_finished" and "run_ms" in item:
                run.append(item["run_ms"])
    return {
        "counts": dict(counters),
        "queue_wait": distribution(queue),
        "total_run": distribution(run),
    }


def iter_log(paths: list[Path]):
    for path in paths:
        for line in path.read_text().splitlines():
            raw = line[line.find('{"event"') :] if '{"event"' in line else ""
            if raw:
                try:
                    yield json.loads(raw)
                except ValueError:
                    continue


async def measure(args) -> dict:
    credentials = {"Authorization": f"Bearer {os.environ['M6_MEASUREMENT_TOKEN']}"}
    base = f"/api/v1/workspaces/{args.workspace}"
    async with httpx.AsyncClient(base_url=args.base_url, timeout=15) as client:
        if args.workload == "reads":
            latencies, requests, _ = await read_requests(
                client, base, credentials, args.samples
            )
            return {
                "latencies": latencies,
                **telemetry_summary(iter_log(args.log), requests, set()),
            }
        reports, runs = await report_requests(
            client, base, credentials, args.samples, args.concurrency
        )
        return {**reports, **telemetry_summary(iter_log(args.log), set(), runs)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--workspace", type=UUID, required=True)
    parser.add_argument("--workload", choices=("reads", "reports"), required=True)
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--concurrency", type=int, choices=(1, 4), default=1)
    parser.add_argument("--log", action="append", type=Path, default=[])
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    if not os.environ.get("M6_MEASUREMENT_TOKEN"):
        parser.error("Set M6_MEASUREMENT_TOKEN")
    print(json.dumps(asyncio.run(measure(args)), indent=2))


if __name__ == "__main__":
    main()
