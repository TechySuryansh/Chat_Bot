"""Optional email accounts and one-use SMTP password-reset links."""
import hashlib
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
import uuid
from email.message import EmailMessage

from backend.security import WorkspaceError
from backend.workspace_store import workspace


def enabled():
    return os.getenv("NEXA_EMAIL_AUTH") == "1"


def smtp_ready():
    return bool(os.getenv("NEXA_SMTP_HOST") and os.getenv("NEXA_SMTP_FROM"))


def _email(value):
    value = value.strip().lower()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value) or len(value) > 254:
        raise WorkspaceError("Enter a valid email address.")
    return value


def _derive(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**15, r=8, p=1,
                          maxmem=64 * 1024 * 1024).hex()


def register(email, name, password):
    email = _email(email)
    if len(password) < 12:
        raise WorkspaceError("Use at least 12 characters for your password.")
    owner, salt = f"email:{uuid.uuid4()}", secrets.token_hex(16)
    try:
        with workspace() as conn:
            conn.execute("INSERT INTO nexa_accounts VALUES (?,?,?,?,?)",
                         (owner, email, name, salt, _derive(password, salt)))
    except sqlite3.IntegrityError:
        raise WorkspaceError("This email address already has an account.", 409) from None
    return owner, name


def authenticate(email, password):
    email = _email(email)
    with workspace() as conn:
        row = conn.execute("SELECT owner,name,salt,password FROM nexa_accounts WHERE email=?", (email,)).fetchone()
    owner, name, salt, expected = row or ("", "", "0" * 32, "0" * 128)
    if not secrets.compare_digest(_derive(password, salt), expected) or not owner:
        raise WorkspaceError("Email or password is incorrect.", 401)
    return owner, name


def credential_version(owner):
    with workspace() as conn:
        row = conn.execute("SELECT salt FROM nexa_accounts WHERE owner=?", (owner,)).fetchone()
    return row[0] if row else None


def send_reset(email, origin):
    email = _email(email)
    if not smtp_ready():
        raise WorkspaceError("Password reset email is not configured.", 503)
    with workspace() as conn:
        row = conn.execute("SELECT owner FROM nexa_accounts WHERE email=?", (email,)).fetchone()
        if not row:
            return
        owner = row[0]
        token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        conn.execute("DELETE FROM nexa_reset WHERE owner=? OR expires<?", (owner, time.time()))
        conn.execute("INSERT INTO nexa_reset VALUES (?,?,?)", (digest, owner, int(time.time()) + 900))
    message = EmailMessage()
    message["From"] = os.environ["NEXA_SMTP_FROM"]
    message["To"] = email
    message["Subject"] = "Reset your Nexa password"
    message.set_content(f"Open this link within 15 minutes to reset your Nexa password:\n\n{origin}/#reset={token}\n")
    host = os.environ["NEXA_SMTP_HOST"]
    user = os.getenv("NEXA_SMTP_USER")
    tls = ssl.create_default_context()
    try:
        with smtplib.SMTP_SSL(host, int(os.getenv("NEXA_SMTP_PORT", "465")), timeout=10, context=tls) as client:
            if user:
                client.login(user, os.environ["NEXA_SMTP_PASSWORD"])
            client.send_message(message)
    except (OSError, smtplib.SMTPException, KeyError, ValueError):
        raise WorkspaceError("Password reset email is temporarily unavailable.", 503) from None


def reset(token, password):
    if len(password) < 12:
        raise WorkspaceError("Use at least 12 characters for your password.")
    digest = hashlib.sha256(token.encode()).hexdigest()
    with workspace() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT owner FROM nexa_reset WHERE digest=? AND expires>?", (digest, time.time())).fetchone()
        if not row:
            raise WorkspaceError("Reset link is invalid or expired.", 400)
        salt = secrets.token_hex(16)
        conn.execute("UPDATE nexa_accounts SET salt=?,password=? WHERE owner=?", (salt, _derive(password, salt), row[0]))
        conn.execute("DELETE FROM nexa_reset WHERE owner=?", (row[0],))
