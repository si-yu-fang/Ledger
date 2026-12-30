import csv
import io
import json
import re
import ssl
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import duckdb
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from projects.ledger import backup, drive, mail, original, photos, router as ledger
from projects.ledger.models import is_zone
from projects.ledger.store import Store
from projects.ledger.times import to_utc, wall

HERE = Path(__file__).resolve().parent
API = "/api/ledger"
app = FastAPI()
app.include_router(ledger.router, prefix=API)
app.mount(original.PATH, original.app)

SETUP = {
    "mode": "trip", "name": "波羅的海", "currency": "DKK", "settle_currency": "DKK", "home_tz": "Asia/Taipei", "start_date": "2025-09-01",
    "categories": [{"name": "Food", "split": None}, {"name": "Drinks"}, {"name": "Supermarket", "split": {"Food": 50, "Drinks": 50}}],
    "members": [{"name": "F", "email": "f@example.com"}, {"name": "Y", "email": " Y@Example.com "}],
}


PHOTO = b"\xff\xd8\xff the photo"


class Person:
    def __init__(self, client, token=""):
        self.client, self.headers = client, {"cookie": f"{ledger.COOKIE}={token}"}

    def call(self, method, path, body=None):
        self.client.cookies.clear()
        if path.endswith(("/receipt", "/photo")) and method in ("POST", "PUT"):
            return self.client.request(method, API + path, content=body if isinstance(body, bytes) else PHOTO, headers=self.headers | {"content-type": "image/jpeg"})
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
    monkeypatch.setenv("LEDGER_READ_AT", "now")
    monkeypatch.setattr(photos, "CHECK_SECONDS", 3600)
    for name in ("ADMIN_EMAIL", "SMTP_URL", "MAIL_FROM", "BACKUP_TO", "DRIVE_CLIENT_ID", "DRIVE_CLIENT_SECRET", "DRIVE_REFRESH_TOKEN"):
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
        "payers": None, "shares": None, "reference": "", "local_time": "2025-09-05T20:30:00.000", "local_tz": "Europe/Prague"}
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
    assert Person(client, r.cookies[ledger.COOKIE]).get("/me").json() == {"email": "f@example.com", "books": [], "read_at": None}
    refused(guest.post("/verify", {"email": "f@example.com", "code": sent["f@example.com"]}), 400, "expired")


def test_strangers_get_the_same_answer_but_no_email(client, sent):
    guest = Person(client)
    r = guest.post("/login", {"email": "stranger@example.com"})
    assert (r.status_code, r.json()) == (200, {"mailed": False}) and not sent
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


def test_strangers_cannot_use_up_every_sign_in(client, sent, monkeypatch):
    monkeypatch.setattr(ledger, "MAX_CODES", 3)
    answers = [Person(client).post("/login", {"email": f"stranger{i}@example.com"}) for i in range(5)]
    assert {(r.status_code, r.text) for r in answers} == {(200, '{"mailed":false}')} and len(ledger.codes) == 3
    assert Person(client).post("/login", {"email": "f@example.com"}).status_code == 200 and "f@example.com" in sent


def test_codes_run_out(client, sent, monkeypatch):
    guest = Person(client)
    guest.post("/login", {"email": "f@example.com"})
    later = time.time() + ledger.CODE_MINUTES * 60 + 1
    monkeypatch.setattr(ledger.time, "time", lambda: later)
    refused(guest.post("/verify", {"email": "f@example.com", "code": sent["f@example.com"]}), 400, "expired")


def test_a_new_code_replaces_the_old_one_and_gets_its_full_time(client, sent, monkeypatch):
    guest = Person(client)
    guest.post("/login", {"email": "f@example.com"})
    first, start = sent["f@example.com"], time.time()
    monkeypatch.setattr(ledger.secrets, "randbelow", lambda _: (int(first) + 1) % 10**6)
    monkeypatch.setattr(ledger.time, "time", lambda: start + 9 * 60)
    guest.post("/login", {"email": "f@example.com"})
    refused(guest.post("/verify", {"email": "f@example.com", "code": first}), 400, "not right")
    monkeypatch.setattr(ledger.time, "time", lambda: start + 18 * 60)
    assert guest.post("/verify", {"email": "f@example.com", "code": sent["f@example.com"]}).status_code == 200


