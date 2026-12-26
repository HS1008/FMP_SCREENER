"""Official monthly publication dates for Census macro series.

Each key is the reference month (first of the month). The value is the scheduled
release date for that print. Dates come from the Census Bureau 2026 economic
indicator calendar. A month with no official date falls back to the series
default lag. A delayed official date does not postpone the first check past
that default lag.
"""

from __future__ import annotations

from datetime import date, timedelta


def _ref(year: int, month: int) -> date:
    return date(year, month, 1)


def default_lag_release_date(reference_month: date, lag_days: int) -> date:
    """Default first check date: ``lag_days`` into the month after the reference month."""
    lag = max(int(lag_days), 1)
    if reference_month.month == 12:
        next_month = date(reference_month.year + 1, 1, 1)
    else:
        next_month = date(reference_month.year, reference_month.month + 1, 1)
    return next_month + timedelta(days=lag - 1)


# Advance Report on Durable Goods. NEWORDER is published with this release.
NEWORDER_RELEASES: dict[date, date] = {
    _ref(2025, 11): date(2026, 1, 26),
    _ref(2025, 12): date(2026, 2, 18),
    _ref(2026, 1): date(2026, 3, 13),
    _ref(2026, 2): date(2026, 4, 7),
    _ref(2026, 3): date(2026, 4, 29),
    _ref(2026, 4): date(2026, 5, 28),
    _ref(2026, 5): date(2026, 6, 25),
    _ref(2026, 6): date(2026, 7, 27),
    _ref(2026, 7): date(2026, 8, 26),
    _ref(2026, 8): date(2026, 9, 25),
    _ref(2026, 9): date(2026, 10, 27),
    _ref(2026, 10): date(2026, 11, 25),
    _ref(2026, 11): date(2026, 12, 23),
}

# New Residential Construction. PERMIT and HOUST share this release.
HOUSING_STARTS_RELEASES: dict[date, date] = {
    _ref(2025, 9): date(2026, 1, 9),
    _ref(2025, 10): date(2026, 1, 9),
    _ref(2025, 11): date(2026, 2, 18),
    _ref(2025, 12): date(2026, 2, 18),
    _ref(2026, 1): date(2026, 3, 12),
    _ref(2026, 2): date(2026, 4, 29),
    _ref(2026, 3): date(2026, 4, 29),
    _ref(2026, 4): date(2026, 5, 21),
    _ref(2026, 5): date(2026, 6, 16),
    _ref(2026, 6): date(2026, 7, 17),
    _ref(2026, 7): date(2026, 8, 18),
    _ref(2026, 8): date(2026, 9, 17),
    _ref(2026, 9): date(2026, 10, 20),
    _ref(2026, 10): date(2026, 11, 18),
    _ref(2026, 11): date(2026, 12, 17),
}

# New Residential Sales. HSN1F and MSACSR share this release.
NEW_HOME_SALES_RELEASES: dict[date, date] = {
    _ref(2025, 9): date(2026, 1, 13),
    _ref(2025, 10): date(2026, 1, 13),
    _ref(2025, 11): date(2026, 2, 20),
    _ref(2025, 12): date(2026, 2, 20),
    _ref(2026, 1): date(2026, 3, 19),
    _ref(2026, 2): date(2026, 5, 5),
    _ref(2026, 3): date(2026, 5, 5),
    _ref(2026, 4): date(2026, 5, 28),
    _ref(2026, 5): date(2026, 6, 24),
    _ref(2026, 6): date(2026, 7, 24),
    _ref(2026, 7): date(2026, 8, 25),
    _ref(2026, 8): date(2026, 9, 24),
    _ref(2026, 9): date(2026, 10, 27),
    _ref(2026, 10): date(2026, 11, 25),
    _ref(2026, 11): date(2026, 12, 23),
}

OFFICIAL_RELEASE_DATES: dict[str, dict[date, date]] = {
    "NEWORDER": NEWORDER_RELEASES,
    "PERMIT": HOUSING_STARTS_RELEASES,
    "HOUST": HOUSING_STARTS_RELEASES,
    "HSN1F": NEW_HOME_SALES_RELEASES,
    "MSACSR": NEW_HOME_SALES_RELEASES,
}


def official_release_date(series_id: str | None, reference_month: date) -> date | None:
    if not series_id:
        return None
    ref = date(reference_month.year, reference_month.month, 1)
    return OFFICIAL_RELEASE_DATES.get(series_id, {}).get(ref)


def monthly_check_date(
    series_id: str | None,
    reference_month: date,
    *,
    lag_days: int,
) -> date:
    """First day the reference month should be requested.

    Uses the official publication date when it is on or before the default lag.
    If the official date is later than the default lag, checking starts on the
    default lag date and continues every day until the print is stored.
    """
    default = default_lag_release_date(reference_month, lag_days)
    official = official_release_date(series_id, reference_month)
    if official is None:
        return default
    return official if official <= default else default
