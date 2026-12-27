"""Macro dashboard catalog, transforms, ranges, recession bands, and page charts."""

from __future__ import annotations

import json
import math
from datetime import date, timedelta
from pathlib import Path

from streamlit.testing.v1 import AppTest

from market_intelligence.analytics import series_metrics
from market_intelligence.catalog import CATALOG_BY_ID, MACRO_MAX_BACKFILL_SERIES, validate_metadata
from market_intelligence.components.market_chart import build_market_chart_payload, observation_day
from market_intelligence.components.tenor_chart import build_policy_rate_option
from market_intelligence.freshness import SERIES_POLICIES
from market_intelligence.macro_dashboard import (
    CHART_TITLES,
    CHARTS,
    DISPLAY_SCALE,
    GROUP_LABELS,
    GROUP_ORDER,
    chart_format,
    chart_unit,
    group_source_ids,
    history_window_bounds,
    policy_rate_frame,
    prepare_line_points,
    recession_intervals,
    rows_in_range,
    scale_level,
    selected_lines,
)
from market_intelligence.read_models import MACRO_HISTORY_LIMIT, MAX_HISTORY_ROWS
from market_intelligence.transforms import ann3m_pct, ann6m_pct, mom_pct, period_difference, qoq_annualized_pct, yoy_pct
from tests.mi_fixtures import official_metadata

ROOT = Path(__file__).resolve().parents[1]
NEW_SERIES = (
    "NFCI",
    "CUSR0000SASL2RS",
    "PERMIT",
    "NEWORDER",
    "AWHMAN",
    "CMRMT",
    "PCEC96",
    "W875RX1",
    "UEMPMED",
    "ISRATIO",
    "BUSLOANS",
    "DRBLACBS",
    "ULCNFB",
    "USREC",
    "TREAST",
    "WSHOMCB",
    "WSHOFADSL",
    "WLCFLPCL",
    "WRBWFRBL",
    "WCICL",
    "WDTGAL",
    "WLRRAL",
    "WCPIL",
    "WCSL",
    "TRMMEANCPIM159SFRBCLE",
    "PCETRIM12M159SFRBDAL",
    "CPIUFDSL",
    "CPIENGSL",
    "CUSR0000SACL1E",
    "CUSR0000SASLE",
    "DDURRG3M086SBEA",
    "DNDGRG3M086SBEA",
    "DSERRG3M086SBEA",
)


def _month(year: int, month: int, value: float) -> tuple[date, float]:
    return date(year, month, 1), value


def _monthly_levels() -> dict[date, float]:
    levels: dict[date, float] = {}
    value = 100.0
    year, month = 2022, 1
    for _ in range(30):
        levels[date(year, month, 1)] = value
        value *= 1.01
        month += 1
        if month == 13:
            month = 1
            year += 1
    return levels


def test_new_macro_series_match_official_metadata():
    for series_id in NEW_SERIES + ("DFEDTARL", "DFEDTARU"):
        spec = CATALOG_BY_ID[series_id]
        status, mismatches = validate_metadata(spec, official_metadata(series_id))
        assert status == "VALIDATED", (series_id, mismatches)
        assert series_id in SERIES_POLICIES
    assert CATALOG_BY_ID["ICSA"].category == "labor"
    assert CATALOG_BY_ID["UNRATE"].category == "labor"
    assert CATALOG_BY_ID["USREC"].category == "recession"
    assert "NFCI" in MACRO_MAX_BACKFILL_SERIES
    assert "USREC" in MACRO_MAX_BACKFILL_SERIES


def test_canonical_growth_formulas_use_calendar_lags():
    levels = _monthly_levels()
    at = date(2024, 6, 1)
    lag = date(2023, 6, 1)
    yoy = yoy_pct(levels, at)
    assert yoy.value == 100.0 * (levels[at] / levels[lag] - 1.0)
    three = ann3m_pct(levels, at)
    assert three.value == 100.0 * ((levels[at] / levels[date(2024, 3, 1)]) ** 4 - 1.0)
    six = ann6m_pct(levels, at)
    assert six.value == 100.0 * ((levels[at] / levels[date(2023, 12, 1)]) ** 2 - 1.0)
    missing = dict(levels)
    del missing[date(2023, 6, 1)]
    assert yoy_pct(missing, at).value is None
    quarterly = {date(2023, 1, 1): 100.0, date(2023, 4, 1): 101.0, date(2023, 7, 1): 102.0, date(2024, 1, 1): 104.0, date(2024, 4, 1): 105.0}
    qoq = qoq_annualized_pct(quarterly, date(2024, 4, 1))
    assert qoq.value == 100.0 * ((105.0 / 104.0) ** 4 - 1.0)
    assert qoq_annualized_pct(quarterly, date(2024, 1, 1)).value is None


