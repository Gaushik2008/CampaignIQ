"""Audit saved runs against the release, independent arithmetic and tool traces."""

import csv
import json
import os
import re
import sys
from collections import Counter
from decimal import Decimal as D
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from agent import sources
from comparisons import feasibility
from evidence import DATA, ROOT, requests_for, retrieve
from nim import compact, decode_reply


def verify(ok, reason):
    if not ok:
        raise ValueError(reason)


def audit_numbers(e, ms, plans, left):
    r = e["request"]
    scopes = {s["scope_id"]: s for s in e["scopes"]}
    deliveries = {
        d["delivery_id"]: d for d in e["deliveries"] if e["ads"][d["ad_id"]]["ad_source"] == "campaign"
    }
    seen = []
    valid = {}
    minimum = re.search(r"at least (\d+) confirmed outcomes", r["question"])
    for m in ms:
        sid, ad = m["scope"]["scope_id"], m["ad_variant_id"]
        ids = m["delivery_ids"]
        seen.extend(ids)
        verify(
            ids and all((deliveries[i]["scope_id"], deliveries[i]["ad_id"]) == (sid, ad) for i in ids),
            "foreign placement",
        )
        spend = sum(D(str(deliveries[i]["spend_usd"])) for i in ids)

        def newest(table, predicate, ids=ids):
            return [
                max(
                    (row for row in e[table] if row["delivery_id"] == i and predicate(row)),
                    key=lambda z: z["reported_on"],
                    default=None,
                )
                for i in ids
            ]

        obs = newest(
            "outcome_reports",
            lambda x: (
                x["event"] == r["success_event"]
                and x["stage"] == "outcome"
                and "Operational dashboard" not in (x["measurement_definition"] or "")
            ),
        )
        sec = newest("secondary_reports", lambda x: x["metric"] == r["secondary_metric"])
        verify(
            set(m["report_ids"]) == {x["report_id"] for x in obs + sec if x}, "wrong report revisions"
        )
        n = sum(x["count"] for x in obs) if all(x and x["count"] is not None for x in obs) else None
        verify(
            m["qualifying_outcomes"] == n and D(str(m["spend_usd"])) == spend, "wrong counts or spend"
        )
        s, p = m["secondary"], m["primary"]
        op = r["secondary_operator"]
        threshold = D(r["secondary_limit_pct"])
        verify(
            s["name"] == r["secondary_metric"]
            and s["operator"] == op
            and s["limit"] == float(threshold)
            and p["name"] == r["objective"],
            "wrong objective or threshold",
        )
        passed = rate = None
        denom = sum(x["denominator"] for x in sec) if all(x and x["denominator"] for x in sec) else None
        num = (
            sum(x["numerator"] for x in sec)
            if all(x and x["numerator"] is not None for x in sec)
            else None
        )
        state = "unavailable"
        if all(sec) and num is None:
            state = "pending"
        elif denom and num is not None:
            state = "confirmed"
            rate = D(100 * num) / denom
            passed = rate <= threshold if op == "<=" else rate >= threshold
        if len({x["window_days"] for x in sec if x}) > 1:
            state, rate, passed = "partial_window", None, None
        bound = re.search(
            r"fixed (\d+)-checkout cohort: (\d+) have.*?records (\d+) misroutes", r["question"]
        )
        if bound and state == "pending" and denom == int(bound[1]):
            top = int(bound[3]) + denom - int(bound[2])
            state, passed = "partial_window", top * 100 <= threshold * denom
            verify(m["worst_case_pct"] == round(100 * top / denom, 2), "uncertainty bound")
        verify(
            s["status"] == state
            and s["meets_limit"] is passed
            and s["numerator"] == num
            and s["denominator"] == denom
            and s["value"] == (None if rate is None else float(round(rate, 2))),
            "secondary arithmetic",
        )
        lim = max(
            (x for x in e["ad_limits"] if (x["scope_id"], x["ad_id"]) == (sid, ad)),
            key=lambda x: (x["effective_on"], x["reported_on"]),
            default={},
        )
        price = lim.get("max_spend_usd")
        block = lim.get("reason", "").startswith(("Signed indivisible", "Signed account finance"))
        amount = D(str(price)) if block else spend
        projected = int(n * amount / spend) if block and n is not None else n
        value = projected
        if p["name"] == "cost_per_outcome":
            value = spend / n if n else None
        elif p["name"] == "net_value" and n is not None:
            term = re.search(r"\$([\d.]+) (?:per qualifying unit )?for " + ad + r"\b", r["question"])
            quote = re.search(r"Contribution is \$([\d.]+)", lim.get("reason", ""))
            unit = (quote or term)[1] if quote or term else r["outcome_value_usd"]
            value = (D(unit) - D(r["incentive_cost_usd"] or "0")) * projected - amount if unit else None
        expected = "projected" if block else "confirmed"
        if value is None:
            expected = "pending" if n is None and all(obs) else "unavailable"
        verify(
            p["status"] == expected
            and p["value"] == (None if value is None else float(round(value, 2))),
            "primary arithmetic",
        )
        if (
            passed
            and scopes[sid]["eligible"]
            and value
            and value > 0
            and n >= int(minimum[1] if minimum else 1)
        ):
            valid[sid, ad] = (lim, spend, n, block)
    verify(Counter(seen) == Counter(deliveries.keys()), "missing or repeated delivery")
    if "fixed booking options" in r["question"]:
        from performance import fixed_options

        feasible = [o for o in fixed_options(e) if o["eligible"]]
        chosen = {(a["scope"]["scope_id"], a["ad_variant_id"], a["allocation_usd"]) for a in plans}
        winner = max(feasible, key=lambda o: o["outcomes"])
        verify(
            chosen == {(x["scope_id"], x["ad_id"], x["allocation_usd"]) for x in winner["lines"]}
            and len(chosen) == len(plans)
            and winner["cost"] + left == float(r["budget_usd"]),
            "signed package",
        )
        return
    totals = Counter()
    spent = Counter()
    for a in plans:
        sid, ad = a["scope"]["scope_id"], a["ad_variant_id"]
        amt = D(str(a["allocation_usd"]))
        verify(
            amt > 0 and amt == round(amt, 2) and (sid, ad) in valid and not spent[sid, ad],
            "unsupported spend",
        )
        lim, spend, n, block = valid[sid, ad]
        cap = lim.get("max_spend_usd")
        verify(cap is None or amt <= cap, "ad cap")
        verify(not block or (amt == cap and len(plans) == 1), "partial booking")
        verify(
            lim.get("remaining_capacity") is None or amt * n <= spend * lim["remaining_capacity"],
            "capacity",
        )
        totals[sid] += amt
        spent[sid, ad] += amt
        cap = scopes[sid]["max_spend_usd"]
        verify(cap is None or totals[sid] <= cap, "scope cap")
    caps = re.findall(r"shared cap published and effective on (\S+) \w+ \$(\d+)", r["question"])
    active = [(d, int(v)) for d, v in caps if d <= r["as_of"]]
    if active:
        verify(sum(totals.values()) <= max(active)[1], "shared cap")
    verify(left >= 0 and sum(totals.values()) + D(str(left)) == D(r["budget_usd"]), "budget")


