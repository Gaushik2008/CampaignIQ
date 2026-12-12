import re
from collections import defaultdict
from decimal import ROUND_HALF_EVEN, Decimal

from evidence import latest


def money(value):
    return Decimal(str(value or 0))


def display(n):
    return None if n is None else float(money(n).quantize(Decimal(".01"), rounding=ROUND_HALF_EVEN))


def groups(e):
    result = defaultdict(list)
    for d in e["deliveries"]:
        if e["ads"][d["ad_id"]]["ad_source"] == "campaign":
            result[d["scope_id"], d["ad_id"]].append(d)
    return result


def limits(e):
    return latest(e["ad_limits"], "scope_id", "ad_id")


def unit_value(r, ad, limit):
    terms = {
        a: v for v, a in re.findall(r"\$([\d.]+) (?:per qualifying unit )?for (ad_\d+)", r["question"])
    }
    signed = re.search(r"Contribution is \$([\d.]+)", limit.get("reason", ""), re.IGNORECASE)
    value = signed[1] if signed else terms.get(ad, r["outcome_value_usd"])
    if not value:
        return None
    return money(value) - money(r["incentive_cost_usd"])


def status(rows, field):
    if not all(rows):
        return "unavailable"
    if any(row[field] is None for row in rows):
        return "pending"
    if any("partial" in (row.get("measurement_definition") or "").lower() for row in rows):
        return "partial_window"
    return "confirmed"