def test_the_page_is_told_whether_email_is_set_up(client, monkeypatch):
    monkeypatch.setenv("LEDGER_SMTP_URL", "smtps://a:b@smtp.example.com")
    answers = [Person(client).post("/login", {"email": e}).json() for e in ("f@example.com", "stranger@example.com")]
    assert answers == [{"mailed": True}] * 2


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
    assert book["categories"] == [{"name": "Food", "split": None, "shares": None}, {"name": "Drinks", "split": None, "shares": None}, {"name": "Supermarket", "split": {"Food": 50, "Drinks": 50}, "shares": None}]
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
    for used in ({"paid_by": trip.Y}, {"shares": {trip.Y: 1}}, {"amount": 30, "payers": {trip.F: 20, trip.Y: 10}}):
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
    ({"currency": "EUR", "rate": 7.4, "rate_source": ""}, "Rate source"), ({"paid_by": "nobody"}, "Choose who paid"), ({"shares": {"nobody": 1}}, "Choose who it was for"), ({"shares": {}}, "Choose who it was for"),
    ({"shares": {"x": 0}}, "Choose who it was for"), ({"shares": {"x": -1}}, "shares from 0"), ({"reference": "x" * 201}, "200 characters"), ({"local_time": "2025-09-05T10:00:61.000"}, "date and time"),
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
    assert {k: e[k] for k in ("name", "amount", "currency", "rate", "rate_source", "category", "paid_by", "payers", "shares", "reference", "local_time", "local_tz")} == trip.entry | {"rate": 1}
    assert (e["home_time"], e["home_tz"], e["updated_by"]) == ("2025-09-06T02:30", "Asia/Taipei", "y@example.com")


def test_foreign_money_and_several_payers(trip):
    entry = trip.entry | {"amount": 0.3, "currency": "EUR", "rate": 7.4637, "rate_source": "Manual", "payers": {trip.F: 0.1, trip.Y: 0.2}, "shares": {trip.F: 0, trip.Y: 1.5}}
    assert trip.f.put(f"{trip.path}/expenses/entry-0001", entry).status_code == 200
    [e] = trip.read()["expenses"]
    assert (e["amount"], e["rate"], e["payers"], e["shares"]) == (0.3, 7.4637, entry["payers"], {trip.Y: 1.5})


def test_newest_entry_is_first_in_real_time_not_local_time(trip):
    trip.f.put(f"{trip.path}/expenses/entry-taipei", trip.entry | {"local_time": "2025-09-05T21:00", "local_tz": "Asia/Taipei"})
    trip.f.put(f"{trip.path}/expenses/entry-prague", trip.entry | {"local_time": "2025-09-05T20:00"})
    assert [e["id"] for e in trip.read()["expenses"]] == ["entry-prague", "entry-taipei"]


def test_who_saved_last_and_when(trip, monkeypatch):
    address = f"{trip.path}/expenses/entry-0001"
    for person, at in ((trip.f, 1_000), (trip.y, 2_000)):
        monkeypatch.setattr(ledger, "now_ms", lambda: at)
        assert person.put(address, trip.entry).status_code == 200
    [e] = trip.read()["expenses"]
    assert (e["created_at"], e["updated_at"], e["updated_by"]) == (1_000, 2_000, "y@example.com")


def test_default_shares_of_a_category(trip):
    members = trip.read()["members"]
    change = SETUP | {"members": members, "categories": [{"name": "Food", "shares": {trip.F: 2, trip.Y: 1, "gone": 3}}, {"name": "Drinks", "shares": {"gone": 1}}]}
    assert trip.f.put(trip.path, change).status_code == 200
    assert [c["shares"] for c in trip.read()["categories"]] == [{trip.F: 2, trip.Y: 1}, None]
    assert trip.f.put(trip.path, change | {"removed": [trip.Y]}).status_code == 200
    assert trip.read()["categories"][0]["shares"] == {trip.F: 2}


