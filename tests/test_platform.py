import io
import asyncio
import base64
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import asynccontextmanager
from importlib import reload
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image
from starlette.websockets import WebSocketDisconnect

from backend import langgraph_backend, providers, security, workspace_ai, workspace_store as store

ORIGIN = "http://localhost"
CODE = "temporary-workspace-testing-access-code"


class PlatformTests(unittest.TestCase):
    def setUp(self):
        from backend import main

        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(security, "DATABASE", Path(temp) / "nexa.sqlite"))
        self.enterContext(patch.dict(os.environ, {
            "NEXA_PUBLIC_URL": ORIGIN, "NEXA_LOCAL_ACCESS_CODE": CODE, "NEXA_EMAIL_AUTH": "1",
            "NEXA_SESSION_SECRET": "isolated-test-signing-secret-not-a-deployment-secret",
            "NEXA_GOOGLE_CLIENT_ID": "", "NEXA_GOOGLE_CLIENT_SECRET": "",
            "NEXA_GEMINI_MODEL": "gemini-3.5-flash-lite", "GEMINI_API_KEY": "fixture-credential",
            "BRAVE_SEARCH_API_KEY": "", "NEXA_GEMINI_LIVE_MODEL": "",
        }))
        self.main = reload(main)
        langgraph_backend.checkpointer.cache_clear()
        self.addCleanup(self.close_checkpointer)
        self.client = self.client_for_test()
        self.assertEqual(self.client.post("/auth/local", content=CODE, headers={
            "Content-Type": "text/plain", "Origin": ORIGIN,
        }).status_code, 200)
        self.headers = {"X-CSRF-Token": self.client.get("/auth/session").json()["csrf"], "Origin": ORIGIN}

    @staticmethod
    def close_checkpointer():
        if langgraph_backend.checkpointer.cache_info().currsize:
            langgraph_backend.checkpointer().conn.close()
        langgraph_backend.checkpointer.cache_clear()

    def client_for_test(self):
        return TestClient(self.main.app, base_url=ORIGIN, client=("127.0.0.1", 49000))

    def request(self, method, path, body=None, client=None, headers=None):
        receiver = client or self.client
        answer = receiver.request(method, path, json=body, headers=self.headers if headers is None else headers)
        self.assertLess(answer.status_code, 300, answer.text)
        return answer.json()

    def stream(self, body):
        with patch.object(providers, "model_stream", side_effect=lambda *args: iter([
            {"text": "A real adapter would "}, {"text": "stream here."}, {"input": 14, "output": 8},
        ])):
            response = self.client.post("/api/chat", json=body, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn("data: [DONE]", response.text)
        events = [json.loads(line[6:]) for line in response.text.splitlines()
                  if line.startswith("data: ") and line != "data: [DONE]"]
        self.assertFalse([event for event in events if event["type"] == "error"], events)
        return events

    def test_hosted_sign_in_uses_email_even_with_google_credentials(self):
        origin = "https://nexa.example"
        with patch.dict(os.environ, {
            "NEXA_PUBLIC_URL": origin,
            "NEXA_GOOGLE_CLIENT_ID": "test-client",
            "NEXA_GOOGLE_CLIENT_SECRET": "test-client-secret",
        }):
            hosted = TestClient(reload(self.main).app, base_url=origin)
            response = hosted.get("/auth/session")
            self.assertEqual(response.status_code, 401)
            self.assertFalse(response.json()["google_login"])
            self.assertTrue(response.json()["email_login"])
            for path in ("/auth/login", "/auth/callback"):
                self.assertEqual(hosted.get(path).status_code, 503)
            registered = hosted.post("/auth/email/register", headers={"Origin": origin}, json={
                "email": "hosted@example.com", "name": "Hosted user", "password": "test-only-password",
            })
            self.assertEqual(registered.status_code, 200)
            self.assertEqual(hosted.get("/auth/session").json()["method"], "email")

    def test_project_conversation_sharing_and_branching(self):
        project = self.request("POST", "/api/projects", {"name": "Documentation", "instructions": "Use examples."})
        events = self.stream({"message": "Find my answer", "project": project["id"]})
        thread = next(event["id"] for event in events if event["type"] == "thread")
        records = self.request("GET", "/api/conversations/" + thread)
        self.assertEqual([item["role"] for item in records], ["user", "assistant"])
        self.assertEqual(records[-1]["text"], "A real adapter would stream here.")
        self.request("PATCH", "/api/conversations/" + thread, {"title": "Renamed", "pinned": True})
        self.assertEqual(self.request("GET", "/api/conversations?q=stream")[0]["title"], "Renamed")
        self.request("POST", "/api/messages/" + records[-1]["id"] + "/feedback", {"value": 1})
        fork = self.request("POST", "/api/conversations/" + thread + "/branch", {"through": 0})
        self.assertEqual(len(self.request("GET", "/api/conversations/" + fork["id"])), 1)
        path = self.request("POST", "/api/conversations/" + thread + "/share")["path"]
        token = path.split("share=")[1]
        stranger = self.client_for_test()
        self.assertEqual(stranger.get("/api/share/" + token).json()["title"], "Renamed")
        self.assertEqual(stranger.get("/api/conversations/" + thread).status_code, 401)
        self.request("DELETE", "/api/conversations/" + thread + "/share")
        self.assertEqual(stranger.get("/api/share/" + token).status_code, 404)
        self.request("PATCH", "/api/conversations/" + thread, {"archived": True})
        self.assertEqual(self.request("GET", "/api/conversations?archived=true")[0]["id"], thread)

    def test_file_and_artifact_isolation(self):
        office = io.BytesIO()
        with zipfile.ZipFile(office, "w") as archive:
            archive.writestr("word/document.xml", '<w:document xmlns:w="urn:test"><w:body><w:p><w:r><w:t>Office content</w:t></w:r></w:p></w:body></w:document>')
        file = self.client.post("/api/files/upload", content=office.getvalue(), headers=self.headers | {
            "Content-Type": "application/octet-stream", "X-Document-Name": "notes.docx",
        })
        self.assertEqual(file.status_code, 200, file.text)
        self.assertEqual(store.file_record("local:workspace", file.json()["id"])[2], "Office content")
        artifact = self.request("POST", "/api/artifacts", {"name": "Page", "language": "html", "content": "<p>Hello</p>"})
        result = self.client.get("/api/artifacts/" + artifact["id"] + "/preview")
        self.assertEqual(result.status_code, 200)
        self.assertTrue(result.headers["Content-Security-Policy"].startswith("sandbox;"))
        assert "<p>Hello</p>" in result.text
        other = self.client_for_test()
        sign_in = other.post("/auth/email/register", headers={"Origin": ORIGIN}, json={
            "email": "other@example.test", "name": "Other", "password": "temporary-testing-password",
        })
        self.assertEqual(sign_in.status_code, 200, sign_in.text)
        self.assertEqual(other.get("/api/files/" + file.json()["id"] + "/content").status_code, 404)
        self.assertEqual(other.get("/api/artifacts/" + artifact["id"] + "/preview").status_code, 404)
        logout = other.post("/auth/logout", headers={"X-CSRF-Token": other.get("/auth/session").json()["csrf"]})
        self.assertEqual(logout.status_code, 200)
        login = other.post("/auth/email/login", headers={"Origin": ORIGIN}, json={
            "email": "other@example.test", "password": "temporary-testing-password",
        })
        self.assertEqual(login.status_code, 200)

    def test_temporary_preferences_and_search(self):
        self.request("PATCH", "/api/preferences", {"theme": "dark", "instructions": "Be concise."})
        self.request("POST", "/api/memories", {"name": "Language preference", "value": "Prefer Python."})
        self.assertEqual(self.request("GET", "/api/preferences")["theme"], "dark")
        with patch("backend.workspace_ai.legacy.public_search", return_value="Python (https://www.python.org/): Official source") as search:
            events = self.stream({"message": "Look up Python", "temporary": True, "tool": "search"})
        search.assert_called_once_with("Look up Python")
        self.assertEqual(next(event for event in events if event["type"] == "sources")["items"][0]["url"],
                         "https://www.python.org/")
        self.assertEqual(self.request("GET", "/api/conversations"), [])
        self.assertEqual(self.request("GET", "/api/usage")["daily"]["requests"], 0)

    def test_configured_router_and_budget(self):
        descriptors = [{
            "id": "test-reasoner", "label": "Fixture Reasoner", "tier": "thinking",
            "provider": "openai", "reasoning": True, "input_price": 1, "output_price": 2,
        }]
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fake", "NEXA_MODELS_JSON": json.dumps(descriptors)}):
            self.assertEqual(providers.choose("Prove this theorem", "auto")[0].id, "test-reasoner")
            self.assertEqual(providers.choose("Describe this image", "auto", images=True)[0].provider, "gemini")
            with self.assertRaises(security.WorkspaceError):
                providers.choose("Use a model", "auto", budget=0)

    def test_interrupted_response_keeps_partial_without_duplicate_prompt(self):
        from backend.workspace_routes import Prompt, _prompt_values

        def tokens(*_args):
            yield {"text": "First partial chunk"}
            yield {"text": "Second chunk"}

        with patch.object(providers, "model_stream", side_effect=tokens):
            stream = workspace_ai.event_stream("local:workspace", _prompt_values(Prompt(message="Example")))
            thread = next(stream)["id"]
            self.assertEqual(next(stream)["type"], "model")
            self.assertEqual(next(stream)["text"], "First partial chunk")
            stream.close()
        saved = store.records("local:workspace", thread)
        self.assertEqual([message["text"] for message in saved], ["Example", "First partial chunk"])
        self.assertEqual(saved[-1]["status"], "interrupted")

    def test_account_purge_revokes_other_signed_in_sessions(self):
        second = self.client_for_test()
        self.assertEqual(second.post("/auth/local", content=CODE, headers={
            "Content-Type": "text/plain", "Origin": ORIGIN,
        }).status_code, 200)
        self.request("DELETE", "/api/account")
        self.assertEqual(second.get("/api/conversations").status_code, 401)

    def test_optional_voice_is_authenticated_and_relays_audio(self):
        from backend import live_voice

        @asynccontextmanager
        async def connect(**_options):
            class Session:
                event = asyncio.Event()

                async def send_realtime_input(self, audio):
                    self.event.set()

                async def receive(self):
                    await self.event.wait()
                    audio = SimpleNamespace(inline_data=SimpleNamespace(data=b"\x01\x00"), thought=False)
                    yield SimpleNamespace(server_content=SimpleNamespace(
                        interrupted=False, input_transcription=None, output_transcription=None,
                        model_turn=SimpleNamespace(parts=[audio]), turn_complete=True,
                    ))
                    await asyncio.Future()

            yield Session()

        @asynccontextmanager
        async def fake_aio():
            yield SimpleNamespace(live=SimpleNamespace(connect=connect))

        voice_url = "ws://localhost/api/voice/live"
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect(voice_url, headers={"Origin": ORIGIN}):
                pass
        with (
            patch.object(live_voice, "configuration", return_value=("fixture-live", "fixture-key")),
            patch.object(live_voice.genai, "Client", return_value=SimpleNamespace(aio=fake_aio())),
        ):
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect(voice_url, headers={"Origin": "https://another.example"}):
                    pass
            with self.client.websocket_connect(voice_url, headers={"Origin": ORIGIN}) as socket:
                self.assertEqual(socket.receive_json(), {"type": "ready"})
                socket.send_bytes(b"\x00\x00")
                self.assertEqual(socket.receive_bytes(), b"\x01\x00")
                self.assertEqual(socket.receive_json(), {"type": "turn-complete"})
                socket.send_bytes(b"\x00")
                self.assertEqual(socket.receive_json()["type"], "error")
                self.assertEqual(socket.receive()["type"], "websocket.close")

    def test_generated_image_is_saved_under_current_owner(self):
        image = io.BytesIO()
        Image.new("RGB", (16, 16), "#345d42").save(image, "PNG")
        body = {"candidates": [{"content": {"parts": [
            {"inlineData": {"data": base64.b64encode(image.getvalue()).decode(), "mimeType": "image/png"}},
        ]}}]}
        with (
            patch.dict(os.environ, {"NEXA_GEMINI_IMAGE_MODEL": "fixture-image"}),
            patch("backend.workspace_ai.httpx.post") as provider,
        ):
            provider.return_value.json.return_value = body
            response = self.request("POST", "/api/images/generate", {"prompt": "Generate a leaf study."})
        picture = self.client.get("/api/files/" + response["id"] + "/content")
        self.assertEqual(picture.status_code, 200)
        self.assertEqual(picture.headers["Content-Type"], "image/jpeg")
        self.assertFalse(self.client_for_test().get("/api/files/" + response["id"] + "/content").is_success)
