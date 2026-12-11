from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from app import config as app_config


ABC_A_THRESHOLD = getattr(app_config, "ABC_A_THRESHOLD", 0.70)
ABC_B_THRESHOLD = getattr(app_config, "ABC_B_THRESHOLD", 0.90)
NEW_CUSTOMER_START_DATE = getattr(app_config, "NEW_CUSTOMER_START_DATE", "2026-07-01")
CUSTOMER_VALUE_DECLINE_THRESHOLD = getattr(app_config, "CUSTOMER_VALUE_DECLINE_THRESHOLD", 0.30)
CUSTOMER_VALUE_DECLINE_MIN_AMOUNT = getattr(app_config, "CUSTOMER_VALUE_DECLINE_MIN_AMOUNT", 500)
CUSTOMER_FREQUENCY_DECLINE_THRESHOLD = getattr(app_config, "CUSTOMER_FREQUENCY_DECLINE_THRESHOLD", 0.30)
CUSTOMER_FREQUENCY_MIN_BASE_ORDERS = getattr(app_config, "CUSTOMER_FREQUENCY_MIN_BASE_ORDERS", 4)
CUSTOMER_MIN_ORDERS_FOR_INTERVAL = getattr(app_config, "CUSTOMER_MIN_ORDERS_FOR_INTERVAL", 4)
CUSTOMER_INTERVAL_NORMAL_RATIO = getattr(app_config, "CUSTOMER_INTERVAL_NORMAL_RATIO", 1.2)
CUSTOMER_INTERVAL_WARNING_RATIO = getattr(app_config, "CUSTOMER_INTERVAL_WARNING_RATIO", 1.8)
CUSTOMER_INTERVAL_HIGH_RISK_RATIO = getattr(app_config, "CUSTOMER_INTERVAL_HIGH_RISK_RATIO", 2.5)
CUSTOMER_INTERVAL_STABILITY_VERY_STABLE_CV = getattr(app_config, "CUSTOMER_INTERVAL_STABILITY_VERY_STABLE_CV", 0.25)
CUSTOMER_INTERVAL_STABILITY_STABLE_CV = getattr(app_config, "CUSTOMER_INTERVAL_STABILITY_STABLE_CV", 0.50)
CUSTOMER_ACTIONABLE_MAX_DAYS_SINCE_ORDER = getattr(app_config, "CUSTOMER_ACTIONABLE_MAX_DAYS_SINCE_ORDER", 90)
CUSTOMER_ACTIONABLE_MIN_HISTORICAL_SALES = getattr(app_config, "CUSTOMER_ACTIONABLE_MIN_HISTORICAL_SALES", 3000)
CUSTOMER_ACTIONABLE_MIN_INTERVAL_RATIO = getattr(app_config, "CUSTOMER_ACTIONABLE_MIN_INTERVAL_RATIO", 1.4)
CUSTOMER_ACTIONABLE_MAX_INTERVAL_RATIO = getattr(app_config, "CUSTOMER_ACTIONABLE_MAX_INTERVAL_RATIO", 5.0)
CUSTOMER_VALUE_IMPROVEMENT_THRESHOLD = getattr(app_config, "CUSTOMER_VALUE_IMPROVEMENT_THRESHOLD", 0.20)
CUSTOMER_VALUE_IMPROVEMENT_MIN_AMOUNT = getattr(app_config, "CUSTOMER_VALUE_IMPROVEMENT_MIN_AMOUNT", 500)
CUSTOMER_FREQUENCY_IMPROVEMENT_THRESHOLD = getattr(app_config, "CUSTOMER_FREQUENCY_IMPROVEMENT_THRESHOLD", 0.20)


PRIORITY_ORDER = {"高优先级": 0, "中优先级": 1, "低优先级": 2}
ABC_ORDER = {"A": 0, "B": 1, "C": 2, "未分类": 3}


@dataclass(frozen=True)
class ActiveCustomerMetrics:
    anchor_date: pd.Timestamp
    current_active: int
    previous_year_active: int | None
    previous_month_active: int | None
    yoy: float | None
    mom: float | None


@dataclass(frozen=True)
class CustomerHealthResult:
    active_metrics: ActiveCustomerMetrics
    new_customers: pd.DataFrame
    dormant_30: pd.DataFrame
    dormant_90: pd.DataFrame
    dormant_lost_customers: pd.DataFrame
    value_decline: pd.DataFrame
    frequency_decline: pd.DataFrame
    risk_customers: pd.DataFrame
    follow_up: pd.DataFrame
    improving_customers: pd.DataFrame
    excluded_missing_customer_code: int
    abc_fallback_used: bool


