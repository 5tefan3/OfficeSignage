"""When an item is shown: weekdays, a daily time window and a date range.

All fields are optional; an item without any of them is always shown.
Times use the server's clock, so screens agree even if a TV's clock is off."""
from __future__ import annotations

from datetime import datetime

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def has_schedule(item: dict) -> bool:
    return any(item.get(k) for k in ("days", "time_from", "time_to", "date_from", "date_to"))


def is_active(item: dict, now: datetime | None = None) -> bool:
    now = now or datetime.now()
    today = now.date().isoformat()
    if item.get("date_from") and today < item["date_from"]:
        return False
    if item.get("date_to") and today > item["date_to"]:
        return False

    start, end = item.get("time_from"), item.get("time_to")
    clock = now.strftime("%H:%M")
    day = now.isoweekday()
    if start and end and start > end:
        # Window crosses midnight (e.g. 22:00-06:00): the part after midnight
        # belongs to the previous day's schedule.
        if clock >= start:
            in_window = True
        elif clock < end:
            in_window = True
            day = (day - 2) % 7 + 1
        else:
            in_window = False
    else:
        in_window = (not start or clock >= start) and (not end or clock < end)
    if not in_window:
        return False

    days = item.get("days")
    return not days or str(day) in days


def describe(item: dict) -> str:
    """Short text like 'Mon-Fri 11:00-13:30' for the admin page."""
    parts = []
    days = item.get("days") or ""
    if days and len(days) < 7:
        nums = sorted(int(d) for d in days)
        if len(nums) > 2 and nums == list(range(nums[0], nums[-1] + 1)):
            parts.append(f"{DAY_NAMES[nums[0] - 1]}-{DAY_NAMES[nums[-1] - 1]}")
        else:
            parts.append(", ".join(DAY_NAMES[n - 1] for n in nums))
    if item.get("time_from") or item.get("time_to"):
        parts.append(f"{item.get('time_from') or '00:00'}-{item.get('time_to') or '24:00'}")
    if item.get("date_from") or item.get("date_to"):
        parts.append(f"{item.get('date_from') or '…'} to {item.get('date_to') or '…'}")
    return " ".join(parts)
