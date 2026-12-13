import csv
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from allocate import allocate
from comparisons import comparisons, feasibility
from evaluation.main import audit_numbers, evaluate
from evidence import DATA, media, requests_for, retrieve
from nim import Client
from performance import diagnostics, metrics


def allocations(items):
    return sorted((m["scope"]["scope_id"], m["ad_variant_id"], m["allocation_usd"]) for m in items)


class CampaignTest(unittest.TestCase):
    def test_all_cases(self):
        for r in requests_for() + requests_for(True):
            with self.subTest(case=r["case_id"]):
                e = retrieve(r)
                self.assertTrue(all(s["case_id"] == r["case_id"] for s in e["scopes"]))
                for rows in e.values():
                    if isinstance(rows, list):
                        for row in rows:
                            for date in ("delivery_date", "reported_on", "effective_on"):
                                self.assertLessEqual(row.get(date, ""), r["as_of"])
                ms = metrics(e)
                plan, left = allocate(e, ms)
                audit_numbers(e, ms, plan, left)
                comparisons(e)
                diagnostics(e)
                f = feasibility(e, left)
                if f:
                    self.assertEqual(f["fits_budget"], f["estimated_cost_usd"] <= left)
                    if "result_date" in f:
                        self.assertEqual(f["fits_deadline"], f["result_date"] <= f["deadline"])

    def test_worked_examples(self):
        with (DATA / "sample_output.csv").open() as stream:
            worked = {x["case_id"]: x for x in csv.DictReader(stream)}
        count = 0
        for r in requests_for(True):
            e = retrieve(r)
            y = worked.pop(r["case_id"])
            from agent import sources

            refs = sources(e)
            self.assertTrue(all(x["source_id"] in refs for x in json.loads(y["evidence_refs_json"])))
            self.assertEqual(
                {t["comparison_id"]: set(t["arms"]) for t in comparisons(e)},
                {
                    t["comparison_id"]: set(t["arms"])
                    for t in json.loads(y["comparisons_json"])
                    if t["status"] == "analyzed"
                },
            )
            ms = metrics(e)
            plan, left = allocate(e, ms)
            self.assertEqual(allocations(plan), allocations(json.loads(y["allocations_json"])))
            self.assertEqual(left, float(y["unallocated_budget_usd"]))
            for expected in json.loads(y["decision_metrics_json"]):
                m = next(
                    m
                    for m in ms
                    if m["scope"] == expected["scope"]
                    and m["ad_variant_id"] == expected["ad_variant_id"]
                )
                for key in ("primary", "secondary"):
                    for field in expected[key]:
                        self.assertEqual(m[key][field], expected[key][field])
                    count += 1
        self.assertFalse(worked)
        print(f"Worked metrics checked: {count}")

    def test_tampering(self):
        e = retrieve(requests_for(True)[0])
        ms = metrics(e)
        plan, left = allocate(e, ms)
        for bad, balance in [(plan * 2, left), (plan, left + 1), ([], left)]:
            with self.assertRaises(ValueError):
                audit_numbers(e, ms, bad, balance)
        for k, v in (("qualifying_outcomes", 999), ("report_ids", []), ("delivery_ids", ["foreign"])):
            altered = deepcopy(ms)
            altered[0][k] = v
            with self.assertRaises((KeyError, ValueError)):
                audit_numbers(e, altered, plan, left)
        with self.assertRaises(ValueError):
            media("../README.md")

    def test_zero_denominator(self):
        e = deepcopy(retrieve(requests_for(True)[0]))
        for row in e["secondary_reports"]:
            row["denominator"] = 0
        self.assertEqual(allocate(e, metrics(e))[0], [])

    def test_bad_csv(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "bad.csv"
            for data in ("case_id\n", (DATA / "output.csv").read_text(), "bad\r\n"):
                path.write_text(data)
                with self.assertRaises(ValueError):
                    evaluate(path, path.parent, True)

    def test_uncertainty(self):
        outcomes = set()
        for r in requests_for():
            for m in metrics(retrieve(r)):
                if "worst_case_pct" in m:
                    outcomes.add(m["secondary"]["meets_limit"])
                    self.assertIsNone(m["secondary"]["value"])
        self.assertEqual(outcomes, {True, False})

    def test_transport_retry_and_cache(self):
        with (
            TemporaryDirectory() as folder,
            patch("nim.ROOT", Path(folder)),
            patch("nim.throttle"),
            patch("nim.time.sleep"),
            patch.dict("os.environ", NVIDIA_API_KEY="test"),
            patch("nim.requests.post") as post,
        ):
            ok = Mock(ok=True)
            ok.json.return_value = {"choices": [{"message": {"content": '{"ok":true}'}}]}
            post.side_effect = [Mock(ok=False, status_code=429, headers={}), ok]
            client = Client(("test", "vision"), "test", "local")
            for _ in range(2):
                self.assertTrue(client.ask("test", {"ok": bool})["ok"])
            self.assertEqual(post.call_count, 2)
            self.assertTrue(client.events[-1]["cached"])

    def test_fixed_quotes(self):
        from performance import fixed_options

        for r in requests_for():
            if "fixed booking options" in r["question"]:
                e = retrieve(r)
                options = fixed_options(e)
                best = max((o for o in options if o["eligible"]), key=lambda o: o["outcomes"])
                self.assertLessEqual(best["rate_pct"], float(r["secondary_limit_pct"]))
                if "every funded market" in r["question"]:
                    self.assertTrue(
                        all(x["uninstalls"] * 100 <= 12 * x["installs"] for x in best["lines"])
                    )
                self.assertEqual(
                    sum(x["allocation_usd"] for x in allocate(e, metrics(e))[0]), best["cost"]
                )

    def test_api_contract_in_memory(self):
        from agent import solve
        from evaluation.main import audit

        r = next(
            r
            for r in requests_for()
            if not retrieve(r)["ab_tests"] and r["question"].startswith("Which creative earns")
        )
        responses = iter(
            [
                {"tool": "retrieve", "case_id": r["case_id"], "questions": ["eligibility"]},
                {"tool": "measure_and_compare", "inspect": [], "focus": "delivery"},
                {"tool": "allocate", "exclude": []},
                {"rationale": "unit test", "creative": [], "findings": {}, "proposals": []},
            ]
        )
        with (
            TemporaryDirectory() as folder,
            patch("nim.ROOT", Path(folder)),
            patch("nim.throttle"),
            patch.dict("os.environ", NVIDIA_API_KEY="test"),
            patch("nim.requests.post") as post,
        ):
            post.side_effect = [
                Mock(
                    ok=True,
                    json=Mock(return_value={"choices": [{"message": {"content": json.dumps(x)}}]}),
                )
                for x in responses
            ]
            client = Client(("unit", "unit"), "unit", "unit")
            row = solve(r, client)
            trace = {"events": client.events, "result": row}
            self.assertTrue(audit(r, row, trace))
            row["evidence_refs_json"].pop()
            with self.assertRaises(ValueError):
                audit(r, row, trace)

    def test_vision_preserves_frame_observations(self):
        with (
            TemporaryDirectory() as folder,
            patch("nim.ROOT", Path(folder)),
            patch("nim.throttle"),
            patch.dict("os.environ", NVIDIA_API_KEY="test"),
            patch("nim.requests.post") as post,
        ):
            response = [{"observation": "frame one"}, {"observation": "frame two"}]
            post.return_value.json.return_value = {
                "choices": [{"message": {"content": json.dumps(response)}}]
            }
            client = Client(("text", "vision"), "test", "local")
            result = client.ask("inspect", {"observation": str}, image="test")
            self.assertEqual(result["observation"], "frame one\nframe two")
            self.assertEqual(client.events[0]["model"], "vision")
            self.assertNotIn("Authorization", client.path.read_text())

    def test_checkpoint_usage_once(self):
        from evaluation.main import usage

        with (
            TemporaryDirectory() as folder,
            patch("evaluation.main.HERE", Path(folder)),
            patch.dict("os.environ", NIM_USD_PER_MILLION="{}"),
        ):
            response = {
                "model": "unit",
                "call_id": "one",
                "usage": {"prompt_tokens": 4, "completion_tokens": 3},
            }
            usage(
                [
                    {"events": [response], "transport_errors": [{"error": 429}]},
                    {"events": [response], "prior_responses": [dict(response, call_id="retry")]},
                ],
                2,
            )
            report = (Path(folder) / "usage_report.md").read_text()
            self.assertIn("Overall calls 2", report)
            self.assertIn("8 input, 6 output, 14 total", report)
            self.assertIn("Failed transport attempts 1", report)
            self.assertIn("cost unavailable", report)

    def test_money_mentions(self):
        from agent import dollar_amounts

        allowed = dollar_amounts("Book for $125.00. Unallocated USD 0.00. Confirmed net USD 4819.36.")
        self.assertTrue(dollar_amounts("Use $125, net USD 4,819.36") <= allowed)
        self.assertFalse(dollar_amounts("Forecast $2,750") <= allowed)

    def test_proposed_test_names(self):
        from comparisons import proposed_test

        design = {
            "arms": [".", "."],
            "varied": ["opening shot"],
            "held_fixed": ["CTA"],
            "hypothesis": "improves completion",
            "decision_rule": "require lower cost",
        }
        proposal = proposed_test(design, {})
        self.assertEqual(len(set(proposal["arms"])), 2)
        self.assertIn("opening shot", proposal["arms"][1])
        self.assertIsNone(proposal["comparison_id"])

    def test_duplicate_model_replies(self):
        from nim import decode_reply

        self.assertEqual(decode_reply('{"a":1}\n\n{"a":1}'), {"a": 1})
        with self.assertRaises(ValueError):
            decode_reply('{"a":1}\n{"a":2}')

    def test_offline_replay_requires_matching_request(self):
        with (
            TemporaryDirectory() as folder,
            patch("nim.ROOT", Path(folder)),
            patch("nim.throttle"),
            patch.dict("os.environ", NVIDIA_API_KEY="test"),
            patch("nim.requests.post") as post,
        ):
            post.return_value.json.return_value = {"choices": [{"message": {"content": '{"ok":true}'}}]}
            client = Client(("test", "vision"), "test", "local")
            client.ask("original", {"ok": bool})
            event = client.events[0]
            saved = {"test": {event["digest"]: event["output"]}}
            replay = Client(("", ""), "test", "replay", replay=saved)
            self.assertTrue(replay.ask("original", {"ok": bool})["ok"])
            with self.assertRaises(ValueError):
                replay.ask("changed", {"ok": bool})
            self.assertFalse(replay.path.exists())
            post.assert_called_once()

    def test_linked_dataset(self):
        with TemporaryDirectory() as folder:
            linked = Path(folder) / "dataset"
            linked.symlink_to(DATA, target_is_directory=True)
            asset = next((DATA / "media").rglob("*.jpg"))
            with patch("evidence.DATA", linked):
                self.assertEqual(media(asset.relative_to(DATA)), asset.resolve())
                with self.assertRaises(ValueError):
                    media("output.csv")
