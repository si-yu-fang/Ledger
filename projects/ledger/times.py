from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

MINUTE = "%Y-%m-%dT%H:%M"


def wall(moment, zone):
    return moment.astimezone(ZoneInfo(zone)).strftime(MINUTE)


def to_utc(local, zone):
    exact = datetime.fromisoformat(local).replace(tzinfo=timezone.utc)
    want = moment = exact.replace(second=0, microsecond=0)
    for _ in range(2):
        shown = datetime.strptime(wall(moment, zone), MINUTE).replace(tzinfo=timezone.utc)
        moment += want - shown
    return moment + (exact - want)


def offset(local, zone):
    minutes = round((datetime.fromisoformat(local).replace(tzinfo=timezone.utc) - to_utc(local, zone)) / timedelta(minutes=1))
    return f"{'-' if minutes < 0 else '+'}{abs(minutes) // 60:02}:{abs(minutes) % 60:02}"


def days_ago(date, now=None):
    now = now or datetime.now(timezone.utc)
    return (now - datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc)) / timedelta(days=1)
