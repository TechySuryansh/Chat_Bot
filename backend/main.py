import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Annotated
from urllib.parse import unquote, urlsplit
from uuid import UUID

import anyio
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from backend import accounts, live_voice, rag_utils, workspace_store
from backend.langgraph_backend import conversation, stream_chat
from backend.security import (
    MAX_MESSAGE, MAX_PERSONA, MAX_UPLOAD, WorkLimit, WorkspaceError, authorize_thread, list_threads,
    principal,
)

logger = logging.getLogger(__name__)
FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
OIDC_METADATA = "https://accounts.google.com/.well-known/openid-configuration"
SESSION_SECONDS = 8 * 60 * 60
upload_receivers = threading.BoundedSemaphore(2)
local_attempts = WorkLimit(per_minute=8, total_per_minute=8, parallel=1)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.mount("/assets", StaticFiles(directory=FRONTEND / "assets"), name="assets")

cookie_secret = os.getenv("NEXA_SESSION_SECRET", "")
public_url = os.getenv("NEXA_PUBLIC_URL", "").rstrip("/")
public_origin = urlsplit(public_url)
loopback_hosts = {"localhost", "127.0.0.1", "::1"}
loopback = public_origin.hostname in loopback_hosts
client_id = os.getenv("NEXA_GOOGLE_CLIENT_ID") if loopback else None
client_secret = os.getenv("NEXA_GOOGLE_CLIENT_SECRET") if loopback else None
valid_origin = (
    public_origin.netloc and not public_origin.username and not public_origin.password
    and not (public_origin.path or public_origin.query or public_origin.fragment)
    and (public_origin.scheme == "https" or (public_origin.scheme == "http" and loopback))
)
callback_url = f"{public_url}/auth/callback"
if loopback and os.getenv("NEXA_LOCAL_ROOT_CALLBACK") == "1":
    callback_url = public_url

oauth = None
auth_configured = len(cookie_secret) >= 32 and valid_origin
local_code = os.getenv("NEXA_LOCAL_ACCESS_CODE", "") if auth_configured and loopback else ""

if auth_configured and ((client_id and client_secret) or len(local_code) >= 32 or accounts.enabled()):
    app.add_middleware(
        SessionMiddleware,
        secret_key=cookie_secret,
        session_cookie="__Host-nexa_workspace_v2" if public_origin.scheme == "https" else "nexa_workspace_v2",
        https_only=public_origin.scheme == "https",
        same_site="lax",
        max_age=SESSION_SECONDS,
    )

if auth_configured and client_id and client_secret:
    from authlib.integrations.starlette_client import OAuth

    oauth = OAuth()
    oauth.register(
        name="google", client_id=client_id, client_secret=client_secret,
        server_metadata_url=OIDC_METADATA,
        client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"},
    )


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    if "Content-Security-Policy" not in response.headers:
        ws_origin = (
            f"{'wss' if public_origin.scheme == 'https' else 'ws'}://{public_origin.netloc}"
            if valid_origin and live_voice.configuration()[0] else ""
        )
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            f"font-src 'self'; media-src 'self' blob:; frame-src 'self'; connect-src 'self' {ws_origin}; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=(self)"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(WorkspaceError)
async def workspace_error(_request, error):
    return JSONResponse({"detail": str(error)}, status_code=error.status)


def local_sign_in_available(request):
    return bool(
        len(local_code) >= 32
        and request.client
        and request.client.host in loopback_hosts
        and request.headers.get("host") == public_origin.netloc
    )


def session(request):
    if oauth is None and not local_sign_in_available(request) and not (auth_configured and accounts.enabled()):
        raise WorkspaceError("Sign-in is not configured on this server.", 503)
    return request.session


def signed_in(request):
    state = session(request)
    if state.get("method") == "local" and not local_sign_in_available(request):
        raise WorkspaceError("Sign in to access your workspace.", 401)
    if not state.get("owner") or state.get("expires", 0) <= time.time():
        state.clear()
        raise WorkspaceError("Sign in to access your workspace.", 401)
    issued = state.get("issued", (state["expires"] - SESSION_SECONDS) * 1_000_000_000)
    if workspace_store.session_revoked(state["owner"], issued):
        state.clear()
        raise WorkspaceError("Sign in to access your workspace.", 401)
    if state.get("method") == "email" and (
        not accounts.enabled() or accounts.credential_version(state["owner"]) != state.get("version")
    ):
        state.clear()
        raise WorkspaceError("Sign in to access your workspace.", 401)
    return state


