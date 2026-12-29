import json
import secrets
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode

from .mail import setting

TOKENS = "https://oauth2.googleapis.com/token"
FILES = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"
SCOPE = "https://www.googleapis.com/auth/drive.file"
kept = {}


def ready():
    return all(setting(f"DRIVE_{name}") for name in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"))


def call(url, data=None, headers=None, raw=False):
    request = urllib.request.Request(url, data, headers or {})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            body = reply.read()
    except urllib.error.HTTPError as error:
        detail = error.read(2000).decode(errors="replace")
        raise RuntimeError(f"Google answered {error.code}: {' '.join(detail.split())[:300]}") from None
    return body if raw else json.loads(body)


def token():
    key = setting("DRIVE_REFRESH_TOKEN")
    if kept.get("key") != key or kept["until"] < time.time():
        found = call(TOKENS, urlencode({
            "client_id": setting("DRIVE_CLIENT_ID"), "client_secret": setting("DRIVE_CLIENT_SECRET"), "refresh_token": key, "grant_type": "refresh_token"}).encode())
        kept.clear()
        kept.update(key=key, token=found["access_token"], until=time.time() + found["expires_in"] - 120, folders={})
    return {"Authorization": f"Bearer {kept['token']}"}


def folder(mark, name, parent=None):
    headers = token()
    if mark not in kept["folders"]:
        query = f"appProperties has {{ key='ledger' and value='{mark}' }} and mimeType='{FOLDER}' and trashed=false"
        found = call(f"{FILES}?{urlencode({'q': query, 'fields': 'files(id)'})}", headers=headers)["files"]
        if not found:
            details = {"name": name, "mimeType": FOLDER, "appProperties": {"ledger": mark}} | ({"parents": [parent]} if parent else {})
            found = [call(f"{FILES}?fields=id", json.dumps(details).encode(), headers | {"Content-Type": "application/json"})]
        kept["folders"][mark] = found[0]["id"]
    return kept["folders"][mark]


def upload(book_id, book_name, name, photo):
    parent = folder(book_id, book_name, folder("receipts", "Ledger receipts"))
    line = secrets.token_hex(16)
    details = json.dumps({"name": name, "parents": [parent]}, ensure_ascii=False)
    body = b"".join([
        f"--{line}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{details}\r\n--{line}\r\nContent-Type: image/jpeg\r\n\r\n".encode(),
        photo, f"\r\n--{line}--".encode()])
    try:
        return call(f"{UPLOAD}?uploadType=multipart&fields=id,webViewLink", body, token() | {"Content-Type": f"multipart/related; boundary={line}"})
    except RuntimeError:
        kept.clear()
        raise


def download(file_id):
    return call(f"{FILES}/{file_id}?alt=media", headers=token(), raw=True)
