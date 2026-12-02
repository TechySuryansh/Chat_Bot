"""Authenticated, bounded WebSocket relay for an optional Gemini Live model."""
import asyncio
import os
import re
import time
from contextlib import suppress

from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types
from starlette.concurrency import run_in_threadpool

from backend import providers
from backend.security import WorkLimit, WorkspaceError

VOICES = ("Kore", "Puck", "Aoede")
voice_limit = WorkLimit(per_minute=2, total_per_minute=8, parallel=2)


def configuration():
    model = os.getenv("NEXA_GEMINI_LIVE_MODEL", "").removeprefix("models/")
    _, key = providers.credentials(providers.BY_PROVIDER["gemini"])
    return (model, key) if key and re.fullmatch(r"[\w.-]{1,100}", model) else ("", "")


async def relay(socket: WebSocket, origin, signed_in):
    model, key = configuration()
    if not model or socket.headers.get("origin") != origin:
        await socket.close(code=1008)
        return
    try:
        caller = await run_in_threadpool(signed_in, socket)
    except WorkspaceError:
        await socket.close(code=1008)
        return

    voice = socket.query_params.get("voice", VOICES[0])
    if voice not in VOICES:
        await socket.close(code=1008)
        return

    async def send_microphone(session):
        interval = time.monotonic()
        buffered = 0
        while True:
            chunk = await socket.receive_bytes()
            now = time.monotonic()
            if now - interval >= 1:
                interval, buffered = now, 0
            buffered += len(chunk)
            if not chunk or len(chunk) % 2 or len(chunk) > 3200 or buffered > 64_000:
                raise WorkspaceError("The live audio stream exceeded its rate limit.", 400)
            await session.send_realtime_input(audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000"))

    async def play_replies(session):
        while True:
            async for entry in session.receive():
                item = entry.server_content
                if not item:
                    continue
                if item.interrupted:
                    await socket.send_json({"type": "interrupted"})
                if item.input_transcription and item.input_transcription.text:
                    await socket.send_json({"type": "heard", "text": item.input_transcription.text[:4000]})
                if item.output_transcription and item.output_transcription.text:
                    await socket.send_json({"type": "reply", "text": item.output_transcription.text[:4000]})
                if item.model_turn:
                    for part in item.model_turn.parts or []:
                        if part.inline_data and part.inline_data.data and not part.thought:
                            await socket.send_bytes(part.inline_data.data)
                if item.turn_complete:
                    await socket.send_json({"type": "turn-complete"})

    await socket.accept()
    try:
        with voice_limit.claim(caller["owner"]):
            async with asyncio.timeout(120):
                async with genai.Client(api_key=key, http_options={"api_version": "v1beta"}).aio as client:
                    async with client.live.connect(model=model, config={
                        "response_modalities": ["AUDIO"],
                        "input_audio_transcription": {}, "output_audio_transcription": {},
                        "speech_config": {"voice_config": {"prebuilt_voice_config": {"voice_name": voice}}},
                    }) as session:
                        await socket.send_json({"type": "ready"})
                        tasks = [asyncio.create_task(send_microphone(session)), asyncio.create_task(play_replies(session))]
                        try:
                            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                            for task in done:
                                task.result()
                        finally:
                            for task in tasks:
                                task.cancel()
                            await asyncio.gather(*tasks, return_exceptions=True)
    except WebSocketDisconnect:
        return
    except TimeoutError:
        with suppress(WebSocketDisconnect, RuntimeError):
            await socket.send_json({"type": "status", "text": "The two-minute live session ended."})
    except Exception:
        with suppress(WebSocketDisconnect, RuntimeError):
            await socket.send_json({"type": "error", "text": "Gemini Live is unavailable or the session could not continue."})
    with suppress(WebSocketDisconnect, RuntimeError):
        await socket.close()
