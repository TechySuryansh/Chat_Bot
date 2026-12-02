"""Account-scoped workspace records and additive SQLite migrations."""
import json
import secrets
import time
import uuid
from contextlib import contextmanager

from backend.security import WorkspaceError, thread_database

SCHEMA = """
CREATE TABLE IF NOT EXISTS nexa_thread_options (
    thread_id TEXT PRIMARY KEY, owner TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0, project TEXT
);
CREATE TABLE IF NOT EXISTS nexa_messages (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, thread_id TEXT NOT NULL, role TEXT NOT NULL,
    text TEXT NOT NULL, model TEXT, status TEXT NOT NULL,
    feedback INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS nexa_messages_thread ON nexa_messages(owner, thread_id, created);
CREATE TABLE IF NOT EXISTS nexa_message_details (id TEXT PRIMARY KEY, owner TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS nexa_thread_details (thread_id TEXT PRIMARY KEY, owner TEXT NOT NULL, assistant TEXT);
CREATE TABLE IF NOT EXISTS nexa_preferences (owner TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS nexa_objects (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS nexa_objects_owner ON nexa_objects(owner, kind, created);
CREATE TABLE IF NOT EXISTS nexa_files (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, project TEXT, name TEXT NOT NULL, media TEXT NOT NULL,
    text TEXT NOT NULL, blob BLOB, size INTEGER NOT NULL, created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS nexa_files_owner ON nexa_files(owner, project, created);
CREATE TABLE IF NOT EXISTS nexa_shares (
    token TEXT PRIMARY KEY, owner TEXT NOT NULL, thread_id TEXT NOT NULL, data TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS nexa_usage (
    id INTEGER PRIMARY KEY, owner TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL, cost REAL, duration INTEGER NOT NULL,
    status TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS nexa_usage_owner ON nexa_usage(owner, created);
CREATE TABLE IF NOT EXISTS nexa_accounts (
    owner TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL, salt TEXT NOT NULL,
    password TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nexa_reset (
    digest TEXT PRIMARY KEY, owner TEXT NOT NULL, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS nexa_revocations (owner TEXT PRIMARY KEY, cutoff INTEGER NOT NULL);
"""


@contextmanager
def workspace():
    with thread_database() as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        if conn.execute("PRAGMA user_version").fetchone()[0] < 3:
            conn.executescript(SCHEMA + "\nPRAGMA user_version=3;")
        yield conn


def _id():
    return str(uuid.uuid4())


def owner_thread(conn, owner, thread):
    if not conn.execute("SELECT 1 FROM workspace_threads WHERE owner=? AND id=?", (owner, thread)).fetchone():
        raise WorkspaceError("Conversation not found.", 404)


def conversations(owner, query="", archived=False, project=None, before=None, limit=50, offset=0):
    conditions = [
        "t.owner=?", "COALESCE(o.archived, 0)=?",
        """(?='' OR instr(lower(t.title), lower(?))>0 OR EXISTS (
             SELECT 1 FROM nexa_messages AS m WHERE m.thread_id=t.id AND m.owner=t.owner
             AND instr(lower(m.text), lower(?))>0))""",
    ]
    values = [owner, int(archived), query, query, query]
    if project:
        conditions.append("o.project=?")
        values.append(project)
    if before:
        conditions.append("t.updated < ?")
        values.append(before)
    with workspace() as conn:
        rows = conn.execute(
            f"""SELECT t.id, t.title, t.updated, COALESCE(o.pinned,0), o.project, d.assistant
                FROM workspace_threads AS t LEFT JOIN nexa_thread_options AS o ON t.id=o.thread_id
                LEFT JOIN nexa_thread_details AS d ON t.id=d.thread_id
                WHERE {' AND '.join(conditions)}
                ORDER BY COALESCE(o.pinned,0) DESC,t.updated DESC,t.id LIMIT ? OFFSET ?""",
            (*values, limit, offset),
        ).fetchall()
    return [dict(id=key, title=title, updated=updated // 1_000_000, pinned=bool(pin), project=proj,
                 assistant=assistant)
            for key, title, updated, pin, proj, assistant in rows]


