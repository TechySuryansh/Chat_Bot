"""HTTP API for the Nexa workspace."""
import json
import logging
import os
import secrets
import threading
from html import escape
from pathlib import Path
from typing import Literal
from urllib.parse import quote, unquote
from uuid import UUID

import anyio
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from backend import live_voice, providers, workspace_ai as ai, workspace_files as uploads, workspace_store as store
from backend.langgraph_backend import checkpointer
from backend.security import MAX_UPLOAD, WorkspaceError, chat_limit

logger = logging.getLogger(__name__)
upload_slots = threading.BoundedSemaphore(2)
ARTIFACT_RUNNER = Path(__file__).resolve().parents[1] / "frontend" / "assets" / "artifact-runner.js"


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TextMessage(Payload):
    role: Literal["user", "assistant"]
    text: str = Field(min_length=1, max_length=16_000)


class Prompt(Payload):
    message: str = Field(min_length=1, max_length=8000)
    thread: UUID | None = None
    retry_message: UUID | None = None
    project: UUID | None = None
    assistant: UUID | None = None
    temporary: bool = False
    model: str | None = Field(default=None, max_length=180)
    effort: Literal["low", "medium", "high", "extra-high"] = "medium"
    tool: Literal["chat", "search", "research", "analysis"] = "chat"
    attachments: list[UUID] = Field(default_factory=list, max_length=8)
    history: list[TextMessage] = Field(default_factory=list, max_length=12)


class ThreadChange(Payload):
    title: str | None = Field(default=None, max_length=90)
    pinned: bool | None = None
    archived: bool | None = None
    project: UUID | None = None


class Branch(Payload):
    through: int = Field(ge=-1, le=150)
    exclude_selected: bool = False


class Vote(Payload):
    value: Literal[-1, 0, 1]


class Preferences(Payload):
    theme: Literal["light", "dark", "system"] | None = None
    instructions: str | None = Field(default=None, max_length=3000)
    memory: bool | None = None
    model: str | None = Field(default=None, max_length=180)
    voice: str | None = Field(default=None, max_length=150)
    budget: float | None = Field(default=None, ge=0, le=1000)


class WorkspaceObject(Payload):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=700)
    instructions: str = Field(default="", max_length=3000)
    model: str = Field(default="auto", max_length=180)
    category: Literal["Coding", "Education", "Productivity", "Writing", "Research", "Business", "Data analysis", "Design"] = "Productivity"
    starters: list[str] = Field(default_factory=list, max_length=5)
    tools: list[Literal["search", "research", "analysis"]] = Field(default_factory=list, max_length=3)
    files: list[UUID] = Field(default_factory=list, max_length=8)
    memory: bool = True
    visibility: Literal["private", "unlisted"] = "private"
    avatar: UUID | None = None


class Memory(Payload):
    name: str = Field(min_length=1, max_length=100)
    value: str = Field(min_length=1, max_length=500)


class Artifact(Payload):
    name: str = Field(min_length=1, max_length=100)
    language: str = Field(min_length=1, max_length=32, pattern=r"^[\w+-]+$")
    content: str = Field(min_length=1, max_length=100_000)


class ImageRequest(Payload):
    prompt: str = Field(min_length=1, max_length=3000)
    aspect: Literal["1:1", "4:3", "3:4", "16:9", "9:16"] = "1:1"
    source: UUID | None = None


def events(generator):
    def encode():
        try:
            for entry in generator:
                yield f"data: {json.dumps(entry)}\n\n"
        except WorkspaceError as error:
            yield f"data: {json.dumps({'type': 'error', 'text': str(error)})}\n\n"
        except Exception as error:
            logger.error("Workspace stream stopped (%s)", type(error).__name__)
            yield 'data: {"type":"error","text":"The workspace could not complete this response."}\n\n'
        finally:
            generator.close()
        yield "data: [DONE]\n\n"

    async def body():
        iterator = encode()
        try:
            while (entry := await run_in_threadpool(next, iterator, None)) is not None:
                yield entry
        finally:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(iterator.close)

    return StreamingResponse(body(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})


