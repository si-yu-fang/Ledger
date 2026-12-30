import asyncio
import hashlib
import json
import logging
import math
import secrets
import time
import urllib.request
import uuid
from contextlib import asynccontextmanager
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute

from . import drive, mail, photos
from .backup import back_up, send_backup
from .export import read_detail, records, to_csv, to_json
from .models import BookChange, Code, Currency, Expense, NewBook, Payment, SignIn, Start, cents, clean_email, matches
from .photos import MAX_PHOTO, database
from .store import Store, list_books, load_book
from .times import days_ago, to_utc, wall

log = logging.getLogger("uvicorn.error")
COOKIE = "ledger_session"
SESSION_DAYS = 90
CODE_MINUTES = 10
MAX_BODY = 100_000
MAX_CODES = 200
store = Store()
codes = {}
codes_lock = Lock()

digest = lambda text: hashlib.sha256(text.encode()).hexdigest()
now_ms = lambda: int(time.time() * 1000)


async def daily():
    while True:
        try:
            await asyncio.to_thread(back_up, store, send_backup)
            photos.state["backup_failed"] = False
        except Exception as error:
            log.warning("Ledger backup failed: %s", error)
            photos.state["backup_failed"] = True
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(_):
    codes.clear()
    photos.start()
    try:
        await asyncio.to_thread(store.open, database())
    except Exception:
        log.exception("The ledger is off, its database did not open")
    if not allowed():
        log.warning("LEDGER_ADMIN_EMAIL is not set, so only people already in a book can sign in")
    tasks = [asyncio.create_task(photos.work(store))]
    if mail.ready() and mail.setting("BACKUP_TO"):
        tasks.append(asyncio.create_task(daily()))
    try:
        yield
    finally:
        photos.stop()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(store.close)


def problem(error):
    first = error.errors()[0]
    if first["type"] == "value_error":
        return str(first["ctx"]["error"])
    if first["type"] == "json_invalid":
        return "Expected JSON"
    return f"{' '.join(str(p) for p in first['loc'][1:]) or 'Request'}: {first['msg']}"


class LedgerRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def run(request: Request):
            if request.method != "GET":
                photo = request.method != "DELETE" and self.path.endswith(("/receipt", "/photo"))
                if not request.headers.get("content-type", "").startswith("image/" if photo else "application/json"):
                    raise HTTPException(415, "Expected a photo" if photo else "Expected JSON")
                size = request.headers.get("content-length", "")
                if not size.isdigit() or int(size) > (MAX_PHOTO if photo else MAX_BODY):
                    raise HTTPException(413, "Request is too large")
            try:
                response = await handle(request)
            except RequestValidationError as error:
                raise HTTPException(400, problem(error)) from None
            response.headers["Cache-Control"] = "no-store"
            return response

        return run


router = APIRouter(lifespan=lifespan, route_class=LedgerRoute)


def signed_in(request: Request):
    with store.work() as sql:
        found = sql("select email from sessions where token = $1 and expires > $2", digest(request.cookies.get(COOKIE, "")), now_ms())
    if not found:
        raise HTTPException(401, "Sign in to continue")
    return found[0]["email"]


Me = Annotated[str, Depends(signed_in)]
EntryId = Annotated[str, Path(pattern=r"^[\w-]{8,140}$")]
Date = matches(r"\d{4}-\d\d-\d\d", "Date is invalid")


def need(ok, message, status=400):
    if not ok:
        raise HTTPException(status, message)


def is_admin(email):
    return email == clean_email(mail.setting("ADMIN_EMAIL"))


def allowed():
    return {clean_email(e) for e in f"{mail.setting('ADMIN_EMAIL')},{mail.setting('ALLOWED_EMAILS')}".split(",")} - {""}


def may_sign_in(email):
    if email in allowed():
        return True
    with store.work() as sql:
        return bool(sql("select 1 from members where email = $1 limit 1", email))


def set_cookie(request, response, value, age):
    https = "https" in (request.url.scheme, request.headers.get("x-forwarded-proto"))
    path = request.url.path.rsplit("/", 1)[0]
    response.set_cookie(COOKIE, value, max_age=age, path=path, httponly=True, samesite="lax", secure=https)


def new_session(email):
    token = secrets.token_urlsafe(32)
    with store.work() as sql:
        sql("delete from sessions where expires < $1", now_ms())
        sql("insert into sessions values ($1, $2, $3)", digest(token), email, now_ms() + SESSION_DAYS * 86_400_000)
    return token


