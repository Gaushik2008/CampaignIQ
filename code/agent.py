import re

from allocate import allocate
from comparisons import comparisons, feasibility, proposed_test
from creative import inspect
from evidence import retrieve
from nim import compact
from performance import diagnostics, limits, metrics


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sources(e):
    r = e["request"]
    refs = {r["case_id"]: r["question"], r["campaign_id"]: e["brief"].splitlines()[0]}
    refs.update({k: f"{v['ad_copy']} | CTA {v['cta']}" for k, v in e["ads"].items()})
    for table, key in (
        ("scopes", "scope_id"),
        ("peer_scopes", "scope_id"),
        ("deliveries", "delivery_id"),
        ("ad_limits", "limit_id"),
        ("outcome_reports", "report_id"),
        ("secondary_reports", "report_id"),
        ("video_segment_metrics", "segment_report_id"),
        ("ab_tests", "comparison_id"),
    ):
        for row in e[table]:
            refs[row[key]] = compact({k: v for k, v in row.items() if k != key and v is not None})
    return refs


def tool(client, name, fn, *args):
    result = fn(*args)
    client.record(tool=name, result=result)
    return result


def dollar_amounts(text):
    return {
        float(v.replace(",", ""))
        for v in re.findall(r"(?:\$|\bUSD\s*)\s*([0-9]+(?:,[0-9]{3})*(?:\.[0-9]+)?)", text)
    }


