import json
from contextlib import contextmanager
from threading import RLock

import duckdb
from fastapi import HTTPException

SCHEMA = [
    """create table if not exists books (
        id varchar primary key, name varchar, mode varchar, currency varchar, settle_currency varchar, home_tz varchar,
        categories varchar, created_at timestamp default now()::timestamp, start_date varchar)""",
    "create table if not exists members (id varchar primary key, book_id varchar, name varchar, email varchar, position integer)",
    """create table if not exists expenses (
        book_id varchar, id varchar, name varchar, amount decimal(18,2), currency varchar, rate double, rate_source varchar,
        category varchar, paid_by varchar, owed_by varchar, local_time timestamp, local_tz varchar, home_time timestamp,
        home_tz varchar, utc_time timestamp, updated_by varchar, payers varchar, primary key (book_id, id))""",
    """create table if not exists payments (
        book_id varchar, id varchar, from_id varchar, to_id varchar, amount bigint, paid_at bigint, updated_by varchar,
        primary key (book_id, id))""",
    """create table if not exists receipts (
        book_id varchar, id varchar, photo varchar, state varchar, found varchar, drive_id varchar, link varchar,
        added_at bigint, read_at bigint, updated_by varchar, primary key (book_id, id))""",
    "create table if not exists sessions (token varchar primary key, email varchar, expires bigint)",
    "create table if not exists rates (date varchar, base varchar, quote varchar, rate double, rate_date varchar, primary key (date, base, quote))",
    "create table if not exists backups (id integer primary key, hash varchar, sent_at bigint)",
]


class Store:
    def __init__(self):
        self.con = None
        self.lock = RLock()

    def open(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            self.con = duckdb.connect(str(path), config={"threads": 1, "memory_limit": "96MB"})
            for statement in SCHEMA:
                self.con.execute(statement)

    def close(self):
        with self.lock:
            if self.con:
                self.con.close()
                self.con = None

    @contextmanager
    def work(self):
        with self.lock:
            if not self.con:
                raise HTTPException(503, "The ledger is not available right now. Try again later")
            self.con.execute("begin")
            try:
                yield self.rows
            except BaseException:
                self.con.execute("rollback")
                raise
            self.con.execute("commit")

    def rows(self, sql, *params):
        result = self.con.execute(sql, params)
        names = [c[0] for c in result.description]
        return [dict(zip(names, row)) for row in result.fetchall()]


def load_book(sql, book_id, email):
    found = sql(
        "select * exclude (created_at) from books where id = $1 and id in (select book_id from members where email = $2)", book_id, email)
    if not found:
        raise HTTPException(404, "This book does not exist or is not shared with you")
    book = found[0]
    book["categories"] = json.loads(book["categories"])
    book["members"] = sql("select id, name, email from members where book_id = $1 order by position", book_id)
    return book


def list_books(sql, email):
    return sql(
        """select id, name, mode, start_date, (select count(*) from members m where m.book_id = books.id) as members
        from books where id in (select book_id from members where email = $1) order by created_at desc""", email)
