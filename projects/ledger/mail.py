import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from urllib.parse import unquote, urlsplit

log = logging.getLogger("uvicorn.error")
setting = lambda name: os.environ.get(f"LEDGER_{name}", "").strip()

CODE_PAGE = """<div style="font:16px/1.5 -apple-system,'Segoe UI',Roboto,sans-serif;color:#111;max-width:420px">
<p style="margin:0">Your sign-in code</p>
<p style="margin:8px 0 16px;font-size:38px;line-height:1.2;font-weight:700;letter-spacing:6px">{code}</p>
<p style="margin:0;color:#555">It works for {minutes} minutes. If you did not ask for it, you can ignore this email.</p>
</div>"""


def ready():
    return bool(setting("SMTP_URL"))


def send(to, subject, text, page=None, attachment=None):
    url = urlsplit(setting("SMTP_URL"))
    user, password = unquote(url.username or ""), unquote(url.password or "")
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = setting("MAIL_FROM") or user, to, subject
    message["Date"] = formatdate()
    message["Message-ID"] = make_msgid(domain=parseaddr(message["From"])[1].rpartition("@")[2] or url.hostname)
    message.set_content(text)
    if page:
        message.add_alternative(page, subtype="html")
    if attachment:
        name, content = attachment
        message.add_attachment(content, maintype="application", subtype="gzip", filename=name)
    trust = ssl.create_default_context()
    if url.scheme == "smtps":
        server = smtplib.SMTP_SSL(url.hostname, url.port or 465, timeout=10, context=trust)
    else:
        server = smtplib.SMTP(url.hostname, url.port or 587, timeout=10)
    with server:
        if url.scheme != "smtps":
            server.starttls(context=trust)
        if user:
            server.login(user, password)
        server.send_message(message)


def send_code(to, code, minutes):
    if not ready():
        log.warning("Ledger sign-in code for %s: %s", to, code)
        return
    send(
        to, f"{code} is your sign-in code",
        f"Your sign-in code is {code}\n\nIt works for {minutes} minutes. If you did not ask for it, you can ignore this email.\n",
        CODE_PAGE.format(code=code, minutes=minutes))
