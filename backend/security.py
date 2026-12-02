"""Identity, storage and workload limits shared by both entry points."""

import hashlib
import os
import sqlite3
import threading
import time
import uuid
from collections import deque
from contextlib import closing, contextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parents[1]
DATABASE = Path(os.environ.get("NEXA_DB", ROOT / ".nexa" / "workspace.sqlite3"))
GOOGLE_ISSUERS = {"https://accounts.google.com", "accounts.google.com"}
MAX_MESSAGE = 4000
MAX_PERSONA = 600
MAX_UPLOAD = 8 * 1024 * 1024


class WorkspaceError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def principal(claims):
    subject = claims.get("sub")
    if claims.get("iss") not in GOOGLE_ISSUERS or not isinstance(subject, str) or not subject:
        raise WorkspaceError("Sign in with a verified Google account.", 401)
    return hashlib.sha256(f"https://accounts.google.com|{subject}".encode()).hexdigest()


def database_connection():
    DATABASE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(DATABASE, flags, 0o600)
    os.close(descriptor)
    return sqlite3.connect(DATABASE, timeout=10, check_same_thread=False)


@contextmanager
def thread_database():
    with closing(database_connection()) as conn, conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS workspace_threads (
                id TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                title TEXT NOT NULL,
                updated INTEGER NOT NULL,
                turns INTEGER NOT NULL DEFAULT 0
            )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS workspace_threads_owner ON workspace_threads(owner, updated)"
        )
        yield conn


def authorize_thread(owner, thread_id):
    with thread_database() as conn:
        row = conn.execute(
            "SELECT 1 FROM workspace_threads WHERE id = ? AND owner = ?", (thread_id, owner)
        ).fetchone()
    if row is None:
        raise WorkspaceError("Conversation not found.", 404)


def list_threads(owner):
    with thread_database() as conn:
        rows = conn.execute(
            "SELECT id, title FROM workspace_threads WHERE owner = ? ORDER BY updated DESC LIMIT 100",
            (owner,),
        ).fetchall()
    return [{"id": thread_id, "title": title} for thread_id, title in rows]


def reserve_turn(owner, thread_id, message):
    with thread_database() as conn:
        conn.execute("BEGIN IMMEDIATE")
        updated = time.time_ns()
        if thread_id is None:
            count = conn.execute(
                "SELECT COUNT(*) FROM workspace_threads WHERE owner = ?", (owner,)
            ).fetchone()[0]
            if count >= 100:
                raise WorkspaceError("This account has reached its conversation limit.", 429)
            thread_id = str(uuid.uuid4())
            title = " ".join(message.split())[:70]
            conn.execute(
                "INSERT INTO workspace_threads (id, owner, title, updated) VALUES (?, ?, ?, ?)",
                (thread_id, owner, title, updated),
            )
        cursor = conn.execute(
            """UPDATE workspace_threads SET turns = turns + 1, updated = ?
               WHERE id = ? AND owner = ? AND turns < 60""",
            (updated, thread_id, owner),
        )
        if not cursor.rowcount:
            row = conn.execute(
                "SELECT 1 FROM workspace_threads WHERE id = ? AND owner = ?", (thread_id, owner)
            ).fetchone()
            if row:
                raise WorkspaceError("This conversation is full. Start a new chat.", 429)
            raise WorkspaceError("Conversation not found.", 404)
    return thread_id


class WorkLimit:
    def __init__(self, per_minute, total_per_minute, parallel):
        self.per_minute = per_minute
        self.total_per_minute = total_per_minute
        self.parallel = parallel
        self.lock = threading.Lock()
        self.recent = deque()
        self.active = set()

    @contextmanager
    def claim(self, owner):
        with self.lock:
            now = time.monotonic()
            while self.recent and self.recent[0][0] <= now - 60:
                self.recent.popleft()
            if owner in self.active:
                raise WorkspaceError("Your previous request is still running.", 429)
            if len(self.active) >= self.parallel:
                raise WorkspaceError("The workspace is busy. Try again shortly.", 429)
            if len(self.recent) >= self.total_per_minute or sum(
                entry_owner == owner for _, entry_owner in self.recent
            ) >= self.per_minute:
                raise WorkspaceError("Request limit reached. Try again shortly.", 429)
            self.recent.append((now, owner))
            self.active.add(owner)
        try:
            yield
        finally:
            with self.lock:
                self.active.remove(owner)


def positive_setting(name, default, cap):
    try:
        return min(max(int(os.getenv(name, default)), 1), cap)
    except ValueError:
        return default


chat_limit = WorkLimit(
    per_minute=positive_setting("NEXA_CHAT_PER_MINUTE", 8, 120),
    total_per_minute=positive_setting("NEXA_CHAT_TOTAL_PER_MINUTE", 40, 1000),
    parallel=positive_setting("NEXA_CHAT_CONCURRENCY", 4, 32),
)
upload_limit = WorkLimit(
    per_minute=positive_setting("NEXA_UPLOAD_PER_MINUTE", 3, 30),
    total_per_minute=positive_setting("NEXA_UPLOAD_TOTAL_PER_MINUTE", 10, 200),
    parallel=2,
)
