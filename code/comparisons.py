import re
from collections import defaultdict
from datetime import datetime, timedelta
from math import ceil

from performance import limits, measure


def comparisons(e):
    tests = defaultdict(lambda: defaultdict(dict))
    ds = {d["delivery_id"]: d for d in e["deliveries"]}
    for x in e["ab_tests"]:
        tests[x["comparison_id"]][x["arm_id"]][x["delivery_id"]] = x
    result = []
    for cid, arms in tests.items():
        if len(arms) < 2:
            continue
        stats = {}
        for arm, rows in arms.items():
            deliveries = [ds[i] for i in rows]
            same = len({(d["ad_id"], d["scope_id"]) for d in deliveries}) == 1
            audit = " ".join(x["assignment_method"] for x in rows.values()).lower()
            pool = same and not re.search(r"repeat shoppers|overlap|no cross-list", audit)
            parts = [measure(e, [d]) for d in deliveries]
            if pool and len(parts) > 1:
                combined = measure(e, deliveries)
                if (
                    combined["secondary"]["status"] == "confirmed"
                    and combined["primary"]["status"] == "confirmed"
                ):
                    parts = [combined]
            stats[arm] = parts
        result.append(
            {"status": "analyzed", "comparison_id": cid, "arms": list(arms), "arm_results": stats}
        )
    return result


def price(cost, balance):
    return {
        "estimated_cost_usd": cost,
        "available_for_test_usd": balance,
        "fits_budget": cost <= balance,
        "shortfall_usd": max(0, cost - balance),
        "surplus_usd": max(0, balance - cost),
    }


def feasibility(e, balance):
    r = e["request"]
    q = r["question"]
    per = re.search(r"\$(\d+)(?: of media)?(?: for each arm| per arm|-per-arm)", q)
    fee = re.search(r"one-time \$(\d+)", q)
    if per:
        setup = int(fee[1]) if fee else 0
        return dict(
            **price(2 * int(per[1]) + setup, balance),
            setup_usd=setup,
            media_per_arm_usd=int(per[1]),
            affordable_per_arm_usd=max(0, balance - setup) / 2,
        )
    note = next((l["reason"] for l in limits(e).values() if "per arm in total" in l["reason"]), "")
    if not note:
        return {}

    def date(text):
        stamp = re.search(r"[A-Z][a-z]+ \d{1,2}\b", text)[0]
        return datetime.strptime(r["as_of"][:4] + " " + stamp, "%Y %B %d").date()

    start, end = date(note), date(q)
    lag = int(re.search(r"allow (two|\d+)", note, re.IGNORECASE)[1].replace("two", "2"))
    slots = []
    for line in note.split(". "):
        if "per arm in total" not in line:
            continue
        if "Each arm must" in line:
            name = "quoted"
            cost, setup = map(int, re.findall(r"\$(\d+)", note))
            cost = cost * 2 + setup
            n, available, daily = map(int, re.findall(r"\d+", line))
        else:
            name = line.split()[0]
            cost, n, third, fourth = map(int, re.findall(r"\d+", line))
            available, daily = (third, fourth) if "available" in line else (fourth, third)
        days = ceil(n / daily)
        ready = start + timedelta(days=days + lag)
        slots.append(
            dict(
                slot=name,
                **price(cost, balance),
                required_per_arm=n,
                available_per_arm=available,
                fits_sample=n <= available,
                delivery_days=days,
                reporting_days=lag,
                result_date=str(ready),
                deadline=str(end),
                fits_deadline=ready <= end,
            )
        )
    best = max(
        slots,
        key=lambda s: (
            s["fits_budget"] and s["fits_deadline"] and s["fits_sample"],
            s["fits_deadline"],
            s["required_per_arm"],
        ),
    )
    return dict(**best, options=slots)


def proposed_test(item, costs):
    """Give prospective variants stable client-facing names. Recorded arm IDs stay untouched."""
    arms = item["arms"]
    if len(set(arms)) != 2 or any(not arm.strip() or arm.startswith(("/", ".")) for arm in arms):
        element = ", ".join(item["varied"])
        arms = [f"A — current {element}", f"B — revised {element}"]
    return dict(
        status="proposed",
        comparison_id=None,
        arms=arms,
        varied=item["varied"],
        held_fixed=item["held_fixed"],
        hypothesis=item["hypothesis"],
        decision_rule=item["decision_rule"],
        **costs,
    )