def test_payroll_change_and_claims_average_do_not_invent_gaps():
    payroll = {date(2024, 1, 1): 155000.0, date(2024, 2, 1): 155180.0}
    change = period_difference(payroll, date(2024, 2, 1), 1, units="thousands")
    assert change.value == 180.0
    assert change.units == "thousands"
    rows = series_metrics(CATALOG_BY_ID["PAYEMS"], payroll, at=date(2024, 2, 1))
    mom = next(row for row in rows if row.metric_id == "PAYEMS.mom_change")
    assert mom.result.value == 180.0
    assert mom.result.units == "thousands"
    start = date(2024, 1, 6)
    claims = {start + timedelta(days=7 * i): 200000.0 + i * 1000 for i in range(6)}
    missing_week = dict(claims)
    del missing_week[start + timedelta(days=21)]
    del missing_week[start + timedelta(days=28)]
    at = start + timedelta(days=35)
    averaged = series_metrics(CATALOG_BY_ID["ICSA"], missing_week, at=at)
    avg = next(row for row in averaged if row.metric_id == "ICSA.avg_4w")
    assert avg.result.status == "GAP_IN_WINDOW"
    trailing = [missing_week[day] for day in sorted(missing_week) if day <= at][-4:]
    assert avg.result.value == sum(trailing) / 4
    assert len(missing_week) == 4


def test_core_capital_goods_orders_include_level_and_mom():
    chart = next(item for item in CHARTS["leading"] if item["title"] == "Core Capital Goods Orders")
    assert chart["modes"] == ("Level", "MoM", "YoY", "3M annualized", "6M annualized")
    assert chart["default"] == "YoY"
    assert selected_lines(chart, mode="Level") == [("NEWORDER", "Core capital goods", False)]
    assert selected_lines(chart, mode="MoM") == [("NEWORDER.mom_pct", "Core capital goods MoM", False)]
    assert chart_unit(chart, mode="Level") == "Millions of USD"
    assert chart_format(chart, mode="MoM") == "percent"
    assert "NEWORDER" in group_source_ids("leading")
    assert "NEWORDER.mom_pct" in group_source_ids("leading")
    spec = CATALOG_BY_ID["NEWORDER"]
    assert "mom_pct" in spec.transforms
    levels = {date(2026, 10, 1): 89396.0, date(2026, 11, 1): 88016.0}
    assert math.isclose(mom_pct(levels, date(2026, 11, 1)).value, 100.0 * (88016.0 / 89396.0 - 1.0))
    rows = series_metrics(spec, levels, at=date(2026, 11, 1))
    stored = next(row for row in rows if row.metric_id == "NEWORDER.mom_pct")
    assert stored.result.value == mom_pct(levels, date(2026, 11, 1)).value


def test_nonfarm_payrolls_include_the_employment_level():
    chart = next(item for item in CHARTS["labor"] if item["title"] == "Nonfarm Payrolls")
    assert chart["modes"] == ("Level", "Monthly change", "3-month average")
    assert chart["default"] == "Monthly change"
    assert selected_lines(chart, mode="Level") == [("PAYEMS", "Payroll level", False)]
    assert selected_lines(chart, mode="Monthly change") == [("PAYEMS.mom_change", "Monthly change", False)]
    assert selected_lines(chart, mode="3-month average") == [("PAYEMS.mom_change_ma3", "3-month average", False)]
    assert chart_unit(chart, mode="Level") == "Thousands of jobs"
    assert chart_format(chart, mode="Level") == "thousands"
    assert "PAYEMS" in group_source_ids("labor")
    assert "PAYEMS.mom_change" in group_source_ids("labor")


def test_loan_yoy_uses_the_monthly_calendar_lag():
    loans = {date(2024, month, 1): 1000.0 + month for month in range(1, 13)}
    loans[date(2025, 1, 1)] = 1120.0
    stored = series_metrics(CATALOG_BY_ID["BUSLOANS"], loans, at=date(2025, 1, 1))
    yoy = next(row for row in stored if row.metric_id == "BUSLOANS.yoy_pct")
    assert yoy.result.value == 100.0 * (1120.0 / 1001.0 - 1.0)
    assert CATALOG_BY_ID["BUSLOANS"].expected_frequency == "M"
    assert CATALOG_BY_ID["BUSLOANS"].expected_sa == "SA"


