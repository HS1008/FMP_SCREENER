"""Source/series-specific publication freshness (versioned).

Compares a stored observation to the *expected latest published* observation,
not merely elapsed time since the economic reference date. Transport status is
never mixed into the observation timestamp: a successful fetch does not refresh
``observation_date``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Mapping

from market_intelligence.calendars import (
    CAL_EVERY_DAY,
    CAL_NYSE,
    CAL_US_FEDERAL,
    CAL_US_TREASURY,
    CAL_WEEKDAY,
    NY_TZ,
    is_session,
    last_completed_session,
    previous_session,
    sessions_between,
)
from market_intelligence.publication_calendar import monthly_check_date

FRESHNESS_POLICY_VERSION = "freshness_policy_v2"

LATEST_AVAILABLE = "LATEST_AVAILABLE"
AWAITING_RELEASE = "AWAITING_RELEASE"
INGESTION_OVERDUE = "INGESTION_OVERDUE"
STALE = "STALE"
CURRENT_TO_SOURCE = "CURRENT_TO_SOURCE"
STALE_INGESTION = "STALE_INGESTION"
STALE_UPSTREAM = "STALE_UPSTREAM"
HEALTHY_CURRENT = "HEALTHY_CURRENT"
HEALTHY_PUBLICATION_LAG = "HEALTHY_PUBLICATION_LAG"
ON_DEMAND = "ON_DEMAND"
MISSING = "MISSING"
INVALID_FUTURE = "INVALID_FUTURE"
TRANSPORT_FAILURE = "TRANSPORT_FAILURE"
UNKNOWN = "UNKNOWN"
NEVER_ATTEMPTED = "NEVER_ATTEMPTED"
RECENT_SUCCESS_HOURS = 36

# Backward-compatible alias used by older chips/tests. Means latest available only.
FRESH = LATEST_AVAILABLE

# Cadence-only fallback when no series policy is registered (conservative).
CADENCE_TOLERANCE = {
    "D": {"sessions": 1, "calendar": CAL_US_TREASURY},
    "W": {"days": 10},
    "BW": {"days": 18},
    "M": {"days": 45},
    "Q": {"days": 110},
    "SA": {"days": 200},
    "A": {"days": 400},
    "MIXED": {"days": 45},
    "ON_DEMAND": {"days": None},
    "INTRADAY": {"hours": 18},
}


@dataclass(frozen=True)
class FreshnessPolicy:
    calendar: str
    cadence: str
    typical_release: time | None = None
    timezone: str = "America/New_York"
    publication_guaranteed: bool = False
    overdue_sessions: int = 1
    stale_sessions: int = 3
    reference_lag_days: int = 0
    same_day_available: bool = False
    week_ending: str | None = None
    # For overnight reference rates: observation date trails the publish day by N sessions.
    observation_lag_sessions: int = 0
    notes: str = ""


def _daily_treasury() -> FreshnessPolicy:
    return FreshnessPolicy(
        calendar=CAL_US_TREASURY,
        cadence="D",
        typical_release=time(15, 30),
        publication_guaranteed=False,
        overdue_sessions=1,
        stale_sessions=3,
        same_day_available=True,
        notes="Treasury par yields: indicative quotations near 15:30 ET; not a guaranteed API publish time.",
    )


def _overnight_reference_rate(*, typical_release: time, notes: str) -> FreshnessPolicy:
    """Overnight money-market reference rates: observation date is T-1 vs publish day.

    SOFR / EFFR (and FRED DFF via H.15) publish the prior business day's rate on the
    next business morning/afternoon — never a same-calendar-day observation.
    """
    return FreshnessPolicy(
        calendar=CAL_US_FEDERAL,
        cadence="D",
        typical_release=typical_release,
        publication_guaranteed=False,
        overdue_sessions=1,
        stale_sessions=3,
        same_day_available=False,
        observation_lag_sessions=1,
        notes=notes,
    )


def _fred_macro_monthly(*, lag_days: int = 20) -> FreshnessPolicy:
    return FreshnessPolicy(
        calendar=CAL_US_FEDERAL,
        cadence="M",
        typical_release=time(8, 30),
        overdue_sessions=5,
        stale_sessions=45,
        reference_lag_days=lag_days,
        notes="Monthly reference period plus a later release. Lag is typical, not official.",
    )


def _fred_macro_quarterly() -> FreshnessPolicy:
    return FreshnessPolicy(
        calendar=CAL_US_FEDERAL,
        cadence="Q",
        typical_release=time(8, 30),
        overdue_sessions=10,
        stale_sessions=120,
        reference_lag_days=40,
        notes="Quarterly reference period plus a later vintage/release.",
    )


SERIES_POLICIES: dict[str, FreshnessPolicy] = {
    **{sid: _daily_treasury() for sid in (
        "DGS1MO", "DGS3MO", "DGS6MO", "DGS1", "DGS2", "DGS3", "DGS5", "DGS7", "DGS10", "DGS20", "DGS30",
        "DFII5", "DFII10", "DFII20", "DFII30",
        "UST_NOM_1M", "UST_NOM_1_5M", "UST_NOM_2M", "UST_NOM_3M", "UST_NOM_4M", "UST_NOM_6M",
        "UST_NOM_1Y", "UST_NOM_2Y", "UST_NOM_3Y", "UST_NOM_5Y", "UST_NOM_7Y", "UST_NOM_10Y",
        "UST_NOM_20Y", "UST_NOM_30Y",
        "UST_REAL_5Y", "UST_REAL_7Y", "UST_REAL_10Y", "UST_REAL_20Y", "UST_REAL_30Y",
    )},
    # Overnight reference rates: observation date is the prior business day; never same-day.
    # SOFR: NY Fed ~08:00 ET for prior session. DFF via FRED/H.15: ~16:15 ET for prior session.
    "SOFR": _overnight_reference_rate(
        typical_release=time(8, 0),
        notes="SOFR: NY Fed publishes prior business day's rate ~08:00 ET (T+1). Not same-day.",
    ),
    "DFF": _overnight_reference_rate(
        typical_release=time(16, 15),
        notes="EFFR/DFF: prior business day's effective rate; FRED/H.15 typically ~16:15 ET (T+1). Not same-day.",
    ),
    # Target range is the policy state in force on the observation date. It is not DFF and is not lagged one session.
    "DFEDTARL": FreshnessPolicy(
        calendar=CAL_US_FEDERAL,
        cadence="D",
        typical_release=time(16, 0),
        publication_guaranteed=False,
        overdue_sessions=1,
        stale_sessions=5,
        same_day_available=True,
        notes="FOMC federal funds target range lower limit. Held until changed. Not the effective funds rate (DFF).",
    ),
    "DFEDTARU": FreshnessPolicy(
        calendar=CAL_US_FEDERAL,
        cadence="D",
        typical_release=time(16, 0),
        publication_guaranteed=False,
        overdue_sessions=1,
        stale_sessions=5,
        same_day_available=True,
        notes="FOMC federal funds target range upper limit. Held until changed. Not the effective funds rate (DFF).",
    ),
    **{sid: FreshnessPolicy(calendar=CAL_NYSE, cadence="D", typical_release=time(16, 0), overdue_sessions=1, stale_sessions=3, same_day_available=True, notes="US equity/ETF last completed session.") for sid in (
        "SPY", "QQQ", "IWM", "DIA", "RSP",
        "XLK", "XLF", "XLE", "XLY", "XLP", "XLV", "XLI", "XLB", "XLU", "XLRE", "XLC", "SMH", "XSD",
        "VEA", "VGK", "EWJ", "VWO", "MCHI", "INDA", "EWZ",
        "equity_eod", "market_monitor_etfs", "precomputed_sector_bundles",
    )},
    "PAYEMS": _fred_macro_monthly(lag_days=10),
    "UNRATE": _fred_macro_monthly(lag_days=10),
    "CPIAUCSL": _fred_macro_monthly(lag_days=18),
    "CPILFESL": _fred_macro_monthly(lag_days=18),
    "TRMMEANCPIM159SFRBCLE": _fred_macro_monthly(lag_days=18),
    "CPIUFDSL": _fred_macro_monthly(lag_days=18),
    "CPIENGSL": _fred_macro_monthly(lag_days=18),
    "CUSR0000SACL1E": _fred_macro_monthly(lag_days=18),
    "CUSR0000SASLE": _fred_macro_monthly(lag_days=18),
    "PCEPI": _fred_macro_monthly(lag_days=35),
    "PCEPILFE": _fred_macro_monthly(lag_days=35),
    "PCETRIM12M159SFRBDAL": _fred_macro_monthly(lag_days=35),
    "DDURRG3M086SBEA": _fred_macro_monthly(lag_days=35),
    "DNDGRG3M086SBEA": _fred_macro_monthly(lag_days=35),
    "DSERRG3M086SBEA": _fred_macro_monthly(lag_days=35),
    "INDPRO": _fred_macro_monthly(lag_days=20),
    "RSAFS": _fred_macro_monthly(lag_days=18),
    "GDPC1": _fred_macro_quarterly(),
    "ICSA": FreshnessPolicy(calendar=CAL_US_FEDERAL, cadence="W", typical_release=time(8, 30), overdue_sessions=8, stale_sessions=21, week_ending="SAT", notes="Week-ending Saturday; typically published the following Thursday 8:30 ET."),
    "CCSA": FreshnessPolicy(calendar=CAL_US_FEDERAL, cadence="W", typical_release=time(8, 30), overdue_sessions=8, stale_sessions=21, week_ending="SAT", notes="Week-ending Saturday; typically published the following Thursday 8:30 ET."),
    "U6RATE": _fred_macro_monthly(lag_days=10),
    "JTSJOL": _fred_macro_monthly(lag_days=40),
    "JTSHIL": _fred_macro_monthly(lag_days=40),
    "JTSQUL": _fred_macro_monthly(lag_days=40),
    "UNEMPLOY": _fred_macro_monthly(lag_days=10),
    "CES0500000003": _fred_macro_monthly(lag_days=10),
    "MORTGAGE30US": FreshnessPolicy(calendar=CAL_US_FEDERAL, cadence="W", typical_release=time(12, 0), overdue_sessions=8, stale_sessions=21, week_ending="THU", notes="Freddie Mac weekly mortgage rate, typically Thursday."),
    "HOUST": FreshnessPolicy(
        calendar=CAL_US_FEDERAL,
        cadence="M",
        typical_release=time(8, 30),
        overdue_sessions=5,
        stale_sessions=45,
        reference_lag_days=20,
        notes="Census new residential construction. Check on the scheduled release date; if delayed, check every day after the 20-day default lag.",
    ),
    "HSN1F": FreshnessPolicy(
        calendar=CAL_US_FEDERAL,
        cadence="M",
        typical_release=time(10, 0),
        overdue_sessions=5,
        stale_sessions=45,
        reference_lag_days=28,
        notes="Census new residential sales. Check on the scheduled 10:00 ET release; if delayed, check every day after the 28-day default lag.",
    ),
    "MSACSR": FreshnessPolicy(
        calendar=CAL_US_FEDERAL,
        cadence="M",
        typical_release=time(10, 0),
        overdue_sessions=5,
        stale_sessions=45,
        reference_lag_days=28,
        notes="Census months' supply, released with new residential sales. Check on the scheduled 10:00 ET release; if delayed, check every day after the 28-day default lag.",
    ),
    "CSUSHPINSA": _fred_macro_monthly(lag_days=35),
    "DSPIC96": _fred_macro_monthly(lag_days=35),
    "PSAVERT": _fred_macro_monthly(lag_days=35),
    "DRCCLACBS": _fred_macro_quarterly(),
    "MTSDS133FMS": _fred_macro_monthly(lag_days=25),
    "MTSR133FMS": _fred_macro_monthly(lag_days=25),
    "MTSO133FMS": _fred_macro_monthly(lag_days=25),
    "FYGFGDQ188S": _fred_macro_quarterly(),
    "A091RC1Q027SBEA": _fred_macro_quarterly(),
    "FGRECPT": _fred_macro_quarterly(),
    "WALCL": FreshnessPolicy(calendar=CAL_US_FEDERAL, cadence="W", typical_release=time(16, 30), overdue_sessions=8, stale_sessions=21, week_ending="WED", notes="H.4.1 Wednesday level; typically published Thursday."),
    **{sid: FreshnessPolicy(calendar=CAL_US_FEDERAL, cadence="W", typical_release=time(16, 30), overdue_sessions=8, stale_sessions=21, week_ending="WED", notes="H.4.1 Wednesday level; typically published Thursday.") for sid in (
        "TREAST", "WSHOMCB", "WSHOFADSL", "WLCFLPCL", "WRBWFRBL", "WCICL", "WDTGAL", "WLRRAL", "WCPIL", "WCSL",
    )},
    "WTREGEN": FreshnessPolicy(calendar=CAL_US_FEDERAL, cadence="W", typical_release=time(16, 30), overdue_sessions=8, stale_sessions=21, week_ending="WED", notes="H.4.1 week average ending Wednesday."),
    "WRESBAL": FreshnessPolicy(calendar=CAL_US_FEDERAL, cadence="W", typical_release=time(16, 30), overdue_sessions=8, stale_sessions=21, week_ending="WED", notes="H.4.1 week average ending Wednesday."),
    "M2SL": _fred_macro_monthly(lag_days=32),
    "NFCI": FreshnessPolicy(calendar=CAL_US_FEDERAL, cadence="W", typical_release=time(8, 30), overdue_sessions=8, stale_sessions=21, week_ending="FRI", notes="Chicago Fed NFCI, week ending Friday. Typically updated mid-week."),
    "CUSR0000SASL2RS": _fred_macro_monthly(lag_days=18),
    "PERMIT": FreshnessPolicy(
        calendar=CAL_US_FEDERAL,
        cadence="M",
        typical_release=time(8, 30),
        overdue_sessions=5,
        stale_sessions=45,
        reference_lag_days=20,
        notes="Census building permits, released with new residential construction. Check on the scheduled release date; if delayed, check every day after the 20-day default lag.",
    ),
    "NEWORDER": FreshnessPolicy(
        calendar=CAL_US_FEDERAL,
        cadence="M",
        typical_release=time(8, 30),
        overdue_sessions=5,
        stale_sessions=45,
        reference_lag_days=28,
        notes="Census advance durable goods. Check on the scheduled release date; if delayed, check every day after the 28-day default lag.",
    ),
    "AWHMAN": _fred_macro_monthly(lag_days=10),
    "CMRMT": _fred_macro_monthly(lag_days=45),
    "PCEC96": _fred_macro_monthly(lag_days=35),
    "W875RX1": _fred_macro_monthly(lag_days=35),
    "UEMPMED": _fred_macro_monthly(lag_days=10),
    "ISRATIO": _fred_macro_monthly(lag_days=45),
    "BUSLOANS": FreshnessPolicy(calendar=CAL_US_FEDERAL, cadence="M", typical_release=time(16, 15), overdue_sessions=5, stale_sessions=45, reference_lag_days=25, notes="H.8 commercial and industrial loans. Monthly, seasonally adjusted. Typically released the following month."),
    "DRBLACBS": _fred_macro_quarterly(),
    "ULCNFB": _fred_macro_quarterly(),
    "USREC": _fred_macro_monthly(lag_days=40),
    **{sid: _daily_treasury() for sid in ("T5YIE", "T10YIE", "T5YIFR", "RRPONTSYD")},
    **{sid: FreshnessPolicy(calendar=CAL_US_TREASURY, cadence="D", typical_release=time(16, 0), overdue_sessions=2, stale_sessions=6, same_day_available=False, notes="ICE BofA OAS via FRED; often lags the cash session.") for sid in (
        "BAMLC0A0CM", "BAMLH0A0HYM2", "BAMLEMCBPIOAS", "BAMLC0A1CAAA", "BAMLC0A2CAA", "BAMLC0A3CA",
        "BAMLC0A4CBBB", "BAMLH0A1HYBB", "BAMLH0A2HYB", "BAMLH0A3HYC",
    )},
    "DCOILWTICO": FreshnessPolicy(calendar=CAL_US_FEDERAL, cadence="D", overdue_sessions=2, stale_sessions=6, notes="EIA WTI spot via FRED. Weekends and holidays are missing, not zero."),
    "DHHNGSP": FreshnessPolicy(calendar=CAL_US_FEDERAL, cadence="D", overdue_sessions=2, stale_sessions=6, notes="EIA Henry Hub spot via FRED. Weekends and holidays are missing, not zero."),
    "PCOPPUSDM": _fred_macro_monthly(lag_days=25),
}

SOURCE_DEFAULT_CALENDAR = {
    "TREASURY": CAL_US_TREASURY,
    "FRED": CAL_US_TREASURY,
    "FINRA_QUERY": CAL_NYSE,
    "EQUITY_EOD": CAL_NYSE,
    "FMP_LEGACY": CAL_NYSE,
    "YAHOO": CAL_NYSE,
    "YAHOO_VOL": CAL_NYSE,
    "IBKR": CAL_NYSE,
    "OPENBB_CBOE_OPTIONS": CAL_NYSE,
    "OPENBB_CBOE_VIX": CAL_NYSE,
    "IBKR_OPTIONS": CAL_NYSE,
    "IBKR_OPTIONS_STORAGE": CAL_NYSE,
    "MSRB_EMMA": CAL_US_FEDERAL,
    "IBKR_MUNICIPAL_BONDS": CAL_NYSE,
    "IBKR_CORPORATE_BONDS": CAL_NYSE,
    "CFTC_COT": CAL_US_FEDERAL,
    "EIA_ENERGY": CAL_US_FEDERAL,
    "YAHOO_FX": CAL_WEEKDAY,
    "YAHOO_FUTURES_PROXY": CAL_NYSE,
    "YAHOO_CRYPTO": CAL_EVERY_DAY,
}


def policy_for(*, series_id: str | None = None, source_id: str | None = None, cadence: str | None = None) -> FreshnessPolicy | None:
    if series_id and series_id in SERIES_POLICIES:
        return SERIES_POLICIES[series_id]
    if source_id and source_id in SOURCE_DEFAULT_CALENDAR:
        cal = SOURCE_DEFAULT_CALENDAR[source_id]
        freq = str(cadence or "D").upper()
        if source_id == "YAHOO_CRYPTO" and freq in {"D", "INTRADAY"}:
            return FreshnessPolicy(
                calendar=CAL_EVERY_DAY,
                cadence="D",
                typical_release=time(0, 0),
                overdue_sessions=3,
                stale_sessions=5,
                same_day_available=True,
                notes="Yahoo crypto daily bars use the provider UTC date, including weekends. Not an NYSE calendar.",
            )
        if source_id == "YAHOO_FX" and freq in {"D", "INTRADAY"}:
            return FreshnessPolicy(
                calendar=CAL_WEEKDAY,
                cadence="D",
                overdue_sessions=1,
                stale_sessions=3,
                same_day_available=True,
                notes="Yahoo FX daily observations. Saturday and Sunday are not expected sessions.",
            )
        if source_id == "YAHOO_FUTURES_PROXY" and freq in {"D", "INTRADAY"}:
            return FreshnessPolicy(
                calendar=CAL_NYSE,
                cadence="D",
                typical_release=time(16, 0),
                overdue_sessions=1,
                stale_sessions=3,
                same_day_available=True,
                notes="Yahoo futures-proxy daily bars. Not an official continuous settlement history.",
            )
        if freq in {"D", "INTRADAY"}:
            # Equity daily bars: expected observation is the last completed NYSE session.
            if cal == CAL_NYSE:
                same_day = source_id != "FINRA_QUERY"
                return FreshnessPolicy(
                    calendar=cal,
                    cadence=freq,
                    typical_release=time(18, 0) if source_id == "FINRA_QUERY" else time(16, 0),
                    overdue_sessions=1,
                    stale_sessions=3,
                    same_day_available=same_day,
                    notes="FINRA Query aggregates are T+1." if source_id == "FINRA_QUERY" else "US equity/ETF last completed session.",
                )
            return FreshnessPolicy(calendar=cal, cadence=freq, overdue_sessions=1, stale_sessions=3)
        if freq == "W" and source_id == "CFTC_COT":
            return FreshnessPolicy(
                calendar=CAL_US_FEDERAL,
                cadence="W",
                typical_release=time(15, 30),
                overdue_sessions=8,
                stale_sessions=21,
                week_ending="TUE",
                notes="COT as-of Tuesday; typically released Friday 15:30 ET.",
            )
        if freq == "W" and source_id == "EIA_ENERGY":
            return FreshnessPolicy(
                calendar=CAL_US_FEDERAL,
                cadence="W",
                typical_release=time(10, 30),
                overdue_sessions=8,
                stale_sessions=21,
                week_ending="FRI",
                notes="EIA weekly petroleum/gas publications; lag is typical, not official.",
            )
    return None


@dataclass(frozen=True)
class FreshnessAssessment:
    status: str
    tolerance_days: int | None
    age_days: int | None
    stale_after: date | None
    policy_version: str = FRESHNESS_POLICY_VERSION
    expected_latest: date | None = None
    transport_status: str | None = None
    reference_period: str | None = None
    release_time: str | None = None


def us_federal_holidays(year: int) -> set[date]:
    from market_intelligence.calendars import holiday_set

    return {d for d in holiday_set(CAL_US_FEDERAL, year) if d.year == year} | {
        d for d in holiday_set(CAL_US_FEDERAL, year + 1) if d.year == year
    } | {d for d in holiday_set(CAL_US_FEDERAL, year - 1) if d.year == year}


def is_business_day(d: date, calendar: str = CAL_US_FEDERAL) -> bool:
    return is_session(d, calendar)


def business_days_between(start: date, end: date, calendar: str = CAL_US_FEDERAL) -> int:
    return sessions_between(start, end, calendar)


def _add_months(year: int, month: int, delta: int) -> date:
    raw = month - 1 + delta
    return date(year + raw // 12, raw % 12 + 1, 1)


def expected_latest_published(
    *,
    policy: FreshnessPolicy,
    now: datetime,
    series_id: str | None = None,
) -> date:
    local = now.astimezone(NY_TZ) if now.tzinfo else now.replace(tzinfo=NY_TZ)
    today = local.date()
    if policy.cadence == "INTRADAY":
        return today if is_session(today, policy.calendar) else previous_session(today, policy.calendar)
    if policy.cadence == "D":
        close = policy.typical_release or time(16, 0)
        if policy.publication_guaranteed:
            return last_completed_session(local, policy.calendar, session_close=close)
        lag = max(int(policy.observation_lag_sessions or 0), 0)
        if lag >= 1:
            # Overnight T+1 rates: after release on session day D, expect prior session;
            # before release (or on non-session days), expect one additional session back.
            steps = lag
            if (not is_session(today, policy.calendar)) or local.timetz().replace(tzinfo=None) < close:
                steps += 1
            cursor = today
            for _ in range(steps):
                cursor = previous_session(cursor, policy.calendar)
            return cursor
        # Not a guaranteed publish time: after the typical window the previous
        # completed session is expected; before it, the session before that may
        # still be the latest *available* print.
        if policy.same_day_available and is_session(today, policy.calendar) and local.timetz().replace(tzinfo=None) >= close:
            return today
        return previous_session(today, policy.calendar)
    if policy.cadence == "W":
        return _expected_week_ending(policy=policy, local=local)
    if policy.cadence == "M":
        # Prefer the official publication date. The default lag is the fallback,
        # and it is also the latest day checking may start if a release is delayed.
        ref = _add_months(today.year, today.month, -1)
        lag = max(policy.reference_lag_days, 1)
        release_clock = policy.typical_release or time(0, 0)
        while True:
            release_on = monthly_check_date(series_id, ref, lag_days=lag)
            release_at = datetime.combine(release_on, release_clock, tzinfo=NY_TZ)
            if local >= release_at:
                return ref
            ref = _add_months(ref.year, ref.month, -1)
    if policy.cadence == "Q":
        q_month = ((today.month - 1) // 3) * 3 + 1
        ref = _add_months(today.year, q_month, -3)
        lag = max(policy.reference_lag_days, 1)
        while True:
            release_on = _add_months(ref.year, ref.month, 3) + timedelta(days=lag - 1)
            if today >= release_on:
                return ref
            ref = _add_months(ref.year, ref.month, -3)
    return previous_session(today, policy.calendar)


def _expected_week_ending(*, policy: FreshnessPolicy, local: datetime) -> date:
    """Week-ending observation date whose typical release has already occurred."""
    today = local.date()
    ending = (policy.week_ending or "MON").upper()
    weekday = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}.get(ending, 0)
    offset = (today.weekday() - weekday) % 7
    period_end = today - timedelta(days=offset)
    release = policy.typical_release or time(8, 30)
    if ending == "SAT":
        release_day = period_end + timedelta(days=5)
    elif ending == "WED":
        release_day = period_end + timedelta(days=1)
    elif ending == "TUE":
        release_day = period_end + timedelta(days=3)
    else:
        release_day = period_end
    release_at = datetime.combine(release_day, release, tzinfo=NY_TZ)
    if local < release_at:
        period_end = period_end - timedelta(days=7)
    return period_end


def assess_freshness(
    latest_observation: date | None,
    cadence: str | None = None,
    today: date | None = None,
    *,
    series_id: str | None = None,
    source_id: str | None = None,
    now: datetime | None = None,
    release_time: datetime | None = None,
    reference_period: str | None = None,
    transport_status: str | None = None,
    last_success_at: datetime | None = None,
    upstream_latest: date | None = None,
) -> FreshnessAssessment:
    transport = (transport_status or "").upper() or None
    clock = now
    if clock is None:
        if today is not None:
            clock = datetime.combine(today, time(23, 59), tzinfo=NY_TZ)
        else:
            clock = datetime.now(NY_TZ)
    eval_day = clock.astimezone(NY_TZ).date() if clock.tzinfo else clock.date()

    if transport in {"FAILED", "TRANSPORT_FAILED"} and latest_observation is None:
        return FreshnessAssessment(TRANSPORT_FAILURE, None, None, None, transport_status=transport)

    if latest_observation is None:
        return FreshnessAssessment(MISSING if series_id or source_id else UNKNOWN, None, None, None, transport_status=transport)

    if latest_observation > eval_day:
        age = (eval_day - latest_observation).days
        return FreshnessAssessment(
            INVALID_FUTURE,
            None,
            age,
            None,
            expected_latest=eval_day,
            transport_status=transport,
            reference_period=reference_period,
            release_time=release_time.isoformat() if release_time else None,
        )

    policy = policy_for(series_id=series_id, source_id=source_id, cadence=cadence)
    age = (eval_day - latest_observation).days
    if policy is None:
        rule = CADENCE_TOLERANCE.get(str(cadence or "").upper())
        if rule is None:
            return FreshnessAssessment(UNKNOWN, None, age, None, transport_status=transport)
        if "sessions" in rule:
            cal = str(rule.get("calendar") or CAL_US_TREASURY)
            expected = last_completed_session(clock, cal, session_close=time(16, 0))
            gap = sessions_between(latest_observation, expected, cal)
            tol = int(rule["sessions"])
            if latest_observation > expected:
                status = INVALID_FUTURE
            elif latest_observation == expected:
                status = LATEST_AVAILABLE
            elif gap <= 0:
                status = AWAITING_RELEASE
            elif gap <= tol:
                status = INGESTION_OVERDUE
            else:
                status = STALE
            return FreshnessAssessment(status, tol, age, expected, expected_latest=expected, transport_status=transport)
        if rule.get("hours") is not None:
            expected = eval_day
            status = LATEST_AVAILABLE if age <= 0 else (INGESTION_OVERDUE if age == 1 else STALE)
            return FreshnessAssessment(status, 1, age, expected, expected_latest=expected, transport_status=transport)
        tol_days = rule.get("days")
        if tol_days is None:
            return FreshnessAssessment(UNKNOWN, None, age, None, transport_status=transport)
        status = LATEST_AVAILABLE if age <= int(tol_days) else STALE
        return FreshnessAssessment(status, int(tol_days), age, latest_observation + timedelta(days=int(tol_days)), expected_latest=None, transport_status=transport)

    expected = expected_latest_published(policy=policy, now=clock, series_id=series_id)
    if latest_observation > expected and latest_observation <= eval_day:
        # Observation is newer than the conservative expected print (API appeared early).
        status = LATEST_AVAILABLE
        gap = 0
    elif latest_observation == expected:
        status = LATEST_AVAILABLE
        gap = 0
    else:
        gap = sessions_between(latest_observation, expected, policy.calendar) if policy.cadence in {"D", "INTRADAY"} else (expected - latest_observation).days
        if gap <= 0:
            status = AWAITING_RELEASE
        elif gap <= policy.overdue_sessions:
            status = INGESTION_OVERDUE
        elif gap <= policy.stale_sessions:
            status = STALE
        else:
            status = STALE
    if transport in {"FAILED", "TRANSPORT_FAILED"} and status != LATEST_AVAILABLE:
        # Keep observation freshness; callers also see transport separately.
        pass
    status = _classify_with_upstream(
        status,
        latest_observation=latest_observation,
        expected=expected,
        upstream_latest=upstream_latest,
        last_success_at=last_success_at,
        clock=clock,
        transport=transport,
        policy=policy,
    )
    return FreshnessAssessment(
        status,
        policy.overdue_sessions,
        age,
        expected,
        expected_latest=expected,
        transport_status=transport,
        reference_period=reference_period,
        release_time=release_time.isoformat() if release_time else None,
    )


def recent_success(last_success_at: datetime | None, clock: datetime) -> bool:
    if last_success_at is None:
        return False
    success = last_success_at if last_success_at.tzinfo else last_success_at.replace(tzinfo=NY_TZ)
    now = clock if clock.tzinfo else clock.replace(tzinfo=NY_TZ)
    delta = (now - success).total_seconds()
    return 0 <= delta <= RECENT_SUCCESS_HOURS * 3600


def _recent_success(last_success_at: datetime | None, clock: datetime) -> bool:
    return recent_success(last_success_at, clock)


def _classify_with_upstream(
    status: str,
    *,
    latest_observation: date,
    expected: date | None,
    upstream_latest: date | None,
    last_success_at: datetime | None,
    clock: datetime,
    transport: str | None,
    policy: FreshnessPolicy,
) -> str:
    """Separate publication lag from a failed ingest when the collector is current to the provider."""
    provider_latest = upstream_latest
    if provider_latest is None:
        # last_success alone does not prove the provider has nothing newer.
        # Weekly/monthly publication lag is modeled in expected_latest_published.
        return status
    if expected is not None and provider_latest < expected:
        if policy.cadence in {"D", "INTRADAY"}:
            upstream_gap = sessions_between(provider_latest, expected, policy.calendar)
        else:
            upstream_gap = (expected - provider_latest).days
        # A coverage payload from a historical as-of ingest is not a live probe.
        if upstream_gap > policy.stale_sessions:
            return status
    if latest_observation < provider_latest:
        return STALE_INGESTION
    if latest_observation == provider_latest:
        if status in {LATEST_AVAILABLE, AWAITING_RELEASE}:
            return status
        if expected is not None and latest_observation < expected:
            return STALE_UPSTREAM if not _recent_success(last_success_at, clock) and transport != "OK" else CURRENT_TO_SOURCE
        return CURRENT_TO_SOURCE if status in {STALE, INGESTION_OVERDUE} else status
    return status


def provider_latest_from_coverage(coverage: Any) -> date | None:
    """Read the provider's latest print from a freshness coverage payload."""
    if coverage is None:
        return None
    payload = coverage
    if isinstance(coverage, str):
        try:
            payload = json.loads(coverage)
        except ValueError:
            return None
    if not isinstance(payload, Mapping):
        return None
    raw = payload.get("provider_latest_observation_date") or payload.get("upstream_latest")
    if raw is None:
        return None
    text = str(raw).strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def health_label(status: str | None) -> str:
    """Data Health vocabulary that separates publication lag from a missed ingest."""
    key = str(status or "").upper()
    mapping = {
        LATEST_AVAILABLE: HEALTHY_CURRENT,
        FRESH: HEALTHY_CURRENT,
        "CURRENT": HEALTHY_CURRENT,
        "OK": HEALTHY_CURRENT,
        CURRENT_TO_SOURCE: HEALTHY_PUBLICATION_LAG,
        AWAITING_RELEASE: HEALTHY_PUBLICATION_LAG,
        STALE_UPSTREAM: HEALTHY_PUBLICATION_LAG,
        STALE_INGESTION: STALE_INGESTION,
        INGESTION_OVERDUE: STALE_INGESTION,
        STALE: STALE,
        ON_DEMAND: ON_DEMAND,
        TRANSPORT_FAILURE: "FAILED",
        MISSING: MISSING,
        UNKNOWN: UNKNOWN,
    }
    return mapping.get(key, key or UNKNOWN)