@router.post("/login")
def login(body: SignIn):
    now = time.time()
    code = f"{secrets.randbelow(10**6):06}"
    known = may_sign_in(body.email)
    with codes_lock:
        for email in [e for e, c in codes.items() if c["expires"] < now]:
            del codes[email]
        old = codes.get(body.email)
        if old and old["window"] < now:
            old = None
        need(not old or old["sent"] < 3, "Too many codes requested. Try again in 10 minutes", 429)
        if not known and len(codes) >= MAX_CODES:
            return {"mailed": mail.ready()}
        codes[body.email] = {
            "hash": digest(code), "tries": 0, "expires": now + CODE_MINUTES * 60,
            "sent": old["sent"] + 1 if old else 1, "window": old["window"] if old else now + CODE_MINUTES * 60}
    if known:
        try:
            mail.send_code(body.email, code, CODE_MINUTES)
        except Exception as error:
            log.warning("Ledger email failed: %s", error)
            raise HTTPException(502, "The code could not be emailed. Try again in a minute") from None
    return {"mailed": mail.ready()}


@router.post("/verify")
def verify(body: Code, request: Request, response: Response):
    allowed = may_sign_in(body.email)
    with codes_lock:
        entry = codes.get(body.email)
        need(entry and entry["expires"] > time.time() and entry["tries"] < 5, "That code has expired. Request a new one")
        entry["tries"] += 1
        need(secrets.compare_digest(entry["hash"], digest(body.code)) and allowed, "That code is not right")
        del codes[body.email]
    set_cookie(request, response, new_session(body.email), SESSION_DAYS * 86_400)
    return {"email": body.email}


@router.post("/logout")
def logout(_: Me, request: Request, response: Response):
    with store.work() as sql:
        sql("delete from sessions where token = $1", digest(request.cookies.get(COOKIE, "")))
    set_cookie(request, response, "", 0)
    return {}


@router.get("/me")
def me(email: Me):
    with store.work() as sql:
        found = {"email": email, "books": list_books(sql, email), "read_at": None if photos.at_once() else photos.plan()[0].strftime("%H:%M")}
    return found | ({"admin": photos.status(store)} if is_admin(email) else {})


@router.post("/read-now")
def read_now(email: Me):
    need(is_admin(email), "Only the admin can do this", 403)
    photos.state["asked"] = now_ms()
    return {}


def people(change, old, email):
    known = {m["id"]: m for m in old}
    removed = {m for m in change.removed if m in known}
    incoming = [{"id": m.id if m.id in known else str(uuid.uuid4()), "name": m.name, "email": m.email or None} for m in change.members if m.id not in removed]
    ids = {m["id"] for m in incoming}
    need(len(ids) == len(incoming), "A person is listed twice")
    members = [m for m in old if m["id"] not in ids and m["id"] not in removed] + incoming
    emails = [m["email"] for m in members if m["email"]]
    need(len({m["name"] for m in members}) == len(members), "Two people have the same name")
    need(len(set(emails)) == len(emails), "Two people have the same email")
    need(email in emails, "Keep your own email in this book, or you will lose access to it")
    return members, [known[m] for m in removed]


def save_people(sql, book_id, members, removed):
    for m in removed:
        used = sql(
            """select 1 from expenses where book_id = $1 and (paid_by = $2 or contains(shares, $2) or contains(payers, $2))
            union all select 1 from payments where book_id = $1 and (from_id = $2 or to_id = $2) limit 1""", book_id, m["id"])
        need(not used, f"{m['name']} is used in entries or paid transfers. Change those first", 409)
        sql("delete from members where id = $1 and book_id = $2", m["id"], book_id)
    for place, m in enumerate(members):
        sql(
            """insert into members values ($1, $2, $3, $4, $5)
            on conflict (id) do update set name = excluded.name, email = excluded.email, position = excluded.position""",
            m["id"], book_id, m["name"], m["email"], place)


def categories(change, members):
    ids = {m["id"] for m in members}
    for c in change.categories:
        c.shares = {m: s for m, s in (c.shares or {}).items() if s and m in ids} or None
    return json.dumps([c.model_dump() for c in change.categories], ensure_ascii=False)


@router.post("/books")
def new_book(body: NewBook, email: Me):
    book_id = str(uuid.uuid4())
    members, _ = people(body, [], email)
    with store.work() as sql:
        sql(
            "insert into books (id, name, mode, currency, settle_currency, home_tz, categories, start_date) values ($1, $2, $3, $4, $5, $6, $7, $8)",
            book_id, body.name, body.mode, body.currency, body.settle_currency, body.home_tz, categories(body, members), body.start_date and body.start_date.isoformat())
        save_people(sql, book_id, members, [])
    return {"id": book_id}