def test_the_download_has_one_row_per_entry(entry, monkeypatch):
    f, first = entry.f, entry.entry | {"local_time": "2025-09-05T20:30:05.123", "reference": "=Order 7", "shares": {entry.F: 2, entry.Y: 1}}
    monkeypatch.setenv("LEDGER_ADMIN_EMAIL", "f@example.com")
    monkeypatch.setattr(photos, "due", lambda: 2**62)
    monkeypatch.setattr(photos, "run_reader", lambda *_: FOUND | {"amount": 9.42, "currency": "DKK", "items": [*ITEMS, {"name": "CARD FEE", "amount": 1.67}]})
    f.put(entry.at, first)
    f.put(f"{entry.at}/photo")
    photos.read_next(ledger.store)
    f.put(f"{entry.path}/expenses/entry-0002", entry.entry | {
        "name": "Taxi, late", "local_time": "2025-09-06T09:00", "local_tz": "Asia/Taipei", "currency": "EUR", "amount": 10, "rate": 7.4637, "rate_source": "Manual", "payers": {entry.F: 4, entry.Y: 6}})
    late, row = f.get(f"{entry.path}/export.json").json()[::-1]
    assert list(row) == [
        "when", "time", "place", "id", "name", "who", "category", "price", "currency", "exchange_target_currency", "exchange_rate", "rate_source", "converted", "receipt", "link",
        "reference", "created_at", "updated_at", "updated_by"]
    assert (row["when"], row["time"], row["place"]) == ("Prague UTC+02:00 2025-09-05 20:30:05.123", "2025-09-05T20:30:05.123+02:00", "Europe/Prague")
    assert row["who"] == {"F": {"paid": 7.75, "share": 2}, "Y": {"paid": 0, "share": 1}} and row["updated_by"] == "F" and row["reference"] == "=Order 7"
    assert row["receipt"] == {"state": "read", "items": [{"name": "Gin", "amount": 5.0}, {"name": "Bread", "amount": 2.75}], "card_fee": 1.67, "total": 9.42, "currency": "DKK", "difference": 1.67}
    assert late["who"] == {"F": {"paid": 4, "share": 1}, "Y": {"paid": 6, "share": 1}} and (late["converted"], late["exchange_target_currency"], late["receipt"]) == (74.64, "DKK", None)
    a, b = csv.DictReader(io.StringIO(f.get(f"{entry.path}/export.csv").text))
    assert (a["F share"], a["Y paid"], a["receipt_items"], a["card_fee"], a["difference"], a["reference"]) == ("2", "0", "Gin 5.00; Bread 2.75", "1.67", "1.67", "'=Order 7")
    assert (b["name"], b["price"], b["receipt_state"]) == ("Taxi, late", "10", "")


def test_an_empty_book_downloads_as_an_empty_file(trip):
    assert trip.f.get(f"{trip.path}/export.json").json() == [] and trip.f.get(f"{trip.path}/export.csv").text == ""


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


FOUND = {"shop": "Cafe", "amount": 7.75, "currency": "EUR", "date": "2026-12-20", "time": "14:05", "sure": True}


def test_scanning_a_receipt(f, monkeypatch):
    seen = []
    monkeypatch.setattr(photos, "run_reader", lambda photo: seen.append(photo) or FOUND)
    r = f.post("/receipt", b"the photo")
    assert (r.status_code, r.json(), seen) == (200, FOUND, [b"the photo"])
    assert f.get("/me").json()["books"] == []


def test_photos_that_do_not_work(f, monkeypatch):
    refused(f.post("/receipt", b"not a photo"), 422, "could not be read")
    refused(f.post("/receipt", b"x" * (ledger.MAX_PHOTO + 1)), 413)
    refused(f.client.post(API + "/receipt", json={}, headers=f.headers), 415, "photo")
    monkeypatch.setattr(photos, "run_reader", lambda _: FOUND | {"amount": None, "shop": None})
    refused(f.post("/receipt"), 422, "No receipt found")
    assert not photos.reader_lock.locked()


ITEMS = [{"name": "Gin", "amount": 5.0, "discount": 1.0}, {"name": "Bread", "amount": 2.75}]


@pytest.fixture
def entry(trip, monkeypatch):
    monkeypatch.setenv("LEDGER_READ_AT", "22:00 Europe/Copenhagen")
    monkeypatch.setattr(photos, "run_reader", lambda photo, _=0: FOUND | {"items": ITEMS})
    trip.entry |= {"amount": 7.75, "currency": "DKK"}
    trip.at = f"{trip.path}/expenses/entry-0001"
    assert trip.f.put(trip.at, trip.entry).status_code == 200
    trip.receipt = lambda who=trip.f: who.get(trip.path).json()["expenses"][0]["receipt"]
    return trip


