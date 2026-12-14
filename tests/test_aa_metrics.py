"""Deterministic AA parser checks; opt-in live page smoke check.

Run: python -m unittest discover -s tests -p test_aa_metrics.py
Live: set AA_LIVE_TEST=1 before the same command.
"""
import importlib.util
import json
import math
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "codex_model_monitor_aa_test", Path(__file__).resolve().parents[1] / "codex_model_monitor.py")
monitor = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = monitor
spec.loader.exec_module(monitor)


def row(**changes):
    value = dict(slug="gpt-6-astra-xhigh", name="GPT-6 Astra (xhigh)",
                 release={"slug": "gpt-6-astra"}, effort={"slug": "xhigh"},
                 intelligenceIndex=52.3863277108782,
                 intelligenceIndexCostPerTask={"cost": {"total": 2.308795912269076}},
                 intelligenceIndexTimePerTask=340.65660916177904)
    value.update(changes)
    return value


def page(current, neighbour=None):
    fragment = json.dumps({"currentModel": current, "comparisonModels": [neighbour or row()]})
    return "<script>self.__next_f.push(" + json.dumps([1, "e:" + fragment]) + ")</script>"


def parse(content):
    return monitor.parse_aa_metrics(content, "gpt-6-astra-xhigh", "GPT-6 Astra (xhigh)",
                                    "gpt-6-astra", "xhigh")