def _valid_customer_data(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    required = {"Customer Code", "Performance Date", "Sales Amount", "Order No."}
    if not required.issubset(df.columns):
        return pd.DataFrame()
    result = df.copy()
    result["Performance Date"] = pd.to_datetime(result["Performance Date"], errors="coerce")
    result["Customer Code"] = result["Customer Code"].astype("string").str.strip()
    result = result.dropna(subset=["Performance Date", "Customer Code"])
    result = result[result["Customer Code"].ne("")]
    result["Sales Amount"] = pd.to_numeric(result["Sales Amount"], errors="coerce").fillna(0.0)
    return result


def analysis_cutoff(df: pd.DataFrame) -> pd.Timestamp | None:
    valid = _valid_customer_data(df)
    if valid.empty:
        return None
    return valid["Performance Date"].max().normalize()


def _safe_ratio(numerator: float, denominator: float) -> float | None:
    if denominator == 0:
        return None
    return numerator / denominator


def _last_complete_week_end(anchor: pd.Timestamp) -> pd.Timestamp:
    monday = anchor.normalize() - pd.Timedelta(days=anchor.weekday())
    return monday - pd.Timedelta(days=1)


def _comparison_windows(anchor: pd.Timestamp, weeks: int) -> tuple[pd.Timestamp, pd.Timestamp, pd.Timestamp, pd.Timestamp]:
    recent_end = _last_complete_week_end(anchor)
    recent_start = recent_end - pd.Timedelta(weeks=weeks) + pd.Timedelta(days=1)
    previous_end = recent_start - pd.Timedelta(days=1)
    previous_start = previous_end - pd.Timedelta(weeks=weeks) + pd.Timedelta(days=1)
    return recent_start, recent_end, previous_start, previous_end


def _latest_value(group: pd.DataFrame, column: str) -> object:
    if column not in group.columns:
        return pd.NA
    values = group.sort_values("Performance Date").dropna(subset=[column])
    return pd.NA if values.empty else values.iloc[-1][column]


def _month_to_date_bounds(anchor: pd.Timestamp, month_offset: int = 0, year_offset: int = 0) -> tuple[pd.Timestamp, pd.Timestamp]:
    comparable = anchor + pd.DateOffset(months=month_offset, years=year_offset)
    start = pd.Timestamp(year=comparable.year, month=comparable.month, day=1)
    month_end = start + pd.offsets.MonthEnd(0)
    day = min(anchor.day, int(month_end.day))
    end = pd.Timestamp(year=comparable.year, month=comparable.month, day=day)
    return start, end


def _active_count_between(df: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> int:
    mask = df["Performance Date"].between(start, end, inclusive="both")
    return int(df.loc[mask, "Customer Code"].nunique())


def active_customer_metrics(df: pd.DataFrame, anchor: pd.Timestamp) -> ActiveCustomerMetrics:
    valid = _valid_customer_data(df)
    current_start, current_end = _month_to_date_bounds(anchor)
    previous_year_start, previous_year_end = _month_to_date_bounds(anchor, year_offset=-1)
    previous_month_start, previous_month_end = _month_to_date_bounds(anchor, month_offset=-1)

    current = _active_count_between(valid, current_start, current_end)
    previous_year = _active_count_between(valid, previous_year_start, previous_year_end)
    previous_month = _active_count_between(valid, previous_month_start, previous_month_end)
    return ActiveCustomerMetrics(
        anchor_date=anchor,
        current_active=current,
        previous_year_active=previous_year if previous_year > 0 else None,
        previous_month_active=previous_month if previous_month > 0 else None,
        yoy=None if previous_year <= 0 else _safe_ratio(current - previous_year, previous_year),
        mom=None if previous_month <= 0 else _safe_ratio(current - previous_month, previous_month),
    )


def _order_table(df: pd.DataFrame) -> pd.DataFrame:
    valid = _valid_customer_data(df)
    if valid.empty:
        return pd.DataFrame()
    return (
        valid.groupby(["Customer Code", "Order No."], dropna=False)
        .agg(
            OrderDate=("Performance Date", "min"),
            OrderSales=("Sales Amount", "sum"),
            CustomerName=("Customer Name", "last"),
            CustomerType=("Customer Type", "last"),
        )
        .reset_index()
    )


def _order_gap_stats(order_dates: pd.Series, anchor: pd.Timestamp) -> dict[str, object]:
    unique_dates = pd.to_datetime(order_dates, errors="coerce").dropna().dt.normalize().drop_duplicates().sort_values()
    if unique_dates.empty:
        return {
            "Historical Order Count": 0,
            "Recent 6 Months Order Count": 0,
            "Typical Order Interval Days": pd.NA,
            "Typical Interval Source": "历史订单不足",
            "Average Order Interval Days": pd.NA,
            "Median Order Interval Days": pd.NA,
            "Recent Median Interval Days": pd.NA,
            "Interval Stability Score": pd.NA,
            "Interval Stability Status": "历史不足",
        }
    gaps = unique_dates.diff().dt.days.dropna()
    recent_dates = unique_dates[unique_dates.ge(anchor.normalize() - pd.DateOffset(months=6))]
    recent_gaps = recent_dates.diff().dt.days.dropna()
    historical_order_count = int(len(unique_dates))
    recent_order_count = int(len(recent_dates))
    average_gap = float(gaps.mean()) if len(gaps) >= 1 else pd.NA
    median_gap = float(gaps.median()) if len(gaps) >= 1 else pd.NA
    recent_median_gap = float(recent_gaps.median()) if len(recent_gaps) >= 1 else pd.NA
    if historical_order_count < CUSTOMER_MIN_ORDERS_FOR_INTERVAL:
        typical = pd.NA
        source = "历史订单不足"
    elif recent_order_count >= CUSTOMER_MIN_ORDERS_FOR_INTERVAL and pd.notna(recent_median_gap):
        typical = recent_median_gap
        source = "最近6个月中位数"
    else:
        typical = median_gap
        source = "历史中位数" if pd.notna(median_gap) else "历史订单不足"
    stability_score = pd.NA
    stability_status = "历史不足"
    if len(gaps) >= CUSTOMER_MIN_ORDERS_FOR_INTERVAL - 1 and pd.notna(average_gap) and average_gap > 0:
        stability_score = float(gaps.std(ddof=0) / average_gap)
        if stability_score <= CUSTOMER_INTERVAL_STABILITY_VERY_STABLE_CV:
            stability_status = "非常稳定"
        elif stability_score <= CUSTOMER_INTERVAL_STABILITY_STABLE_CV:
            stability_status = "较稳定"
        else:
            stability_status = "波动较大"
    return {
        "Historical Order Count": historical_order_count,
        "Recent 6 Months Order Count": recent_order_count,
        "Typical Order Interval Days": typical,
        "Typical Interval Source": source,
        "Average Order Interval Days": average_gap,
        "Median Order Interval Days": median_gap,
        "Recent Median Interval Days": recent_median_gap,
        "Interval Stability Score": stability_score,
        "Interval Stability Status": stability_status,
    }


def _interval_status(interval_ratio: object, historical_order_count: object) -> str:
    order_count = pd.to_numeric(historical_order_count, errors="coerce")
    if pd.isna(order_count) or order_count < CUSTOMER_MIN_ORDERS_FOR_INTERVAL or pd.isna(interval_ratio):
        return "数据不足"
    ratio = float(interval_ratio)
    if ratio <= CUSTOMER_INTERVAL_NORMAL_RATIO:
        return "正常节奏"
    if ratio <= CUSTOMER_INTERVAL_WARNING_RATIO:
        return "轻度延迟"
    if ratio <= CUSTOMER_INTERVAL_HIGH_RISK_RATIO:
        return "明显延迟"
    return "高风险延迟"


def _health_status(priority: str, interval_status: str) -> str:
    if priority == "高优先级":
        return "高风险"
    if priority == "中优先级":
        return "中风险"
    if priority == "低优先级":
        return "轻度风险"
    if interval_status == "数据不足":
        return "数据不足"
    return "正常"


def _trend_direction(row: pd.Series) -> str:
    risks = str(row.get("风险类型", ""))
    if any(token in risks for token in ["采购金额下降", "下单频次下降", "30天未下单", "90天未下单"]):
        return "恶化"
    if pd.notna(row.get("Improvement Type", pd.NA)) and str(row.get("Improvement Type")) != "无":
        improvement = str(row.get("Improvement Type", ""))
        if "恢复正常" in improvement or "节奏恢复" in improvement:
            return "恢复正常"
        return "改善"
    if risks:
        return "恶化"
    return "稳定"


def get_customer_status_style(value: object) -> str:
    text = "" if pd.isna(value) else str(value)
    red_values = {"高优先级", "高风险", "高风险延迟", "恶化", "明显恶化"}
    orange_values = {"中优先级", "中风险", "明显延迟"}
    yellow_values = {"轻度风险", "轻度延迟", "需要观察"}
    green_values = {"金额改善", "频次改善", "节奏恢复", "恢复正常", "持续稳定", "改善", "正常", "正常节奏"}
    gray_values = {"数据不足", "暂无稳定频率基准", "稳定", "历史不足", "无", "长期沉睡", "沉睡", "高流失风险", "长期流失/待清理", "节奏严重偏离"}
    if text in red_values:
        return "background-color: #fde8e8; color: #991b1b; font-weight: 600;"
    if text in orange_values:
        return "background-color: #fff4e5; color: #9a4b00; font-weight: 600;"
    if text in yellow_values:
        return "background-color: #fff9db; color: #854d0e; font-weight: 600;"
    if text in green_values:
        return "background-color: #e8f5ee; color: #166534; font-weight: 600;"
    if text in gray_values:
        return "background-color: #f3f4f6; color: #4b5563;"
    return ""


def _customer_profile(history_df: pd.DataFrame, anchor: pd.Timestamp | None = None) -> tuple[pd.DataFrame, bool]:
    valid = _valid_customer_data(history_df)
    if valid.empty:
        return pd.DataFrame(), False
    if anchor is None:
        anchor = valid["Performance Date"].max().normalize()
    orders = _order_table(valid)
    last_orders = orders.sort_values("OrderDate").groupby("Customer Code", dropna=False).tail(1)
    total_sales = valid.groupby("Customer Code", dropna=False)["Sales Amount"].sum().rename("历史累计销售额")
    order_counts = orders.groupby("Customer Code", dropna=False)["Order No."].nunique().rename("历史订单数")
    avg_order = orders.groupby("Customer Code", dropna=False)["OrderSales"].mean().rename("历史平均订单金额")
    profile = (
        total_sales.to_frame()
        .join(order_counts)
        .join(avg_order)
        .reset_index()
        .merge(
            last_orders[["Customer Code", "OrderDate", "OrderSales"]].rename(
                columns={"OrderDate": "最近下单日期", "OrderSales": "最近一次订单金额"}
            ),
            on="Customer Code",
            how="left",
        )
    )

    latest_columns = ["Customer Code"]
    if "Customer Name" in valid.columns:
        latest_columns.append("Customer Name")
    if "Customer Type" in valid.columns:
        latest_columns.append("Customer Type")
    latest = valid.sort_values("Performance Date").drop_duplicates("Customer Code", keep="last")[latest_columns]
    profile = profile.merge(latest, on="Customer Code", how="left")
    gap_stats = (
        orders.groupby("Customer Code", dropna=False)["OrderDate"]
        .apply(lambda dates: pd.Series(_order_gap_stats(dates, anchor)))
        .unstack()
        .reset_index()
    )
    profile = profile.merge(gap_stats, on="Customer Code", how="left")
    last_dates = pd.to_datetime(profile["最近下单日期"], errors="coerce").dt.normalize()
    profile["Days Since Last Order"] = (anchor.normalize() - last_dates).dt.days.clip(lower=0)
    typical = pd.to_numeric(profile["Typical Order Interval Days"], errors="coerce")
    profile["Expected Next Order Date"] = pd.NaT
    valid_typical = typical.notna() & typical.gt(0) & last_dates.notna()
    profile.loc[valid_typical, "Expected Next Order Date"] = last_dates.loc[valid_typical] + pd.to_timedelta(typical.loc[valid_typical], unit="D")
    expected_dates = pd.to_datetime(profile["Expected Next Order Date"], errors="coerce").dt.normalize()
    profile["Days Overdue"] = (anchor.normalize() - expected_dates).dt.days.clip(lower=0)
    profile["Interval Ratio"] = pd.NA
    profile.loc[valid_typical, "Interval Ratio"] = profile.loc[valid_typical, "Days Since Last Order"] / typical.loc[valid_typical]
    ratio = pd.to_numeric(profile["Interval Ratio"], errors="coerce")
    order_count = pd.to_numeric(profile["Historical Order Count"], errors="coerce")
    profile["Interval Status"] = "数据不足"
    stable_base = order_count.ge(CUSTOMER_MIN_ORDERS_FOR_INTERVAL) & ratio.notna()
    profile.loc[stable_base & ratio.le(CUSTOMER_INTERVAL_NORMAL_RATIO), "Interval Status"] = "正常节奏"
    profile.loc[stable_base & ratio.gt(CUSTOMER_INTERVAL_NORMAL_RATIO) & ratio.le(CUSTOMER_INTERVAL_WARNING_RATIO), "Interval Status"] = "轻度延迟"
    profile.loc[stable_base & ratio.gt(CUSTOMER_INTERVAL_WARNING_RATIO) & ratio.le(CUSTOMER_INTERVAL_HIGH_RISK_RATIO), "Interval Status"] = "明显延迟"
    profile.loc[stable_base & ratio.gt(CUSTOMER_INTERVAL_HIGH_RISK_RATIO), "Interval Status"] = "高风险延迟"

    if "ABC Class" in valid.columns and valid["ABC Class"].notna().any():
        abc = valid.sort_values("Performance Date").groupby("Customer Code", dropna=False)["ABC Class"].last().rename("ABC Class").reset_index()
        fallback_used = False
    else:
        ranked = profile.sort_values("历史累计销售额", ascending=False).copy()
        total = float(ranked["历史累计销售额"].sum())
        ranked["ABC Class"] = "C"
        if total > 0:
            previous_cumulative = ranked["历史累计销售额"].cumsum().shift(fill_value=0) / total
            ranked.loc[previous_cumulative < ABC_A_THRESHOLD, "ABC Class"] = "A"
            ranked.loc[(previous_cumulative >= ABC_A_THRESHOLD) & (previous_cumulative < ABC_B_THRESHOLD), "ABC Class"] = "B"
        abc = ranked[["Customer Code", "ABC Class"]]
        fallback_used = True
    profile = profile.merge(abc, on="Customer Code", how="left")
    profile["ABC Class"] = profile["ABC Class"].fillna("未分类")
    return profile, fallback_used


def new_customer_table(
    current_df: pd.DataFrame,
    history_df: pd.DataFrame,
    anchor: pd.Timestamp,
    profile: pd.DataFrame | None = None,
) -> pd.DataFrame:
    if anchor.to_period("M") < pd.Timestamp(NEW_CUSTOMER_START_DATE).to_period("M"):
        return pd.DataFrame()
    current = _valid_customer_data(current_df)
    history = _valid_customer_data(history_df)
    if current.empty or history.empty:
        return pd.DataFrame()

    month_start, month_end = _month_to_date_bounds(anchor)
    first_dates = history.groupby("Customer Code", dropna=False)["Performance Date"].min().rename("首次下单日期").reset_index()
    new_start = pd.Timestamp(NEW_CUSTOMER_START_DATE)
    new_codes = first_dates[
        first_dates["首次下单日期"].ge(new_start)
        & first_dates["首次下单日期"].between(month_start, month_end, inclusive="both")
    ]
    if new_codes.empty:
        return pd.DataFrame()

    month_rows = current[current["Performance Date"].between(month_start, month_end, inclusive="both")].copy()
    first_order_sales = (
        _order_table(history)
        .sort_values("OrderDate")
        .groupby("Customer Code", dropna=False)
        .head(1)[["Customer Code", "OrderSales"]]
        .rename(columns={"OrderSales": "首单金额"})
    )
    month_summary = (
        month_rows.groupby("Customer Code", dropna=False)
        .agg(当月累计销售额=("Sales Amount", "sum"), 当月订单数=("Order No.", "nunique"))
        .reset_index()
    )
    if profile is None:
        profile, _ = _customer_profile(history)
    return (
        new_codes.merge(profile[["Customer Code", "Customer Name", "Customer Type"]], on="Customer Code", how="left")
        .merge(first_order_sales, on="Customer Code", how="left")
        .merge(month_summary, on="Customer Code", how="left")
        .sort_values("首次下单日期")
        .reset_index(drop=True)
    )[
        ["Customer Code", "Customer Name", "Customer Type", "首次下单日期", "首单金额", "当月累计销售额", "当月订单数"]
    ]


def dormant_customers(history_df: pd.DataFrame, anchor: pd.Timestamp, profile: pd.DataFrame | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    if profile is None:
        profile, _ = _customer_profile(history_df, anchor)
    if profile.empty:
        return pd.DataFrame(), pd.DataFrame()
    result = profile.copy()
    result["未下单天数"] = pd.to_numeric(result["Days Since Last Order"], errors="coerce").fillna(0).astype(int)
    base_columns = [
        "Customer Code",
        "Customer Name",
        "Customer Type",
        "ABC Class",
        "最近下单日期",
        "未下单天数",
        "历史累计销售额",
        "最近一次订单金额",
        "历史平均订单金额",
        "Typical Order Interval Days",
        "Typical Interval Source",
        "Average Order Interval Days",
        "Median Order Interval Days",
        "Recent Median Interval Days",
        "Interval Stability Score",
        "Interval Stability Status",
        "Expected Next Order Date",
        "Days Since Last Order",
        "Days Overdue",
        "Interval Ratio",
        "Interval Status",
        "Historical Order Count",
        "Recent 6 Months Order Count",
        "风险类型",
    ]
    dormant_30 = result[result["未下单天数"].gt(30) & result["未下单天数"].le(90)].copy()
    dormant_30["风险类型"] = "30天未下单"
    dormant_90 = result[result["未下单天数"].gt(90)].copy()
    dormant_90["风险类型"] = "90天未下单"
    return dormant_30[base_columns], dormant_90[base_columns]


def dormant_or_lost_customers(history_df: pd.DataFrame, anchor: pd.Timestamp, profile: pd.DataFrame | None = None) -> pd.DataFrame:
    if profile is None:
        profile, _ = _customer_profile(history_df, anchor)
    if profile.empty:
        return pd.DataFrame()
    result = profile.copy()
    result["未下单天数"] = pd.to_numeric(result["Days Since Last Order"], errors="coerce").fillna(0).clip(lower=0).astype(int)
    result["_interval_ratio"] = pd.to_numeric(result["Interval Ratio"], errors="coerce")
    dormant_mask = (
        result["未下单天数"].gt(CUSTOMER_ACTIONABLE_MAX_DAYS_SINCE_ORDER)
        | result["_interval_ratio"].gt(CUSTOMER_ACTIONABLE_MAX_INTERVAL_RATIO)
        | result["未下单天数"].gt(180)
    )
    result = result[dormant_mask].copy()
    if result.empty:
        return pd.DataFrame()

    result["沉睡状态"] = "沉睡"
    result.loc[result["_interval_ratio"].gt(CUSTOMER_ACTIONABLE_MAX_INTERVAL_RATIO), "沉睡状态"] = "节奏严重偏离"
    result.loc[result["未下单天数"].gt(CUSTOMER_ACTIONABLE_MAX_DAYS_SINCE_ORDER), "沉睡状态"] = "沉睡"
    result.loc[result["未下单天数"].gt(180), "沉睡状态"] = "高流失风险"
    result.loc[result["未下单天数"].gt(365), "沉睡状态"] = "长期流失/待清理"
    result["Health Status"] = "长期沉睡"
    result["Trend Direction"] = "稳定"
    result["风险类型"] = result["沉睡状态"]
    result["_abc_order"] = result["ABC Class"].map(ABC_ORDER).fillna(9)
    result = result.sort_values(["沉睡状态", "_abc_order", "历史累计销售额", "未下单天数"], ascending=[True, True, False, False])
    return result[
        [
            "Customer Code",
            "Customer Name",
            "Customer Type",
            "ABC Class",
            "Health Status",
            "Trend Direction",
            "风险类型",
            "沉睡状态",
            "最近下单日期",
            "未下单天数",
            "Typical Order Interval Days",
            "Typical Interval Source",
            "Average Order Interval Days",
            "Median Order Interval Days",
            "Recent Median Interval Days",
            "Interval Stability Score",
            "Interval Stability Status",
            "Expected Next Order Date",
            "Days Since Last Order",
            "Days Overdue",
            "Interval Ratio",
            "Interval Status",
            "Historical Order Count",
            "Recent 6 Months Order Count",
            "历史累计销售额",
            "最近一次订单金额",
            "历史平均订单金额",
        ]
    ].reset_index(drop=True)


def _window_sales(df: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp, key: str = "Customer Code") -> pd.Series:
    mask = df["Performance Date"].between(start, end, inclusive="both")
    return df.loc[mask].groupby(key, dropna=False)["Sales Amount"].sum()


def _purchase_windows(anchor: pd.Timestamp, comparison: str = "yoy"):
    start, end, prior_start, prior_end = _comparison_windows(anchor, 4)
    if comparison == "yoy":
        offset = pd.Timedelta(weeks=52)
        return start, end, start - offset, end - offset
    if comparison == "mom":
        return start, end, prior_start, prior_end
    raise ValueError(f"Unsupported purchase comparison: {comparison}")


def customer_purchase_changes(history: pd.DataFrame, anchor: pd.Timestamp, customer_code: str, comparison: str = "yoy"):
    """Compare one customer's SKU sales using the health card's four-week windows."""
    bounds = _purchase_windows(anchor, comparison)
    recent_start, recent_end, previous_start, previous_end = bounds
    codes = history["Customer Code"].astype("string").str.strip()
    rows = _valid_customer_data(history.loc[codes.eq(customer_code.strip())])
    if rows.empty:
        return bounds, pd.DataFrame()
    rows = rows.loc[rows["Performance Date"].between(previous_start, recent_end)].copy()
    if rows.empty:
        return bounds, pd.DataFrame()
    sku = rows.get("Product Code", pd.Series(pd.NA, index=rows.index, dtype="string"))
    rows["SKU"] = sku.astype("string").str.strip().replace("", pd.NA)
    previous = _window_sales(rows, previous_start, previous_end, "SKU")
    recent = _window_sales(rows, recent_start, recent_end, "SKU")
    table = pd.concat([previous.rename("对比期销售额"), recent.rename("最近4周销售额")], axis=1)
    labels = rows.sort_values("Performance Date", kind="stable").groupby("SKU")
    for column, title in [("Product Name", "产品名称"), ("Product Group", "产品系列")]:
        table[title] = labels[column].last() if column in rows else pd.NA
    table["采购状态"] = "两期均有记录"
    table.loc[table["最近4周销售额"].isna(), "采购状态"] = "本期未采购"
    table.loc[table["对比期销售额"].isna(), "采购状态"] = "本期新增采购"
    table.loc[table.index.isna(), "采购状态"] = "缺少产品编码"
    for column in ["对比期销售额", "最近4周销售额"]:
        table[column] = table[column].fillna(0.0)
    base = table["对比期销售额"]
    table["销售额净变化"] = table["最近4周销售额"] - base
    table["变化率"] = table["销售额净变化"].div(base.where(base.gt(0)))
    return bounds, table.reset_index().assign(SKU=lambda data: data["SKU"].fillna("未归属"))


def purchase_group_changes(table: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    """Roll up the existing SKU detail using its latest known series labels."""
    from app.product_groups import canonical_product_group

    detail = table.copy()
    detail["产品系列"] = detail["产品系列"].map(canonical_product_group).fillna("未分类").replace("", "未分类")
    detail = detail.sort_values("销售额净变化", kind="stable")
    grouped = detail.groupby("产品系列", sort=False)
    amounts = ["对比期销售额", "最近4周销售额", "销售额净变化"]
    overview = grouped[amounts].sum().sort_values("销售额净变化", kind="stable")
    base = overview["对比期销售额"]
    change = overview["销售额净变化"]
    overview["变化率"] = change.div(base.where(base.gt(0)))
    overview["贡献占比"] = pd.NA
    for mask in (change.lt(0), change.gt(0)):
        if mask.any():
            overview.loc[mask, "贡献占比"] = change.loc[mask] / change.loc[mask].sum()
    return overview.reset_index(), dict(iter(grouped))


def _window_orders(df: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> pd.Series:
    mask = df["Performance Date"].between(start, end, inclusive="both")
    return df.loc[mask].groupby("Customer Code", dropna=False)["Order No."].nunique()


def purchase_amount_comparisons(history: pd.DataFrame, anchor: pd.Timestamp) -> pd.DataFrame:
    columns = ["Customer Code", "Performance Date", "Sales Amount", "Order No."]
    valid = _valid_customer_data(history.reindex(columns=columns))
    if valid.empty:
        return pd.DataFrame()
    start, end, ly_start, ly_end = _purchase_windows(anchor)
    _, _, prior_start, prior_end = _purchase_windows(anchor, "mom")
    table = pd.concat([
        _window_sales(valid, start, end).rename("最近4周销售额"),
        _window_sales(valid, ly_start, ly_end).rename("去年同期销售额"),
        _window_sales(valid, prior_start, prior_end).rename("前4周销售额"),
    ], axis=1).fillna(0.0).reset_index()
    for label, baseline in [("同比变化率", "去年同期销售额"), ("环比变化率", "前4周销售额")]:
        base = table[baseline]
        table[label] = (table["最近4周销售额"] - base).div(base.where(base.gt(0)))
    return table


def value_decline_customers(history_df: pd.DataFrame, anchor: pd.Timestamp, profile: pd.DataFrame | None = None) -> pd.DataFrame:
    table = purchase_amount_comparisons(history_df, anchor)
    if table.empty:
        return table
    table["绝对下降金额"] = table["去年同期销售额"] - table["最近4周销售额"]
    table["下降比例"] = -table["同比变化率"]
    table = table[
        table["去年同期销售额"].gt(0)
        & table["绝对下降金额"].ge(CUSTOMER_VALUE_DECLINE_MIN_AMOUNT)
        & table["下降比例"].ge(CUSTOMER_VALUE_DECLINE_THRESHOLD)
    ].copy()
    if table.empty:
        return pd.DataFrame()
    if profile is None:
        profile, _ = _customer_profile(history_df, anchor)
    table = table.merge(profile[["Customer Code", "Customer Name", "Customer Type", "ABC Class", "最近下单日期", "历史累计销售额"]], on="Customer Code", how="left")
    table["风险类型"] = "采购金额下降"
    return table[
        [
            "Customer Code",
            "Customer Name",
            "Customer Type",
            "ABC Class",
            "最近4周销售额",
            "去年同期销售额",
            "前4周销售额",
            "绝对下降金额",
            "下降比例",
            "最近下单日期",
            "历史累计销售额",
            "风险类型",
        ]
    ]


def frequency_decline_customers(history_df: pd.DataFrame, anchor: pd.Timestamp, profile: pd.DataFrame | None = None) -> pd.DataFrame:
    valid = _valid_customer_data(history_df)
    if valid.empty:
        return pd.DataFrame()
    recent_start, recent_end, previous_start, previous_end = _comparison_windows(anchor, 8)

    recent = _window_orders(valid, recent_start, recent_end).rename("最近8周订单数")
    previous = _window_orders(valid, previous_start, previous_end).rename("前8周订单数")
    table = pd.concat([recent, previous], axis=1).fillna(0).reset_index()
    table["订单数变化"] = table["最近8周订单数"] - table["前8周订单数"]
    table["频次变化率"] = pd.NA
    base = pd.to_numeric(table["前8周订单数"], errors="coerce")
    valid_base = base.gt(0)
    table.loc[valid_base, "频次变化率"] = table.loc[valid_base, "订单数变化"] / base.loc[valid_base]
    table = table[
        table["前8周订单数"].ge(CUSTOMER_FREQUENCY_MIN_BASE_ORDERS)
        & table["频次变化率"].le(-CUSTOMER_FREQUENCY_DECLINE_THRESHOLD)
    ].copy()
    if table.empty:
        return pd.DataFrame()
    if profile is None:
        profile, _ = _customer_profile(valid, anchor)
    table = table.merge(profile[["Customer Code", "Customer Name", "Customer Type", "ABC Class", "最近下单日期", "历史累计销售额"]], on="Customer Code", how="left")
    table["风险类型"] = "下单频次下降"
    return table[
        [
            "Customer Code",
            "Customer Name",
            "Customer Type",
            "ABC Class",
            "最近8周订单数",
            "前8周订单数",
            "订单数变化",
            "频次变化率",
            "最近下单日期",
            "历史累计销售额",
            "风险类型",
        ]
    ]


def _priority_for_row(row: pd.Series) -> str:
    abc = str(row.get("ABC Class", "未分类"))
    risks = set(str(row.get("风险类型", "")).split("；"))
    value_decline_rate = row.get("金额变化率")
    frequency_decline_rate = row.get("频次变化率")
    interval_ratio = row.get("Interval Ratio")
    days_overdue = row.get("Days Overdue")
    stability = str(row.get("Interval Stability Status", "历史不足"))
    history_sales = float(row.get("历史累计销售额", 0.0) or 0.0)
    high_contribution = bool(row.get("_high_contribution", False))

    if abc == "A" and pd.notna(interval_ratio) and float(interval_ratio) > CUSTOMER_INTERVAL_WARNING_RATIO:
        return "高优先级"
    if abc in {"A", "B"} and pd.notna(value_decline_rate) and value_decline_rate <= -0.40:
        return "高优先级"
    if abc == "A" and pd.notna(interval_ratio) and float(interval_ratio) > CUSTOMER_INTERVAL_NORMAL_RATIO and ({"采购金额下降", "下单频次下降"} & risks):
        return "高优先级"
    if high_contribution and pd.notna(interval_ratio) and float(interval_ratio) > CUSTOMER_INTERVAL_HIGH_RISK_RATIO and history_sales > 0:
        return "高优先级"
    if "90天未下单" in risks and high_contribution and history_sales > 0:
        return "高优先级"
    if stability in {"非常稳定", "较稳定"} and pd.notna(interval_ratio) and float(interval_ratio) > CUSTOMER_INTERVAL_WARNING_RATIO:
        return "高优先级"
    if pd.notna(interval_ratio) and float(interval_ratio) > CUSTOMER_INTERVAL_HIGH_RISK_RATIO and stability != "波动较大":
        return "高优先级"
    if abc == "B" and pd.notna(interval_ratio) and float(interval_ratio) > CUSTOMER_INTERVAL_WARNING_RATIO:
        return "中优先级"
    if abc in {"A", "B"} and pd.notna(interval_ratio) and float(interval_ratio) > CUSTOMER_INTERVAL_NORMAL_RATIO and ({"采购金额下降", "下单频次下降"} & risks):
        return "中优先级"
    if abc in {"A", "B"} and "下单频次下降" in risks:
        return "中优先级"
    if "采购金额下降" in risks:
        return "中优先级"
    if pd.notna(frequency_decline_rate) and frequency_decline_rate <= -CUSTOMER_FREQUENCY_DECLINE_THRESHOLD:
        return "中优先级"
    if "30天未下单" in risks and pd.notna(interval_ratio) and float(interval_ratio) > CUSTOMER_INTERVAL_NORMAL_RATIO:
        return "中优先级"
    if pd.notna(days_overdue) and float(days_overdue) > 0 and pd.notna(interval_ratio) and float(interval_ratio) > CUSTOMER_INTERVAL_NORMAL_RATIO:
        return "中优先级"
    return "低优先级"


def interval_delay_customers(history_df: pd.DataFrame, anchor: pd.Timestamp, profile: pd.DataFrame | None = None) -> pd.DataFrame:
    if profile is None:
        profile, _ = _customer_profile(history_df, anchor)
    if profile.empty:
        return pd.DataFrame()
    delayed = profile[
        pd.to_numeric(profile["Interval Ratio"], errors="coerce").gt(CUSTOMER_INTERVAL_NORMAL_RATIO)
        & ~profile["Interval Status"].eq("数据不足")
    ].copy()
    if delayed.empty:
        return pd.DataFrame()
    delayed["风险类型"] = "下单节奏延迟"
    return delayed[
        [
            "Customer Code",
            "Customer Name",
            "Customer Type",
            "ABC Class",
            "最近下单日期",
            "Days Since Last Order",
            "Typical Order Interval Days",
            "Typical Interval Source",
            "Average Order Interval Days",
            "Median Order Interval Days",
            "Recent Median Interval Days",
            "Interval Stability Score",
            "Interval Stability Status",
            "Expected Next Order Date",
            "Days Overdue",
            "Interval Ratio",
            "Interval Status",
            "Historical Order Count",
            "Recent 6 Months Order Count",
            "历史累计销售额",
            "风险类型",
        ]
    ]


def improvement_customers(history_df: pd.DataFrame, anchor: pd.Timestamp, profile: pd.DataFrame | None = None) -> pd.DataFrame:
    valid = _valid_customer_data(history_df)
    if valid.empty:
        return pd.DataFrame()
    recent4_start, recent4_end, previous4_start, previous4_end = _comparison_windows(anchor, 4)
    recent8_start, recent8_end, previous8_start, previous8_end = _comparison_windows(anchor, 8)
    sales_recent = _window_sales(valid, recent4_start, recent4_end).rename("最近4周销售额")
    sales_previous = _window_sales(valid, previous4_start, previous4_end).rename("前4周销售额")
    orders_recent = _window_orders(valid, recent8_start, recent8_end).rename("最近8周订单数")
    orders_previous = _window_orders(valid, previous8_start, previous8_end).rename("前8周订单数")
    table = pd.concat([sales_recent, sales_previous, orders_recent, orders_previous], axis=1).fillna(0).reset_index()
    table["金额增长"] = table["最近4周销售额"] - table["前4周销售额"]
    table["金额增长率"] = pd.NA
    value_base = pd.to_numeric(table["前4周销售额"], errors="coerce")
    valid_value_base = value_base.gt(0)
    table.loc[valid_value_base, "金额增长率"] = table.loc[valid_value_base, "金额增长"] / value_base.loc[valid_value_base]
    table["订单增长"] = table["最近8周订单数"] - table["前8周订单数"]
    table["订单增长率"] = pd.NA
    order_base = pd.to_numeric(table["前8周订单数"], errors="coerce")
    valid_order_base = order_base.gt(0)
    table.loc[valid_order_base, "订单增长率"] = table.loc[valid_order_base, "订单增长"] / order_base.loc[valid_order_base]
    if profile is None:
        profile, _ = _customer_profile(valid, anchor)
    table = table.merge(
        profile[
            [
                "Customer Code",
                "Customer Name",
                "Customer Type",
                "ABC Class",
                "历史累计销售额",
                "Typical Order Interval Days",
                "Typical Interval Source",
                "Interval Stability Score",
                "Interval Stability Status",
                "Expected Next Order Date",
                "Days Since Last Order",
                "Days Overdue",
                "Interval Ratio",
                "Interval Status",
                "Historical Order Count",
                "Recent 6 Months Order Count",
            ]
        ],
        on="Customer Code",
        how="left",
    )

    value_improved = (
        pd.to_numeric(table["金额增长率"], errors="coerce").ge(CUSTOMER_VALUE_IMPROVEMENT_THRESHOLD)
        & pd.to_numeric(table["金额增长"], errors="coerce").ge(CUSTOMER_VALUE_IMPROVEMENT_MIN_AMOUNT)
    )
    frequency_improved = (
        pd.to_numeric(table["前8周订单数"], errors="coerce").gt(0)
        & pd.to_numeric(table["订单增长率"], errors="coerce").ge(CUSTOMER_FREQUENCY_IMPROVEMENT_THRESHOLD)
    )
    recovered = (
        pd.to_numeric(table["Interval Ratio"], errors="coerce").le(CUSTOMER_INTERVAL_NORMAL_RATIO)
        & pd.to_numeric(table["Historical Order Count"], errors="coerce").ge(CUSTOMER_MIN_ORDERS_FOR_INTERVAL)
    )
    stable = table["Interval Status"].eq("正常节奏") & ~value_improved & ~frequency_improved
    table["Improvement Type"] = None
    table.loc[stable, "Improvement Type"] = "无"
    table.loc[frequency_improved, "Improvement Type"] = "频次改善"
    table.loc[value_improved, "Improvement Type"] = "金额改善"
    table.loc[recovered, "Improvement Type"] = "节奏恢复"
    table = table[table["Improvement Type"].notna() & ~table["Improvement Type"].eq("无")].copy()
    if table.empty:
        return pd.DataFrame()
    table["Trend Direction"] = table["Improvement Type"].map(lambda value: "恢复正常" if value == "节奏恢复" else "改善")
    improvement_order = {"节奏恢复": 0, "金额改善": 1, "频次改善": 2}
    table["_improvement_order"] = table["Improvement Type"].map(improvement_order).fillna(9)
    return (
        table.sort_values(
            ["_improvement_order", "金额增长", "金额增长率", "订单增长", "历史累计销售额"],
            ascending=[True, False, False, False, False],
        )
        .drop(columns=["_improvement_order"])
        .reset_index(drop=True)
    )


def merge_risk_customers(
    history_df: pd.DataFrame,
    anchor: pd.Timestamp,
    dormant_30: pd.DataFrame,
    dormant_90: pd.DataFrame,
    value_decline: pd.DataFrame,
    frequency_decline: pd.DataFrame,
    interval_delay: pd.DataFrame,
    improving: pd.DataFrame,
    profile: pd.DataFrame | None = None,
) -> pd.DataFrame:
    if profile is None:
        profile, _ = _customer_profile(history_df, anchor)
    if profile.empty:
        return pd.DataFrame()
    risk_frames = []
    for frame in [dormant_30, dormant_90, value_decline, frequency_decline, interval_delay]:
        if frame is not None and not frame.empty:
            risk_frames.append(frame[["Customer Code", "风险类型"]])
    if not risk_frames:
        return pd.DataFrame()
    risk_types = pd.concat(risk_frames, ignore_index=True).groupby("Customer Code", dropna=False)["风险类型"].agg(lambda values: "；".join(sorted(set(values)))).reset_index()
    result = risk_types.merge(profile, on="Customer Code", how="left")

    value_cols = ["Customer Code", "最近4周销售额", "去年同期销售额", "前4周销售额", "绝对下降金额", "下降比例"]
    if not value_decline.empty:
        result = result.merge(value_decline[value_cols], on="Customer Code", how="left")
    else:
        for col in value_cols[1:]:
            result[col] = pd.NA
    freq_cols = ["Customer Code", "最近8周订单数", "前8周订单数", "订单数变化", "频次变化率"]
    if not frequency_decline.empty:
        result = result.merge(frequency_decline[freq_cols], on="Customer Code", how="left")
    else:
        for col in freq_cols[1:]:
            result[col] = pd.NA
    interval_cols = [
        "Customer Code",
        "Typical Order Interval Days",
        "Typical Interval Source",
        "Average Order Interval Days",
        "Median Order Interval Days",
        "Recent Median Interval Days",
        "Interval Stability Score",
        "Interval Stability Status",
        "Expected Next Order Date",
        "Days Since Last Order",
        "Days Overdue",
        "Interval Ratio",
        "Interval Status",
        "Historical Order Count",
        "Recent 6 Months Order Count",
    ]
    if not interval_delay.empty:
        result = result.drop(columns=[col for col in interval_cols[1:] if col in result.columns], errors="ignore")
        result = result.merge(interval_delay[interval_cols], on="Customer Code", how="left")

    for column in interval_cols[1:]:
        if column in result.columns:
            result[column] = result[column].combine_first(profile.set_index("Customer Code")[column].reindex(result["Customer Code"]).reset_index(drop=True))
    result["未下单天数"] = pd.to_numeric(result["Days Since Last Order"], errors="coerce").fillna(0).clip(lower=0).astype(int)
    result["金额变化率"] = -pd.to_numeric(result["下降比例"], errors="coerce")
    result["频次变化率"] = pd.to_numeric(result["频次变化率"], errors="coerce")
    if not improving.empty:
        result = result.merge(improving[["Customer Code", "Improvement Type"]], on="Customer Code", how="left")
    else:
        result["Improvement Type"] = pd.NA
    result["Improvement Type"] = result["Improvement Type"].fillna("无")
    contribution_threshold = result["历史累计销售额"].quantile(0.20) if result["历史累计销售额"].notna().any() else 0.0
    result["_high_contribution"] = result["历史累计销售额"].ge(contribution_threshold)
    result["风险等级"] = result.apply(_priority_for_row, axis=1)
    result["Health Status"] = result.apply(lambda row: _health_status(row["风险等级"], row["Interval Status"]), axis=1)
    result["Trend Direction"] = result.apply(_trend_direction, axis=1)
    result["主要风险原因"] = result["风险类型"].str.split("；").str[0]
    result["_priority_order"] = result["风险等级"].map(PRIORITY_ORDER).fillna(9)
    result["_abc_order"] = result["ABC Class"].map(ABC_ORDER).fillna(9)
    result["_sort_impact"] = pd.to_numeric(result["未下单天数"], errors="coerce").fillna(0) + pd.to_numeric(result["绝对下降金额"], errors="coerce").fillna(0) / 1000
    ordered = result.sort_values(["_priority_order", "_abc_order", "历史累计销售额", "_sort_impact"], ascending=[True, True, False, False])
    return ordered[
        [
            "风险等级",
            "风险类型",
            "Customer Code",
            "Customer Name",
            "Customer Type",
            "ABC Class",
            "Health Status",
            "Trend Direction",
            "Improvement Type",
            "最近下单日期",
            "未下单天数",
            "Typical Order Interval Days",
            "Typical Interval Source",
            "Average Order Interval Days",
            "Median Order Interval Days",
            "Recent Median Interval Days",
            "Interval Stability Score",
            "Interval Stability Status",
            "Expected Next Order Date",
            "Days Since Last Order",
            "Days Overdue",
            "Interval Ratio",
            "Interval Status",
            "Historical Order Count",
            "Recent 6 Months Order Count",
            "最近4周销售额",
            "去年同期销售额",
            "前4周销售额",
            "绝对下降金额",
            "金额变化率",
            "最近8周订单数",
            "前8周订单数",
            "订单数变化",
            "频次变化率",
            "历史累计销售额",
            "最近一次订单金额",
            "历史平均订单金额",
            "主要风险原因",
        ]
    ].reset_index(drop=True)


def follow_up_customers(risk_customers: pd.DataFrame, dormant_lost_customers: pd.DataFrame | None = None, limit: int = 15) -> pd.DataFrame:
    if risk_customers is None or risk_customers.empty:
        return pd.DataFrame()
    result = risk_customers.copy()
    dormant_codes: set[str] = set()
    if dormant_lost_customers is not None and not dormant_lost_customers.empty:
        dormant_codes = set(dormant_lost_customers["Customer Code"].dropna().astype(str))
    result["_customer_code"] = result["Customer Code"].astype(str)
    result["_historical_orders"] = pd.to_numeric(result["Historical Order Count"], errors="coerce").fillna(0)
    result["_historical_sales"] = pd.to_numeric(result["历史累计销售额"], errors="coerce").fillna(0)
    result["_days_since"] = pd.to_numeric(result["Days Since Last Order"], errors="coerce").fillna(0).clip(lower=0)
    result["_typical_interval"] = pd.to_numeric(result["Typical Order Interval Days"], errors="coerce")
    result["_interval_ratio"] = pd.to_numeric(result["Interval Ratio"], errors="coerce")
    result["_value_decline_amount"] = pd.to_numeric(result["绝对下降金额"], errors="coerce").fillna(0)
    result["_value_decline"] = pd.to_numeric(result["金额变化率"], errors="coerce")
    result["_frequency_decline"] = pd.to_numeric(result["频次变化率"], errors="coerce")
    result["_recent_activity"] = result["_days_since"].le(CUSTOMER_ACTIONABLE_MAX_DAYS_SINCE_ORDER)

    base_mask = (
        result["_historical_orders"].ge(CUSTOMER_MIN_ORDERS_FOR_INTERVAL)
        & result["_typical_interval"].notna()
        & result["_typical_interval"].gt(0)
        & result["_days_since"].le(CUSTOMER_ACTIONABLE_MAX_DAYS_SINCE_ORDER)
        & result["_historical_sales"].ge(CUSTOMER_ACTIONABLE_MIN_HISTORICAL_SALES)
        & ~result["_customer_code"].isin(dormant_codes)
    )
    interval_candidate = result["_interval_ratio"].gt(CUSTOMER_ACTIONABLE_MIN_INTERVAL_RATIO) & result["_interval_ratio"].le(CUSTOMER_ACTIONABLE_MAX_INTERVAL_RATIO)
    value_candidate = result["_value_decline"].le(-CUSTOMER_VALUE_DECLINE_THRESHOLD) & result["_recent_activity"]
    frequency_candidate = result["_frequency_decline"].le(-CUSTOMER_FREQUENCY_DECLINE_THRESHOLD) & result["_recent_activity"]
    result = result[base_mask & (interval_candidate | value_candidate | frequency_candidate)].copy()
    if result.empty:
        return pd.DataFrame()

    result["_priority_order"] = result["风险等级"].map(PRIORITY_ORDER).fillna(9)
    result["_abc_order"] = result["ABC Class"].map(ABC_ORDER).fillna(9)
    result["_recoverable"] = 1
    result["_ratio_distance"] = (result["_interval_ratio"].fillna(CUSTOMER_ACTIONABLE_MIN_INTERVAL_RATIO) - 2.2).abs()
    result["_frequency_decline_abs"] = result["_frequency_decline"].fillna(0).abs()
    result = result.sort_values(
        [
            "_recoverable",
            "_priority_order",
            "_abc_order",
            "_historical_sales",
            "_ratio_distance",
            "_value_decline_amount",
            "_frequency_decline_abs",
            "_days_since",
        ],
        ascending=[False, True, True, False, True, False, False, False],
    )
    return result.head(limit).drop(
        columns=[
            "_customer_code",
            "_historical_orders",
            "_historical_sales",
            "_days_since",
            "_typical_interval",
            "_interval_ratio",
            "_value_decline_amount",
            "_value_decline",
            "_frequency_decline",
            "_recent_activity",
            "_priority_order",
            "_abc_order",
            "_recoverable",
            "_ratio_distance",
            "_frequency_decline_abs",
        ],
        errors="ignore",
    )


def build_customer_health(current_df: pd.DataFrame, history_df: pd.DataFrame) -> CustomerHealthResult:
    valid_current = _valid_customer_data(current_df)
    valid_history = _valid_customer_data(history_df)
    excluded = 0 if current_df is None or current_df.empty or "Customer Code" not in current_df.columns else int(current_df["Customer Code"].isna().sum())
    anchor = analysis_cutoff(valid_current)
    if anchor is None:
        empty_active = ActiveCustomerMetrics(pd.Timestamp.today().normalize(), 0, None, None, None, None)
        return CustomerHealthResult(empty_active, pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), excluded, False)

    active = active_customer_metrics(valid_history, anchor)
    profile, abc_fallback = _customer_profile(valid_history, anchor)
    new_customers = new_customer_table(valid_current, valid_history, anchor, profile)
    dormant_30, dormant_90 = dormant_customers(valid_history, anchor, profile)
    dormant_lost = dormant_or_lost_customers(valid_history, anchor, profile)
    value_decline = value_decline_customers(valid_history, anchor, profile)
    frequency_decline = frequency_decline_customers(valid_history, anchor, profile)
    interval_delay = interval_delay_customers(valid_history, anchor, profile)
    improving = improvement_customers(valid_history, anchor, profile)
    risk = merge_risk_customers(valid_history, anchor, dormant_30, dormant_90, value_decline, frequency_decline, interval_delay, improving, profile)
    follow_up = follow_up_customers(risk, dormant_lost)
    return CustomerHealthResult(
        active_metrics=active,
        new_customers=new_customers,
        dormant_30=dormant_30,
        dormant_90=dormant_90,
        dormant_lost_customers=dormant_lost,
        value_decline=value_decline,
        frequency_decline=frequency_decline,
        risk_customers=risk,
        follow_up=follow_up,
        improving_customers=improving,
        excluded_missing_customer_code=excluded,
        abc_fallback_used=abc_fallback,
    )