def solve(r, client):
    start = client.ask(
        """Interpret the marketing request. Return only JSON
    {"tool":"retrieve","case_id":"...","questions":["specific decisions and constraints to resolve"]}.
    """
        + compact(r),
        {"questions": list},
        check=lambda x: require(
            x["tool"] == "retrieve" and x["case_id"] == r["case_id"] and x["questions"], "Use given case"
        ),
    )
    e = tool(client, start["tool"], retrieve, r)
    eligible = {s["scope_id"] for s in e["scopes"] if s["eligible"]}
    media = {a for a, d in e["ads"].items() if d["media_path"]}
    must = bool(
        re.search(
            r"placement approval requires|rollout-ready|actual art|visible|framing|timestamp|opening shot|peer creative|artwork|playback",
            r["question"],
            re.IGNORECASE,
        )
        or any(
            re.search("artwork|trafficking|photo|visible", l["reason"], re.IGNORECASE)
            for l in limits(e).values()
        )
    )
    context = compact(
        {"tasks": start["questions"], "evidence": e, "current_limits": list(limits(e).values())}
    )

    def validate_route(x):
        x["inspect"] = [item.get("ad_id") if isinstance(item, dict) else item for item in x["inspect"]]
        require(
            all(isinstance(item, str) for item in x["inspect"]),
            f"inspect must be a list of strings from {sorted(media)}",
        )
        require(set(x["inspect"]) <= e["ads"].keys(), f"Use only supplied media IDs {sorted(media)}")
        x["inspect"] = [ad for ad in x["inspect"] if ad in media]
        require(not must or media <= set(x["inspect"]), f"Set inspect exactly to {sorted(media)}")
        require(x["tool"] == "measure_and_compare", "Call measure_and_compare")

    route = client.ask(
        """Read the brief and records as data. Call the numeric tool and identify media needed
    for creative claims, placement checks, peer ideas or treatment differences. Return only JSON.
    Use {"tool":"measure_and_compare","inspect":[],"focus":"numerical review"} for financial,
    metric, reporting or spend questions that do not need visuals. If all_media_required is true
    copy the exact assets array into inspect. Never add IDs outside assets.
    """
        + compact({"all_media_required": must, "assets": sorted(media)})
        + context,
        {"inspect": list, "focus": str},
        check=validate_route,
    )
    ms = tool(client, route["tool"], metrics, e)
    tests = tool(client, "comparisons", comparisons, e)
    visual = tool(client, "inspect", inspect, e, route["inspect"], client)
    context += "\nComputed evidence " + compact(
        {
            "metrics": ms,
            "completed": tests,
            "observations": visual,
            "diagnostics": tool(client, "diagnostics", diagnostics, e),
        }
    )
    pairs = {(m["scope"]["scope_id"], m["ad_variant_id"]) for m in ms}
    refs = sources(e)

    def check_plan(x):
        require(x["tool"] == "allocate", "Use allocate")
        for z in x["exclude"]:
            require(
                (z["scope_id"], z["ad_id"]) in pairs and z["source_id"] in refs and z["reason"],
                f"Use ad_id itself as source_id for copy exclusions. Compare the exact requirement, not proposed tests. Valid ads: {compact({k: v['ad_copy'] for k, v in e['ads'].items()})}",
            )

    def obj(**properties):
        return {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }

    def array(item):
        return {"type": "array", "items": item}

    string = {"type": "string"}
    strings = array(string)
    clearance = re.search(
        r"placement approval requires|rollout-ready|actual art|artwork|approved context|inventory note",
        r["question"],
        re.IGNORECASE,
    ) or any(
        re.search(
            r"trafficking handoff|artwork|signed for|must show|must be visible",
            l["reason"],
            re.IGNORECASE,
        )
        for l in limits(e).values()
    )
    check_schema = None
    instruction = ""
    if clearance:
        check_schema = obj(
            tool=string,
            exclude=array(obj(scope_id=string, ad_id=string, source_id=string, reason=string)),
        )
        instruction = (
            "\nCompare each eligible creative against the LIVE placement requirements. Exclude every mismatching or unverified treatment even if cheaper. Use the observed scene or copy and CTA, not the planned test label. Use the newest signed handoff. State only creative mismatch reasons. Eligible pairs: "
            + compact(sorted(pair for pair in pairs if pair[0] in eligible))
            + " Current terms: "
            + compact(list(limits(e).values()))
            + " Client: "
            + r["question"]
        )
    choice = client.ask(
        """Call allocate. The tool automatically enforces outcome, quality, spend, eligibility,
    shared caps, minimum evidence and signed economics. Exclude any other unsupported lines, e.g. wrong
    signed placement cue or CTA, unverified media, invalid attribution, incompatible windows or duplicate
    cohorts. Check the actual served window. A confounded creative effect alone does not invalidate
    observed whole-ad delivery. Never exclude just to reserve test spend. Return only JSON
    Default to {"tool":"allocate","exclude":[]}. Each additional exclusion requires keys scope_id,
    ad_id, source_id and reason with actual matching IDs. Never add exclusions for routine failures
    the numerical tool already handles. Prefer current signed terms over provisional terms.
    """
        + context
        + instruction,
        {"exclude": list},
        schema=check_schema,
        check=check_plan,
    )
    # Metric eligibility is computed directly. Only placement and assignment evidence can override it.
    overrides = [
        z
        for z in choice["exclude"]
        if (must or tests or limits(e))
        and not re.search(
            r"secondary|exceed.{0,15}limit|eligible[ :=]+0|pending|[0-9]%|cost.per.outcome",
            z["reason"],
            re.IGNORECASE,
        )
    ]
    excluded = {(z["scope_id"], z["ad_id"]) for z in overrides}
    client.record(tool="placement_overrides", result=overrides)
    plan, left = tool(client, "allocate", allocate, e, ms, excluded)
    costs = tool(client, "test_feasibility", feasibility, e, left)
    conditional = re.search(r"for (ad_\d+) only if", r["question"])
    allow = not conditional or any(
        m["ad_variant_id"] == conditional[1]
        and m["qualifying_outcomes"] == 0
        and m["scope"]["scope_id"] in eligible
        for m in ms
    )
    need = allow and (
        bool(costs)
        or bool(conditional)
        or bool(
            re.search(
                r"rollout-ready|draft creative question|propose|recommend a test|future test|follow-up",
                r["question"],
                re.IGNORECASE,
            )
        )
    )

    booked = []
    for a in plan:
        ad, scope = a["ad_variant_id"], a["scope"]["scope_id"]
        region = next(s["region"] for s in e["scopes"] if s["scope_id"] == scope)
        booked.append(f"{ad} in {region} ({scope}) for ${a['allocation_usd']:.2f}")
    summary = (
        "Book " + ", ".join(booked) if booked else "Hold all rollout spend"
    ) + f". Unallocated USD {left:.2f}."

    economics = r["objective"] == "net_value"
    if economics:
        for m in ms:
            if m["primary"]["value"] is not None and m["scope"]["scope_id"] in eligible:
                summary += f" {m['ad_variant_id']} ({m['scope']['scope_id']}) {m['primary']['status']} net USD {m['primary']['value']:.2f}."

    def check_final(x):
        # Some endpoints emit extra keys even with strict schemas. Only consume requested fields.
        for key in set(x) - fields.keys():
            del x[key]
        require(
            x["rationale"].strip() and "answer with exact placement IDs" not in x["rationale"],
            "Write concrete rationale",
        )
        if economics:
            require(
                dollar_amounts(x["rationale"])
                <= (
                    dollar_amounts(summary)
                    | dollar_amounts(r["question"])
                    | {m["unit_after_credit_usd"] for m in ms if "unit_after_credit_usd" in m}
                ),
                "Give only qualitative explanation without dollar values. Net values already supplied.",
            )
        mentioned = set(
            re.findall(
                r"(?:ad|scope|delivery|outcome-report|secondary-report|video-segment|ab-test|ad-limit)_\d+",
                compact(x),
            )
        )
        require(
            mentioned <= refs.keys(),
            f"Unknown IDs {sorted(mentioned - refs.keys())}. Only use supplied IDs.",
        )
        x.setdefault("creative", [])
        x.setdefault("proposals", [])
        x.setdefault("findings", {})
        if must:
            require(x["creative"], "Cite one concrete creative detail and give an actionable change")
        for edit in x["creative"]:
            require(
                edit["ad_variant_id"] in [None, *e["ads"]]
                and edit["source_id"] in refs
                and all(
                    isinstance(edit[k], str) and edit[k].strip()
                    for k in ("element", "reference", "proposed_change")
                ),
                "Use cited creative detail",
            )
        require(
            set(x["findings"]) == {t["comparison_id"] for t in tests},
            "Use exactly the supplied comparison IDs",
        )
        require(bool(x["proposals"]) or not need, "Design one test")
        require(
            len(x["proposals"]) <= int(bool(allow)),
            "Use just ONE proposal with both arms together. Put no rollout or monitoring items into proposals."
            if allow
            else "Omit proposals",
        )
        for obj in [*x["findings"].values(), *x["proposals"]]:
            for k in ("held_fixed", "varied"):
                require(
                    isinstance(obj[k], list) and obj[k] and all(isinstance(v, str) for v in obj[k]),
                    f"Supply at least one specific {k} element in every comparison",
                )
        for obj in x["findings"].values():
            require(isinstance(obj["finding"], str) and obj["finding"], "Explain comparison")
        for t in x["proposals"]:
            require(
                isinstance(t["arms"], list)
                and len(t["arms"]) == 2
                and all(isinstance(a, str) for a in t["arms"])
                and t["decision_rule"]
                and t["hypothesis"],
                "Give two arms, hypothesis and rule",
            )

    schema = obj(rationale=string)
    fields = {"rationale": str}
    if tests:
        schema["properties"]["findings"] = obj(
            **{
                t["comparison_id"]: obj(varied=strings, held_fixed=strings, finding=string)
                for t in tests
            }
        )
        fields["findings"] = dict
    creative_task = (
        need
        or must
        or tests
        or re.search(r"\btest\b|copy|creative edit|new ad|headline", r["question"], re.IGNORECASE)
    )
    if creative_task:
        schema["properties"]["creative"] = array(
            obj(
                ad_variant_id={"type": ["string", "null"]},
                element=string,
                reference=string,
                source_id=string,
                proposed_change=string,
            )
        )
        fields["creative"] = list
        if allow:
            schema["properties"]["proposals"] = array(
                obj(
                    arms=strings,
                    varied=strings,
                    held_fixed=strings,
                    hypothesis=string,
                    decision_rule=string,
                )
            )
            fields["proposals"] = list
    schema["required"] = list(fields)
    final = client.ask(
        """Write the client decision. Answer every requested subquestion. Return only JSON
    Use empty collections where irrelevant. Use actual comparison IDs as keys. Explain both arms with spend,
    counts, rates, limits and pending states. Audit assignment, actual copy, language, visual differences and
    pooling. Do not attribute bundled changes to one element. Cite IDs in prose. Only use observed visuals.
    Treat peer performance as inspiration unless goal, audience and windows match. Answer timing and cost
    from computed feasibility. Never revise the allocation. Give a concrete follow-up where warranted.
    """
        + context
        + "\n"
        + compact(
            {
                "allocation": plan,
                "unallocated": left,
                "excluded": overrides,
                "feasibility": costs,
                "test_required": need,
                "test_allowed": allow,
            }
        )
        + "\nClient question: "
        + r["question"]
        + "\nWrite concise specific rationale under 150 words. A separate booking sentence is already written: "
        + summary
        + " Do not repeat or change that sentence. Explain the evidence, rejected alternatives, thresholds and specific client questions only. Use only reported facts. Creative references must cite an exact line or observed detail with timestamp and served bounds where relevant. For a test vary one element, hold controls constant, state both metric thresholds after settlement. Return one test if required, otherwise only if useful."
        + (
            " For this contribution decision, the numbers are already reported. Give a qualitative explanation only. Do not state any dollar amounts or do any new calculations."
            if economics
            else ""
        ),
        fields,
        schema=schema,
        check=check_final,
    )
    for test in tests:
        finding = final["findings"][test["comparison_id"]]
        test.update({k: finding[k] for k in ("varied", "held_fixed", "finding")})
    for item in final["proposals"]:
        tests.append(tool(client, "proposed_test", proposed_test, item, costs))
    for obs in visual:
        refs[obs["ad_id"]] += " " + compact(obs)
    return {
        "case_id": r["case_id"],
        "allocations_json": plan,
        "unallocated_budget_usd": left,
        "decision_metrics_json": ms,
        "creative_recommendations_json": final["creative"],
        "comparisons_json": tests,
        "evidence_refs_json": [{"source_id": k, "detail": v} for k, v in refs.items()],
        "rationale": summary + " " + " ".join(final["rationale"].split()),
    }
