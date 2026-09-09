import json
import unittest

from codex_model_monitor import parse_aa_cost


class CostParserTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
