"""Run from the checkout with python3 code/main.py [--sample]."""

import argparse
import csv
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
        save(traces / (r["case_id"] + ".json"), {"events": client.events, "result": result})
        return {k: compact(v) if k.endswith("_json") else v for k, v in result.items()}

    first = one(rows[0])
    tmp = target.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf8") as stream:
        writer = csv.DictWriter(stream, columns, lineterminator="\n")
        writer.writeheader()
        writer.writerow(first)
        with ThreadPoolExecutor(max_workers=min(8, max(1, int(os.getenv("NIM_WORKERS", "2"))))) as pool:
            for row in pool.map(one, rows[1:]):
                writer.writerow(row)
                print(row["case_id"], flush=True)
    from evaluation.main import evaluate

    evaluate(tmp, traces, sample)
    tmp.replace(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sample", action="store_true")
    run(parser.parse_args().sample)