class AAParserTests(unittest.TestCase):
    def test_new_release_table_matches_effort_and_ignores_unrelated_rows(self):
        import gzip
        model = "gpt-6.3-astra"
        keys = [(model, "max"), (model, "persistent"), (model, "high")]
        maximum = row(slug="gpt-6-3-astra", name="GPT-6.3 Astra (Max)",
                      release={"slug": "gpt-6-3-astra"}, creator={"slug": "openai"},
                      effort={"slug": "max"}, intelligenceIndex=64, intelligenceIndexTimePerTask=None)
        persistent = dict(maximum, slug="gpt-6-3-astra-persistent",
                          name="GPT-6.3 Astra (Persistent)", effort={"slug":"persistent"},
                          intelligenceIndex=63)
        invalid = dict(maximum, slug="gpt-6-3-astra-high", name="GPT-6.3 Astra (High)")
        fragment = json.dumps({"initialModels": [
            dict(maximum, intelligenceIndex=90, creator={"slug": "other"}), invalid,
            dict(persistent, intelligenceIndex=85, release={"slug":"gpt-6-2-astra"}),
            persistent, maximum, row()]})
        data = "".join("<script>self.__next_f.push(" + json.dumps([1, part]) + ")</script>"
                       for part in (fragment[:100], fragment[100:]))
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def geturl(self): return "https://artificialanalysis.ai/models/gpt-6-3-astra"
            def read(self): return gzip.compress(data.encode())
        with patch.object(monitor, "AA_COST_PAGES", {k:monitor.AA_COST_PAGES[k] for k in keys}), \
             patch.object(monitor.urllib.request, "urlopen", return_value=Response()) as opened:
            result = monitor.fetch_aa_metrics()
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(result.metrics[keys[0]].iq, 64)
        self.assertIsNone(result.metrics[keys[0]].minutes)
        self.assertEqual(result.metrics[keys[1]].iq, 63)
        self.assertNotIn(keys[2], result.metrics)
        self.assertIn(keys[2], result.metric_errors)

    def test_exact_fields_and_units(self):
        metric = parse(page(row()))
        self.assertEqual(metric.source, "aa")
        self.assertEqual(metric.iq, 52.3863277108782)
        self.assertEqual(metric.cost, 2.308795912269076)
        self.assertAlmostEqual(metric.minutes, 340.65660916177904 / 60)
        self.assertIsNone(metric.samples)
        self.assertIsNone(metric.observed_at)

    def test_neighbours_cannot_supply_identity_or_values(self):
        for changes in ({"slug": "gpt-6-astra"}, {"name": "GPT-6 Astra (max)"},
                        {"effort": {"slug": "max"}}, {"release": {"slug": "gpt-6-sol"}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                parse(page(row(**changes)))

    def test_missing_fields_stay_missing(self):
        metric = parse(page(row(intelligenceIndex=None, intelligenceIndexCostPerTask=None,
                                intelligenceIndexTimePerTask=None)))
        self.assertIsNone(metric.iq)
        self.assertIsNone(metric.cost)
        self.assertIsNone(metric.minutes)

    def test_display_label_case_changes_do_not_hide_data(self):
        for name in ("GPT-6 Astra (Xhigh)", "GPT-6 Astra (XHigh)", "GPT-6 ASTRA (XHIGH)"):
            metric = parse(page(row(name=name)))
            self.assertIsNotNone(metric.iq)
        with self.assertRaises(ValueError):
            parse(page(row(name="GPT-6 Sol (Xhigh)")))
        with self.assertRaises(ValueError):
            parse(page(row(name="GPT-6 Astra (Xhigh)", effort={"slug": "Xhigh"})))

    def test_generic_update_date_is_not_benchmark_date(self):
        metric = parse(page(row(updatedAt="2026-09-30T02:00:00Z",
                                release={"slug": "gpt-6-astra", "releaseDate": "2026-09-01"})))
        self.assertIsNone(metric.observed_at)
        self.assertIsNone(metric.fetched_at)

    def test_exact_added_model_identities(self):
        for effort in ("low", "medium", "high", "xhigh", "max"):
            slug, label = monitor.AA_COST_PAGES[("gpt-6.1-sol", effort)]
            content = page(row(slug=slug, name=label, release={"slug": "gpt-6-1-sol"}, effort={"slug": effort}))
            metric = monitor.parse_aa_metrics(content, slug, label, "gpt-6.1-sol", effort)
            self.assertEqual(metric.model, "gpt-6.1-sol")
            self.assertEqual(metric.effort, effort)
            with self.assertRaises(ValueError):
                monitor.parse_aa_metrics(content, slug, label, "gpt-6-sol", effort)
        content = page(row(slug="gpt-5-6-luna", name="GPT-5.6 Luna (max)",
                           release={"slug": "gpt-5-6-luna", "deprecatedTo": "gpt-6-luna"},
                           effort={"slug": "max"}))
        metric = monitor.parse_aa_metrics(content, "gpt-5-6-luna", "GPT-5.6 Luna (max)", "gpt-5.6-luna", "max")
        self.assertEqual(metric.model, "gpt-5.6-luna")
        content = page(row(slug="gpt-6-sol-non-reasoning", name="GPT-6 Sol (Non-reasoning)",
                           release={"slug": "gpt-6-sol"}, effort=None))
        metric = monitor.parse_aa_metrics(content, "gpt-6-sol-non-reasoning", "GPT-6 Sol (Non-reasoning)", "gpt-6-sol", "none")
        self.assertEqual(metric.effort, "none")
        with self.assertRaises(ValueError):
            monitor.parse_aa_metrics(content, "gpt-6-sol-non-reasoning", "GPT-6 Sol (Non-reasoning)", "gpt-6-sol", "max")

    def test_invalid_numbers_are_not_shown(self):
        for value in (True, "52", -1, math.nan, math.inf):
            with self.subTest(value=value):
                metric = parse(page(row(intelligenceIndex=value,
                                        intelligenceIndexCostPerTask={"cost": {"total": value}},
                                        intelligenceIndexTimePerTask=value)))
                self.assertIsNone(metric.iq)
                self.assertIsNone(metric.cost)
                self.assertIsNone(metric.minutes)

    def test_flight_fragments_can_split_model_object(self):
        data = json.dumps({"currentModel": row()})
        content = "".join("<script>self.__next_f.push(" + json.dumps([1, part]) + ")</script>"
                          for part in (data[:70], data[70:]))
        self.assertEqual(parse(content).cost, 2.308795912269076)

    def test_partial_fetch_keeps_missing_models_absent(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def geturl(self): return "https://artificialanalysis.ai/models/gpt-6-astra"
            def read(self): return page(row()).encode()
        def open_page(request, timeout):
            if request.full_url.endswith("gpt-6-astra"):
                return Response()
            raise OSError("404 fixture")
        with patch.object(monitor.urllib.request, "urlopen", open_page):
            result = monitor.fetch_aa_metrics()
        self.assertEqual(set(result.metrics), {("gpt-6-astra", "xhigh")})
        self.assertIsNone(result.error)
        self.assertIsNone(result.observed_at)
        self.assertIsNotNone(result.fetched_at.tzinfo)

    def test_progressive_result_reaches_ui_before_final_result(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def geturl(self): return "https://artificialanalysis.ai/models/gpt-6-astra"
            def read(self): return page(row()).encode()
        key = ("gpt-6-astra", "xhigh")
        updates = []
        with patch.object(monitor, "AA_COST_PAGES", {key: monitor.AA_COST_PAGES[key]}), patch.object(monitor.urllib.request, "urlopen", return_value=Response()):
            result = monitor.fetch_aa_metrics(updates.append)
        self.assertEqual(len(updates), 1)
        self.assertTrue(updates[0].partial)
        self.assertIn(key, updates[0].metrics)
        self.assertFalse(result.partial)
        self.assertEqual(updates[0].metrics, result.metrics)

    @unittest.skipUnless(os.environ.get("AA_LIVE_TEST") == "1", "opt-in live check")
    def test_live_exact_tiers(self):
        result = monitor.fetch_aa_metrics()
        self.assertIn(("gpt-6-astra", "xhigh"), result.metrics, result.error)
        for effort in ("low", "medium", "high", "xhigh", "max"):
            self.assertIn(("gpt-6.1-sol", effort), result.metrics, result.metric_errors)
        for key in [("gpt-5.6-luna", "max"), *(("gpt-6-sol", effort) for effort in ("none", "low", "medium", "high", "xhigh", "max"))]:
            self.assertIn(key, result.metrics, result.metric_errors)
        self.assertIsNone(result.observed_at)
        for key, metric in result.metrics.items():
            self.assertEqual((metric.model, metric.effort), key)
            self.assertEqual(metric.source, "aa")
            self.assertIsNone(metric.samples)
            self.assertIsNone(metric.observed_at)

    def test_transient_network_failure_retries_once(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def geturl(self): return "https://artificialanalysis.ai/models/gpt-6-astra"
            def read(self): return page(row(name="GPT-6 Astra (Xhigh)")).encode()
        key = ("gpt-6-astra", "xhigh")
        with patch.object(monitor, "AA_COST_PAGES", {key: monitor.AA_COST_PAGES[key]}), \
             patch.object(monitor.urllib.request, "urlopen", side_effect=[monitor.urllib.error.URLError("SSL EOF"), Response()]) as opened:
            result = monitor.fetch_aa_metrics()
        self.assertEqual(opened.call_count, 2)
        self.assertIn(key, result.metrics)
        self.assertIsNone(result.error)


if __name__ == "__main__":
    unittest.main()
