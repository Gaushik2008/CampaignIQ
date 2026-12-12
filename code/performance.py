from collections import defaultdict
from decimal import Decimal, ROUND_HALF_EVEN
import re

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
    terms = dict((a, v) for v, a in re.findall(r'\$([\d.]+) (?:per qualifying unit )?for (ad_\d+)', r["question"]))
    signed = re.search(r'Contribution is \$([\d.]+)', limit.get("reason", ""), re.I)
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
    outcomes = latest([o for o in e["outcome_reports"] if o["event"] == r["success_event"]
                       and o["stage"] == "outcome" and not (o["measurement_definition"] or "").startswith("Operational")],
                      "delivery_id")
    reviews = latest([s for s in e["secondary_reports"] if s["metric"] == r["secondary_metric"]], "delivery_id")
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
        extra.update(unit_after_credit_usd=float(unit), net_per_dollar=display(value/spend) if spend else None)
        if "reversed" in r["question"]:
            extra["net_after_one_reversal_usd"] = display(value - unit)
    if value is not None and spend and ("indivisible" in lim.get("reason", "") or r["incentive_cost_usd"]):
        price = money(lim["max_spend_usd"])
        forecast = int(price*n // spend)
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
    if s == "confirmed":
        rate = money(100)*num/den
        passed = rate <= threshold if op == "<=" else rate >= threshold
        if re.search("additional|second substitution|tolerate|ceiling before|room for a", r["question"], re.I) and op == "<=":
            extra.update(max_allowed=int(threshold*den//100), one_more_pct=display(money(100)*(num+1)/den),
                         one_more_passes=(num+1)*100 <= threshold*den)
    return dict(ad_variant_id=ad, scope=dict(scope_id=scope), delivery_ids=ids,
                spend_usd=float(spend), qualifying_outcomes=n,
                report_ids=[x["report_id"] for x in os+ss if x],
                primary=dict(name=obj, value=display(value), status=p,
                             unit="count" if obj == "max_confirmed_outcomes" else "USD"),
                secondary=dict(name=r["secondary_metric"], unit="percent", value=display(rate),
                               numerator=num, denominator=den, status=s, operator=op,
                               limit=float(threshold), meets_limit=passed), **extra)


def metrics(e):
    return [measure(e, ds) for ds in groups(e).values()]
