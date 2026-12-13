"""Read-only, case-local evidence API. Dates in the release are ISO calendar dates."""

import csv
import re
import sqlite3
from collections import defaultdict
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "dataset"


def requests_for(sample=False):
    name = "sample_marketing_requests.csv" if sample else "marketing_requests.csv"
    with (DATA / name).open(encoding="utf8") as f:
        return list(csv.DictReader(f))


@cache
def index(table, key):
    db = sqlite3.connect((DATA / (table + ".sqlite")).as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    groups = defaultdict(list)
    try:
        for row in db.execute(f'SELECT * FROM "{table}"'):
            groups[row[key]].append(dict(row))
    finally:
        db.close()
    return dict(groups)


@cache
def briefs():
    result = {}
    for path in (DATA / "campaign_briefs").glob("*.md"):
        body = path.read_text(encoding="utf8")
        result[re.search(r"campaign_\d+", body)[0]] = body
    return result


def retrieve(r):
    cutoff = r["as_of"]
    campaign = r["campaign_id"]
    scopes = index("case_scopes", "case_id")[r["case_id"]]
    deliveries = [
        d
        for s in scopes
        for d in index("delivery_report", "scope_id").get(s["scope_id"], [])
        if d["delivery_date"] <= cutoff
    ]
    named = set(re.findall(r"delivery_\d+", r["question"]))
    peers = []
    for peer in index("case_scopes", "case_id").get(None, []):
        for d in index("delivery_report", "scope_id").get(peer["scope_id"], []):
            a = index("ads", "ad_id")[d["ad_id"]][0]
            if a["campaign_id"] != campaign or a["ad_source"] != "peer" or d["delivery_date"] > cutoff:
                continue
            if d["delivery_id"] in named if named else a["brand"].casefold() in r["question"].casefold():
                deliveries.append(d)
                if peer not in peers:
                    peers.append(peer)
    ads = {d["ad_id"]: index("ads", "ad_id")[d["ad_id"]][0] for d in deliveries}
    if any(a["campaign_id"] != campaign for a in ads.values()):
        raise ValueError("Catalog campaign mismatch")
    result = {
        "request": r,
        "brief": briefs()[campaign],
        "scopes": scopes,
        "peer_scopes": peers,
        "ads": ads,
        "deliveries": deliveries,
    }
    for table in (
        "outcome_reports",
        "secondary_reports",
        "ab_tests",
        "video_segment_metrics",
        "ad_limits",
    ):
        key, parents = ("scope_id", scopes) if table == "ad_limits" else ("delivery_id", deliveries)
        result[table] = [
            row
            for p in parents
            for row in index(table, key).get(p[key], [])
            if row["reported_on"] <= cutoff and row.get("effective_on", "") <= cutoff
        ]
    return result


def latest(rows, *keys):
    result = {}
    for row in sorted(rows, key=lambda x: (x.get("effective_on", ""), x["reported_on"])):
        result[tuple(row[k] for k in keys)] = row
    return result


def media(name):
    path = (DATA / name).resolve()
    if not path.is_relative_to(DATA.resolve() / "media") or not path.is_file():
        raise ValueError("Invalid local asset")
    return path
