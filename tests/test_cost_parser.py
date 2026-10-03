import json
import unittest
from dataclasses import dataclass

from codex_model_monitor import (
    AA_COST_PAGES,
    MIN_METRIC_SAMPLE_COUNT,
    MODEL_SPECS,
    Metric,
    is_iq_score_displayable,
    metric_has_sufficient_samples,
    order_cards_by_visible_iq,
    parse_aa_cost,
    parse_radar_metrics,
)


class CostParserTests(unittest.TestCase):
    def test_gpt6_sol_luna_data_routes(self):
        self.assertIn(("gpt-6-sol", "max"), AA_COST_PAGES)
        self.assertIn(("gpt-6-sol", "xhigh"), AA_COST_PAGES)
        self.assertIn(("gpt-6-luna", "max"), AA_COST_PAGES)
        self.assertFalse(any(model == "gpt-5.6-sol" for model, *_ in MODEL_SPECS))
        self.assertTrue(any(model == "gpt-5.6-luna" for model, *_ in MODEL_SPECS))

    def page(self, value, label="Model", slug="model"):
        data = {"@type": "Dataset", "name": "Cost per Task", "data": [
            {"label": label, "detailsUrl": "/models/" + slug,
             "costPerIntelligenceIndexTask": value}]}
        return '<script type="application/ld+json">' + json.dumps(data) + '</script>'

    def test_exact_cost(self):
        self.assertEqual(parse_aa_cost(self.page(1.25), "model", "Model"), 1.25)

    def test_invalid_costs(self):
        for value in (-1, True, float("nan"), float("inf"), "1.25", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_aa_cost(self.page(value), "model", "Model")

    def test_wrong_model_and_missing_data(self):
        for page in (self.page(1, label="Other"), self.page(1, slug="other"), "<html></html>"):
            with self.subTest(page=page), self.assertRaises(ValueError):
                parse_aa_cost(page, "model", "Model")

    def test_radar_uses_cumulative_samples_and_hides_tiny_aggregates(self):
        row = {
            "model": "gpt-6-luna", "effort": "max", "iq": 150.0,
            "average_minutes": 31.75, "passed": 2, "total": 2,
            "runs_24h": 2,
        }
        metric = parse_radar_metrics([row])[ ("gpt-6-luna", "max") ]
        self.assertEqual(metric.samples, 2)
        self.assertEqual(metric.iq, 150.0)
        self.assertEqual(metric.minutes, 31.75)
        self.assertFalse(metric_has_sufficient_samples(metric))
        self.assertFalse(is_iq_score_displayable(metric))

        row.update(total=MIN_METRIC_SAMPLE_COUNT, runs_24h=1)
        metric = parse_radar_metrics([row])[ ("gpt-6-luna", "max") ]
        self.assertEqual(metric.samples, MIN_METRIC_SAMPLE_COUNT)
        self.assertTrue(metric_has_sufficient_samples(metric))
        self.assertTrue(is_iq_score_displayable(metric))

        astra = Metric("gpt-6-astra", "high", "Astra high", "purple", iq=110, samples=10)
        self.assertTrue(is_iq_score_displayable(astra))

    def test_hidden_iq_does_not_change_card_slots(self):
        @dataclass(frozen=True)
        class CardRef:
            model: str
            effort: str

        cards = [
            CardRef("gpt-6-sol", "max"),
            CardRef("gpt-6-sol", "xhigh"),
            CardRef("gpt-6-luna", "max"),
            CardRef("gpt-6-astra", "low"),
            CardRef("gpt-6-astra", "medium"),
            CardRef("gpt-6-astra", "high"),
        ]
        original_order = {(card.model, card.effort): index for index, card in enumerate(cards)}
        iq_by_card = {
            cards[0]: 999.0,
            cards[1]: -100.0,
            cards[2]: 500.0,
            cards[3]: 90.0,
            cards[4]: 110.0,
            cards[5]: 105.0,
        }
        first = order_cards_by_visible_iq(cards, iq_by_card, original_order)
        self.assertEqual(first, [cards[0], cards[2], cards[4], cards[5], cards[3], cards[1]])

        iq_by_card.update({cards[0]: -500.0, cards[1]: 10000.0, cards[2]: 0.0})
        second = order_cards_by_visible_iq(cards, iq_by_card, original_order)
        self.assertEqual(second, [cards[1], cards[4], cards[5], cards[3], cards[2], cards[0]])
        subset = [cards[2], cards[3], cards[5]]
        subset_order = order_cards_by_visible_iq(subset, iq_by_card, original_order)
        self.assertEqual(subset_order, [cards[5], cards[3], cards[2]])

    def test_zero_iq_is_not_treated_as_missing(self):
        metric = parse_radar_metrics([{
            "model": "gpt-6-luna", "effort": "high", "iq": 0.0,
            "score": 99.0, "total": 10,
        }])[ ("gpt-6-luna", "high") ]
        self.assertEqual(metric.iq, 0.0)


if __name__ == "__main__":
    unittest.main()
