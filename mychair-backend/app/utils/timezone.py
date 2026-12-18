from datetime import date, datetime, time, timedelta, timezone
from typing import Optional, Tuple, Union
from zoneinfo import ZoneInfo

KOLKATA_TZ = ZoneInfo("Asia/Kolkata")
BUSINESS_TIMEZONE_NAME = "Asia/Kolkata"


def resolve_business_tz(tz_name: Optional[str] = None) -> ZoneInfo:
    """Resolve configured timezone, standardizing empty/UTC defaults to Asia/Kolkata."""
    cleaned = (tz_name or "").strip()
    if not cleaned or cleaned.upper() == "UTC":
        return KOLKATA_TZ
    try:
        return ZoneInfo(cleaned)
    except Exception:
        return KOLKATA_TZ


def now_utc() -> datetime:
    """Returns current datetime in UTC, aware."""
    return datetime.now(timezone.utc)


def now_ist() -> datetime:
    """Returns current datetime in Asia/Kolkata, aware."""
    return now_utc().astimezone(KOLKATA_TZ)


def make_aware(dt: datetime) -> datetime:
    """Converts a naive datetime to aware UTC datetime."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_ist(dt: datetime) -> datetime:
    """Converts any datetime (naive or aware) to aware Asia/Kolkata datetime."""
    return make_aware(dt).astimezone(KOLKATA_TZ)


def ist_to_utc(dt: datetime) -> datetime:
    """Converts an IST datetime (naive or aware) to aware UTC datetime."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=KOLKATA_TZ).astimezone(timezone.utc)
    return dt.astimezone(timezone.utc)


def today_ist_str() -> str:
    """Returns today's date in Asia/Kolkata in YYYY-MM-DD format."""
    return now_ist().strftime("%Y-%m-%d")


def yesterday_ist_str() -> str:
    """Returns yesterday's date in Asia/Kolkata in YYYY-MM-DD format."""
    return (now_ist() - timedelta(days=1)).strftime("%Y-%m-%d")


def combine_ist_datetime(date_str: str, time_str: str) -> datetime:
    """
    Combines YYYY-MM-DD and HH:MM into an aware Asia/Kolkata datetime.
    Supports HH:MM or HH:MM:SS.
    """
    date_parts = [int(p) for p in date_str.split("-")]
    time_parts = [int(p) for p in time_str.split(":")]
    return datetime(
        year=date_parts[0],
        month=date_parts[1],
        day=date_parts[2],
        hour=time_parts[0],
        minute=time_parts[1],
        second=time_parts[2] if len(time_parts) > 2 else 0,
        microsecond=0,
        tzinfo=KOLKATA_TZ,
    )


def to_utc_iso(dt: datetime) -> str:
    """Returns ISO format UTC representation of the datetime."""
    return make_aware(dt).isoformat()


def optional_to_utc_iso(dt: Optional[datetime]) -> Optional[str]:
    """Safely serialize an optional datetime to timezone-aware UTC ISO-8601."""
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return to_utc_iso(dt)
    return str(dt)


def _coerce_ist_date(value: Union[date, datetime, str]) -> date:
    if isinstance(value, datetime):
        return to_ist(value).date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if len(text) == 10 and "-" in text:
        return date.fromisoformat(text)
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.date()
    return to_ist(parsed).date()


def ist_day_bounds_utc(
    value: Union[date, datetime, str],
    tz: Optional[ZoneInfo] = None,
) -> Tuple[datetime, datetime]:
    """Return [start_utc, next_day_start_utc) boundaries for an IST calendar day."""
    target_tz = tz or KOLKATA_TZ
    day = _coerce_ist_date(value)
    start_local = datetime.combine(day, time.min, tzinfo=target_tz)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def ist_day_range_utc(
    value: Union[date, datetime, str],
    tz: Optional[ZoneInfo] = None,
) -> Tuple[datetime, datetime]:
    """Return inclusive [00:00:00 IST, 23:59:59.999999 IST] bounds converted to UTC."""
    target_tz = tz or KOLKATA_TZ
    day = _coerce_ist_date(value)
    start_local = datetime.combine(day, time.min, tzinfo=target_tz)
    end_local = datetime.combine(day, time.max, tzinfo=target_tz)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def ist_month_bounds_utc(
    year: int,
    month: int,
    tz: Optional[ZoneInfo] = None,
) -> Tuple[datetime, datetime]:
    """Return [month_start_utc, next_month_start_utc) for an IST calendar month."""
    target_tz = tz or KOLKATA_TZ
    start_local = datetime(year, month, 1, 0, 0, 0, tzinfo=target_tz)
    if month == 12:
        end_local = datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=target_tz)
    else:
        end_local = datetime(year, month + 1, 1, 0, 0, 0, tzinfo=target_tz)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def ist_week_bounds_utc(
    ref_date: Optional[date] = None,
    tz: Optional[ZoneInfo] = None,
) -> Tuple[datetime, datetime]:
    """Return [Monday 00:00 IST, next Monday 00:00 IST) converted to UTC."""
    target_tz = tz or KOLKATA_TZ
    today = ref_date or datetime.now(target_tz).date()
    monday = today - timedelta(days=today.weekday())
    start_local = datetime.combine(monday, time.min, tzinfo=target_tz)
    end_local = start_local + timedelta(days=7)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def parse_ist_date_bound(
    value: str,
    *,
    end_of_day: bool = False,
    tz: Optional[ZoneInfo] = None,
) -> datetime:
    """
    Parse a date (YYYY-MM-DD) or ISO timestamp into an aware UTC datetime.
    Date-only strings are anchored to Asia/Kolkata start/end of day.
    """
    target_tz = tz or KOLKATA_TZ
    text = value.strip()
    if len(text) == 10 and "T" not in text:
        day = date.fromisoformat(text)
        local_dt = datetime.combine(day, time.max if end_of_day else time.min, tzinfo=target_tz)
        return local_dt.astimezone(timezone.utc)
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=target_tz)
    return parsed.astimezone(timezone.utc)


def format_ist_date(dt: datetime) -> str:
    """Format any datetime into DD-MM-YYYY in Asia/Kolkata."""
    return to_ist(dt).strftime("%d-%m-%Y")


def format_ist_time(dt: datetime) -> str:
    """Format any datetime into HH:MM AM/PM in Asia/Kolkata."""
    return to_ist(dt).strftime("%I:%M %p")


def format_ist_datetime(dt: datetime) -> str:
    """Format any datetime into DD-MM-YYYY HH:MM AM/PM in Asia/Kolkata."""
    return to_ist(dt).strftime("%d-%m-%Y %I:%M %p")