def test_liquidity_display_scale_is_one_conversion():
    assert scale_level("WALCL", 8_500_000) == 8.5
    assert DISPLAY_SCALE["WALCL"]["divisor"] == 1_000_000
    assert scale_level("WALCL", 8_500_000) != 8.5 / 1000
    assert scale_level("WRESBAL", 3_300_000) == 3300
    assert scale_level("WTREGEN", 700_000) == 700
    assert scale_level("RRPONTSYD", 450) == 450
    assert scale_level("M2SL", 21_000) == 21
    assert scale_level("M2SL", None) is None
    balance = next(chart for chart in CHARTS["fed"] if chart["title"] == "Federal Reserve Balance Sheet")
    assert chart_unit(balance) == "Millions of USD"
    assert balance["kind"] == "balance_sheet"
    assert [item[0] for item in balance["series"]][0] == "WALCL"
    assert "WRESBAL" not in {item[0] for item in balance["series"]}
    assert "RRPONTSYD" not in {item[0] for item in balance["series"]}
    m2 = next(chart for chart in CHARTS["fed"] if chart["title"] == "M2 Money Supply")
    assert chart_unit(m2, mode="Level") == "USD tn"
    assert chart_unit(m2, mode="YoY %") == "Percent"
    assert selected_lines(m2, mode="Level")[0][0] == "M2SL"
    assert selected_lines(m2, mode="YoY %")[0][0] == "M2SL.yoy_pct"


def test_recession_intervals_and_chart_payload():
    rows = [
        {"as_of": "2019-12-01", "value": 0},
        {"as_of": "2020-02-01", "value": 1},
        {"as_of": "2020-03-01", "value": 1},
        {"as_of": "2020-04-01", "value": 0},
        {"as_of": "2020-05-01", "value": 1},
        {"as_of": "2020-06-01", "value": None},
    ]
    intervals = recession_intervals(rows)
    assert intervals == [
        {"start": "2020-02-01", "end": "2020-03-01"},
        {"start": "2020-05-01", "end": "2020-05-01"},
    ]
    assert intervals[0]["start"] != "2020-01-01"
    points = [{"as_of": "2020-03-01", "value": 4.2}]
    payload = build_market_chart_payload(points, series_label="Unemployment rate", recession_bands=intervals, value_format="percent")
    assert payload["series"][0]["points"][0]["value"] == 4.2
    assert payload["recession_bands"] == intervals
    plain = build_market_chart_payload(points, series_label="Unemployment rate")
    assert "recession_bands" not in plain
    encoded = json.dumps(payload)
    assert "NaN" not in encoded and "Infinity" not in encoded
    assert observation_day("2020-03-01") == date(2020, 3, 1)


def test_subsection_date_window_is_an_inclusive_union():
    early = [{"as_of": "2000-01-01", "value": 1.0}, {"as_of": "2024-01-01", "value": 2.0}]
    later = [{"as_of": "2010-04-01", "value": 3.0}, {"as_of": "2024-06-01", "value": None}]
    start, end = history_window_bounds([early, later])
    assert start == date(2000, 1, 1)
    assert end == date(2024, 1, 1)
    kept = rows_in_range(early + later, start=date(2010, 4, 1), end=date(2010, 4, 1))
    assert [row["as_of"] for row in kept] == ["2010-04-01"]
    assert rows_in_range(early, start=date(2024, 2, 1), end=date(2024, 1, 1)) == []
    quarterly = [{"as_of": "2024-01-01", "value": 1.0}, {"as_of": "2024-04-01", "value": 1.1}]
    window = prepare_line_points(quarterly, start=date(2024, 1, 1), end=date(2024, 6, 1))
    assert [point["as_of"] for point in window] == ["2024-01-01", "2024-04-01"]
    assert all(math.isfinite(point["value"]) for point in window)


def test_policy_frame_does_not_paint_the_range_backward():
    lower = [{"as_of": "2008-12-16", "value": 0.0}, {"as_of": "2008-12-17", "value": 0.0}]
    upper = [{"as_of": "2008-12-16", "value": 0.25}, {"as_of": "2008-12-17", "value": 0.25}]
    effective = [{"as_of": "2008-12-01", "value": 0.5}, {"as_of": "2008-12-16", "value": 0.12}]
    frame = policy_rate_frame(lower, upper, effective, [], [], start=date(2008, 12, 1), end=date(2008, 12, 17))
    by_day = {row[0]: row[1] for row in frame["lower"]}
    assert by_day["2008-12-01"] is None
    assert by_day["2008-12-16"] == 0.0
    option = build_policy_rate_option(frame)
    assert option["chartKind"] == "policy_rates"
    assert option["yAxis"]["name"] == "Percent"
    encoded = json.dumps(option)
    assert "NaN" not in encoded