@router.get("/books/{book_id}")
def get_book(book_id: str, email: Me):
    with store.work() as sql:
        book = load_book(sql, book_id, email)
        book["expenses"] = sql(
            """select * exclude (book_id, home_time, utc_time) replace (amount::double as amount, strftime(local_time, '%Y-%m-%dT%H:%M:%S.%g') as local_time),
            strftime(home_time, '%Y-%m-%dT%H:%M') as home_time from expenses where book_id = $1 order by expenses.utc_time desc, id""", book_id)
        book["payments"] = sql('select id, from_id as "from", to_id as "to", amount from payments where book_id = $1 order by paid_at, id', book_id)
        receipts = {r.pop("id"): r for r in sql("select id, state, found, link from receipts where book_id = $1", book_id)}
    for e in book["expenses"]:
        e |= {"payers": json.loads(e["payers"] or "null"), "shares": json.loads(e["shares"] or "null"), "reference": e["reference"] or ""}
        r = receipts.get(e["id"])
        e["receipt"] = r and {"state": r["state"], "link": r["link"] if is_admin(email) else None} | read_detail(json.loads(r["found"] or "{}"))
    return book


@router.get("/books/{book_id}/export.json")
def export_json(book_id: str, email: Me):
    return Response(to_json(records(get_book(book_id, email))), media_type="application/json")


@router.get("/books/{book_id}/export.csv")
def export_csv(book_id: str, email: Me):
    return Response(to_csv(records(get_book(book_id, email))), media_type="text/csv")


@router.put("/books/{book_id}")
def change_book(book_id: str, body: BookChange, email: Me):
    with store.work() as sql:
        members, removed = people(body, load_book(sql, book_id, email)["members"], email)
        sql(
            "update books set name = $2, currency = $3, home_tz = $4, categories = $5, start_date = $6 where id = $1",
            book_id, body.name, body.currency, body.home_tz, categories(body, members), body.start_date and body.start_date.isoformat())
        save_people(sql, book_id, members, removed)
    return {"id": book_id}


@router.put("/books/{book_id}/start")
def change_start(book_id: str, body: Start, email: Me):
    with store.work() as sql:
        load_book(sql, book_id, email)
        sql("update books set start_date = $2 where id = $1", book_id, body.start_date and body.start_date.isoformat())
    return {}


@router.put("/books/{book_id}/expenses/{entry_id}")
def save_expense(book_id: str, entry_id: EntryId, body: Expense, email: Me):
    with store.work() as sql:
        book = load_book(sql, book_id, email)
        ids = {m["id"] for m in book["members"]}
        need({body.paid_by, *(body.payers or {})} <= ids, "Choose who paid")
        need(set(body.shares or {}) <= ids, "Choose who it was for")
        same = body.currency == book["settle_currency"]
        rate = 1 if same else body.rate or 0
        need(math.isfinite(rate) and 0 < rate < 1e9, f"Enter the {body.currency} to {book['settle_currency']} rate")
        source = None if same else (body.rate_source or "").strip()
        need(same or 1 <= len(source) <= 80, "Rate source must be 1 to 80 characters")
        utc = to_utc(body.local_time, body.local_tz)
        payers = body.payers and json.dumps({m: cents(a) / 100 for m, a in body.payers.items()})
        row = {
            "book_id": book_id, "id": entry_id, "name": body.name, "amount": f"{cents(body.amount) / 100:.2f}", "currency": body.currency, "rate": float(rate), "rate_source": source,
            "category": body.category, "paid_by": body.paid_by, "payers": payers, "shares": body.shares and json.dumps(body.shares), "reference": body.reference or None,
            "local_time": body.local_time, "local_tz": body.local_tz, "home_time": wall(utc, book["home_tz"]), "home_tz": book["home_tz"],
            "utc_time": utc.strftime("%Y-%m-%dT%H:%M:%S.%f"), "created_at": now_ms(), "updated_at": now_ms(), "updated_by": email}
        changes = ", ".join(f"{c} = excluded.{c}" for c in row if c not in ("book_id", "id", "created_at"))
        sql(
            f"""insert into expenses ({", ".join(row)}) values ({", ".join(f"${i}" for i in range(1, len(row) + 1))})
            on conflict (book_id, id) do update set {changes}""", *row.values())
    return {}