def measure(e, ds):
    r = e["request"]
    scope, ad = ds[0]["scope_id"], ds[0]["ad_id"]
    ids = [d["delivery_id"] for d in ds]
    lim = limits(e).get((scope, ad), {})
    outcomes = latest(
        [
            o
            for o in e["outcome_reports"]
            if o["event"] == r["success_event"]
            and o["stage"] == "outcome"
            and not (o["measurement_definition"] or "").startswith("Operational")
        ],
        "delivery_id",
    )
    reviews = latest(
        [s for s in e["secondary_reports"] if s["metric"] == r["secondary_metric"]], "delivery_id"
    )
    os = [outcomes.get((i,)) for i in ids]
    ss = [reviews.get((i,)) for i in ids]
    p, s = status(os, "count"), status(ss, "numerator")
    spend = sum(money(d["spend_usd"]) for d in ds)
    n = sum(o["count"] for o in os) if p == "confirmed" else None
    obj = r["objective"]
    extra = {}
    value = n
    if obj == "cost_per_outcome":
        value = spend / n if n else None
    elif obj == "net_value" and (n is None or unit_value(r, ad, lim) is None):
        value = None
    elif obj == "net_value":
        unit = unit_value(r, ad, lim)
        value = n * unit - spend
        extra.update(
            unit_after_credit_usd=float(unit), net_per_dollar=display(value / spend) if spend else None
        )
        if "reversed" in r["question"]:
            extra["net_after_one_reversal_usd"] = display(value - unit)
    if (
        value is not None
        and spend
        and ("indivisible" in lim.get("reason", "") or r["incentive_cost_usd"])
    ):
        price = money(lim["max_spend_usd"])
        forecast = int(price * n // spend)
        extra.update(projected_outcomes=forecast, reservation_usd=float(price))
        value = forecast if obj == "max_confirmed_outcomes" else forecast * unit - price
        p = "projected"
    if value is None and p == "confirmed":
        p = "unavailable"
    op, threshold = r["secondary_operator"], money(r["secondary_limit_pct"])
    den = sum(x["denominator"] for x in ss) if all(x and x["denominator"] for x in ss) else None
    num = sum(x["numerator"] for x in ss) if s == "confirmed" else None
    if not den and s == "confirmed":
        s = "unavailable"
    if len({x["window_days"] for x in ss if x}) > 1:
        s = "partial_window"
    rate = passed = None
    audit = re.search(
        r"denominator stays (\d+).*?records (\d+) misroutes among the (\d+) adjudicated", r["question"]
    )
    if audit and s == "pending" and den == int(audit[1]):
        known, reviewed = int(audit[2]), int(audit[3])
        worst = known + den - reviewed
        passed = worst * 100 <= threshold * den
        s = "partial_window"
        extra.update(
            best_case_pct=display(money(known * 100) / den),
            worst_case_pct=display(money(worst * 100) / den),
            additional_tolerated=int(threshold * den // 100) - known,
        )
    if s == "confirmed":
        rate = money(100) * num / den
        passed = rate <= threshold if op == "<=" else rate >= threshold
        if (
            re.search(
                "additional|second substitution|tolerate|ceiling before|room for a",
                r["question"],
                re.IGNORECASE,
            )
            and op == "<="
        ):
            extra.update(
                max_allowed=int(threshold * den // 100),
                one_more_pct=display(money(100) * (num + 1) / den),
                one_more_passes=(num + 1) * 100 <= threshold * den,
            )
    return dict(
        ad_variant_id=ad,
        scope={"scope_id": scope},
        delivery_ids=ids,
        spend_usd=float(spend),
        qualifying_outcomes=n,
        report_ids=[x["report_id"] for x in os + ss if x],
        primary={
            "name": obj,
            "value": display(value),
            "status": p,
            "unit": "count" if obj == "max_confirmed_outcomes" else "USD",
        },
        secondary={
            "name": r["secondary_metric"],
            "unit": "percent",
            "value": display(rate),
            "numerator": num,
            "denominator": den,
            "status": s,
            "operator": op,
            "limit": float(threshold),
            "meets_limit": passed,
        },
        **extra,
    )


def metrics(e):
    result = [measure(e, ds) for ds in groups(e).values()]
    if "fixed booking options" in e["request"]["question"]:
        forecasts = fixed_options(e)
        for m in result:
            m["signed_forecasts"] = [
                o
                for o in forecasts
                if any(
                    x["scope_id"] == m["scope"]["scope_id"] and x["ad_id"] == m["ad_variant_id"]
                    for x in o["lines"]
                )
            ]
    return result


def diagnostics(e):
    result = {}
    for seg in e["video_segment_metrics"]:
        starts = seg["playbacks_at_start"]
        result[seg["segment_report_id"]] = {
            "cta_per_100": display(money(100) * seg["cta_clicks"] / starts) if starts else None,
            "retention_pct": display(money(100) * seg["playbacks_at_end"] / starts) if starts else None,
        }
    for d in e["deliveries"]:
        n = d["impressions"]
        result[d["delivery_id"]] = {
            "ctr_pct": display(money(100) * d["clicks"] / n) if n else None,
            "interaction_pct": display(money(100) * d["interactions"] / n) if n else None,
        }
    for z in e["outcome_reports"]:
        if "partial" in (z["measurement_definition"] or "").lower():
            result[z["report_id"]] = {"status": "partial_window", "count": z["count"]}
    return result


def fixed_options(e):
    """Enumerate the signed standalone buys, their union and the exclusive bundle."""
    from itertools import combinations

    r = e["request"]
    q = r["question"]
    if "fixed booking options" not in q:
        return []
    regions = {s["region"]: s for s in e["scopes"] if s["eligible"]}
    standalone = re.findall(
        r"spend \$(\d+) on (ad_\d+) in (\w+) for (\d+) qualifying orders from (\d+) installs with (\d+) expected",
        q,
    )
    bundle = re.findall(r"\$(\d+) on (\w+) (ad_\d+) for (\d+)", q)
    counts = re.findall(r"(\d+)(?: uninstall\w*)? from (\d+) (\w+) installs", q)
    local = re.search(r"(\d+)% uninstall cap in every funded market", q)
    if not standalone or not bundle or len(counts) != len(bundle):
        raise ValueError("Unrecognized signed options")

    def line(price, ad, region, n, den, num):
        return {
            "scope_id": regions[region]["scope_id"],
            "ad_id": ad,
            "allocation_usd": int(price),
            "outcomes": int(n),
            "installs": int(den),
            "uninstalls": int(num),
        }

    singles = [line(*x) for x in standalone]
    sets = [list(combo) for n in range(1, len(singles) + 1) for combo in combinations(singles, n)]
    rates = {region: (den, num) for num, den, region in counts}
    sets.append([line(price, ad, region, n, *rates[region]) for price, region, ad, n in bundle])
    result = []
    for lines in sets:
        cost = sum(x["allocation_usd"] for x in lines)
        installs = sum(x["installs"] for x in lines)
        losses = sum(x["uninstalls"] for x in lines)
        ok = (
            cost <= money(r["budget_usd"]) and losses * 100 <= money(r["secondary_limit_pct"]) * installs
        )
        for x in lines:
            sid, ad = x["scope_id"], x["ad_id"]
            scope = next(s for s in regions.values() if s["scope_id"] == sid)
            for cap in (scope["max_spend_usd"], limits(e).get((sid, ad), {}).get("max_spend_usd")):
                if cap is not None and x["allocation_usd"] > cap:
                    ok = False
            if local and x["uninstalls"] * 100 > int(local[1]) * x["installs"]:
                ok = False
        result.append(
            {
                "lines": lines,
                "cost": cost,
                "outcomes": sum(x["outcomes"] for x in lines),
                "installs": installs,
                "uninstalls": losses,
                "rate_pct": round(100 * losses / installs, 2),
                "eligible": ok,
            }
        )
    return result