def test_macro_history_cap_covers_daily_fed_funds():
    assert MACRO_HISTORY_LIMIT >= 50000
    assert MACRO_HISTORY_LIMIT > MAX_HISTORY_ROWS


def test_macro_backfill_is_not_part_of_scheduled_refresh():
    from jobs.market_intelligence_refresh import build_parser, plan

    scheduled = plan(build_parser().parse_args(["--all-configured"]), {})
    names = {step["step"] for step in scheduled["steps"]}
    assert "fred_macro_backfill" not in names
    assert "fred_h41_backfill" not in names
    assert "fred_inflation_backfill" not in names
    assert "fred_macro_expansion_backfill" not in names
    assert "treasury_auctions_backfill" not in names
    assert "treasury_auctions" in names
    assert "fred_macro_coverage" not in names
    from market_intelligence.catalog import H41_WEDNESDAY_LEVEL_SERIES

    h41 = plan(build_parser().parse_args(["--fred-h41-backfill"]), {})
    h41_step = h41["steps"][0]
    assert h41_step["mode"] == "max"
    assert h41_step["series"] == list(H41_WEDNESDAY_LEVEL_SERIES)
    assert len(H41_WEDNESDAY_LEVEL_SERIES) == 11
    from market_intelligence.catalog import INFLATION_COMPONENT_SERIES

    inflation = plan(build_parser().parse_args(["--fred-inflation-backfill"]), {})
    inflation_step = inflation["steps"][0]
    assert inflation_step["mode"] == "max"
    assert inflation_step["series"] == list(INFLATION_COMPONENT_SERIES)
    assert "TRMMEANCPIM159SFRBCLE" in MACRO_MAX_BACKFILL_SERIES
    from market_intelligence.catalog import MACRO_EXPANSION_SERIES

    expansion = plan(build_parser().parse_args(["--fred-macro-expansion-backfill"]), {"FRED_API_KEY": "test"})
    expansion_step = expansion["steps"][0]
    assert expansion_step["step"] == "fred_macro_expansion_backfill"
    assert expansion_step["mode"] == "max"
    assert "U6RATE" in expansion_step["series"]
    assert "PAYEMS" in expansion_step["series"]
    auctions = plan(build_parser().parse_args(["--treasury-auctions-backfill"]), {})
    assert auctions["steps"][0]["step"] == "treasury_auctions_backfill"
    assert auctions["steps"][0]["mode"] == "max"
    assert "U6RATE" in MACRO_EXPANSION_SERIES
    assert "PCETRIM12M159SFRBDAL" in MACRO_MAX_BACKFILL_SERIES
    explicit = plan(build_parser().parse_args(["--fred-macro-backfill"]), {})
    step = explicit["steps"][0]
    assert step["mode"] == "max"
    assert step["series"] == list(MACRO_MAX_BACKFILL_SERIES)


def _texts(at: AppTest) -> str:
    chunks = []
    for widget in (*at.title, *at.subheader, *at.caption, *at.markdown, *at.info):
        chunks.append(str(widget.value))
    return "\n".join(chunks)


def _fake_observation_history(series_id):
    value = 1.0
    return [
        {"observation_date": date(2020, 1, 1), "value": 0.0 if series_id == "USREC" else value},
        {"observation_date": date(2020, 3, 1), "value": value},
        {"observation_date": date(2024, 6, 1), "value": value + 1},
    ]


def _fake_metric_history():
    return [
        {"as_of": date(1998, 1, 1), "value": 2.1},
        {"as_of": date(2020, 3, 1), "value": 2.5},
        {"as_of": date(2024, 6, 1), "value": 2.8},
    ]


def _fake_read(fn_name, *args, **kwargs):
    if fn_name == "observation_history":
        return _fake_observation_history(args[0])
    if fn_name == "metric_history":
        return _fake_metric_history()
    # The Macro page batches a whole group into one read per source kind.
    if fn_name == "observation_histories":
        return {series_id: _fake_observation_history(series_id) for series_id in args[0]}
    if fn_name == "metric_histories":
        return {metric_id: _fake_metric_history() for metric_id in args[0]}
    raise AssertionError(fn_name)


