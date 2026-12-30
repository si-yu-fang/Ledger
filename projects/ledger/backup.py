import gzip
import hashlib
import json
import sys
import time
from datetime import datetime, timezone

from . import mail

TABLES = {"books": "id", "members": "id", "expenses": "book_id, t.id", "payments": "book_id, t.id", "receipts": "book_id, t.id"}
DAY = 23.5 * 36e5


def dump(sql):
    columns = ", ".join(
        f"(select to_json(list(t order by t.{key})) from (select columns(*)::varchar from {table}) t) as {table}" for table, key in TABLES.items())
    row = sql(f"select {columns}")[0]
    return {table: json.loads(row[table] or "[]") for table in TABLES}


def restore(sql, data):
    if sql("select 1 from books limit 1"):
        raise ValueError("This ledger already has books. Restore into an empty one")
    for table in TABLES:
        columns = sql("select column_name as name, data_type as type from information_schema.columns where table_name = $1 order by ordinal_position", table)
        slots = ", ".join(f"${i}::{c['type']}" for i, c in enumerate(columns, 1))
        for row in data.get(table, []):
            if row.get("owed_by"):
                row["shares"] = json.dumps({row["owed_by"]: 1})
            sql(f"insert into {table} values ({slots})", *[row.get(c["name"]) for c in columns])


def back_up(store, send, now=None):
    now = now or int(time.time() * 1000)
    with store.work() as sql:
        last = next(iter(sql("select hash, sent_at from backups")), None)
        if last and now - last["sent_at"] < DAY:
            return False
        data = dump(sql)
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    digest = hashlib.sha256(text).hexdigest()
    if not data["books"] or last and last["hash"] == digest:
        return False
    send(datetime.fromtimestamp(now / 1000, timezone.utc).date().isoformat(), len(data["books"]), len(data["expenses"]), gzip.compress(text))
    with store.work() as sql:
        sql("insert into backups values (1, $1, $2) on conflict (id) do update set hash = excluded.hash, sent_at = excluded.sent_at", digest, now)
    return True


def send_backup(date, books, entries, content):
    mail.send(
        mail.setting("BACKUP_TO"), f"Ledger backup {date}",
        f"{books} books, {entries} entries. Keep this email. The README explains how to restore the attached file.",
        attachment=(f"ledger-{date}.json.gz", content))


def main():
    from .photos import database
    from .store import Store

    store = Store()
    try:
        raw = open(sys.argv[1], "rb").read() if len(sys.argv) > 1 else sys.stdin.buffer.read()
        data = json.loads(gzip.decompress(raw))
        store.open(database())
        with store.work() as sql:
            restore(sql, data)
    except Exception as error:
        sys.exit("The site is still running. Stop it first, then restore" if "lock" in str(error).lower() else str(error))
    finally:
        store.close()
    print(f"Restored {len(data['books'])} books and {len(data['expenses'])} entries")


if __name__ == "__main__":
    main()
