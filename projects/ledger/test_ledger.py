import json
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from projects.ledger import backup, mail, router as ledger
from projects.ledger.models import is_zone
from projects.ledger.store import Store
from projects.ledger.times import to_utc, wall

HERE = Path(__file__).resolve().parent
API = "/api/ledger"
app = FastAPI()
app.include_router(ledger.router, prefix=API)

SETUP = {
    "mode": "trip", "name": "波羅的海", "currency": "DKK", "settle_currency": "DKK", "home_tz": "Asia/Taipei", "start_date": "2025-09-01",
    "categories": [{"name": "Food", "split": None}, {"name": "Drinks"}, {"name": "Supermarket", "split": {"Food": 50, "Drinks": 50}}],
    "members": [{"name": "F", "email": "f@example.com"}, {"name": "Y", "email": " Y@Example.com "}],
}


class Person:
    def __init__(self, client, token=""):
        self.client, self.headers = client, {"cookie": f"{ledger.COOKIE}={token}"}

    def call(self, method, path, body=None):
        self.client.cookies.clear()
        if method != "GET":
            return self.client.request(method, API + path, json=body or {}, headers=self.headers)
        return self.client.get(API + path, headers=self.headers)

    def get(self, path):
        return self.call("GET", path)

    def put(self, path, body=None):
        return self.call("PUT", path, body)

    def post(self, path, body=None):
        return self.call("POST", path, body)

    def delete(self, path):
        return self.call("DELETE", path)


@pytest.fixture
def sent(monkeypatch, tmp_path):
    codes = {}
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LEDGER_ALLOWED_EMAILS", "f@example.com, X@example.com")
    for name in ("SMTP_URL", "MAIL_FROM", "BACKUP_TO"):
        monkeypatch.delenv(f"LEDGER_{name}", raising=False)
    monkeypatch.setattr(mail, "send_code", lambda to, code, minutes: codes.__setitem__(to, code))
    return codes


@pytest.fixture
def client(sent):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def sign_in(client, sent):
    def go(email):
        guest = Person(client)
        assert guest.post("/login", {"email": email}).status_code == 200
        r = guest.post("/verify", {"email": email, "code": sent[email]})
        assert r.status_code == 200
        return Person(client, r.cookies[ledger.COOKIE])
    return go


@pytest.fixture
def f(sign_in):
    return sign_in("f@example.com")


@pytest.fixture
def trip(f, sign_in):
    class Trip:
        id = f.post("/books", SETUP).json()["id"]
        path = f"/books/{id}"
    Trip.f, Trip.y, Trip.x = f, sign_in("y@example.com"), sign_in("x@example.com")
    Trip.F, Trip.Y = [m["id"] for m in f.get(Trip.path).json()["members"]]
    Trip.read = staticmethod(lambda: f.get(Trip.path).json())
    Trip.entry = {
        "name": "Hotel 旅館", "amount": 12635.65, "currency": "DKK", "rate": 0, "rate_source": None, "category": "Supermarket", "paid_by": Trip.F,
        "payers": None, "owed_by": None, "local_time": "2025-09-05T20:30", "local_tz": "Europe/Prague"}
    return Trip


def refused(response, status, words=""):
    assert response.status_code == status, response.text
    assert isinstance(response.json()["detail"], str) and words in response.json()["detail"]


def test_code_works_once_and_email_case_does_not_matter(client, sent):
    guest = Person(client)
    guest.post("/login", {"email": " F@Example.com "})
    assert re.fullmatch(r"\d{6}", sent["f@example.com"])
    r = guest.post("/verify", {"email": "F@example.com", "code": f" {sent['f@example.com']} "})
    assert r.json() == {"email": "f@example.com"}
    assert Person(client, r.cookies[ledger.COOKIE]).get("/me").json() == {"email": "f@example.com", "books": []}
    refused(guest.post("/verify", {"email": "f@example.com", "code": sent["f@example.com"]}), 400, "expired")


def test_strangers_get_the_same_answer_but_no_email(client, sent):
    guest = Person(client)
    r = guest.post("/login", {"email": "stranger@example.com"})
    assert (r.status_code, r.json()) == (200, {}) and not sent
    refused(guest.post("/verify", {"email": "stranger@example.com", "code": "000000"}), 400)