def _macro_page(monkeypatch, section: str) -> AppTest:
    monkeypatch.setattr("market_intelligence.ui.cached_read", _fake_read)
    at = AppTest.from_file(str(ROOT / "pages" / "11_Macro_Overview.py"), default_timeout=90)
    at.session_state["macro_section"] = section
    at.run()
    assert not at.exception, [item.value for item in at.exception]
    return at


def test_macro_page_renders_each_subsection(monkeypatch):
    for group in GROUP_ORDER:
        at = _macro_page(monkeypatch, GROUP_LABELS[group])
        assert at.title[0].value == "Macro & Liquidity"
        assert len(at.dataframe) == 0
        landed = _texts(at)
        assert "latest stored FRED vintage" in landed
        for title in CHART_TITLES[group]:
            assert title in landed, group
    leading = _macro_page(monkeypatch, "Leading indicators")
    assert "Conference Board" in _texts(leading)
    coincident = _macro_page(monkeypatch, "Coincident indicators")
    assert "proprietary coincident index" in _texts(coincident)


def test_policy_readout_uses_each_series_latest_print_and_leaves_gaps_blank():
    from market_intelligence.components.tenor_chart import policy_readout

    frame = policy_rate_frame(
        [{"as_of": date(2008, 12, 16), "value": 0.0}, {"as_of": date(2026, 9, 18), "value": 3.75}],
        [{"as_of": date(2008, 12, 16), "value": 0.25}, {"as_of": date(2026, 9, 18), "value": 4.0}],
        [{"as_of": date(2026, 10, 1), "value": 3.88}, {"as_of": date(2026, 10, 2), "value": 3.87}],
        [{"as_of": date(2018, 4, 3), "value": 1.8}],
        [],
        start=date(2000, 1, 1),
        end=date(2026, 10, 2),
    )
    readout = policy_readout(frame)
    by_label = {row["label"]: row for row in readout["rows"]}
    assert readout["date"] == "2026-10-02"
    assert by_label["Target lower"] == {"label": "Target lower", "date": "2026-09-18", "value": 3.75}
    assert by_label["Target upper"]["value"] == 4.0
    assert by_label["Effective Fed Funds"] == {
        "label": "Effective Fed Funds",
        "date": "2026-10-02",
        "value": 3.87,
    }
    assert by_label["SOFR"]["date"] == "2018-04-03"
    empty = policy_rate_frame([], [], [], [], [], start=date(2026, 1, 1), end=date(2026, 1, 31))
    blank = policy_readout(empty)
    assert blank["date"] is None
    assert all(row["value"] is None for row in blank["rows"])
    hovered = {item[0]: item[1] for item in frame["sofr"]}
    assert hovered.get("2026-10-02") is None


def test_fed_charts_share_one_window_and_keep_the_policy_default():
    from market_intelligence.history_range import align_range_selection, quick_range_bounds
    from market_intelligence.macro_dashboard import POLICY_RATES_DEFAULT_START
    from market_intelligence.macro_ui import fed_shared_observation_rows

    histories = {
        "DFF": [{"as_of": date(1954, 7, 1), "value": 1.0}, {"as_of": date(2026, 10, 2), "value": 3.87}],
        "DFEDTARL": [{"as_of": date(2008, 12, 16), "value": 0.0}],
        "DFEDTARU": [{"as_of": date(2008, 12, 16), "value": 0.25}],
        "SOFR": [{"as_of": date(2018, 4, 3), "value": 1.8}],
        "M2SL": [{"as_of": date(1959, 1, 1), "value": 286.6}, {"as_of": date(2026, 8, 1), "value": 23342.8}],
        "M2SL.yoy_pct": [{"as_of": date(1960, 1, 1), "value": 1.0}],
        "NFCI": [{"as_of": date(1971, 1, 8), "value": 0.1}, {"as_of": date(2026, 9, 25), "value": -0.5}],
        "WALCL": [{"as_of": date(2002, 12, 18), "value": 700000}],
    }
    start, end = history_window_bounds(fed_shared_observation_rows(histories))
    assert start == date(1954, 7, 1)
    assert end == date(2026, 10, 2)
    assert quick_range_bounds("Full range", earliest=start, latest=end) == (start, end)
    assert quick_range_bounds("1M", earliest=start, latest=end) == (date(2026, 9, 2), end)
    assert quick_range_bounds("YTD", earliest=start, latest=end) == (date(2026, 1, 1), end)
    assert quick_range_bounds("3Y", earliest=start, latest=end)[0] == date(2023, 10, 2)
    default = align_range_selection(
        earliest=start,
        latest=end,
        previous_span=None,
        current_from=None,
        current_to=None,
        default_start=POLICY_RATES_DEFAULT_START,
    )
    assert default == (date(2000, 1, 1), end)
    page = (ROOT / "market_intelligence" / "macro_ui.py").read_text(encoding="utf-8")
    assert page.count('key="macro_fed"') == 0
    assert "macro_fed_policy" in page
    assert "chart_ranges=False" in page


