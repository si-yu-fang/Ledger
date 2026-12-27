import logging
import os
import smtplib
from email.message import EmailMessage
from urllib.parse import unquote, urlsplit

log = logging.getLogger("uvicorn.error")
setting = lambda name: os.environ.get(f"LEDGER_{name}", "").strip()


def ready():
    return bool(setting("SMTP_URL"))


def send(to, subject, text, attachment=None):
    url = urlsplit(setting("SMTP_URL"))
    user, password = unquote(url.username or ""), unquote(url.password or "")
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = setting("MAIL_FROM") or user, to, subject
    message.set_content(text)
    if attachment:
        name, content = attachment
        message.add_attachment(content, maintype="application", subtype="gzip", filename=name)
    if url.scheme == "smtps":
        server = smtplib.SMTP_SSL(url.hostname, url.port or 465, timeout=10)
    else:
        server = smtplib.SMTP(url.hostname, url.port or 587, timeout=10)
    with server:
        if url.scheme != "smtps":
            server.starttls()
        if user:
            server.login(user, password)
        server.send_message(message)


def send_code(to, code, minutes):
    if not ready():
        log.warning("Ledger sign-in code for %s: %s", to, code)
        return
    send(to, f"{code} is your sign-in code", f"Your sign-in code is {code}. It works for {minutes} minutes.")