def audit(r, row, trace):
    verify(trace["result"] == row and row["rationale"].strip(), "output differs from trace")
    e = retrieve(r)
    events = trace["events"]
    tools = {x["tool"]: x["result"] for x in events if "tool" in x}
    verify(tools["retrieve"] == e, "retrieval mismatch")
    for table in (
        "deliveries",
        "ab_tests",
        "ad_limits",
        "outcome_reports",
        "secondary_reports",
        "video_segment_metrics",
    ):
        for record in e[table]:
            verify(
                all(
                    record.get(k, "") <= r["as_of"]
                    for k in ("reported_on", "effective_on", "delivery_date")
                ),
                "future record",
            )
    verify(all(s["case_id"] == r["case_id"] for s in e["scopes"]), "case contamination")
    verify(len([x for x in events if x.get("output")]) >= 4, "incomplete model trace")
    ms, plans, left = (
        row["decision_metrics_json"],
        row["allocations_json"],
        row["unallocated_budget_usd"],
    )
    verify(
        tools["allocate"] == [plans, left] and ms == tools["measure_and_compare"],
        "numerical tool mismatch",
    )
    audit_numbers(e, ms, plans, left)
    from allocate import allocate

    decisions = [
        x["output"]
        for x in events
        if x.get("prompt", "").startswith("Call allocate.") and x.get("output")
    ][-1:]
    verify(decisions, "no allocation decision")
    exclusions = {(x["scope_id"], x["ad_id"]) for x in decode_reply(decisions[0])["exclude"]}
    if "placement_overrides" in tools:
        applied = {(z["scope_id"], z["ad_id"]) for z in tools["placement_overrides"]}
        verify(applied <= exclusions, "unknown exclusion")
        exclusions = applied
    verify(allocate(e, ms, exclusions) == (plans, left), "objective or ranking mismatch")
    refs = sources(e)
    cited = {x["source_id"]: x["detail"] for x in row["evidence_refs_json"]}
    verify(
        set(refs) == set(cited) and all(cited[k].startswith(v) for k, v in refs.items()),
        "citation coverage",
    )
    for x in row["creative_recommendations_json"]:
        verify(
            x["source_id"] in refs and x["reference"] and x["element"] and x["proposed_change"],
            "creative citation",
        )
        if re.search(r"\d+:\d+|\d+\.\d+s", x["reference"]):
            verify(
                any(
                    v["ad_id"] == x["ad_variant_id"] and v["timestamps"] != ["still"]
                    for v in tools["inspect"]
                ),
                "missing frame",
            )
    expected = {x["comparison_id"]: x for x in tools["comparisons"]}
    costs = feasibility(e, left)
    proposals = 0
    for t in row["comparisons_json"]:
        for k in ("arms", "varied", "held_fixed"):
            verify(
                isinstance(t[k], list) and t[k] and all(isinstance(i, str) for i in t[k]),
                "comparison schema",
            )
        if t["status"] == "analyzed":
            base = expected.pop(t["comparison_id"])
            verify(all(t[k] == v for k, v in base.items()) and t["finding"], "arm results")
            for arm, results in t["arm_results"].items():
                assigned = {
                    a["delivery_id"]
                    for a in e["ab_tests"]
                    if a["comparison_id"] == t["comparison_id"] and a["arm_id"] == arm
                }
                verify(
                    Counter(i for m in results for i in m["delivery_ids"]) == Counter(assigned),
                    "arm assignment",
                )
        else:
            proposals += 1
            verify(
                t["status"] == "proposed"
                and t["comparison_id"] is None
                and len(t["arms"]) == len(set(t["arms"])) == 2
                and all(arm.strip() and not arm.startswith(("/", ".")) for arm in t["arms"])
                and t == tools["proposed_test"]
                and t["decision_rule"]
                and t["hypothesis"]
                and all(t[k] == v for k, v in costs.items()),
                "test feasibility",
            )
    verify(not expected and (not costs or proposals == 1), "missing comparison")
    return f"{len(ms)} placements checked, {len(plans)} funded, USD {left:.2f} left, {len(cited)} sources, {len(tools['comparisons'])} completed tests"