def test_a_stranger_with_the_right_code_still_stays_out(client, monkeypatch):
    monkeypatch.setattr(ledger.secrets, "randbelow", lambda _: 123456)
    guest = Person(client)
    guest.post("/login", {"email": "stranger@example.com"})
    refused(guest.post("/verify", {"email": "stranger@example.com", "code": "123456"}), 400, "not right")


def test_nobody_new_can_sign_in_without_an_allow_list(client, sent, monkeypatch):
    monkeypatch.setenv("LEDGER_ALLOWED_EMAILS", "")
    Person(client).post("/login", {"email": "f@example.com"})
    assert not sent


def test_five_wrong_codes_lock_the_right_one(client, sent):
    guest = Person(client)
    guest.post("/login", {"email": "f@example.com"})
    for _ in range(5):
        refused(guest.post("/verify", {"email": "f@example.com", "code": "nope"}), 400, "not right")
    refused(guest.post("/verify", {"email": "f@example.com", "code": sent["f@example.com"]}), 400, "expired")


def test_too_many_codes(client):
    guest = Person(client)
    for _ in range(3):
        assert guest.post("/login", {"email": "f@example.com"}).status_code == 200
    refused(guest.post("/login", {"email": "f@example.com"}), 429)
    assert guest.post("/login", {"email": "x@example.com"}).status_code == 200


def test_codes_run_out(client, sent, monkeypatch):
    guest = Person(client)
    guest.post("/login", {"email": "f@example.com"})
    later = time.time() + ledger.CODE_MINUTES * 60 + 1
    monkeypatch.setattr(ledger.time, "time", lambda: later)
    refused(guest.post("/verify", {"email": "f@example.com", "code": sent["f@example.com"]}), 400, "expired")


def test_sessions_run_out(client, f, monkeypatch):
    assert f.get("/me").status_code == 200
    later = time.time() + ledger.SESSION_DAYS * 86400 + 1
    monkeypatch.setattr(ledger.time, "time", lambda: later)
    refused(f.get("/me"), 401)


def test_sign_out_ends_only_this_session(sign_in):
    phone, laptop = sign_in("f@example.com"), sign_in("f@example.com")
    assert phone.post("/logout").status_code == 200
    refused(phone.get("/me"), 401)
    assert laptop.get("/me").status_code == 200


def test_broken_mail_is_reported(client, monkeypatch):
    def fail(*_):
        raise OSError("mail is down")
    monkeypatch.setattr(mail, "send_code", fail)
    refused(Person(client).post("/login", {"email": "f@example.com"}), 502, "could not be emailed")


@pytest.mark.parametrize("headers, secure", [({}, False), ({"x-forwarded-proto": "https"}, True)])
def test_cookie_is_locked_down(client, sent, headers, secure):
    client.post(API + "/login", json={"email": "f@example.com"})
    cookie = client.post(API + "/verify", json={"email": "f@example.com", "code": sent["f@example.com"]}, headers=headers).headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and f"Path={API};" in cookie + ";" and ("Secure" in cookie) == secure


def test_only_hashes_are_stored(client, f):
    token = f.headers["cookie"].split("=", 1)[1]
    with ledger.store.work() as sql:
        assert [s["token"] for s in sql("select token from sessions")] == [ledger.digest(token)]


ROUTES = [(m, r.path) for r in ledger.router.routes for m in r.methods if r.path not in ("/login", "/verify")]
BOOK_ROUTES = [(m, p) for m, p in ROUTES if "{book_id}" in p]


def body_for(path, trip):
    if "expenses" in path:
        return trip.entry
    if "payments" in path:
        return {"from": trip.Y, "to": trip.F, "amount": 1}
    return SETUP


@pytest.mark.parametrize("method, path", ROUTES)
def test_every_route_needs_a_sign_in(client, method, path):
    refused(Person(client, "made-up").call(method, re.sub(r"{\w+}", "whatever-1", path)), 401)


@pytest.mark.parametrize("method, path", BOOK_ROUTES)
def test_outsiders_cannot_touch_a_book(trip, method, path):
    trip.f.put(f"{trip.path}/expenses/entry-0001", trip.entry)
    trip.f.put(f"{trip.path}/payments/entry-0001", {"from": trip.Y, "to": trip.F, "amount": 5})
    before = trip.read()
    address = path.replace("{book_id}", trip.id).replace("{entry_id}", "entry-0001").replace("{payment_id}", "entry-0001")
    refused(trip.x.call(method, address, body_for(path, trip)), 404, "not shared with you")
    assert trip.read() == before


