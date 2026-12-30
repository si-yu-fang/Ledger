import os
import smtplib
import threading
import urllib.request
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import dev


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LEDGER_ALLOWED_EMAILS", "")
    monkeypatch.setattr(dev, "SETTINGS", tmp_path / ".env")
    monkeypatch.delenv("LEDGER_SMTP_URL", raising=False)
    with TestClient(dev.app) as c:
        yield c


@pytest.mark.parametrize("address", ["/", "/tool/ledger"])
def test_short_addresses_lead_to_the_page(client, address):
    r = client.get(address)
    assert r.status_code == 200 and str(r.url).endswith("/tool/ledger/") and '<div id="app">' in r.text


def test_the_demo_link_signs_in(client):
    r = client.get(f"/open/{dev.demo_key()}")
    assert r.status_code == 200 and str(r.url).endswith("/tool/ledger/")
    assert client.get("/api/ledger/me").json() == {"email": dev.DEMO, "books": [], "read_at": "22:00"}


def test_the_admin_link_needs_an_admin(client, monkeypatch):
    monkeypatch.delenv("LEDGER_ADMIN_EMAIL", raising=False)
    assert dev.demo_key("admin") != dev.demo_key()
    assert client.get(f"/open/{dev.demo_key('admin')}").status_code == 404
    monkeypatch.setenv("LEDGER_ADMIN_EMAIL", "Boss@example.com")
    client.get(f"/open/{dev.demo_key('admin')}")
    me = client.get("/api/ledger/me").json()
    assert me["email"] == "boss@example.com" and me["admin"] == {"waiting": 0, "mail": False, "drive": False, "drive_failed": False, "backup_failed": False}


def test_a_wrong_demo_link_does_not(client):
    assert client.get("/open/wrong").status_code == 404
    assert client.get("/api/ledger/me").status_code == 401


def test_settings_file(tmp_path, monkeypatch):
    monkeypatch.setenv("LEDGER_A", "kept")
    monkeypatch.setattr(os, "environ", dict(os.environ))
    (tmp_path / ".env").write_text("# LEDGER_C=1\nLEDGER_A=changed\nLEDGER_B = smtps://a%40b.c:d=e@host:465\n\n")
    dev.read_settings(tmp_path / ".env")
    assert (os.environ["LEDGER_A"], os.environ["LEDGER_B"], "LEDGER_C" in os.environ) == ("kept", "smtps://a%40b.c:d=e@host:465", False)
    dev.read_settings(tmp_path / "missing")