def test_fed_page_has_one_shared_date_window(monkeypatch):
    at = _macro_page(monkeypatch, "Fed")
    labels = [widget.label for widget in at.date_input]
    assert labels.count("From") == 1
    assert labels.count("To") == 1
    assert "Comparison date" not in labels
    names = [button.label for button in at.button]
    assert "Full range" in names
    assert "1Y" in names
    landed = _texts(at)
    assert "M2 Money Supply" in landed
    assert "Financial Conditions" in landed
    assert any(widget.label == "M2 Money Supply" for widget in at.pills)


def test_m2_window_keeps_history_that_starts_before_nfci():
    from market_intelligence.macro_ui import _chart_histories

    m2 = next(chart for chart in CHARTS["fed"] if chart["title"] == "M2 Money Supply")
    nfci = next(chart for chart in CHARTS["fed"] if chart["title"] == "Financial Conditions")
    histories = {
        "M2SL": [{"as_of": date(1959, 1, 1), "value": 1.0}, {"as_of": date(2026, 8, 1), "value": 2.0}],
        "M2SL.yoy_pct": [{"as_of": date(1960, 1, 1), "value": 1.0}],
        "NFCI": [{"as_of": date(1971, 1, 8), "value": 0.1}, {"as_of": date(2026, 9, 25), "value": -0.5}],
    }
    start, end = history_window_bounds(_chart_histories(m2, histories) + _chart_histories(nfci, histories))
    assert start == date(1959, 1, 1)
    assert end == date(2026, 9, 25)


def test_inflation_charts_use_yoy_rates_and_published_trimmed_means():
    from market_intelligence.catalog import INFLATION_COMPONENT_SERIES

    cpi = next(chart for chart in CHARTS["inflation"] if chart["title"] == "Headline, Core, and Trimmed Mean CPI")
    pce = next(chart for chart in CHARTS["inflation"] if chart["title"] == "Headline, Core, and Trimmed Mean PCE")
    cpi_parts = next(chart for chart in CHARTS["inflation"] if chart["title"] == "CPI Decomposition")
    pce_parts = next(chart for chart in CHARTS["inflation"] if chart["title"] == "PCE Decomposition")
    expectations = next(chart for chart in CHARTS["inflation"] if chart["title"] == "Market Inflation Expectations")
    assert [row[0] for row in cpi["series"]] == [
        "CPIAUCSL.yoy_pct",
        "CPILFESL.yoy_pct",
        "TRMMEANCPIM159SFRBCLE",
    ]
    assert [row[0] for row in pce["series"]] == [
        "PCEPI.yoy_pct",
        "PCEPILFE.yoy_pct",
        "PCETRIM12M159SFRBDAL",
    ]
    for series_id in ("TRMMEANCPIM159SFRBCLE", "PCETRIM12M159SFRBDAL"):
        spec = CATALOG_BY_ID[series_id]
        assert spec.transforms == ()
        assert spec.value_kind == "percent"
        assert spec.expected_sa == "SA"
        assert spec.expected_frequency == "M"
        assert series_id in INFLATION_COMPONENT_SERIES
    for forbidden in (
        "TRMMEANCPIM158SFRBCLE",
        "PCETRIM1M158SFRBDAL",
        "PCETRIM6M680SFRBDAL",
        "MEDCPIM158SFRBCLE",
    ):
        assert forbidden not in CATALOG_BY_ID
    assert all(row[0].endswith(".yoy_pct") for row in cpi_parts["series"])
    assert all(row[0].endswith(".yoy_pct") for row in pce_parts["series"])
    assert [row[1] for row in cpi_parts["series"]] == ["Food", "Energy", "Core goods", "Core services"]
    assert [row[1] for row in pce_parts["series"]] == ["Durable goods", "Nondurable goods", "Services"]
    assert "not contributions" in cpi_parts["caption"]
    assert "not contributions" in pce_parts["caption"]
    for series_id, _label, _scale in cpi_parts["series"] + pce_parts["series"]:
        spec = CATALOG_BY_ID[series_id.split(".", 1)[0]]
        assert spec.transforms == ("yoy_pct",)
        assert spec.value_kind == "index"
    assert [row[0] for row in expectations["series"]] == ["T5YIE", "T10YIE", "T5YIFR"]
    assert "liquidity premiums" in expectations["caption"]
    assert "survey" in expectations["caption"]
    assert selected_lines(cpi)[2][0] == "TRMMEANCPIM159SFRBCLE"
    assert selected_lines(cpi, chosen=["CPILFESL.yoy_pct"]) == [("CPILFESL.yoy_pct", "Core", False)]
    colored = build_market_chart_payload(
        series=[{"label": "Core", "points": [{"as_of": "2024-08-01", "value": 2.5}], "color_index": 1}],
        align_union=False,
    )
    assert colored["series"][0]["colorIndex"] == 1
    assert selected_lines(cpi, chosen=[]) == []
    levels = {date(2023, 8, 1): 100.0, date(2024, 8, 1): 103.0}
    assert math.isclose(yoy_pct(levels, date(2024, 8, 1)).value, 3.0)
    assert yoy_pct({date(2024, 8, 1): 103.0}, date(2024, 8, 1)).value is None
    monthly = [
        {"as_of": date(2024, 1, 1), "value": 2.0},
        {"as_of": date(2024, 8, 1), "value": None},
        {"as_of": date(2024, 9, 1), "value": 2.4},
    ]
    daily = [{"as_of": date(2024, 8, 2), "value": 2.31}]
    assert [point["as_of"] for point in prepare_line_points(monthly, start=date(2024, 3, 1), end=date(2024, 9, 1))] == [
        date(2024, 9, 1)
    ]
    assert prepare_line_points(daily, start=date(2024, 8, 1), end=date(2024, 8, 2))[0]["as_of"] == date(2024, 8, 2)
    assert prepare_line_points(monthly, start=date(2024, 8, 2), end=date(2024, 8, 2)) == []


