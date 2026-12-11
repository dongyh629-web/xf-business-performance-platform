import unittest

import pandas as pd

from app.customer_health import customer_purchase_changes, purchase_amount_comparisons, purchase_group_changes, value_decline_customers


class CustomerPurchaseChangesTests(unittest.TestCase):
    def test_series_rollup_reconciles_and_keeps_both_directions_in_drilldown(self):
        skus = pd.DataFrame([
            ("A", "Shrimp Paste(虾滑)", 150, 50, -100),
            ("B", "8.0虾滑Shrimp Paste", 20, 40, 20),
            ("C", None, 40, 20, -20),
            ("D", "Other", 10, 40, 30),
        ], columns=["SKU", "产品系列", "对比期销售额", "最近4周销售额", "销售额净变化"])
        overview, details = purchase_group_changes(skus)
        self.assertEqual([-80, -20, 30], overview["销售额净变化"].tolist())
        self.assertEqual([0.8, 0.2, 1.0], overview["贡献占比"].tolist())
        self.assertEqual(["A", "B"], details["8.0虾滑Shrimp Paste"]["SKU"].tolist())
        for column in ["对比期销售额", "最近4周销售额", "销售额净变化"]:
            self.assertEqual(skus[column].sum(), overview[column].sum())
            for group, rows in details.items():
                self.assertEqual(rows[column].sum(), overview.set_index("产品系列").loc[group, column])
        self.assertIsNone(skus.loc[2, "产品系列"])

    def test_reconciles_using_codes_and_complete_weeks(self):
        data = pd.DataFrame([
            ("2026-11-02", "C1", "A", "Old name", 1000),
            ("2026-11-03", "C1", "B", "Shared name", 500),
            ("2026-11-30", "C1", "A", "New name", 100),
            ("2026-12-06", "C1", "D", "Shared name", 50),
            ("2026-12-06", "C1", None, "Unknown", 20),
            ("2026-12-07", "C1", "A", "Excluded", 999),
            ("2026-12-06", "C2", "A", "Other customer", 999),
        ], columns=["Performance Date", "Customer Code", "Product Code", "Product Name", "Sales Amount"])
        data["Order No."] = range(len(data))
        anchor = pd.Timestamp("2026-12-11")
        windows, changes = customer_purchase_changes(data, anchor, "C1", "mom")
        self.assertEqual(tuple(map(pd.Timestamp, ["2026-11-09", "2026-12-06", "2026-10-12", "2026-11-08"])), windows)
        items = changes.set_index("SKU")
        self.assertEqual("New name", items.loc["A", "产品名称"])
        self.assertEqual("本期未采购", items.loc["B", "采购状态"])
        self.assertEqual("本期新增采购", items.loc["D", "采购状态"])
        self.assertEqual(20, items.loc["未归属", "销售额净变化"])
        profile = pd.DataFrame([["C1", "Customer", "Retail", "A", anchor, 1670]], columns=[
            "Customer Code", "Customer Name", "Customer Type", "ABC Class", "最近下单日期", "历史累计销售额",
        ])
        self.assertEqual(-1330, changes["销售额净变化"].sum())
        self.assertTrue(value_decline_customers(data, anchor, profile).empty)
        baseline = data.iloc[:2].copy()
        baseline["Performance Date"] = pd.to_datetime(baseline["Performance Date"]) + pd.Timedelta(weeks=-48)
        historical = pd.concat([data, baseline])
        yoy_bounds, yoy_detail = customer_purchase_changes(historical, anchor, "C1")
        self.assertEqual(windows[0] - pd.Timedelta(weeks=52), yoy_bounds[2])
        self.assertEqual(windows[1] - pd.Timedelta(weeks=52), yoy_bounds[3])
        decline = value_decline_customers(historical, anchor, profile)
        self.assertEqual(1330, decline.iloc[0]["绝对下降金额"])
        self.assertEqual(-1330, yoy_detail["销售额净变化"].sum())
        comparison = purchase_amount_comparisons(historical, anchor).set_index("Customer Code")
        self.assertAlmostEqual(-1330 / 1500, comparison.loc["C1", "同比变化率"])
        self.assertTrue(pd.isna(comparison.loc["C2", "同比变化率"]))