def test_the_list_shows_only_your_books(trip):
    book = {"id": trip.id, "name": "波羅的海", "mode": "trip", "start_date": "2025-09-01", "members": 2}
    assert trip.f.get("/me").json()["books"] == trip.y.get("/me").json()["books"] == [book]
    assert trip.x.get("/me").json()["books"] == []


@pytest.mark.parametrize("send, status", [
    ({"content": "{}", "headers": {"content-type": "text/plain"}}, 415),
    ({"content": "{}"}, 415),
    ({"content": "{", "headers": {"content-type": "application/json"}}, 400),
    ({"content": "[1]", "headers": {"content-type": "application/json"}}, 400),
    ({"content": json.dumps({"email": "a" * 100_001}), "headers": {"content-type": "application/json"}}, 413),
    ({"content": iter([b"{}"]), "headers": {"content-type": "application/json"}}, 413),
])
def test_strange_requests_are_refused(client, send, status):
    refused(client.post(API + "/login", **send), status)


def test_answers_are_never_cached(f):
    assert f.get("/me").headers["cache-control"] == "no-store"


BAD_BOOKS = [
    ({"name": " "}, "Name must be"), ({"name": "x" * 81}, "Name must be"), ({"mode": "party"}, "mode"), ({"currency": "kr"}, "Choose a currency"),
    ({"settle_currency": None}, "Choose a currency"), ({"home_tz": "Mars/Base"}, "Unknown time zone"), ({"home_tz": "../etc/passwd"}, "Unknown time zone"),
    ({"start_date": "soon"}, "Start date"), ({"start_date": "2025-02-30"}, "Start date"), ({"members": []}, "at least one person"),
    ({"members": SETUP["members"][1:]}, "Keep your own email"), ({"members": [*SETUP["members"], {"name": "F"}]}, "same name"),
    ({"members": [*SETUP["members"], {"name": "Z", "email": "f@example.com"}]}, "same email"),
    ({"members": [*SETUP["members"], {"name": "Z", "email": "nope"}]}, "Z's email"), ({"members": [*SETUP["members"], {"name": ""}]}, "Each person's name"),
    ({"members": [{"name": str(i), "email": "f@example.com" if not i else ""} for i in range(31)]}, "30 people"),
    ({"categories": [{"name": "Food"}, {"name": "Food"}]}, "same name"), ({"categories": [{"name": "Food"}, {"name": "S", "split": {"Food": 40}}]}, "100%"),
    ({"categories": [{"name": "S", "split": {"Gone": 100}}]}, "missing category"), ({"categories": [{"name": "A"}, {"name": "B"}, {"name": "S", "split": {"A": 150, "B": -50}}]}, "missing category"),
    ({"categories": "all"}, "categories"),
]


@pytest.mark.parametrize("change, words", BAD_BOOKS)
def test_bad_books_are_refused(f, change, words):
    refused(f.post("/books", SETUP | change), 400, words)
    assert f.get("/me").json()["books"] == []


def test_a_new_book_comes_back_as_it_was_entered(trip):
    book = trip.read()
    assert [(m["name"], m["email"]) for m in book["members"]] == [("F", "f@example.com"), ("Y", "y@example.com")]
    assert book["categories"] == [{"name": "Food", "split": None}, {"name": "Drinks", "split": None}, {"name": "Supermarket", "split": {"Food": 50, "Drinks": 50}}]
    assert book["expenses"] == book["payments"] == [] and book["start_date"] == "2025-09-01"


def test_editing_a_book(trip):
    members = trip.read()["members"]
    change = SETUP | {"name": "Baltics", "settle_currency": "TWD", "mode": "daily", "start_date": "", "members": [members[1] | {"name": "Yun"}, members[0], {"name": "Z"}]}
    assert trip.y.put(trip.path, change).status_code == 200
    book = trip.read()
    assert (book["name"], book["settle_currency"], book["mode"], book["start_date"]) == ("Baltics", "DKK", "trip", None)
    assert [m["name"] for m in book["members"]] == ["Yun", "F", "Z"] and [m["id"] for m in book["members"][:2]] == [trip.Y, trip.F]


