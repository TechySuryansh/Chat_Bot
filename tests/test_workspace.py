import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from langchain_core.embeddings.fake import DeterministicFakeEmbedding
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.prebuilt import create_react_agent
from pypdf import PdfWriter

from backend import langgraph_backend, rag_utils, security


class LocalChatModel(FakeMessagesListChatModel):
    def bind_tools(self, _tools, **_kwargs):
        return self


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from importlib import reload
        from backend import main

        # Configure a test-only OAuth client. The verified-provider boundary is mocked.
        with patch.dict(os.environ, {
            "NEXA_PUBLIC_URL": "http://localhost",
            "NEXA_SESSION_SECRET": "temporary-test-configuration-for-local-unittest",
            "NEXA_GOOGLE_CLIENT_ID": "test-client",
            "NEXA_GOOGLE_CLIENT_SECRET": "test-client-secret",
            "NEXA_LOCAL_ROOT_CALLBACK": "0",
            "NEXA_LOCAL_ACCESS_CODE": "",
        }):
            cls.main = reload(main)

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(security, "DATABASE", Path(directory) / "test.sqlite3"))
        self.enterContext(patch.object(rag_utils, "_indexes", {}))
        self.enterContext(patch.object(rag_utils, "_embedding_model", DeterministicFakeEmbedding(size=16)))
        self.enterContext(patch.object(rag_utils, "upload_limit", security.WorkLimit(3, 10, 2)))

    def sign_in(self, account):
        client = TestClient(self.main.app, base_url="http://localhost")
        claims = {"iss": "https://accounts.google.com", "sub": account, "name": account}
        with patch.object(
            self.main.oauth.google,
            "authorize_access_token",
            AsyncMock(return_value={"userinfo": claims}),
        ):
            response = client.get("/auth/callback", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        details = client.get("/auth/session").json()
        return client, security.principal(claims), {"X-CSRF-Token": details["csrf"]}

    def test_private_routes_require_sign_in(self):
        client = TestClient(self.main.app, base_url="http://localhost")
        self.assertEqual(client.get("/history").status_code, 401)
        self.assertEqual(client.post("/chat/stream", json={"message": "Hello"}).status_code, 401)
        self.assertEqual(client.post("/upload", content=b"sample").status_code, 401)
        self.assertIn("script-src 'self'", client.get("/").headers["content-security-policy"])

    def test_login_callback_requires_matching_oauth_state(self):
        client = TestClient(self.main.app, base_url="http://localhost")
        result = client.get("/auth/callback", follow_redirects=False)
        self.assertEqual(result.headers["Location"], "/?signin=failed")
        self.assertEqual(client.get("/auth/session").status_code, 401)

    def test_local_root_callback_uses_the_same_oauth_state_validation(self):
        client = TestClient(self.main.app, base_url="http://localhost")
        with patch.object(self.main, "callback_url", "http://localhost"):
            self.assertEqual(client.get("/").status_code, 200)
            result = client.get("/?state=unrecognized", follow_redirects=False)
        self.assertEqual(result.headers["Location"], "/?signin=failed")
        self.assertEqual(client.get("/auth/session").status_code, 401)

    def test_local_access_requires_loopback_origin_and_correct_code(self):
        code = "local-test-code-for-this-unittest-only"
        browser = TestClient(self.main.app, base_url="http://localhost", client=("127.0.0.1", 50000))
        headers = {"Content-Type": "text/plain", "Origin": "http://localhost"}
        self.assertEqual(browser.post("/auth/local", headers=headers, content=code).status_code, 404)
        with patch.object(self.main, "local_code", code):
            self.assertTrue(browser.get("/auth/session").json()["local_login"])
            remote = TestClient(self.main.app, base_url="http://localhost", client=("192.0.2.1", 50000))
            self.assertEqual(remote.post("/auth/local", headers=headers, content=code).status_code, 404)
            self.assertEqual(browser.post(
                "/auth/local", headers=headers | {"Origin": "https://another.example"}, content=code
            ).status_code, 403)
            self.assertEqual(browser.post("/auth/local", headers=headers, content="wrong").status_code, 401)
            self.assertEqual(browser.post("/auth/local", headers=headers, content=code).status_code, 200)
            account = browser.get("/auth/session").json()
            self.assertEqual(account["method"], "local")
            thread = security.reserve_turn("local:workspace", None, "Local conversation")
            self.assertEqual(browser.get("/history").json()["history"][0]["id"], thread)
            google, _, _ = self.sign_in("google")
            self.assertEqual(google.get(f"/history/{thread}").status_code, 404)
            self.assertEqual(browser.post(
                "/auth/logout", headers=headers | {"X-CSRF-Token": account["csrf"]}
            ).status_code, 200)
            self.assertEqual(browser.get("/history").status_code, 401)

    def test_thread_ownership_applies_to_history_and_chat(self):
        alice, owner, _ = self.sign_in("alice")
        bob, _, csrf = self.sign_in("bob")
        thread = security.reserve_turn(owner, None, "A private conversation")
        self.assertEqual(alice.get("/history").json()["history"][0]["id"], thread)
        self.assertEqual(bob.get("/history").json(), {"history": []})
        self.assertEqual(bob.get(f"/history/{thread}").status_code, 404)
        self.assertEqual(
            bob.post("/chat/stream", headers=csrf, json={"message": "Hello", "thread_id": thread}).status_code,
            404,
        )

    def test_upload_requires_csrf_and_enforces_body_limits(self):
        client, _, csrf = self.sign_in("alice")
        headers = {"Content-Type": "application/pdf"}
        self.assertEqual(client.post("/upload", headers=headers, content=b"PDF").status_code, 403)
        self.assertEqual(client.post(
            "/upload", headers=csrf | headers | {"Origin": "https://another.example"}, content=b"PDF"
        ).status_code, 403)
        self.assertEqual(client.post(
            "/upload", headers=csrf | headers, content=b"0" * (security.MAX_UPLOAD + 1)
        ).status_code, 413)
        self.assertEqual(client.post("/upload", headers=csrf | headers, content=b"PDF").status_code, 415)

    def test_stream_persists_chat_and_resolves_document_owner_server_side(self):
        client, owner, csrf = self.sign_in("alice")
        model = LocalChatModel(responses=[
            AIMessage(content="", tool_calls=[{
                "id": "document-lookup",
                "name": "document_search",
                "args": {"query": "notes"},
            }]),
            AIMessage(content="Here is your answer."),
        ])
        langgraph_backend.checkpointer.cache_clear()
        checkpointer = langgraph_backend.checkpointer()
        self.addCleanup(langgraph_backend.checkpointer.cache_clear)
        self.addCleanup(checkpointer.conn.close)
        agent = create_react_agent(
            model,
            [langgraph_backend.document_search],
            checkpointer=checkpointer,
            prompt=langgraph_backend._prompt,
        )
        with (
            patch.object(langgraph_backend, "workflow", return_value=agent),
            patch.object(rag_utils, "search_documents", return_value="Private notes.") as search,
        ):
            response = client.post("/chat/stream", headers=csrf, json={"message": "What do my notes say?"})
        search.assert_called_once_with(owner, "notes")
        self.assertIn("Here is your answer.", response.text)
        self.assertIn("data: [DONE]", response.text)
        thread_id = client.get("/history").json()["history"][0]["id"]
        self.assertEqual(client.get(f"/history/{thread_id}").json()["messages"], [
            {"role": "user", "text": "What do my notes say?"},
            {"role": "assistant", "text": "Here is your answer."},
        ])

    def test_documents_are_scoped_and_filename_is_display_only(self):
        alice, owner, csrf = self.sign_in("alice")
        _, other, _ = self.sign_in("bob")
        with patch.object(rag_utils, "_extract_pages", return_value=["Private account notes."]):
            response = alice.post(
                "/upload", content=b"%PDF-test", headers=csrf | {
                    "Content-Type": "application/pdf", "X-Document-Name": "client/folder/notes.pdf",
                },
            )
        self.assertEqual(response.json(), {"name": "notes.pdf", "chunks": 1})
        self.assertIn("Private account notes.", rag_utils.search_documents(owner, "notes"))
        self.assertEqual(rag_utils.search_documents(other, "notes"), "You have no indexed documents.")
        self.assertEqual(alice.delete("/documents", headers=csrf).status_code, 200)
        self.assertEqual(rag_utils.search_documents(owner, "notes"), "You have no indexed documents.")

    def test_pdf_worker_and_work_limits(self):
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        sink = io.BytesIO()
        writer.write(sink)
        self.assertEqual(rag_utils._extract_pages(sink.getvalue()), [""])
        limiter = security.WorkLimit(1, 2, 1)
        with limiter.claim("alice"):
            with self.assertRaises(security.WorkspaceError):
                with limiter.claim("bob"):
                    pass
        with self.assertRaises(security.WorkspaceError):
            with limiter.claim("alice"):
                pass
        with limiter.claim("bob"):
            pass


if __name__ == "__main__":
    unittest.main()
