import asyncio
import hashlib
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock
from zoneinfo import ZoneInfo

from . import drive
from .mail import setting

log = logging.getLogger("uvicorn.error")
READ_AT = "22:00 Europe/Copenhagen"
MAX_PHOTO = 4_000_000
MAX_STORED = 500_000_000
WAIT_SECONDS = 45
NIGHT_SECONDS = 180
CHECK_SECONDS = 15
reader_lock = Lock()
recent = {}
state = {"asked": 0, "child": None, "stopping": False, "drive_failed": False, "backup_failed": False}


def database():
    return Path(os.environ.get("DATA_DIR") or Path(__file__).resolve().parent / ".runtime") / "ledger.duckdb"


def path_of(name):
    return database().parent / "receipts" / name


def at_once():
    return setting("READ_AT") == "now"


def plan():
    for text in (setting("READ_AT"), READ_AT):
        clock, _, zone = text.partition(" ")
        try:
            hour, minute = map(int, clock.split(":"))
            return datetime(2000, 1, 1, hour, minute).time(), ZoneInfo(zone.strip() or READ_AT.partition(" ")[2])
        except Exception:
            continue


def due(now=None):
    if at_once():
        return 2**62
    clock, zone = plan()
    here = datetime.fromtimestamp(now or time.time(), zone)
    last = datetime.combine(here.date(), clock, zone)
    if last > here:
        last = datetime.combine(here.date() - timedelta(days=1), clock, zone)
    return max(int(last.timestamp() * 1000), state["asked"])


def run_reader(photo, seconds=WAIT_SECONDS):
    key = hashlib.sha256(photo).digest()
    if key in recent:
        return recent[key]
    root = Path(__file__).resolve().parents[2]
    with subprocess.Popen(
            [sys.executable, "-m", f"{__package__}.receipt"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=root,
            env={"PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "MALLOC_ARENA_MAX": "2"}) as child:
        state["child"] = child
        try:
            out, problems = child.communicate(photo, timeout=seconds)
        finally:
            state["child"] = None
            child.kill()
    if child.returncode:
        raise RuntimeError(problems.decode(errors="replace").strip().rpartition("\n")[2])
    if len(recent) > 7:
        recent.pop(next(iter(recent)))
    recent[key] = json.loads(out)
    return recent[key]


def keep(sql, book_id, entry_id, photo, email):
    folder = path_of("")
    folder.mkdir(parents=True, exist_ok=True)
    if sum(f.stat().st_size for f in folder.iterdir()) + len(photo) > MAX_STORED:
        return False
    forget(sql, book_id, entry_id)
    name = f"{uuid.uuid4()}.jpg"
    path_of(name).write_bytes(photo)
    sql("insert into receipts (book_id, id, photo, state, added_at, updated_by) values ($1, $2, $3, 'waiting', $4, $5)",
        book_id, entry_id, name, int(time.time() * 1000), email)
    return True


def forget(sql, book_id, entry_id):
    for row in sql("delete from receipts where book_id = $1 and id = $2 returning photo", book_id, entry_id):
        path_of(row["photo"]).unlink(missing_ok=True)


def load(sql, book_id, entry_id):
    row = next(iter(sql("select photo, drive_id from receipts where book_id = $1 and id = $2", book_id, entry_id)), None)
    return row and (path_of(row["photo"]), row["drive_id"])


def read_next(store):
    with store.work() as sql:
        row = next(iter(sql("select photo from receipts where state = 'waiting' and added_at <= $1 order by added_at limit 1", due())), None)
    if not row:
        return False
    found = {}
    try:
        with reader_lock:
            found = run_reader(path_of(row["photo"]).read_bytes(), NIGHT_SECONDS)
    except Exception as error:
        if state["stopping"]:
            return False
        log.warning("A receipt could not be read: %s", str(error)[:300])
    with store.work() as sql:
        sql("update receipts set state = $2, found = $3, read_at = $4 where photo = $1",
            row["photo"], "read" if found.get("amount") or found.get("items") else "failed", json.dumps(found, ensure_ascii=False), int(time.time() * 1000))
    return True


def send_next(store):
    with store.work() as sql:
        row = next(iter(sql(
            """select r.photo, r.book_id, b.name as book, e.name, e.amount::varchar as amount, e.currency, strftime(e.local_time, '%Y-%m-%d') as day
            from receipts r join books b on b.id = r.book_id join expenses e on e.book_id = r.book_id and e.id = r.id
            where r.state <> 'waiting' and r.drive_id is null order by r.added_at limit 1""")), None)
    if not row:
        return False
    file = path_of(row["photo"])
    if not file.exists():
        with store.work() as sql:
            sql("update receipts set drive_id = '' where photo = $1", row["photo"])
        return True
    sent = drive.upload(row["book_id"], row["book"], f"{row['day']} {row['name']} {row['amount']} {row['currency']}.jpg", file.read_bytes())
    with store.work() as sql:
        sql("update receipts set drive_id = $2, link = $3 where photo = $1", row["photo"], sent["id"], sent["webViewLink"])
    file.unlink(missing_ok=True)
    return True


async def work(store):
    rest = 0
    while True:
        try:
            while await asyncio.to_thread(read_next, store):
                await asyncio.sleep(0.5)
        except Exception as error:
            log.warning("Receipts could not be read: %s", error)
        if drive.ready() and time.monotonic() >= rest:
            try:
                while await asyncio.to_thread(send_next, store):
                    await asyncio.sleep(0)
                state["drive_failed"] = False
            except Exception as error:
                log.warning("A photo could not be sent to Google Drive, next try in an hour: %s", error)
                state["drive_failed"] = True
                rest = time.monotonic() + 3600
        await asyncio.sleep(CHECK_SECONDS)


def start():
    state.update(asked=0, stopping=False, drive_failed=False, backup_failed=False)
    recent.clear()


def stop():
    state["stopping"] = True
    if state["child"]:
        state["child"].kill()


def status(store):
    with store.work() as sql:
        waiting = sql("select count(*) as n from receipts where state = 'waiting'")[0]["n"]
    return {"waiting": waiting, "mail": bool(setting("SMTP_URL")), "drive": drive.ready(), "drive_failed": state["drive_failed"], "backup_failed": state["backup_failed"]}