def is_current_status(status: str | None) -> bool:
    return str(status or "").upper() in {
        LATEST_AVAILABLE,
        FRESH,
        "CURRENT",
        "OK",
        AWAITING_RELEASE,
        CURRENT_TO_SOURCE,
        ON_DEMAND,
        HEALTHY_CURRENT,
        HEALTHY_PUBLICATION_LAG,
        STALE_UPSTREAM,
    }


__all__ = [
    "AWAITING_RELEASE",
    "CADENCE_TOLERANCE",
    "CURRENT_TO_SOURCE",
    "FRESH",
    "HEALTHY_CURRENT",
    "HEALTHY_PUBLICATION_LAG",
    "ON_DEMAND",
    "STALE_INGESTION",
    "STALE_UPSTREAM",
    "FRESHNESS_POLICY_VERSION",
    "FreshnessAssessment",
    "FreshnessPolicy",
    "INGESTION_OVERDUE",
    "INVALID_FUTURE",
    "LATEST_AVAILABLE",
    "MISSING",
    "NEVER_ATTEMPTED",
    "SERIES_POLICIES",
    "STALE",
    "TRANSPORT_FAILURE",
    "UNKNOWN",
    "assess_freshness",
    "business_days_between",
    "expected_latest_published",
    "health_label",
    "is_business_day",
    "is_current_status",
    "policy_for",
    "provider_latest_from_coverage",
    "recent_success",
    "us_federal_holidays",
]
