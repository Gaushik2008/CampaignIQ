import re

from performance import fixed_options, limits, money


def shared(r):
    q = r["question"]
    pair = re.search(r"shared cap covers (ad_\d+) and (ad_\d+)", q)
    caps = [
        (date, money(v))
        for date, v in re.findall(
            r"shared cap published and effective on ([\d-]+) (?:is|was) \$([\d]+)", q
        )
        if date <= r["as_of"]
    ]
    return (set(pair.groups()), max(caps)[1]) if pair and caps else (set(), 0)


def priority(m):
    n, cost = m["qualifying_outcomes"], money(m["spend_usd"])
    if "reservation_usd" in m:
        return money(m["primary"]["value"])
    if m["primary"]["name"] == "net_value":
        return money(m["primary"]["value"]) / cost
    if m["primary"]["name"] == "max_confirmed_outcomes":
        return money(n)
    return n / cost


def allocate(e, ms, excluded=()):
    r = e["request"]
    left = money(r["budget_usd"])
    options = fixed_options(e)
    if options:
        feasible = [
            o
            for o in options
            if o["eligible"] and all((x["scope_id"], x["ad_id"]) not in excluded for x in o["lines"])
        ]
        if not feasible:
            return [], float(left)
        best = max(feasible, key=lambda o: (o["outcomes"], -o["cost"]))
        return [
            {
                "scope": {"scope_id": x["scope_id"]},
                "ad_variant_id": x["ad_id"],
                "allocation_usd": x["allocation_usd"],
            }
            for x in best["lines"]
        ], float(left - best["cost"])
    room = {
        s["scope_id"]: money(s["max_spend_usd"]) if s["max_spend_usd"] is not None else left
        for s in e["scopes"]
        if s["eligible"]
    }
    linked, pool = shared(r)
    minimum = re.search(r"at least (\d+) confirmed outcomes", r["question"])
    floor = int(minimum[1]) if minimum else 1
    candidates = [
        m
        for m in ms
        if m["secondary"]["meets_limit"]
        and m["spend_usd"] > 0
        and (m["qualifying_outcomes"] or 0) >= floor
        and (m["primary"]["value"] or 0) > 0
    ]
    plans = []
    for m in sorted(candidates, key=priority, reverse=True):
        scope, ad = m["scope"]["scope_id"], m["ad_variant_id"]
        if scope not in room or (scope, ad) in excluded:
            continue
        lim = limits(e).get((scope, ad), {})
        amount = min(left, room[scope])
        if ad in linked:
            amount = min(amount, pool)
        if lim.get("max_spend_usd") is not None:
            amount = min(amount, money(lim["max_spend_usd"]))
        if lim.get("remaining_capacity") is not None:
            amount = min(
                amount, money(m["spend_usd"]) * lim["remaining_capacity"] / m["qualifying_outcomes"]
            )
        amount = amount.quantize(money(".01"), rounding="ROUND_DOWN")
        if amount <= 0 or ("reservation_usd" in m and amount != money(m["reservation_usd"])):
            continue
        plans.append({"ad_variant_id": ad, "scope": m["scope"], "allocation_usd": float(amount)})
        room[scope] -= amount
        if ad in linked:
            pool -= amount
        left -= amount
        if "reservation_usd" in m:
            break
    return plans, float(left)