def usage(traces, count):
    calls = {}
    failures = Counter()
    for trace in traces:
        failures.update(
            str(x["error"])
            for x in trace.get("transport_errors", [x for x in trace["events"] if "error" in x])
        )
        for event in trace.get("prior_responses", []) + trace["events"]:
            if "call_id" in event:
                calls[event["call_id"]] = event
    lines = [
        "# NVIDIA NIM usage",
        "",
        f"{count} requests. Unique model responses including validation retries and reused checkpoints.",
        f"Failed transport attempts {sum(failures.values())}. "
        + ", ".join(f"{key} ({n})" for key, n in sorted(failures.items())),
        "Counts exclude sample traffic and connectivity probes. Interrupted calls without provider usage cannot be priced.",
        "",
    ]
    rates = json.loads(os.getenv("NIM_USD_PER_MILLION", "{}"))
    overall = []
    for model in sorted({x["model"] for x in calls.values()}):
        entries = [x for x in calls.values() if x["model"] == model]
        tokens = [x.get("usage") or {} for x in entries]
        measured = all(
            all(t.get(k) is not None for k in ("prompt_tokens", "completion_tokens")) for t in tokens
        )
        a, b = (sum(t.get(k) or 0 for t in tokens) for k in ("prompt_tokens", "completion_tokens"))
        cost = (a * rates[model][0] + b * rates[model][1]) / 1e6 if measured and model in rates else None
        overall.append((len(entries), a, b, cost, measured))
        lines.append(
            f"- {model} | {len(entries)} calls | "
            + (f"{a} input, {b} output, {a + b} total" if measured else "tokens unavailable")
            + f" | USD {cost if cost is not None else 'unavailable'}"
        )
    lines.append(f"\nOverall calls {len(calls)}, {len(calls) / count:.3f} per request")
    if all(x[4] for x in overall):
        a, b = [sum(x[i] for x in overall) for i in (1, 2)]
        lines.append(
            f"Tokens {a} input, {b} output, {a + b} total, {a / count:.2f} input and {b / count:.2f} output per request, {(a + b) / count:.2f} total per request"
        )
    else:
        lines.append("Overall tokens unavailable")
    if all(x[3] is not None for x in overall):
        cost = sum(x[3] for x in overall)
        lines.append(f"Estimated USD {cost:.6f}, {cost / count:.6f} per request")
    else:
        lines.append("Total and per-request cost unavailable")
    (HERE / "usage_report.md").write_text("\n".join(lines) + "\n")