def start_session(request, owner, name, method):
    state = session(request)
    state.clear()
    state.update(
        owner=owner, name=name, method=method, csrf=secrets.token_urlsafe(32),
        expires=int(time.time()) + SESSION_SECONDS, issued=time.time_ns(),
    )
    if method == "email":
        state["version"] = accounts.credential_version(owner)


def mutation(request):
    state = signed_in(request)
    token = request.headers.get("x-csrf-token", "")
    if request.headers.get("origin") not in (None, public_url) or not secrets.compare_digest(
        token.encode(), state["csrf"].encode()
    ):
        raise WorkspaceError("This request could not be verified. Reload and try again.", 403)
    return state["owner"]


async def read_body(request, *, media_type, limit):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != media_type:
        raise WorkspaceError(f"Expected {media_type}.", 415)
    data = bytearray()
    try:
        with anyio.fail_after(20):
            async for chunk in request.stream():
                if len(data) + len(chunk) > limit:
                    raise WorkspaceError("Request exceeds the size limit.", 413)
                data.extend(chunk)
    except TimeoutError:
        raise WorkspaceError("Request took too long.", 408) from None
    return bytes(data)


@app.get("/")
async def index(request: Request):
    if callback_url == public_url and "state" in request.query_params:
        return await login_callback(request)
    return FileResponse(FRONTEND / "index.html")


@app.get("/auth/login")
async def login(request: Request):
    if oauth is None:
        raise WorkspaceError("Google sign-in is not configured on this server.", 503)
    state = session(request)
    if state.get("owner") and state.get("expires", 0) > time.time():
        return RedirectResponse("/", status_code=303)
    state.clear()
    try:
        return await oauth.google.authorize_redirect(request, callback_url)
    except Exception:
        logger.warning("Could not initialize Google sign-in")
        return RedirectResponse("/?signin=failed", status_code=303)


@app.get("/auth/callback")
async def login_callback(request: Request):
    if oauth is None:
        raise WorkspaceError("Google sign-in is not configured on this server.", 503)
    state = session(request)
    if state.get("owner") and state.get("expires", 0) > time.time():
        return RedirectResponse("/", status_code=303)
    try:
        token = await oauth.google.authorize_access_token(request)
        claims = token["userinfo"]
        owner = principal(claims)
    except Exception:
        state.clear()
        logger.warning("Google sign-in callback failed")
        return RedirectResponse("/?signin=failed", status_code=303)
    start_session(request, owner, str(claims.get("name") or "Google user")[:100], "google")
    return RedirectResponse("/", status_code=303)


@app.post("/auth/local")
async def local_login(request: Request):
    if not local_sign_in_available(request):
        raise WorkspaceError("Local access is unavailable.", 404)
    if request.headers.get("origin") != public_url:
        raise WorkspaceError("Open Nexa from its localhost address.", 403)
    data = await read_body(request, media_type="text/plain", limit=256)
    with local_attempts.claim("localhost"):
        if not secrets.compare_digest(data.strip(), local_code.encode()):
            raise WorkspaceError("That local access code did not match.", 401)
        start_session(request, "local:workspace", "Local workspace", "local")
    return {"message": "Local workspace unlocked."}


@app.get("/auth/session")
async def current_session(request: Request):
    try:
        state = signed_in(request)
    except WorkspaceError as error:
        return JSONResponse(
            {"detail": str(error), "google_login": oauth is not None,
             "local_login": local_sign_in_available(request), "email_login": bool(auth_configured and accounts.enabled()),
             "password_reset": accounts.smtp_ready()},
            status_code=error.status,
        )
    return {"name": state["name"], "csrf": state["csrf"], "method": state.get("method", "google")}


@app.post("/auth/logout")
async def logout(request: Request):
    mutation(request)
    request.session.clear()
    return {"message": "Signed out."}


@app.get("/history")
def history(request: Request):
    return {"history": list_threads(signed_in(request)["owner"])}


@app.get("/history/{thread_id}")
def thread_history(thread_id: UUID, request: Request):
    return {"messages": conversation(signed_in(request)["owner"], str(thread_id))}


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_MESSAGE)]
    thread_id: UUID | None = None
    persona: Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_PERSONA)] = ""
    search_web: bool = False