def files(tmp_path):
    return sorted((tmp_path / "receipts").glob("*"))


def test_a_photo_waits_for_the_night_and_is_then_read(entry, tmp_path, monkeypatch):
    assert entry.receipt() is None
    assert entry.f.put(f"{entry.at}/photo").status_code == 200
    assert entry.receipt()["state"] == "waiting" and len(files(tmp_path)) == 1
    refused(entry.f.post("/receipt"), 409, "at night")
    assert not photos.read_next(ledger.store)
    monkeypatch.setattr(photos, "due", lambda: 2**62)
    assert photos.read_next(ledger.store) and not photos.read_next(ledger.store)
    assert entry.receipt(entry.y) == {"state": "read", "link": None, "items": [{"name": "Gin", "amount": 5.0}, {"name": "Bread", "amount": 2.75}], "card_fee": None, "total": 7.75, "currency": "EUR"}
    shown = entry.y.get(f"{entry.at}/photo")
    assert (shown.content, shown.headers["content-type"], shown.headers["x-content-type-options"]) == (PHOTO, "image/jpeg", "nosniff")


def test_replacing_and_removing_photos_leaves_no_files(entry, tmp_path):
    refused(entry.f.get(f"{entry.at}/photo"), 404)
    refused(entry.f.put(f"{entry.path}/expenses/entry-0002/photo"), 404, "Save the entry first")
    refused(entry.f.put(f"{entry.at}/photo", b"<svg>"), 415)
    for photo in (PHOTO, PHOTO + b"2"):
        entry.f.put(f"{entry.at}/photo", photo)
    assert [f.read_bytes() for f in files(tmp_path)] == [PHOTO + b"2"]
    assert entry.f.delete(f"{entry.at}/photo").status_code == 200
    assert files(tmp_path) == [] and entry.receipt() is None
    entry.f.put(f"{entry.at}/photo")
    entry.f.delete(entry.at)
    assert files(tmp_path) == []


def test_photos_cannot_fill_the_disk(entry, tmp_path, monkeypatch):
    entry.f.put(f"{entry.at}/photo")
    monkeypatch.setattr(photos, "MAX_STORED", len(PHOTO) + 1)
    refused(entry.f.put(f"{entry.at}/photo", PHOTO + b"2"), 507, "no room")
    assert [f.read_bytes() for f in files(tmp_path)] == [PHOTO]


def test_a_photo_that_cannot_be_read_does_not_block_the_next(entry, monkeypatch):
    def fail(*_):
        raise RuntimeError("too dark")
    entry.f.put(f"{entry.at}/photo")
    monkeypatch.setattr(photos, "due", lambda: 2**62)
    monkeypatch.setattr(photos, "run_reader", fail)
    assert photos.read_next(ledger.store) and not photos.read_next(ledger.store)
    assert entry.receipt()["state"] == "failed" and entry.receipt()["items"] == []


def test_stopping_the_site_keeps_the_photo_waiting(entry, monkeypatch):
    def killed(*_):
        photos.stop()
        raise RuntimeError("killed")
    entry.f.put(f"{entry.at}/photo")
    monkeypatch.setattr(photos, "due", lambda: 2**62)
    monkeypatch.setattr(photos, "run_reader", killed)
    assert not photos.read_next(ledger.store) and entry.receipt()["state"] == "waiting"


@pytest.mark.parametrize("setting, now, expected", [
    ("22:00 Europe/Copenhagen", "2026-12-29T20:59", "2026-12-28T21:00"), ("22:00 Europe/Copenhagen", "2026-12-29T21:00", "2026-12-29T21:00"),
    ("22:00 Europe/Copenhagen", "2026-07-01T20:30", "2026-07-01T20:00"), ("03:30 Asia/Taipei", "2026-12-29T19:31", "2026-12-29T19:30"),
    ("late", "2026-12-29T21:00", "2026-12-29T21:00"), ("", "2026-12-29T21:00", "2026-12-29T21:00"),
])
def test_when_receipts_are_read(monkeypatch, setting, now, expected):
    stamp = lambda text: datetime.fromisoformat(text + "+00:00").timestamp()
    monkeypatch.setenv("LEDGER_READ_AT", setting)
    photos.start()
    assert photos.due(stamp(now)) == stamp(expected) * 1000


