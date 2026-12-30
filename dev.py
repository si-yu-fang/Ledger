import base64
import hashlib
import os
import secrets
import smtplib
import socket
import sys
import webbrowser
from getpass import getpass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import uvicorn
from fastapi import HTTPException
from fastapi.responses import RedirectResponse

from app import API, app
from projects.ledger import drive, mail, original, router as ledger
from projects.ledger.models import clean_email, is_email

ROOT = Path(__file__).resolve().parent
SETTINGS = ROOT / ".env"
DEMO = "demo@example.com"
PORT = 3000


@app.middleware("http")
async def settings(request, call_next):
    read_settings(SETTINGS)
    return await call_next(request)


def demo_key(who="demo"):
    file = ledger.database().parent / f"{who}.key"
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(secrets.token_urlsafe(9))
        file.chmod(0o600)
    return file.read_text().strip()


@app.get("/open/{key}", include_in_schema=False)
def open_demo(key: str):
    admin = clean_email(mail.setting("ADMIN_EMAIL"))
    email = DEMO if secrets.compare_digest(key.encode(), demo_key().encode()) else admin if secrets.compare_digest(key.encode(), demo_key("admin").encode()) else ""
    if not email:
        raise HTTPException(404)
    answer = RedirectResponse(original.PATH + "/", 302, headers={"Cache-Control": "no-store"})
    answer.set_cookie(ledger.COOKIE, ledger.new_session(email), max_age=ledger.SESSION_DAYS * 86_400, path=API, httponly=True, samesite="lax")
    return answer


def read_settings(file):
    for line in file.read_text().splitlines() if file.exists() else []:
        name, found, value = line.partition("=")
        if found and not name.startswith("#"):
            os.environ.setdefault(name.strip(), value.strip())


def write_settings(file, new):
    lines = file.read_text().splitlines() if file.exists() else []
    kept = [line for line in lines if line.partition("=")[0].strip() not in new]
    fresh = file.with_suffix(".new")
    fresh.touch(mode=0o600)
    fresh.write_text("\n".join([*kept, *(f"{name}={value}" for name, value in new.items())]) + "\n")
    fresh.replace(file)


def set_up_mail():
    print("Sign-in codes will be sent from your Gmail address.")
    print("You need an app password, not your normal one: https://myaccount.google.com/apppasswords\n")
    address = clean_email(input("Gmail address: "))
    if not is_email(address):
        sys.exit("That is not an email address. Nothing was saved")
    password = "".join(getpass("App password (it stays hidden): ").split())
    new = {"LEDGER_SMTP_URL": f"smtps://{quote(address, safe='')}:{quote(password, safe='')}@smtp.gmail.com:465", "LEDGER_MAIL_FROM": f"Ledger <{address}>"}
    os.environ.update(new)
    print("Sending a test email to yourself...")
    try:
        mail.send(address, "Ledger can send email", "It works. People you allow can now sign in with a code by email.\n")
    except smtplib.SMTPAuthenticationError:
        sys.exit("Gmail did not accept this address and app password. Nothing was saved")
    except (OSError, smtplib.SMTPException) as error:
        sys.exit(f"The email could not be sent: {error}. Nothing was saved")
    read_settings(SETTINGS)
    write_settings(SETTINGS, new | {name: address for name in ("LEDGER_ADMIN_EMAIL", "LEDGER_BACKUP_TO") if not os.environ.get(name)})
    print(f"Sent. Codes now come by email, and backups go to {mail.setting('BACKUP_TO') or address}. Start the app again to turn backups on")


def wait_for_google(server, state):
    class Answer(BaseHTTPRequestHandler):
        def do_GET(self):
            found = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            if found.get("state") == state:
                server.found = found
            self.send_response(200 if found.get("state") == state else 404)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"You can close this page and go back to the terminal")

        def log_message(self, *_):
            pass

    server.RequestHandlerClass = Answer
    server.found = None
    while not server.found:
        server.handle_request()
    return server.found


def make_folder(project):
    while True:
        try:
            return drive.folder("receipts", "Ledger receipts")
        except RuntimeError as error:
            if "has not been used" not in str(error):
                raise
        print(f"Google Drive is still off for this project. Press Enable on this page:\nhttps://console.cloud.google.com/apis/library/drive.googleapis.com?project={project}\n")
        input("Wait a minute after that, then press Enter here to try again: ")


def set_up_drive():
    print("Receipt photos will be saved in a new folder in your Google Drive.")
    print("The app can only see files it made itself. The README explains where to get these two values.\n")
    client, secret = input("Client ID: ").strip(), getpass("Client secret (it stays hidden): ").strip()
    if not client.endswith(".apps.googleusercontent.com") or not secret:
        sys.exit("The client ID should end in .apps.googleusercontent.com. Nothing was saved")
    state, proof = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    with HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
        back = f"http://127.0.0.1:{server.server_port}"
        link = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": client, "redirect_uri": back, "response_type": "code", "scope": drive.SCOPE, "access_type": "offline", "prompt": "consent", "state": state,
            "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(proof.encode()).digest()).rstrip(b"=").decode(), "code_challenge_method": "S256"})
        print(f"Allow access in your browser. If it does not open, use this link:\n{link}\n")
        webbrowser.open(link)
        found = wait_for_google(server, state)
    if "code" not in found:
        sys.exit(f"Google did not allow it: {found.get('error', 'no code')}. Nothing was saved")
    try:
        answer = drive.call(drive.TOKENS, urlencode({
            "client_id": client, "client_secret": secret, "code": found["code"], "code_verifier": proof, "redirect_uri": back, "grant_type": "authorization_code"}).encode())
        new = {"LEDGER_DRIVE_CLIENT_ID": client, "LEDGER_DRIVE_CLIENT_SECRET": secret, "LEDGER_DRIVE_REFRESH_TOKEN": answer["refresh_token"]}
        os.environ.update(new)
        make_folder(client.partition("-")[0])
    except (OSError, RuntimeError, KeyError) as error:
        sys.exit(f"Google Drive did not work: {error}. Nothing was saved")
    write_settings(SETTINGS, new)
    print('Done. Your Drive now has a folder called "Ledger receipts"')


def addresses():
    yield "localhost"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 1))
            yield s.getsockname()[0]
        except OSError:
            pass


if __name__ == "__main__":
    if sys.argv[1:] == ["mail"]:
        sys.exit(set_up_mail())
    if sys.argv[1:] == ["drive"]:
        sys.exit(set_up_drive())
    read_settings(SETTINGS)
    os.environ.setdefault("DATA_DIR", str(ROOT / "data"))
    for host in addresses():
        print(f"Demo: http://{host}:{PORT}/open/{demo_key()}", flush=True)
        if mail.setting("ADMIN_EMAIL"):
            print(f"You:  http://{host}:{PORT}/open/{demo_key('admin')}", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=PORT, timeout_graceful_shutdown=3)
