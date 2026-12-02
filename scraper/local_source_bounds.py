"""Pure date bounds for an explicitly selected published county index."""
from datetime import date, datetime, timedelta, timezone
import re

# Conservative availability-lag guard, not a capture freshness allowance.
# A recently captured manifest still independently expires after 24 hours.
MAX_AVAILABILITY_LAG_DAYS = 31


def resolve_local_source_bounds(end_date, lookback_days, now_utc=None):
    """Return ISO bounds, start=end-lookback (91 inclusive days for 90).

    The caller explicitly selects the index's available end date; this helper
    never discovers or guesses it. The clock must be UTC-aware. All invalid
    inputs fail with a generic error without echoing source data.
    """
    try:
        if not isinstance(end_date, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', end_date):
            raise ValueError
        if type(lookback_days) is not int or not 1 <= lookback_days <= 90:
            raise ValueError
        now = datetime.now(timezone.utc) if now_utc is None else now_utc
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() != timedelta(0):
            raise ValueError
        end = date.fromisoformat(end_date)
        if not 0 <= (now.date() - end).days <= MAX_AVAILABILITY_LAG_DAYS:
            raise ValueError
        return (end - timedelta(days=lookback_days)).isoformat(), end.isoformat()
    except (ValueError, TypeError, OverflowError):
        raise ValueError('Invalid local source bounds') from None