@app.post("/chat/stream")
async def chat(request: Request):
    owner = mutation(request)
    data = await read_body(request, media_type="application/json", limit=64 * 1024)
    try:
        payload = ChatRequest.model_validate_json(data)
    except ValidationError:
        raise HTTPException(422, "Check the message, conversation ID, and response style.") from None
    thread_id = str(payload.thread_id) if payload.thread_id else None
    if thread_id:
        await run_in_threadpool(authorize_thread, owner, thread_id)

    def events():
        try:
            for event in stream_chat(
                owner, thread_id, payload.message, payload.persona, payload.search_web,
            ):
                yield f"data: {json.dumps(event)}\n\n"
        except WorkspaceError as error:
            yield f"data: {json.dumps({'error': str(error)})}\n\n"
        except Exception:
            logger.exception("Chat generation failed")
            yield 'data: {"error":"The assistant is unavailable. Try again shortly."}\n\n'
        yield "data: [DONE]\n\n"

    async def response_body():
        iterator = events()
        try:
            while (event := await run_in_threadpool(next, iterator, None)) is not None:
                yield event
        finally:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(iterator.close)

    return StreamingResponse(
        response_body(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )


@app.post("/upload")
async def upload(request: Request):
    owner = mutation(request)
    if not upload_receivers.acquire(blocking=False):
        raise WorkspaceError("The workspace is busy. Try again shortly.", 429)
    name = unquote(request.headers.get("x-document-name", "document.pdf")[:2048])
    try:
        data = await read_body(request, media_type="application/pdf", limit=MAX_UPLOAD)
        chunks = await run_in_threadpool(rag_utils.ingest_document, owner, data, name)
    except WorkspaceError:
        raise
    except Exception:
        logger.exception("Document ingestion failed")
        raise WorkspaceError("Could not index this PDF. Try again shortly.", 503) from None
    finally:
        upload_receivers.release()
    return {"name": rag_utils.document_name(name), "chunks": chunks}


@app.delete("/documents")
def clear_documents(request: Request):
    rag_utils.clear_documents(mutation(request))
    return {"message": "Indexed documents cleared."}


account_attempts = WorkLimit(per_minute=6, total_per_minute=30, parallel=4)


class AccountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = ""
    name: str = ""
    password: str = ""
    token: str = ""


@app.post("/auth/email/{action}")
async def email_account(request: Request, action: str):
    if not auth_configured or not accounts.enabled():
        raise WorkspaceError("Email sign-in has not been configured.", 404)
    if request.headers.get("origin") != public_url:
        raise WorkspaceError("Open Nexa from its configured address.", 403)
    raw = await read_body(request, media_type="application/json", limit=4096)
    try:
        payload = AccountRequest.model_validate_json(raw)
        if max(map(len, (payload.email, payload.name, payload.password, payload.token))) > 256:
            raise ValueError()
    except ValueError as error:
        raise WorkspaceError("Check your account details.", 422) from error
    with account_attempts.claim(request.client.host if request.client else "unknown"):
        if action == "register":
            owner, name = await run_in_threadpool(
                accounts.register, payload.email, payload.name.strip()[:100] or "Nexa user", payload.password
            )
        elif action == "login":
            owner, name = await run_in_threadpool(accounts.authenticate, payload.email, payload.password)
        elif action == "forgot":
            await run_in_threadpool(accounts.send_reset, payload.email, public_url)
            return {"message": "If the address has an account, a reset link is on its way."}
        elif action == "reset":
            await run_in_threadpool(accounts.reset, payload.token, payload.password)
            return {"message": "Password updated. Sign in with the new password."}
        else:
            raise WorkspaceError("Unknown account action.", 404)
        start_session(request, owner, name, "email")
    return {"message": "Signed in."}


@app.delete("/api/account")
def delete_account(request: Request):
    from backend.langgraph_backend import checkpointer
    from backend.security import chat_limit

    owner = mutation(request)
    with chat_limit.claim(owner):
        for thread in workspace_store.erase_owner(owner):
            checkpointer().delete_thread(thread)
        rag_utils.clear_documents(owner)
    request.session.clear()
    return {"message": "Account data deleted."}


@app.websocket("/api/voice/live")
async def live_voice_socket(socket: WebSocket):
    await live_voice.relay(socket, public_url, signed_in)


from backend.workspace_routes import register_routes

register_routes(app, signed_in, mutation, read_body)