def test_people_left_out_by_an_old_page_stay(trip):
    members = trip.read()["members"]
    trip.f.put(trip.path, SETUP | {"members": [*members, {"name": "Z"}]})
    assert trip.y.put(trip.path, SETUP | {"members": members}).status_code == 200
    assert {m["name"] for m in trip.read()["members"]} == {"F", "Y", "Z"}


def test_removing_people(trip):
    members = trip.read()["members"]
    remove = SETUP | {"members": members, "removed": [trip.Y]}
    entry = f"{trip.path}/expenses/entry-0001"
    for used in ({"paid_by": trip.Y}, {"owed_by": trip.Y}, {"amount": 30, "payers": {trip.F: 20, trip.Y: 10}}):
        trip.f.put(entry, trip.entry | used)
        refused(trip.f.put(trip.path, remove | {"name": "Half saved"}), 409, "Y is used")
    trip.f.delete(entry)
    trip.f.put(f"{trip.path}/payments/payment-1", {"from": trip.Y, "to": trip.F, "amount": 5})
    refused(trip.f.put(trip.path, remove), 409, "Y is used")
    trip.f.delete(f"{trip.path}/payments/payment-1")
    assert trip.read()["name"] == SETUP["name"]
    assert trip.f.put(trip.path, remove).status_code == 200
    assert [m["name"] for m in trip.read()["members"]] == ["F"]
    refused(trip.y.get(trip.path), 404)


def test_people_of_another_book_cannot_be_taken_over(trip):
    mine = trip.x.post("/books", SETUP | {"members": [{"name": "X", "email": "x@example.com"}, {"id": trip.F, "name": "Stolen"}]}).json()["id"]
    assert trip.F not in [m["id"] for m in trip.x.get(f"/books/{mine}").json()["members"]]
    assert trip.read()["members"][0]["name"] == "F"


def test_start_date(trip):
    refused(trip.y.put(f"{trip.path}/start", {"start_date": "soon"}), 400, "Start date")
    for value, stored in (("2025-09-05", "2025-09-05"), ("", None)):
        assert trip.y.put(f"{trip.path}/start", {"start_date": value}).status_code == 200
        assert trip.read()["start_date"] == stored


BAD_ENTRIES = [
    ({"name": ""}, "Name must be"), ({"amount": 0}, "above zero"), ({"amount": -5}, "above zero"), ({"amount": "12"}, "above zero"), ({"amount": 1e12}, "above zero"),
    ({"amount": None}, "above zero"), ({"currency": "EUR"}, "Enter the EUR to DKK rate"), ({"currency": "EUR", "rate": -1, "rate_source": "Manual"}, "Enter the EUR"),
    ({"currency": "EUR", "rate": 7.4, "rate_source": ""}, "Rate source"), ({"paid_by": "nobody"}, "Choose who paid"), ({"owed_by": "nobody"}, "Choose who it was for"),
    ({"local_time": "yesterday"}, "date and time"), ({"local_time": "2025-02-30T10:00"}, "date and time"), ({"local_tz": "Nowhere"}, "Unknown time zone"),
    ({"category": "x" * 41}, "Category"),
]


@pytest.mark.parametrize("change, words", BAD_ENTRIES)
def test_bad_entries_are_refused(trip, change, words):
    refused(trip.f.put(f"{trip.path}/expenses/entry-0001", trip.entry | change), 400, words)
    assert trip.read()["expenses"] == []


@pytest.mark.parametrize("payers, words", [
    (lambda t: {t.F: 20, t.Y: 9}, "add up to 30.00"), (lambda t: {t.F: 20, "nobody": 10}, "Choose who paid"), (lambda t: {t.F: 30}, "Choose who paid"),
    (lambda t: {t.F: 30, t.Y: 0}, "Choose who paid"), (lambda t: {}, "Choose who paid"),
])
def test_bad_shares_are_refused(trip, payers, words):
    refused(trip.f.put(f"{trip.path}/expenses/entry-0001", trip.entry | {"amount": 30, "payers": payers(trip)}), 400, words)


def test_an_entry_comes_back_as_it_was_entered(trip):
    address = f"{trip.path}/expenses/entry-0001"
    trip.f.put(address, trip.entry | {"amount": 1})
    assert trip.y.put(address, trip.entry).status_code == 200
    [e] = trip.read()["expenses"]
    assert {k: e[k] for k in ("name", "amount", "currency", "rate", "rate_source", "category", "paid_by", "payers", "owed_by", "local_time", "local_tz")} == trip.entry | {"rate": 1}
    assert (e["home_time"], e["home_tz"], e["updated_by"]) == ("2025-09-06T02:30", "Asia/Taipei", "y@example.com")