def change_thread(owner, thread, changes):
    with workspace() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner_thread(conn, owner, thread)
        if "title" in changes:
            title = changes["title"]
            if not title:
                raise WorkspaceError("Enter a title.")
            conn.execute("UPDATE workspace_threads SET title=? WHERE id=? AND owner=?", (title, thread, owner))
        if changes.get("project"):
            object_record(owner, "project", changes["project"], conn)
        conn.execute("INSERT OR IGNORE INTO nexa_thread_options (thread_id,owner) VALUES (?,?)", (thread, owner))
        for field in ("pinned", "archived", "project"):
            if field in changes:
                conn.execute(
                    f"UPDATE nexa_thread_options SET {field}=? WHERE thread_id=? AND owner=?",
                    (changes[field], thread, owner),
                )


def thread_project(owner, thread):
    if not thread:
        return None
    with workspace() as conn:
        owner_thread(conn, owner, thread)
        row = conn.execute(
            "SELECT project FROM nexa_thread_options WHERE thread_id=? AND owner=?", (thread, owner)
        ).fetchone()
    return row[0] if row else None


def erase_thread(owner, thread):
    with workspace() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner_thread(conn, owner, thread)
        conn.execute("DELETE FROM workspace_threads WHERE id=? AND owner=?", (thread, owner))
        conn.execute(
            "DELETE FROM nexa_message_details WHERE owner=? AND id IN (SELECT id FROM nexa_messages WHERE thread_id=? AND owner=?)",
            (owner, thread, owner),
        )
        for table, column in (("nexa_thread_options", "thread_id"), ("nexa_thread_details", "thread_id"),
                              ("nexa_messages", "thread_id"),
                              ("nexa_shares", "thread_id")):
            conn.execute(f"DELETE FROM {table} WHERE owner=? AND {column}=?", (owner, thread))


def records(owner, thread):
    with workspace() as conn:
        owner_thread(conn, owner, thread)
        rows = conn.execute(
            """SELECT m.id,m.role,m.text,m.model,m.status,m.feedback,d.data FROM nexa_messages AS m
               LEFT JOIN nexa_message_details AS d ON m.id=d.id
               WHERE m.owner=? AND m.thread_id=? ORDER BY m.created,m.id""", (owner, thread)
        ).fetchall()
    return [dict(id=key, role=role, text=text, model=model, status=status, feedback=feedback)
            | (json.loads(details) if details else {})
            for key, role, text, model, status, feedback, details in rows]


def add_message(owner, thread, role, text, model=None, status="complete", key=None, details=None):
    key = key or _id()
    with workspace() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner_thread(conn, owner, thread)
        conn.execute(
            """INSERT INTO nexa_messages (id,owner,thread_id,role,text,model,status,created)
               VALUES (?,?,?,?,?,?,?,?)""", (key, owner, thread, role, text, model, status, time.time_ns())
        )
        if details:
            conn.execute("INSERT INTO nexa_message_details VALUES (?,?,?)", (key, owner, json.dumps(details)))
    return key


def feedback(owner, message_id, value):
    with workspace() as conn:
        cursor = conn.execute(
            "UPDATE nexa_messages SET feedback=? WHERE owner=? AND id=? AND role='assistant'",
            (value, owner, message_id),
        )
        if not cursor.rowcount:
            raise WorkspaceError("Message not found.", 404)


def branch(owner, source, messages, project):
    with workspace() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner_thread(conn, owner, source)
        if conn.execute("SELECT count(*) FROM workspace_threads WHERE owner=?", (owner,)).fetchone()[0] >= 100:
            raise WorkspaceError("This account has reached its conversation limit.", 429)
        thread = _id()
        title = conn.execute("SELECT title FROM workspace_threads WHERE id=?", (source,)).fetchone()[0]
        now = time.time_ns()
        conn.execute(
            "INSERT INTO workspace_threads (id,owner,title,updated) VALUES (?,?,?,?)",
            (thread, owner, f"Branch of {title}"[:90], now),
        )
        if project:
            conn.execute("INSERT INTO nexa_thread_options (thread_id,owner,project) VALUES (?,?,?)",
                         (thread, owner, project))
        conn.execute(
            """INSERT INTO nexa_thread_details (thread_id,owner,assistant)
               SELECT ?,owner,assistant FROM nexa_thread_details WHERE thread_id=? AND owner=?""",
            (thread, source, owner),
        )
        conn.executemany(
            """INSERT INTO nexa_messages (id,owner,thread_id,role,text,model,status,created)
               VALUES (?,?,?,?,?,?,?,?)""",
            [(_id(), owner, thread, item["role"], item["text"], item.get("model"), "complete", now + index)
             for index, item in enumerate(messages)],
        )
    return thread