def test_inflation_page_shares_one_window_and_keeps_an_empty_selection(monkeypatch):
    from market_intelligence.macro_ui import _slug

    at = _macro_page(monkeypatch, "Inflation")
    labels = [widget.label for widget in at.date_input]
    assert labels.count("From") == 1
    assert labels.count("To") == 1
    landed = _texts(at)
    assert "Headline, Core, and Trimmed Mean CPI" in landed
    assert "Headline, Core, and Trimmed Mean PCE" in landed
    assert "CPI Decomposition" in landed
    assert "PCE Decomposition" in landed
    assert "Market Inflation Expectations" in landed
    assert "CPI Short-Run Momentum" not in landed
    assert "PCE Short-Run Momentum" not in landed
    assert "Services Inflation ex Rent of Shelter" not in landed
    assert "liquidity premiums" in landed
    from_widget = next(widget for widget in at.date_input if widget.label == "From")
    assert from_widget.value == date(2000, 1, 1)
    assert "not contributions" in landed
    cpi_pills = next(widget for widget in at.pills if widget.label == "Headline, Core, and Trimmed Mean CPI")
    assert set(cpi_pills.value) == {"CPIAUCSL.yoy_pct", "CPILFESL.yoy_pct", "TRMMEANCPIM159SFRBCLE"}
    key = "macro_inflation_{0}_pills".format(_slug("CPI Decomposition"))
    at.session_state[key] = []
    at.run()
    assert not at.exception, [item.value for item in at.exception]
    cleared = _texts(at)
    assert "Select at least one series." in cleared
    assert "Headline, Core, and Trimmed Mean CPI" in cleared
    assert [widget.label for widget in at.date_input].count("From") == 1
    kept = next(widget for widget in at.pills if widget.label == "Headline, Core, and Trimmed Mean CPI")
    assert "TRMMEANCPIM159SFRBCLE" in set(kept.value)
    memory = "macro_inflation_{0}_memory".format(_slug("CPI Decomposition"))
    assert at.session_state[memory] == []


