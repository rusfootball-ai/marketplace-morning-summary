import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from main import analyze, load_rows, verify  # noqa: E402


def row(date, sku, orders, revenue, advertising, stock):
    return {"DATE": date, "SKU": sku, "NAME": sku, "ORDERS": orders,
            "REVENUE": float(revenue), "ADVERTISING": float(advertising),
            "STOCK": stock}


class TestRules(unittest.TestCase):
    def kinds(self, rows, sku="A-01"):
        res = [r for r in analyze(rows) if r["sku"] == sku][0]
        return {k for k, _ in res["signals"]}

    def test_ad_share_signal(self):
        rows = [row("2026-12-24", "A-01", 10, 10000, 1000, 500),
                row("2026-12-25", "A-01", 10, 10000, 2000, 490)]
        self.assertIn("ad", self.kinds(rows))

    def test_no_signal_when_healthy(self):
        rows = [row("2026-12-24", "A-01", 10, 10000, 500, 500),
                row("2026-12-25", "A-01", 11, 11000, 550, 489)]
        self.assertEqual(self.kinds(rows), set())

    def test_stock_days_signal(self):
        rows = [row("2026-12-24", "A-01", 50, 50000, 1000, 130),
                row("2026-12-25", "A-01", 50, 50000, 1000, 80)]
        self.assertIn("stock", self.kinds(rows))

    def test_drop_and_growth(self):
        drop = [row("2026-12-23", "A-01", 20, 20000, 500, 500),
                row("2026-12-24", "A-01", 20, 20000, 500, 480),
                row("2026-12-25", "A-01", 12, 12000, 500, 468)]
        self.assertIn("drop", self.kinds(drop))
        growth = [row("2026-12-23", "A-01", 20, 20000, 500, 500),
                  row("2026-12-24", "A-01", 20, 20000, 500, 480),
                  row("2026-12-25", "A-01", 30, 30000, 500, 450)]
        self.assertIn("growth", self.kinds(growth))

    def test_demo_data_signals_verified(self):
        rows = load_rows(Path(__file__).parent.parent / "data" / "sales.csv")
        results = analyze(rows)
        self.assertEqual(len(results), 12)
        checks = verify(rows, results)
        self.assertTrue(checks)
        self.assertTrue(all(ok for _, _, ok in checks))
        flagged = {r["sku"] for r in results if r["signals"]}
        self.assertIn("MUG-12", flagged)      # реклама, запас и падение сразу
        self.assertIn("BLANKET-05", flagged)  # рост


if __name__ == "__main__":
    unittest.main()