def store_assistant(owner, thread, assistant):
    with workspace() as conn:
        owner_thread(conn, owner, thread)
        conn.execute("INSERT OR REPLACE INTO nexa_thread_details VALUES (?,?,?)", (thread, owner, assistant))


def thread_assistant(owner, thread):
    with workspace() as conn:
        owner_thread(conn, owner, thread)
        row = conn.execute("SELECT assistant FROM nexa_thread_details WHERE thread_id=? AND owner=?",
                           (thread, owner)).fetchone()
    return row[0] if row else None


DEFAULT_PREFS = {"theme": "system", "instructions": "", "memory": True, "model": "auto", "voice": "", "budget": None}


def preferences(owner, changes=None):
    with workspace() as conn:
        if changes is not None:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT data FROM nexa_preferences WHERE owner=?", (owner,)).fetchone()
        result = DEFAULT_PREFS | (json.loads(row[0]) if row else {})
        if changes is not None:
            result.update(changes)
            conn.execute(
                """INSERT INTO nexa_preferences VALUES (?,?)
                   ON CONFLICT(owner) DO UPDATE SET data=excluded.data""",
                (owner, json.dumps(result)),
            )
    return result


def objects(owner, kind):
    with workspace() as conn:
        rows = conn.execute(
            "SELECT id,data FROM nexa_objects WHERE owner=? AND kind=? ORDER BY created DESC LIMIT 100",
            (owner, kind),
        ).fetchall()
    return [json.loads(data) | {"id": key} for key, data in rows]


def object_record(owner, kind, key, conn=None):
    if conn is None:
        with workspace() as connection:
            return object_record(owner, kind, key, connection)
    row = conn.execute("SELECT data FROM nexa_objects WHERE owner=? AND kind=? AND id=?", (owner, kind, key)).fetchone()
    if row is None:
        raise WorkspaceError(f"{kind.title()} not found.", 404)
    return json.loads(row[0]) | {"id": key}


def save_object(owner, kind, data, key=None):
    with workspace() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if key:
            object_record(owner, kind, key, conn)
            conn.execute("UPDATE nexa_objects SET data=? WHERE owner=? AND kind=? AND id=?",
                         (json.dumps(data), owner, kind, key))
        else:
            count = conn.execute("SELECT count(*) FROM nexa_objects WHERE owner=? AND kind=?", (owner, kind)).fetchone()[0]
            if count >= 100:
                raise WorkspaceError("This collection is full.", 429)
            key = _id()
            conn.execute("INSERT INTO nexa_objects VALUES (?,?,?,?,?)",
                         (key, owner, kind, json.dumps(data), time.time_ns()))
    return data | {"id": key}


def remove_object(owner, kind, key=None):
    with workspace() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if key is None:
            conn.execute("DELETE FROM nexa_objects WHERE owner=? AND kind=?", (owner, kind))
            return
        object_record(owner, kind, key, conn)
        conn.execute("DELETE FROM nexa_objects WHERE owner=? AND kind=? AND id=?", (owner, kind, key))
        if kind == "project":
            conn.execute("UPDATE nexa_thread_options SET project=NULL WHERE owner=? AND project=?", (owner, key))
            conn.execute("UPDATE nexa_files SET project=NULL WHERE owner=? AND project=?", (owner, key))
        if kind == "assistant":
            conn.execute("DELETE FROM nexa_thread_details WHERE owner=? AND assistant=?", (owner, key))


def store_file(owner, project, name, media, text, blob, size):
    key = _id()
    with workspace() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if project:
            object_record(owner, "project", project, conn)
        used, count = conn.execute(
            "SELECT COALESCE(sum(size),0),count(*) FROM nexa_files WHERE owner=?", (owner,)
        ).fetchone()
        if used + size > 64 * 1024 * 1024 or count >= 60:
            raise WorkspaceError("Your file storage is full.", 429)
        conn.execute("INSERT INTO nexa_files VALUES (?,?,?,?,?,?,?,?,?)",
                     (key, owner, project, name, media, text, blob, size, time.time_ns()))
    return dict(id=key, name=name, media=media, size=size, project=project)


def files(owner, project=None):
    with workspace() as conn:
        rows = conn.execute(
            """SELECT id,name,media,size,project FROM nexa_files WHERE owner=? AND (? IS NULL OR project=?)
               ORDER BY created DESC""", (owner, project, project)
        ).fetchall()
    return [dict(id=key, name=name, media=media, size=size, project=proj) for key, name, media, size, proj in rows]