def register_routes(app: FastAPI, signed_in, mutation, read_body):
    def owner(request):
        return signed_in(request)["owner"]

    @app.get("/api/conversations")
    def conversations(request: Request, q: str = "", archived: bool = False, project: UUID | None = None,
                      before: int | None = None, offset: int = 0):
        return store.conversations(owner(request), q[:160], archived, str(project) if project else None,
                                   before * 1_000_000 if before else None, offset=min(max(offset, 0), 100))

    @app.get("/api/conversations/{key}")
    def conversation(request: Request, key: UUID):
        return ai.messages(owner(request), str(key))

    @app.patch("/api/conversations/{key}")
    def thread_change(request: Request, key: UUID, payload: ThreadChange):
        changes = payload.model_dump(exclude_unset=True, mode="json")
        if any(changes.get(field) is None for field in changes if field != "project"):
            raise WorkspaceError("Provide a value for each conversation field.")
        store.change_thread(mutation(request), str(key), changes)
        return {"ok": True}

    @app.delete("/api/conversations/{key}")
    def thread_delete(request: Request, key: UUID):
        account = mutation(request)
        with chat_limit.claim(account):
            store.erase_thread(account, str(key))
            checkpointer().delete_thread(str(key))
        return {"ok": True}

    @app.post("/api/conversations/{key}/branch")
    def new_branch(request: Request, key: UUID, payload: Branch):
        account, key = mutation(request), str(key)
        history = ai.messages(account, key)
        count = payload.through + (0 if payload.exclude_selected else 1)
        return {"id": store.branch(account, key, history[:max(0, count)], store.thread_project(account, key))}

    @app.post("/api/conversations/{key}/share")
    def create_share(request: Request, key: UUID):
        account = mutation(request)
        return {"path": "/?share=" + store.share(account, str(key), ai.messages(account, str(key)))}

    @app.delete("/api/conversations/{key}/share")
    def clear_shares(request: Request, key: UUID):
        account = mutation(request)
        store.thread_project(account, str(key))
        store.revoke_shares(account, str(key))
        return {"ok": True}

    @app.get("/api/share/{token}")
    def shared(token: str):
        return store.share_snapshot(token[:100])

    @app.post("/api/messages/{key}/feedback")
    def vote(request: Request, key: UUID, payload: Vote):
        store.feedback(mutation(request), str(key), payload.value)
        return {"ok": True}

    @app.post("/api/chat")
    async def chat(request: Request):
        account = mutation(request)
        data = await read_body(request, media_type="application/json", limit=160 * 1024)
        try:
            payload = Prompt.model_validate_json(data)
        except ValueError as error:
            raise WorkspaceError("Check the message, attachments, and selected options.", 422) from error
        return events(ai.event_stream(account, _prompt_values(payload)))

    @app.get("/api/models")
    def models(request: Request):
        owner(request)
        return providers.catalog() | {
            "image_generation": bool(os.getenv("NEXA_GEMINI_IMAGE_MODEL")
                                     and providers.credentials(providers.BY_PROVIDER["gemini"])[0]),
            "live_voice": bool(live_voice.configuration()[0]),
            "search_provider": "Brave" if os.getenv("BRAVE_SEARCH_API_KEY") else "Bing",
        }

    @app.get("/api/models/{key}/discover")
    def model_discovery(request: Request, key: str):
        owner(request)
        return providers.discover(key)

    @app.get("/api/preferences")
    def get_preferences(request: Request):
        return store.preferences(owner(request))

    @app.patch("/api/preferences")
    def save_preferences(request: Request, payload: Preferences):
        changes = payload.model_dump(exclude_unset=True)
        if any(changes.get(field) is None for field in changes if field != "budget"):
            raise WorkspaceError("Provide a value for each preference.")
        return store.preferences(mutation(request), changes)

    @app.get("/api/usage")
    def usage(request: Request):
        return store.usage(owner(request))

    @app.get("/api/{group}")
    def collection(request: Request, group: Literal["projects", "assistants", "memories", "artifacts"]):
        return store.objects(owner(request), _kind(group))

    @app.post("/api/{group}")
    @app.put("/api/{group}/{key}")
    async def save_collection(request: Request, group: Literal["projects", "assistants", "memories", "artifacts"],
                              key: UUID | None = None):
        account, kind = mutation(request), _kind(group)
        raw = await read_body(request, media_type="application/json", limit=150 * 1024)
        schema = {"artifact": Artifact, "memory": Memory}.get(kind, WorkspaceObject)
        try:
            data = schema.model_validate_json(raw).model_dump(mode="json")
        except ValueError as error:
            raise WorkspaceError("Check the name and fields before saving.", 422) from error
        return await run_in_threadpool(_store_object, account, group, data, str(key) if key else None)

    @app.delete("/api/{group}/{key}")
    def erase_object(request: Request, group: Literal["projects", "assistants", "memories", "artifacts"], key: UUID):
        store.remove_object(mutation(request), _kind(group), str(key))
        return {"ok": True}

    @app.delete("/api/memories")
    def clear_memories(request: Request):
        store.remove_object(mutation(request), "memory")
        return {"ok": True}

    @app.get("/api/files/list")
    def files(request: Request, project: UUID | None = None):
        return store.files(owner(request), str(project) if project else None)

    @app.post("/api/files/upload")
    async def upload(request: Request, project: UUID | None = None):
        account = mutation(request)
        if not upload_slots.acquire(blocking=False):
            raise WorkspaceError("The workspace is processing other uploads. Try again shortly.", 429)
        try:
            name = unquote(request.headers.get("x-document-name", "")[:2048])
            data = await read_body(request, media_type="application/octet-stream", limit=MAX_UPLOAD)
            return await run_in_threadpool(uploads.ingest, account, data, name, str(project) if project else None)
        finally:
            upload_slots.release()

    @app.get("/api/files/{key}/content")
    def file_content(request: Request, key: UUID, download: bool = False):
        name, media, text, blob, _ = store.file_record(owner(request), str(key))
        disposition = f"attachment; filename*=UTF-8''{quote(name if blob else name + '.txt', safe='')}"
        image = bool(blob and media == "image/jpeg")
        if not download and image:
            disposition = "inline"
        return Response(blob if blob else text, media_type=media if image else "application/octet-stream",
                        headers={"Content-Disposition": disposition})

    @app.delete("/api/files/{key}/content")
    def erase_file(request: Request, key: UUID):
        store.erase_file(mutation(request), str(key))
        return {"ok": True}

    @app.post("/api/images/generate")
    def image(request: Request, payload: ImageRequest):
        return ai.image_create(mutation(request), payload.prompt, payload.aspect,
                               str(payload.source) if payload.source else None)

    @app.get("/api/artifacts/{key}/preview")
    def preview(request: Request, key: UUID):
        item = store.object_record(owner(request), "artifact", str(key))
        if item["language"] == "javascript":
            nonce = secrets.token_urlsafe(24)
            source = escape(item["content"])
            runner = ARTIFACT_RUNNER.read_text(encoding="utf-8")
            content = (
                '<!doctype html><meta charset="utf-8"><title>JavaScript console</title>'
                f'<textarea id="program" hidden>{source}</textarea><pre id="console" aria-live="polite"></pre>'
                f'<script nonce="{nonce}">{runner}</script>'
            )
            return HTMLResponse(content, headers={"Content-Security-Policy": (
                f"sandbox allow-scripts; default-src 'none'; script-src 'nonce-{nonce}'; worker-src blob:; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
            )})
        if item["language"] != "html":
            raise WorkspaceError("Preview supports HTML and JavaScript.", 415)
        return HTMLResponse(
            item["content"],
            headers={"Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'; "
                     "img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"},
        )


def _kind(group):
    return "memory" if group == "memories" else group[:-1]


def _prompt_values(payload):
    from types import SimpleNamespace

    return SimpleNamespace(**payload.model_dump(mode="json"))


def _store_object(account, group, data, key):
    if group == "assistants":
        for attachment in data["files"]:
            store.file_record(account, attachment)
        if data["avatar"]:
            _, media, _, blob, _ = store.file_record(account, data["avatar"])
            if not media.startswith("image/") or not blob:
                raise WorkspaceError("Select an image for the assistant avatar.")
        if any(len(item) > 200 for item in data["starters"]):
            raise WorkspaceError("Conversation starters must be 200 characters or shorter.")
    if group == "artifacts":
        versions = store.object_record(account, "artifact", key).get("versions", []) if key else []
        versions.append({field: data[field] for field in ("language", "content")})
        data["versions"] = versions[-8:]
    return store.save_object(account, _kind(group), data, key)
