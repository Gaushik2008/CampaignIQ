"""Run from the checkout with python3 code/main.py [--sample]."""

import argparse
import csv
import json
import os
from concurrent.futures import ThreadPoolExecutor

from agent import solve
from evidence import DATA, ROOT, requests_for
from nim import Client, compact, config, save


def run(sample=False):
    models = config()
    name = "sample" if sample else "scored"
    target = ROOT / ".cache/sample.csv" if sample else ROOT / "output.csv"
    traces = ROOT / (".cache/sample-traces" if sample else "code/traces")
    rows = requests_for(sample)
    columns = (DATA / "output.csv").read_text(encoding="utf-8-sig").strip().split(",")

    def one(r):
        client = Client(models, name, r["case_id"])
        result = solve(r, client)
        # Preserve transport retries and replaced generations across checkpoint recovery.
        calls = {}
        failures = []
        with client.path.open() as journal:
            for line in journal:
                event = json.loads(line)
                if "call_id" in event:
                    calls.setdefault(event["call_id"], event)
                elif "error" in event:
                    failures.append(event)
        active = {x.get("call_id") for x in client.events}
        history = [v for k, v in calls.items() if k not in active]
        save(
            traces / (r["case_id"] + ".json"),
            {
                "events": client.events,
                "result": result,
                "prior_responses": history,
                "transport_errors": failures,
            },
        )
        return {k: compact(v) if k.endswith("_json") else v for k, v in result.items()}

    failures = []

    def attempt(r):
        try:
            return one(r)
        except (ValueError, RuntimeError, KeyError, TypeError) as exc:
            failures.append(r["case_id"])
            print("Failed", r["case_id"], type(exc).__name__, flush=True)
            return None

    first = one(rows[0])
    tmp = target.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf8") as stream:
        writer = csv.DictWriter(stream, columns, lineterminator="\n")
        writer.writeheader()
        writer.writerow(first)
        with ThreadPoolExecutor(max_workers=min(8, max(1, int(os.getenv("NIM_WORKERS", "2"))))) as pool:
            for row in pool.map(attempt, rows[1:]):
                if row is None:
                    continue
                writer.writerow(row)
                print(row["case_id"], flush=True)
    if failures:
        raise RuntimeError(f"Retry required for {failures}")
    from evaluation.main import evaluate

    evaluate(tmp, traces, sample)
    tmp.replace(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", action="store_true")
    run(parser.parse_args().sample)