def test_only_the_admin_can_start_reading(entry, monkeypatch):
    entry.f.put(f"{entry.at}/photo")
    monkeypatch.setenv("LEDGER_ADMIN_EMAIL", "F@example.com")
    refused(entry.y.post("/read-now"), 403)
    assert "admin" not in entry.y.get("/me").json()
    assert entry.f.get("/me").json()["admin"] == {"waiting": 1, "mail": False, "drive": False, "drive_failed": False, "backup_failed": False}
    assert not photos.read_next(ledger.store)
    assert entry.f.post("/read-now").status_code == 200
    assert photos.read_next(ledger.store) and entry.f.get("/me").json()["admin"]["waiting"] == 0


class Google(BaseHTTPRequestHandler):
    def do_GET(self):
        self.answer()

    def do_POST(self):
        self.answer(self.rfile.read(int(self.headers["Content-Length"])))

    def answer(self, body=b""):
        g, path = self.server, self.path
        g.seen.append((path, body))
        if path == "/token":
            reply = {"access_token": "short", "expires_in": 3600}
        elif self.headers["Authorization"] != "Bearer short" or g.broken:
            return self.send_error(403)
        elif path.startswith("/upload"):
            g.photo = body.split(b"image/jpeg\r\n\r\n")[1].rsplit(b"\r\n--", 1)[0]
            reply = {"id": "file-1", "webViewLink": "https://drive.google.com/file/d/file-1/view"}
        elif "alt=media" in path:
            reply = None
        else:
            reply = {"id": f"folder-{len(g.seen)}"} if body else {"files": []}
        data = g.photo if reply is None else json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


@pytest.fixture
def google(monkeypatch):
    with ThreadingHTTPServer(("127.0.0.1", 0), Google) as server:
        server.seen, server.broken, server.photo = [], False, b""
        threading.Thread(target=server.serve_forever, daemon=True).start()
        home = f"http://127.0.0.1:{server.server_port}"
        for name, path in (("TOKENS", "/token"), ("FILES", "/files"), ("UPLOAD", "/upload")):
            monkeypatch.setattr(drive, name, home + path)
        for name in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"):
            monkeypatch.setenv(f"LEDGER_DRIVE_{name}", name.lower())
        drive.kept.clear()
        yield server
        server.shutdown()
        drive.kept.clear()


def test_photos_move_to_google_drive(entry, google, tmp_path, monkeypatch):
    entry.f.put(f"{entry.at}/photo")
    assert not photos.send_next(ledger.store)
    monkeypatch.setattr(photos, "due", lambda: 2**62)
    photos.read_next(ledger.store)
    google.broken = True
    with pytest.raises(RuntimeError, match="403"):
        photos.send_next(ledger.store)
    assert len(files(tmp_path)) == 1 and entry.receipt()["state"] == "read"
    google.broken = False
    assert photos.send_next(ledger.store) and not photos.send_next(ledger.store)
    assert google.photo == PHOTO and files(tmp_path) == []
    sent = google.seen[-1][1].decode(errors="replace")
    assert "2025-09-05 Hotel 旅館 7.75 DKK.jpg" in sent
    monkeypatch.setenv("LEDGER_ADMIN_EMAIL", "f@example.com")
    assert entry.receipt()["link"].startswith("https://drive.google.com/") and entry.receipt(entry.y)["link"] is None
    assert entry.y.get(f"{entry.at}/photo").content == PHOTO
    google.broken = True
    refused(entry.y.get(f"{entry.at}/photo"), 404, "not available right now")


def test_the_night_shift_does_everything_by_itself(sent, google, monkeypatch):
    monkeypatch.setattr(photos, "CHECK_SECONDS", 0.02)
    monkeypatch.setattr(photos, "run_reader", lambda *_: FOUND | {"items": ITEMS})
    with TestClient(app) as c:
        c.post(API + "/login", json={"email": "f@example.com"})
        f = Person(c, c.post(API + "/verify", json={"email": "f@example.com", "code": sent["f@example.com"]}).cookies[ledger.COOKIE])
        path = f"/books/{f.post('/books', SETUP).json()['id']}"
        entry = {"name": "Bar", "amount": 7.75, "currency": "DKK", "paid_by": f.get(path).json()["members"][0]["id"], "shares": None, "local_time": "2025-09-05T20:30", "local_tz": "Europe/Prague"}
        f.put(f"{path}/expenses/entry-0001", entry)
        f.put(f"{path}/expenses/entry-0001/photo")
        for _ in range(200):
            if google.photo:
                break
            time.sleep(0.02)
        assert google.photo == PHOTO and f.get(path).json()["expenses"][0]["receipt"]["state"] == "read"


