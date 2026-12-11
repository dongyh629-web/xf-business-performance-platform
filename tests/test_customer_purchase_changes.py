import unittest

import pandas as pd

from app.customer_health import customer_purchase_changes, value_decline_customers


class CustomerPurchaseChangesTests(unittest.TestCase):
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
        windows, changes = customer_purchase_changes(data, anchor, "C1")
        self.assertEqual(tuple(map(pd.Timestamp, ["2026-11-09", "2026-12-06", "2026-10-12", "2026-11-08"])), windows)
        items = changes.set_index("SKU")
        self.assertEqual("New name", items.loc["A", "产品名称"])
        self.assertEqual("本期未采购", items.loc["B", "采购状态"])
        self.assertEqual("本期新增采购", items.loc["D", "采购状态"])
        self.assertEqual(20, items.loc["未归属", "销售额净变化"])
        profile = pd.DataFrame([["C1", "Customer", "Retail", "A", anchor, 1670]], columns=[
            "Customer Code", "Customer Name", "Customer Type", "ABC Class", "最近下单日期", "历史累计销售额",
        ])
        decline = value_decline_customers(data, anchor, profile)
        self.assertEqual(-1330, changes["销售额净变化"].sum())
        self.assertEqual(1330, decline.iloc[0]["绝对下降金额"])