@router.delete("/books/{book_id}/expenses/{entry_id}")
def delete_expense(book_id: str, entry_id: str, email: Me):
    with store.work() as sql:
        load_book(sql, book_id, email)
        photos.forget(sql, book_id, entry_id)
        sql("delete from expenses where book_id = $1 and id = $2", book_id, entry_id)
    return {}


def keep_photo(book_id, entry_id, photo, email):
    with store.work() as sql:
        load_book(sql, book_id, email)
        need(sql("select 1 from expenses where book_id = $1 and id = $2", book_id, entry_id), "Save the entry first", 404)
        need(photo.startswith(b"\xff\xd8\xff"), "Expected a JPEG photo", 415)
        need(photos.keep(sql, book_id, entry_id, photo, email), "There is no room for more photos on the server", 507)


@router.put("/books/{book_id}/expenses/{entry_id}/photo")
async def add_photo(book_id: str, entry_id: EntryId, email: Me, request: Request):
    await asyncio.to_thread(keep_photo, book_id, entry_id, await request.body(), email)
    return {}


@router.get("/books/{book_id}/expenses/{entry_id}/photo")
def show_photo(book_id: str, entry_id: str, email: Me):
    with store.work() as sql:
        load_book(sql, book_id, email)
        found = photos.load(sql, book_id, entry_id)
    need(found, "This entry has no photo", 404)
    file, drive_id = found
    try:
        photo = drive.download(drive_id) if drive_id else file.read_bytes()
    except Exception as error:
        log.warning("A photo could not be opened: %s", error)
        raise HTTPException(404, "This photo is not available right now") from None
    return Response(photo, media_type="image/jpeg", headers={"X-Content-Type-Options": "nosniff"})


@router.delete("/books/{book_id}/expenses/{entry_id}/photo")
def remove_photo(book_id: str, entry_id: str, email: Me):
    with store.work() as sql:
        load_book(sql, book_id, email)
        photos.forget(sql, book_id, entry_id)
    return {}


@router.put("/books/{book_id}/payments/{payment_id}")
def save_payment(book_id: str, payment_id: EntryId, body: Payment, email: Me):
    with store.work() as sql:
        ids = {m["id"] for m in load_book(sql, book_id, email)["members"]}
        need({body.from_id, body.to_id} <= ids, "Choose who paid whom")
        sql("insert into payments values ($1, $2, $3, $4, $5, $6, $7) on conflict do nothing",
            book_id, payment_id, body.from_id, body.to_id, body.amount, now_ms(), email)
    return {}


@router.delete("/books/{book_id}/payments/{payment_id}")
def delete_payment(book_id: str, payment_id: str, email: Me):
    with store.work() as sql:
        load_book(sql, book_id, email)
        sql("delete from payments where book_id = $1 and id = $2", book_id, payment_id)
    return {}


def fetch_rate(date, base, quote):
    url = f"https://api.frankfurter.dev/v2/rates?date={date}&base={base}&quotes={quote}"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ledger"}), timeout=6) as reply:
        found = json.load(reply)[0]
    return {"rate": found["rate"], "date": found["date"]}


@router.get("/rate")
def rate(_: Me, base: Annotated[Currency, Query()], quote: Annotated[Currency, Query()], date: Annotated[Date, Query()]):
    try:
        age = days_ago(date)
    except ValueError:
        raise HTTPException(400, "Date is invalid") from None
    with store.work() as sql:
        kept = sql("select rate, rate_date as date from rates where date = $1 and base = $2 and quote = $3", date, base, quote)
    if kept:
        return kept[0]
    try:
        found = fetch_rate(date, base, quote)
    except Exception:
        raise HTTPException(404, f"No {base} to {quote} rate found for this date. Enter it yourself") from None
    if age > 7:
        with store.work() as sql:
            sql("insert into rates values ($1, $2, $3, $4, $5) on conflict do nothing", date, base, quote, found["rate"], found["date"])
    return found


def read_photo(photo):
    need(photos.at_once(), "Receipts are read at night. Save the photo with an entry", 409)
    need(photos.reader_lock.acquire(timeout=20), "Another receipt is being read. Try again in a moment", 503)
    try:
        found = photos.run_reader(photo)
    except Exception as error:
        log.warning("A receipt could not be read: %s", str(error)[:300])
        raise HTTPException(422, "This photo could not be read. Enter it yourself") from None
    finally:
        photos.reader_lock.release()
    need(found["amount"] or found["shop"], "No receipt found in this photo. Try again closer, or enter it yourself", 422)
    return found


@router.post("/receipt")
async def receipt(_: Me, request: Request):
    return await asyncio.to_thread(read_photo, await request.body())