def wait_for(ready):
    for _ in range(200):
        if ready():
            return True
        time.sleep(0.02)


def test_the_admin_sees_when_drive_or_backup_fails(sent, google, monkeypatch):
    def fail(*_):
        raise OSError("mail is down")
    monkeypatch.setattr(photos, "CHECK_SECONDS", 0.02)
    monkeypatch.setattr(photos, "send_next", lambda _: drive.call(drive.FILES))
    monkeypatch.setattr(ledger, "back_up", fail)
    monkeypatch.setenv("LEDGER_SMTP_URL", "smtps://a:b@smtp.example.com")
    monkeypatch.setenv("LEDGER_BACKUP_TO", "f@example.com")
    google.broken = True
    with TestClient(app):
        assert wait_for(lambda: photos.state["drive_failed"] and photos.state["backup_failed"])
        shown = photos.status(ledger.store)
        assert shown["drive_failed"] and shown["backup_failed"]
    monkeypatch.setattr(photos, "send_next", lambda _: False)
    monkeypatch.setattr(ledger, "back_up", lambda *_: True)
    with TestClient(app):
        time.sleep(0.1)
        assert not photos.state["drive_failed"] and not photos.state["backup_failed"]


def test_a_reader_that_hangs_is_stopped(f, monkeypatch):
    monkeypatch.setattr(photos.run_reader, "__defaults__", (0.01,))
    refused(f.post("/receipt"), 422, "could not be read")
    assert not photos.reader_lock.locked()


def test_receipts_are_read_one_at_a_time(f, monkeypatch):
    busy = []

    def slow(_):
        busy.append(1)
        assert len(busy) == 1
        time.sleep(0.05)
        busy.pop()
        return FOUND
    monkeypatch.setattr(photos, "run_reader", slow)
    with ThreadPoolExecutor(4) as pool:
        send = lambda _: f.client.post(API + "/receipt", content=b"x", headers=f.headers | {"content-type": "image/jpeg"}).status_code
        assert list(pool.map(send, range(4))) == [200] * 4


def test_the_reader_does_not_get_the_mail_password(monkeypatch):
    seen, real = {}, subprocess.Popen

    def start(command, env, **rest):
        seen.update(env)
        return real([sys.executable, "-c", "print('{}')"], env=env, **rest)
    monkeypatch.setenv("LEDGER_SMTP_URL", "smtps://a:secret@host")
    monkeypatch.setattr(photos.subprocess, "Popen", start)
    photos.run_reader(b"no mail password")
    assert seen and "secret" not in str(seen)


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
        sql("""insert into expenses values ('b1', 'entry-0001', 'Hotel 旅館', 999999999999.99, 'DKK', 0.1::double + 0.2::double, 'Manual', null, 'm1',
            '2025-09-05 20:30', 'Europe/Prague', '2025-09-06 02:30', 'Asia/Taipei', '2025-09-05 18:30', 'f@example.com', '{"m1": 999999999999, "m2": 0.99}',
            '{"m1": 2, "m2": 1}', 'Order 7', 1766700000123, 1766700000456)""")
        sql("insert into payments values ('b1', 'pay-0001', 'm2', 'm1', 88332, 1766700000000, 'f@example.com')")
        sql("insert into receipts values ('b1', 'entry-0001', 'x.jpg', 'read', '{\"items\": []}', 'file-1', 'https://drive.google.com/x', 1, 2, 'f@example.com')")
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


def test_a_backup_with_the_old_owed_by_restores_as_shares(full, tmp_path):
    with full.work() as sql:
        old = backup.dump(sql)
    for name in ("shares", "reference", "created_at", "updated_at"):
        del old["expenses"][0][name]
    old["expenses"][0]["owed_by"] = "m2"
    copy = Store()
    copy.open(tmp_path / "b.duckdb")
    with copy.work() as sql:
        backup.restore(sql, old)
    [e] = read(copy, "expenses")
    assert (json.loads(e["shares"]), e["reference"], e["created_at"]) == ({"m2": 1}, None, None)
    copy.close()