@pytest.fixture
def asked(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(os, "environ", {k: v for k, v in os.environ.items() if not k.startswith("LEDGER_")})
    monkeypatch.setattr(dev, "SETTINGS", tmp_path / ".env")
    monkeypatch.setattr("builtins.input", lambda _: " Me@Gmail.com ")
    monkeypatch.setattr(dev, "getpass", lambda _: "abcd efgh ijkl mnop")
    monkeypatch.setattr(dev.mail, "send", lambda to, *_: sent.append(to))
    return sent


def test_mail_setup_sends_a_test_and_keeps_other_settings(asked, tmp_path, capsys):
    file = tmp_path / ".env"
    file.write_text("# mine\nLEDGER_ALLOWED_EMAILS=friend@example.com\nLEDGER_SMTP_URL=old\nLEDGER_BACKUP_TO=box@example.com\n")
    dev.read_settings(file)
    dev.set_up_mail()
    assert asked == ["me@gmail.com"] and file.stat().st_mode & 0o777 == 0o600
    assert file.read_text().splitlines() == [
        "# mine", "LEDGER_ALLOWED_EMAILS=friend@example.com", "LEDGER_BACKUP_TO=box@example.com", "LEDGER_SMTP_URL=smtps://me%40gmail.com:abcdefghijklmnop@smtp.gmail.com:465",
        "LEDGER_MAIL_FROM=Ledger <me@gmail.com>", "LEDGER_ADMIN_EMAIL=me@gmail.com"]
    assert "abcd" not in capsys.readouterr().out


@pytest.mark.parametrize("error, words", [(smtplib.SMTPAuthenticationError(535, b"no"), "did not accept"), (OSError("offline"), "offline")])
def test_mail_setup_saves_nothing_when_it_fails(asked, tmp_path, monkeypatch, error, words):
    def fail(*_):
        raise error
    monkeypatch.setattr(dev.mail, "send", fail)
    with pytest.raises(SystemExit, match=words):
        dev.set_up_mail()
    assert not (tmp_path / ".env").exists()


def test_new_settings_work_without_a_restart(client, tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", {k: v for k, v in os.environ.items() if k != "LEDGER_ALLOWED_EMAILS"})
    monkeypatch.setattr(dev.mail, "send", lambda *_: None)
    assert client.post("/api/ledger/login", json={"email": "me@gmail.com"}).json() == {"mailed": False}
    dev.write_settings(tmp_path / ".env", {"LEDGER_SMTP_URL": "smtps://a:b@host"})
    assert client.post("/api/ledger/login", json={"email": "me@gmail.com"}).json() == {"mailed": True}


@pytest.fixture
def google(asked, monkeypatch):
    calls = []

    def browser(link):
        asked = {k: v[0] for k, v in parse_qs(urlsplit(link).query).items()}
        calls.append(asked)
        answers = ["state=wrong&code=bad", f"state={asked['state']}&{google.answer}"]
        threading.Thread(target=lambda: [urllib.request.urlopen(f"{asked['redirect_uri']}/?{a}") for a in answers[1:]], daemon=True).start()

    google = type("Google", (), {"answer": "code=good", "calls": calls})
    monkeypatch.setattr("builtins.input", lambda _: "me.apps.googleusercontent.com")
    monkeypatch.setattr(dev, "getpass", lambda _: "hush")
    monkeypatch.setattr(dev.webbrowser, "open", browser)
    monkeypatch.setattr(dev.drive, "call", lambda url, data=None, *_: calls.append(data) or {"refresh_token": "long-lived"})
    monkeypatch.setattr(dev.drive, "folder", lambda *_: "folder-id")
    return google


def test_drive_setup(google, tmp_path, capsys):
    dev.set_up_drive()
    asked, traded = google.calls
    assert asked["scope"] == "https://www.googleapis.com/auth/drive.file" and asked["code_challenge_method"] == "S256"
    assert b"code=good" in traded and b"code_verifier=" in traded
    assert (tmp_path / ".env").read_text().splitlines() == [
        "LEDGER_DRIVE_CLIENT_ID=me.apps.googleusercontent.com", "LEDGER_DRIVE_CLIENT_SECRET=hush", "LEDGER_DRIVE_REFRESH_TOKEN=long-lived"]
    out = capsys.readouterr().out
    assert "hush" not in out and "long-lived" not in out


def test_drive_setup_saves_nothing_when_refused(google, tmp_path):
    google.answer = "error=access_denied"
    with pytest.raises(SystemExit, match="access_denied"):
        dev.set_up_drive()
    assert not (tmp_path / ".env").exists()


def test_drive_setup_waits_until_drive_is_on(google, tmp_path, monkeypatch, capsys):
    answers = [RuntimeError("Google answered 403: Google Drive API has not been used in project 12 before or it is disabled")] * 2 + ["folder-id"]

    def folder(*_):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr("builtins.input", lambda _: "12-me.apps.googleusercontent.com")
    monkeypatch.setattr(dev.drive, "folder", folder)
    dev.set_up_drive()
    assert not answers and len(google.calls) == 2 and "LEDGER_DRIVE_REFRESH_TOKEN=long-lived" in (tmp_path / ".env").read_text()
    assert capsys.readouterr().out.count("drive.googleapis.com?project=12\n") == 2


def test_drive_setup_stops_at_other_problems(google, tmp_path, monkeypatch):
    def folder(*_):
        raise RuntimeError("Google answered 500: broken")
    monkeypatch.setattr(dev.drive, "folder", folder)
    with pytest.raises(SystemExit, match="500"):
        dev.set_up_drive()
    assert not (tmp_path / ".env").exists()