def test_foreign_money_and_several_payers(trip):
    entry = trip.entry | {"amount": 0.3, "currency": "EUR", "rate": 7.4637, "rate_source": "Manual", "payers": {trip.F: 0.1, trip.Y: 0.2}, "owed_by": trip.Y}
    assert trip.f.put(f"{trip.path}/expenses/entry-0001", entry).status_code == 200
    [e] = trip.read()["expenses"]
    assert (e["amount"], e["rate"], e["payers"], e["owed_by"]) == (0.3, 7.4637, entry["payers"], trip.Y)


def test_newest_entry_is_first_in_real_time_not_local_time(trip):
    trip.f.put(f"{trip.path}/expenses/entry-taipei", trip.entry | {"local_time": "2025-09-05T21:00", "local_tz": "Asia/Taipei"})
    trip.f.put(f"{trip.path}/expenses/entry-prague", trip.entry | {"local_time": "2025-09-05T20:00"})
    assert [e["id"] for e in trip.read()["expenses"]] == ["entry-prague", "entry-taipei"]


def test_deleting_an_entry(trip):
    address = f"{trip.path}/expenses/entry-0001"
    trip.f.put(address, trip.entry)
    assert trip.y.delete(address).status_code == trip.y.delete(address).status_code == 200
    assert trip.read()["expenses"] == []


def test_many_people_saving_at_once_lose_nothing(trip):
    with ThreadPoolExecutor(8) as pool:
        status = list(pool.map(lambda i: trip.f.client.put(
            f"{API}{trip.path}/expenses/entry-{i:04}", json=trip.entry | {"amount": i + 1}, headers=trip.f.headers).status_code, range(40)))
    assert set(status) == {200} and sorted(e["amount"] for e in trip.read()["expenses"]) == list(range(1, 41))


def test_marking_a_transfer_as_paid(trip):
    address = f"{trip.path}/payments/{trip.Y}_{trip.F}_88332_0"
    paid = {"from": trip.Y, "to": trip.F, "amount": 88332}
    for _ in range(2):
        assert trip.y.put(address, paid).status_code == 200
    assert trip.read()["payments"] == [{"id": address.rsplit("/", 1)[1], **paid}]
    assert trip.f.delete(address).status_code == 200 and trip.read()["payments"] == []


@pytest.mark.parametrize("change", [{"from": "F"}, {"to": "nobody"}, {"amount": 1.5}, {"amount": 0}, {"amount": -1}, {"amount": True}, {"amount": None}])
def test_bad_payments_are_refused(trip, change):
    paid = {"from": trip.Y, "to": trip.F, "amount": 88332} | {k: trip.F if v == "F" else v for k, v in change.items()}
    refused(trip.f.put(f"{trip.path}/payments/payment-1", paid), 400)
    assert trip.read()["payments"] == []


def test_old_rates_are_kept_and_new_ones_are_asked_again(f, monkeypatch):
    asked = []
    monkeypatch.setattr(ledger, "fetch_rate", lambda *a: asked.append(a) or {"rate": 4.7838, "date": a[0]})
    today = datetime.now(timezone.utc).date()
    for date, times in ((today - timedelta(days=30), 1), (today, 2)):
        asked.clear()
        for _ in range(2):
            assert f.get(f"/rate?base=DKK&quote=TWD&date={date}").json() == {"rate": 4.7838, "date": str(date)}
        assert len(asked) == times


def test_missing_rate_and_bad_questions(f, monkeypatch):
    def nothing(*_):
        raise IndexError
    monkeypatch.setattr(ledger, "fetch_rate", nothing)
    refused(f.get("/rate?base=AAA&quote=TWD&date=2025-09-05"), 404, "Enter it yourself")
    for query in ("base=dkk&quote=TWD&date=2025-09-05", "base=DKK&quote=TWD&date=2025-9-5", "base=DKK&quote=TWD&date=2025-02-30", "base=DKK&quote=TWD"):
        refused(f.get(f"/rate?{query}"), 400)


