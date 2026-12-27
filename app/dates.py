"""Dates the way the person types them: 27/12/2026, or a range such as 27/12/2026 to 31/12/2026. Days are UTC, which is Ghana time."""
import datetime
import re


def day(text):
    """A date from 27/12/2026 or 2026-12-27, or None."""
    t = str(text or "").strip()
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", t)
    try:
        return datetime.date(int(m[3]), int(m[2]), int(m[1])) if m else datetime.date.fromisoformat(t)
    except ValueError:
        return None


def span(text):
    """(first, last) from one date or two joined by "to" or "..", or None."""
    parts = [day(p) for p in re.split(r"\s+to\s+|\.\.", str(text or "").strip())]
    if len(parts) > 2 or None in parts or parts[-1] < parts[0]:
        return None
    return parts[0], parts[-1]


def key(first, last):
    """How a span travels in an address: 2026-12-27, or 2026-12-27..2026-12-31."""
    return first.isoformat() if first == last else f"{first.isoformat()}..{last.isoformat()}"


def show(text):
    """The same span the way the person writes it."""
    s = span(text)
    return "" if not s else f"{s[0]:%d/%m/%Y}" if s[0] == s[1] else f"{s[0]:%d/%m/%Y} to {s[1]:%d/%m/%Y}"


def ms(d):
    return int(datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc).timestamp() * 1000)


def window(first, last):
    """(start, end) in milliseconds: from the first day's midnight to the end of the last day."""
    return ms(first), ms(last + datetime.timedelta(days=1))