def test_series_toggle_memory_survives_when_the_widget_unmounts():
    at = AppTest.from_string(
        "\n".join(
            [
                "import streamlit as st",
                "from market_intelligence.history_range import series_toggles",
                "if st.session_state.get('show', True):",
                "    series_toggles([('a', 'A'), ('b', 'B')], key='demo', group_label='Demo')",
            ]
        )
    )
    at.run()
    assert not at.exception, [item.value for item in at.exception]
    assert set(at.pills[0].value) == {"a", "b"}
    at.session_state["demo_pills"] = []
    at.run()
    assert list(at.pills[0].value or []) == []
    assert at.session_state["demo_memory"] == []
    at.session_state["show"] = False
    at.run()
    assert at.pills == []
    assert at.session_state["demo_memory"] == []
    at.session_state["show"] = True
    at.run()
    assert not at.exception, [item.value for item in at.exception]
    assert list(at.pills[0].value or []) == []


def test_new_macro_sections_render_with_specified_defaults(monkeypatch):
    labor = _macro_page(monkeypatch, "Labor")
    labor_text = _texts(labor)
    for title in CHART_TITLES["labor"]:
        assert title in labor_text
    claims = next(widget for widget in labor.pills if widget.label == "Jobless Claims")
    assert set(claims.value) == {"ICSA", "CCSA"}
    payroll = next(widget for widget in labor.pills if widget.label == "Nonfarm Payrolls")
    assert payroll.value == "Monthly change"
    jolts = next(widget for widget in labor.pills if widget.label == "JOLTS Openings, Hires, and Quits")
    assert set(jolts.value) == {"JTSJOL", "JTSHIL", "JTSQUL"}
    unemployment = next(widget for widget in labor.pills if widget.label == "Unemployment Rate")
    assert set(unemployment.value) == {"UNRATE", "U6RATE"}
    labor_from = next(widget for widget in labor.date_input if widget.label == "From")
    assert labor_from.value == date(2000, 1, 1)
    assert [widget.label for widget in labor.date_input].count("From") == 1

    housing = _macro_page(monkeypatch, "Housing")
    housing_text = _texts(housing)
    for title in CHART_TITLES["housing"]:
        assert title in housing_text
    assert "does not publish a free structured historical API" in housing_text
    permits = next(widget for widget in housing.pills if widget.label == "Building Permits and Housing Starts")
    assert set(permits.value) == {"PERMIT", "HOUST"}

    growth = _macro_page(monkeypatch, "Growth & Consumer")
    growth_text = _texts(growth)
    for title in CHART_TITLES["growth"]:
        assert title in growth_text
    assert "withdrew redistribution" in growth_text
    assert "not substituted" in growth_text
    assert "Economic Growth" in growth_text
    assert "Business Cycle" in growth_text
    assert "Consumer" in growth_text

    fiscal = _macro_page(monkeypatch, "Fiscal")
    fiscal_text = _texts(fiscal)
    for title in CHART_TITLES["fiscal"]:
        assert title in fiscal_text
    assert "positive value is a deficit" in fiscal_text
    assert "Debt Held by the Public / GDP" in fiscal_text
    receipts = next(widget for widget in fiscal.pills if widget.label == "Federal Receipts and Outlays")
    assert set(receipts.value) == {"MTSR133FMS.sum_12m", "MTSO133FMS.sum_12m"}
    issuance = next(widget for widget in fiscal.pills if widget.label == "Treasury Issuance")
    assert set(issuance.value) == {"TREAS_GROSS_BILL", "TREAS_GROSS_NOTE", "TREAS_GROSS_BOND"}
    assert "Budget" in fiscal_text and "Debt Service" in fiscal_text and "Treasury Financing" in fiscal_text


def test_chart_frontend_does_not_request_market_data():
    chart_js = (ROOT / "market_intelligence" / "components" / "market_chart" / "frontend" / "chart.js").read_text(encoding="utf-8")
    tenor_js = (ROOT / "market_intelligence" / "components" / "tenor_chart" / "frontend" / "chart.js").read_text(encoding="utf-8")
    macro_ui = (ROOT / "market_intelligence" / "macro_ui.py").read_text(encoding="utf-8")
    for text in (chart_js, tenor_js, macro_ui):
        assert "fetch(" not in text
        assert "XMLHttpRequest" not in text
        assert "fred.stlouisfed.org" not in text
    assert "recession_bands" in chart_js or "recession" in chart_js
    assert "No network calls" in chart_js
    assert 'padStart(2, "0") + "/"' in chart_js
    assert "appendToBody = false" in tenor_js
    assert "policy-readout" in tenor_js
    assert 'chart.on("globalout"' in tenor_js
    assert "policyValueOnDay" in tenor_js
    assert "pointer-events:none" in tenor_js