def file_record(owner, key, include_blob=True):
    with workspace() as conn:
        blob_column = "blob" if include_blob else "NULL"
        row = conn.execute(f"SELECT name,media,text,{blob_column},project FROM nexa_files WHERE owner=? AND id=?",
                           (owner, key)).fetchone()
    if row is None:
        raise WorkspaceError("File not found.", 404)
    return row


def erase_file(owner, key):
    with workspace() as conn:
        if not conn.execute("DELETE FROM nexa_files WHERE owner=? AND id=?", (owner, key)).rowcount:
            raise WorkspaceError("File not found.", 404)


def share(owner, thread, messages):
    with workspace() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner_thread(conn, owner, thread)
        max_shares = conn.execute("SELECT count(*) FROM nexa_shares WHERE owner=? AND expires>?", (owner, time.time())).fetchone()[0]
        if max_shares >= 50:
            raise WorkspaceError("Revoke a shared link before making another.", 429)
        token = secrets.token_urlsafe(24)
        title = conn.execute("SELECT title FROM workspace_threads WHERE owner=? AND id=?", (owner, thread)).fetchone()[0]
        snapshot = dict(title=title, messages=[dict(role=item["role"], text=item["text"]) for item in messages])
        conn.execute("INSERT INTO nexa_shares VALUES (?,?,?,?,?)",
                     (token, owner, thread, json.dumps(snapshot), int(time.time()) + 7 * 86400))
    return token


def share_snapshot(token):
    with workspace() as conn:
        row = conn.execute("SELECT data FROM nexa_shares WHERE token=? AND expires>?", (token, time.time())).fetchone()
    if row is None:
        raise WorkspaceError("Shared conversation expired or was removed.", 404)
    return json.loads(row[0])


def revoke_shares(owner, thread):
    with workspace() as conn:
        conn.execute("DELETE FROM nexa_shares WHERE owner=? AND thread_id=?", (owner, thread))


def record_usage(owner, provider, model, input_tokens, output_tokens, cost, duration, status):
    with workspace() as conn:
        conn.execute(
            """INSERT INTO nexa_usage (owner,provider,model,input_tokens,output_tokens,cost,duration,status,created)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (owner, provider, model, input_tokens, output_tokens, cost, duration, status, int(time.time())),
        )


def usage(owner):
    with workspace() as conn:
        rows = conn.execute(
            """SELECT provider,model,input_tokens,output_tokens,cost,duration,status,created FROM nexa_usage
               WHERE owner=? AND created>=? ORDER BY id DESC LIMIT 100""", (owner, time.time() - 31 * 86400)
        ).fetchall()
        totals = conn.execute(
            """SELECT COUNT(*),COALESCE(sum(input_tokens),0),COALESCE(sum(output_tokens),0),
                      COALESCE(sum(cost),0),SUM(status!='complete')
               FROM nexa_usage WHERE owner=? AND created>=?""", (owner, time.time() - 30 * 86400)
        ).fetchone()
        today = conn.execute(
            "SELECT count(*),COALESCE(sum(cost),0) FROM nexa_usage WHERE owner=? AND created>=?",
            (owner, int(time.time()) // 86400 * 86400),
        ).fetchone()
    return {
        "recent": [dict(provider=a, model=b, input=c, output=d, cost=e, milliseconds=f, status=g, time=h)
                   for a,b,c,d,e,f,g,h in rows],
        "monthly": dict(requests=totals[0], input=totals[1], output=totals[2], cost=totals[3], failed=totals[4] or 0),
        "daily": dict(requests=today[0], cost=today[1]),
    }


def erase_owner(owner):
    with workspace() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ids = [row[0] for row in conn.execute("SELECT id FROM workspace_threads WHERE owner=?", (owner,))]
        for table in ("workspace_threads", "nexa_thread_options", "nexa_thread_details", "nexa_messages",
                      "nexa_message_details", "nexa_preferences",
                      "nexa_objects", "nexa_files", "nexa_shares", "nexa_usage", "nexa_reset", "nexa_accounts"):
            conn.execute(f"DELETE FROM {table} WHERE owner=?", (owner,))
        conn.execute("INSERT OR REPLACE INTO nexa_revocations VALUES (?,?)", (owner, time.time_ns()))
    return ids


def session_revoked(owner, issued):
    with workspace() as conn:
        row = conn.execute("SELECT cutoff FROM nexa_revocations WHERE owner=?", (owner,)).fetchone()
    return bool(row and issued <= row[0])