def test_everything_survives_a_restart(sent):
    with TestClient(app) as c:
        c.post(API + "/login", json={"email": "f@example.com"})
        token = c.post(API + "/verify", json={"email": "f@example.com", "code": sent["f@example.com"]}).cookies[ledger.COOKIE]
        path = f"/books/{Person(c, token).post('/books', SETUP).json()['id']}"
        before = Person(c, token).get(path).json()
    with TestClient(app) as c:
        assert Person(c, token).get(path).json() == before


def test_a_broken_database_does_not_stop_the_site(sent, tmp_path):
    (tmp_path / "ledger.duckdb").write_text("this is not a database, it is only a long line of text" * 100)
    with TestClient(app) as c:
        refused(c.get(API + "/me"), 503, "not available")
    assert (tmp_path / "ledger.duckdb").read_text().startswith("this is not a database")


@pytest.fixture
def full(tmp_path):
    store = Store()
    store.open(tmp_path / "a.duckdb")
    with store.work() as sql:
        sql("""insert into books values ('b1', '波羅的海 "trip"', 'trip', 'DKK', 'TWD', 'Asia/Taipei', '[{"name":"Food","split":null}]', '2026-12-25 01:02:03.456789', '2026-12-20')""")
        sql("insert into members values ('m1', 'b1', 'F', 'f@example.com', 0), ('m2', 'b1', 'Y', null, 1)")
        sql("""insert into expenses values ('b1', 'entry-0001', 'Hotel 旅館', 999999999999.99, 'DKK', 0.1::double + 0.2::double, 'Manual', null, 'm1', null,
            '2025-09-05 20:30', 'Europe/Prague', '2025-09-06 02:30', 'Asia/Taipei', '2025-09-05 18:30', 'f@example.com', '{"m1": 999999999999, "m2": 0.99}')""")
        sql("insert into payments values ('b1', 'pay-0001', 'm2', 'm1', 88332, 1766700000000, 'f@example.com')")
        sql("insert into sessions values ('secret-token', 'f@example.com', 1)")
    yield store
    store.close()


def read(store, table):
    with store.work() as sql:
        return sql(f"select * from {table} order by id")


def test_backups_are_daily_and_only_when_something_changed(full):
    sent, day = [], 86_400_000
    send = lambda *message: sent.append(message)

    def fail(*_):
        raise OSError("mail is down")
    with pytest.raises(OSError):
        backup.back_up(full, fail, day)
    assert backup.back_up(full, send, day)
    assert not backup.back_up(full, send, day + 3_600_000)
    assert not backup.back_up(full, send, 2 * day)
    with full.work() as sql:
        sql("update books set name = 'Baltics'")
    assert backup.back_up(full, send, 2 * day + 3_600_000)
    assert [m[:3] for m in sent] == [("1970-01-02", 1, 1), ("1970-01-03", 1, 1)]


def test_an_empty_ledger_sends_no_backup(tmp_path):
    store = Store()
    store.open(tmp_path / "empty.duckdb")
    assert not backup.back_up(store, lambda *_: pytest.fail("nothing to send"))
    store.close()


def test_a_backup_restores_everything_exactly(full, tmp_path):
    sent = []
    backup.back_up(full, lambda *message: sent.append(message))
    text = backup.gzip.decompress(sent[0][3]).decode()
    assert "secret-token" not in text
    copy = Store()
    copy.open(tmp_path / "b.duckdb")
    with copy.work() as sql:
        backup.restore(sql, json.loads(text))
    for table in backup.TABLES:
        assert read(copy, table) == read(full, table), table
    with pytest.raises(ValueError, match="already has books"), copy.work() as sql:
        backup.restore(sql, json.loads(text))
    copy.close()


def test_a_backup_from_before_the_newest_columns_still_restores(full, tmp_path):
    with full.work() as sql:
        old = backup.dump(sql)
    del old["payments"], old["books"][0]["start_date"], old["expenses"][0]["payers"]
    copy = Store()
    copy.open(tmp_path / "b.duckdb")
    with copy.work() as sql:
        backup.restore(sql, old)
    assert (read(copy, "books")[0]["start_date"], read(copy, "expenses")[0]["payers"], read(copy, "payments")) == (None, None, [])
    copy.close()


