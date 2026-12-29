from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

MINUTE = "%Y-%m-%dT%H:%M"


def wall(moment, zone):
    return moment.astimezone(ZoneInfo(zone)).strftime(MINUTE)


def to_utc(local, zone):
    want = datetime.strptime(local, MINUTE).replace(tzinfo=timezone.utc)
    moment = want
    for _ in range(2):
        shown = datetime.strptime(wall(moment, zone), MINUTE).replace(tzinfo=timezone.utc)
        moment += want - shown
    return moment


def days_ago(date, now=None):
    now = now or datetime.now(timezone.utc)
    return (now - datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc)) / timedelta(days=1)
