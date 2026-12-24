"""One blueprint per section: codes, leagues, games, imports."""
import datetime
import time


def now_ms():
    return int(time.time() * 1000)


def back_to(target, default):
    """Where to return after a form: only a path inside this app, never another site."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return default


def num(args, key, default):
    try:
        v = args.get(key)
        return float(v) if v not in (None, "") else default
    except ValueError:
        return default


def day_range(args, default_days=2):
    """(start date, end date, start ms, end ms) from ?date=YYYY-MM-DD or ?start=YYYY-MM-DD&end=YYYY-MM-DD, in UTC (Ghana time).
    The end date is included. Defaults to today and the next default_days days."""
    today = datetime.datetime.now(datetime.timezone.utc).date()

    def parse(key, default):
        try:
            return datetime.date.fromisoformat(args.get(key) or "")
        except ValueError:
            return default

    single = parse("date", None)
    if single is not None and not (args.get("start") or args.get("end")):
        start = end = single
    else:
        start = parse("start", today)
        end = parse("end", start + datetime.timedelta(days=default_days))
    if end < start:
        start, end = end, start
    to_ms = lambda d: int(datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc).timestamp() * 1000)
    return start, end, to_ms(start), to_ms(end + datetime.timedelta(days=1))


def weekend_bounds(today=None):
    """(Saturday, Sunday) for the upcoming weekend, or (today, Sunday) if already on Saturday/Sunday."""
    t = today or datetime.datetime.now(datetime.timezone.utc).date()
    wd = t.weekday()  # Mon=0 .. Sun=6
    if wd <= 4:
        sat = t + datetime.timedelta(days=5 - wd)
        sun = sat + datetime.timedelta(days=1)
    elif wd == 5:
        sat, sun = t, t + datetime.timedelta(days=1)
    else:
        sat, sun = t, t
    return sat, sun


def date_presets(today=None):
    """Quick date-range presets [(key, label, start_iso, end_iso), ...] in UTC."""
    t = today or datetime.datetime.now(datetime.timezone.utc).date()
    sat, sun = weekend_bounds(t)
    return [
        ("today", "Today", t.isoformat(), t.isoformat()),
        ("tomorrow", "Tomorrow", (t + datetime.timedelta(days=1)).isoformat(), (t + datetime.timedelta(days=1)).isoformat()),
        ("weekend", "Weekend", sat.isoformat(), sun.isoformat()),
        ("3d", "Next 3 days", t.isoformat(), (t + datetime.timedelta(days=2)).isoformat()),
        ("7d", "Next 7 days", t.isoformat(), (t + datetime.timedelta(days=6)).isoformat()),
    ]