def test_restore_command(full, tmp_path, monkeypatch, capsys):
    with full.work() as sql:
        (tmp_path / "ledger.json.gz").write_bytes(backup.gzip.compress(json.dumps(backup.dump(sql)).encode()))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "new"))
    monkeypatch.setattr("sys.argv", ["backup", str(tmp_path / "ledger.json.gz")])
    backup.main()
    assert "Restored 1 books and 1 entries" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="already has books"):
        backup.main()


class Server:
    def __init__(self, host, port, timeout):
        self.log = [type(self).__name__, host, port]
        Server.last = self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def starttls(self):
        self.log.append("tls")

    def login(self, *who):
        self.log.append(who)

    def send_message(self, message):
        self.message = message


@pytest.mark.parametrize("url, log", [
    ("smtps://me%40example.com:a%3Ab@smtp.example.com:465", ["Secure", "smtp.example.com", 465, ("me@example.com", "a:b")]),
    ("smtp://me:pw@smtp.example.com", ["Server", "smtp.example.com", 587, "tls", ("me", "pw")]),
])
def test_email_is_sent_over_an_encrypted_connection(monkeypatch, url, log):
    monkeypatch.setattr(mail.smtplib, "SMTP", Server)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", type("Secure", (Server,), {}))
    monkeypatch.setenv("LEDGER_SMTP_URL", url)
    monkeypatch.setenv("LEDGER_MAIL_FROM", "Ledger <me@example.com>")
    mail.send_code("f@example.com", "012345", 10)
    assert Server.last.log == log and Server.last.message["To"] == "f@example.com" and "012345" in Server.last.message["Subject"]
    monkeypatch.setenv("LEDGER_BACKUP_TO", "box@example.com")
    backup.send_backup("2026-12-27", 1, 2, b"packed")
    [file] = Server.last.message.iter_attachments()
    assert file.get_filename() == "ledger-2026-12-27.json.gz" and file.get_content() == b"packed" and Server.last.message["To"] == "box@example.com"


def test_time_zones_convert_both_ways():
    assert to_utc("2025-09-05T10:00", "Europe/Prague").isoformat() == "2025-09-05T08:00:00+00:00"
    assert wall(to_utc("2025-09-05T20:30", "Europe/Prague"), "Asia/Taipei") == "2025-09-06T02:30"
    assert to_utc("2026-01-01T00:30", "Asia/Taipei").isoformat() == "2025-12-31T16:30:00+00:00"


def browser(expression):
    script = f"import {{ toUtc }} from './page/core.js'; console.log(JSON.stringify({expression}))"
    return json.loads(subprocess.run(["node", "--input-type=module", "-e", script], cwd=HERE, capture_output=True, text=True, check=True).stdout)


def test_the_server_knows_every_time_zone_the_browser_offers():
    zones = browser("Intl.supportedValuesOf('timeZone')")
    assert len(zones) > 400 and [z for z in zones if is_zone(z) != z] == []


def test_browser_and_server_agree_when_the_clock_changes():
    zones = ["Asia/Taipei", "Europe/Copenhagen", "Europe/London", "Europe/Riga", "America/New_York", "Australia/Sydney", "Asia/Kolkata", "UTC"]
    times = [f"2025-{day}T{hour:02}:30" for day in ("01-15", "03-09", "03-30", "04-06", "07-01", "10-05", "10-26", "11-02", "12-31") for hour in range(24)]
    rows = browser(f"{json.dumps(zones)}.flatMap(z => {json.dumps(times)}.map(t => [t, z, toUtc(t, z).toISOString().slice(0, 16)]))")
    assert [r for r in rows if to_utc(r[0], r[1]).strftime("%Y-%m-%dT%H:%M") != r[2]] == []


def test_the_arithmetic_on_the_page():
    result = subprocess.run(["node", "--test", "test_core.mjs"], cwd=HERE, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout


def test_the_page_works_under_any_address():
    page = (HERE / "page/index.html").read_text()
    icons = [i["src"] for i in json.loads((HERE / "page/app.webmanifest").read_text())["icons"]]
    files = re.findall(r'(?:src|href)="([^"]+)"', page) + icons
    assert len(files) > 6
    for file in files:
        assert (HERE / "page" / file).is_file(), file


def test_the_page_only_talks_to_this_api():
    script = (HERE / "page/app.js").read_text()
    assert re.findall(r"fetch\('([^']+)'", script) == [API]
    assert not re.search(r"https?://", script)