def test_an_older_database_is_upgraded_once(tmp_path):
    file = tmp_path / "old.duckdb"
    with duckdb.connect(str(file)) as con:
        con.execute("""create table expenses (
            book_id varchar, id varchar, name varchar, amount decimal(18,2), currency varchar, rate double, rate_source varchar,
            category varchar, paid_by varchar, owed_by varchar, local_time timestamp, local_tz varchar, home_time timestamp,
            home_tz varchar, utc_time timestamp, updated_by varchar, payers varchar, primary key (book_id, id))""")
        for entry, owed in (("a", None), ("b", "m2")):
            con.execute("insert into expenses values ('b1', $1, 'Bar', 7.75, 'DKK', 1, null, 'Food', 'm1', $2, '2025-09-05 20:30', 'Europe/Prague', '2025-09-06 02:30', 'Asia/Taipei', '2025-09-05 18:30', 'f@example.com', null)", [entry, owed])
    for _ in range(2):
        store = Store()
        store.open(file)
        rows = read(store, "expenses")
        store.close()
        assert [json.loads(r["shares"] or "null") for r in rows] == [None, {"m2": 1}] and "owed_by" not in rows[0]
        assert [(r["name"], str(r["amount"]), r["paid_by"], r["category"]) for r in rows] == [("Bar", "7.75", "m1", "Food")] * 2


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
    def __init__(self, host, port, timeout, context=None):
        self.context = context
        self.log = [type(self).__name__, host, port]
        Server.last = self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def starttls(self, context):
        self.context = context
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
    assert Server.last.context.verify_mode == ssl.CERT_REQUIRED and Server.last.context.check_hostname
    plain, page = Server.last.message.iter_parts()
    assert all("012345" in part.get_content() and "10 minutes" in part.get_content() for part in (plain, page))
    assert Server.last.message["Message-ID"].endswith("@example.com>") and Server.last.message["Date"]
    monkeypatch.setenv("LEDGER_BACKUP_TO", "box@example.com")
    backup.send_backup("2026-12-27", 1, 2, b"packed")
    [file] = Server.last.message.iter_attachments()
    assert file.get_filename() == "ledger-2026-12-27.json.gz" and file.get_content() == b"packed" and Server.last.message["To"] == "box@example.com"


def test_time_zones_convert_both_ways():
    assert to_utc("2025-09-05T10:00", "Europe/Prague").isoformat() == "2025-09-05T08:00:00+00:00"
    assert wall(to_utc("2025-09-05T20:30", "Europe/Prague"), "Asia/Taipei") == "2025-09-06T02:30"
    assert to_utc("2026-01-01T00:30", "Asia/Taipei").isoformat() == "2025-12-31T16:30:00+00:00"


def browser(expression):
    script = f"import {{ toUtc }} from './web/core.js'; console.log(JSON.stringify({expression}))"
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
    page = (HERE / "web/index.html").read_text()
    icons = [i["src"] for i in json.loads((HERE / "web/app.webmanifest").read_text())["icons"]]
    files = re.findall(r'(?:src|href)="([^"]+)"', page) + icons
    assert len(files) > 6
    for file in files:
        assert (HERE / "web" / file).is_file(), file


def test_the_page_is_served_at_its_own_address(client):
    assert original.PATH == "/tool/ledger"
    page = client.get(original.PATH + "/")
    assert page.status_code == 200 and '<div id="app">' in page.text
    for file in re.findall(r'(?:src|href)="([^"]+)"', page.text):
        answer = client.get(f"{original.PATH}/{file}")
        assert (answer.status_code, answer.headers["cache-control"]) == (200, "no-cache"), file
        assert client.get(f"{original.PATH}/{file}", headers={"if-none-match": answer.headers["etag"]}).status_code == 304
    for private in ("router.py", "../router.py", "..%2frouter.py", ".runtime/ledger.duckdb"):
        assert client.get(f"{original.PATH}/{private}").status_code == 404, private


def test_the_page_only_talks_to_this_api():
    script = (HERE / "web/app.js").read_text()
    assert re.findall(r"fetch\('([^']+)'", script) == [API]
    assert not re.search(r"https?://", script)


def test_the_page_may_open_photos_but_nothing_from_outside():
    page = (HERE / "web/index.html").read_text()
    assert "default-src 'self'; img-src 'self' blob:; base-uri 'none'; form-action 'self'" in page