def evaluate(path, folder, sample=False):
    csv.field_size_limit(10000000)
    raw = path.read_bytes()
    verify(b"\r" not in raw and raw.endswith(b"\n"), "line endings")
    rows = csv.DictReader(raw.decode("utf8").splitlines())
    verify(rows.fieldnames == (DATA / "output.csv").read_text().strip().split(","), "header")
    requests = {r["case_id"]: r for r in requests_for(sample)}
    verdicts, traces, errors = [], [], []
    for row in rows:
        key = row["case_id"]
        r = requests.pop(key)
        try:
            verify(None not in row, "extra column")
            for k, v in row.items():
                if k.endswith("_json"):
                    row[k] = json.loads(v)
                    verify(
                        isinstance(row[k], list)
                        and all(isinstance(x, dict) for x in row[k])
                        and compact(row[k]) == v,
                        "JSON shape",
                    )
            row["unallocated_budget_usd"] = float(row["unallocated_budget_usd"])
            trace = json.loads((folder / (key + ".json")).read_text())
            reason = audit(r, row, trace)
            traces.append(trace)
            verdicts.append(f"- {key} PASS | {reason}")
        except (ValueError, KeyError, TypeError, IndexError, OSError) as err:
            errors.append(f"{key} FAIL | {err}")
            verdicts.append("- " + errors[-1])
    verify(not requests, "missing cases")
    report = ROOT / ".cache/sample-evaluation.md" if sample else HERE / "evaluation.md"
    report.write_text(
        "# Automated checks\n\nCreative meaning and causal prose require human review.\n\n"
        + "\n".join(verdicts)
        + "\n"
    )
    verify(not errors, str(errors[:5]))
    if not sample:
        usage(traces, len(verdicts))


if __name__ == "__main__":
    evaluate(ROOT / "output.csv", HERE.parent / "traces")
