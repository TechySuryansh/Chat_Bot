# Nexa Workspace

Nexa is an AI workspace for chat, research, documents, and project work. The FastAPI app is the main interface. The Streamlit entry remains available for the existing Gemini chat and PDF workflow.

## Start locally

```sh
python3 -m venv venv
venv/bin/python -m pip install -r requirements.txt
cp -n .env.example .env
venv/bin/python -m backend.local
```

Open [localhost:8501](http://localhost:8501). Paste the code from `.nexa/local-access-code.txt` into **Local access code**. The launcher binds to loopback and rotates the code and signing secret each time it starts. It supports the existing `google_credentials.json` Web OAuth client if `http://localhost:8501` is registered exactly. If Google returns `redirect_uri_mismatch`, update that client's **Authorized redirect URIs** or sign in with the local code.

Set `GEMINI_API_KEY` for chat. Existing `LANGCHAIN_GEMINI_API_KEY` and `GOOGLE_API_KEY` values also work. You can open the workspace and manage local records when no model is configured.

## Models and external services

Nexa provides a server-side catalog for Gemini, OpenAI, Anthropic, DeepSeek, Mistral, xAI, an OpenAI-compatible Llama deployment, and Ollama. The app includes known Gemini and DeepSeek model IDs. For other models, configure the credentials listed in [.env.example](.env.example), use **Settings → AI models → Discover models**, and register a chat-capable ID. Provider discovery may also list embedding, image, or audio models. Register chat models in `NEXA_MODELS_JSON` as an array of objects. Each object includes an exact discovered `id`, a `label`, a `provider` key, and a `tier` of `instant`, `thinking`, or `pro`. Optional fields include `description`, `usage`, `context`, `vision`, `reasoning`, `tools`, `streaming`, `input_price`, and `output_price`. Prices are USD per million tokens. Context size is in tokens.

- Image generation and editing use a supported Gemini image model specified by `NEXA_GEMINI_IMAGE_MODEL`. Enable the corresponding Google API access before using this feature.
- Web search and research use Brave Search when `BRAVE_SEARCH_API_KEY` is set and Bing's public feed otherwise. Research runs multiple searches and returns available links and excerpts. Uploads and earlier conversation turns are excluded from the search query.
- Browser dictation and read-aloud use browser APIs. To enable full-duplex Gemini voice, set `NEXA_GEMINI_LIVE_MODEL` to a supported Live model. Audio is relayed through an authenticated WebSocket after the user starts recording. Live voice sessions do not store transcripts and stop after two minutes.
- Temporary chats omit local transcript and personalization storage. The selected provider receives the contents needed to generate a reply and applies its own retention and usage policies.
- Daily spending controls rely on provider pricing metadata and token estimates. They apply to chat route selection. Set upstream provider budgets for a hard billing cap.

## Deployment

1. Set an HTTPS `NEXA_PUBLIC_URL`, a fresh `NEXA_SESSION_SECRET`, and `NEXA_DB` on a private persistent volume. Configure Google with an exact `<origin>/auth/callback`, or set `NEXA_EMAIL_AUTH=1` to enable email sign-in. SMTP settings enable password reset. Use a TLS SMTP service supporting implicit SSL.
2. Install dependencies and run `uvicorn backend.main:app --host 0.0.0.0 --port 8000 --no-access-log --limit-concurrency 60 --ws-max-size 16384`, or build the supplied Dockerfile. Run behind an HTTPS reverse proxy that limits body size, forwards SSE without buffering, and supports WebSocket upgrades. Configure trust for proxy forwarding only for known proxies.
3. Start with a single worker. Configure shared rate limiting, shared document retrieval for the legacy app, and a database designed for multi-node writes before replicating. Snapshot the database regularly. Keep old Google and Gemini secrets out of Git and rotate any exposed signing key.
4. Verify sign-in, configured provider availability, MIME and body limits, and streaming through the final HTTPS domain.

The Streamlit entry uses `streamlit run frontend/streamlit_frontend.py`. Configure the native Google OpenID Connect `[auth]` settings in `.streamlit/secrets.toml` or the managed secret store. Use a fresh `cookie_secret` and register the exact `/oauth2callback` URL for Streamlit.

## Architecture

- FastAPI serves the browser workspace and authenticated JSON/stream endpoints. The browser performs real file uploads and renders sanitized Markdown, code, math, and diagrams. HTML artifact previews use a sandboxed iframe and an isolated content policy.
- SQLite stores ownership, conversations, messages, metadata, projects, memory, assistants, assets, shares, preferences, and usage. Startup migrations are additive. Existing workspace threads remain readable from the legacy LangGraph SQLite checkpoints. Old `chats.db` stays offline because historical thread IDs do not prove ownership.
- `providers.py` defines model catalog, provider discovery, routing, native streaming adapters, and capabilities. `workspace_ai.py` assembles bounded context, performs opt-in search, streams text, and persists completed or partial replies.
- `workspace_files.py` validates image signatures, office archives, JSON and text. A subprocess parses PDFs with a timeout. The workspace stores files and extracted text under account ownership and ranks document passages lexically. The separate Streamlit path retains its PDF vector index.
- Authentication uses Google OpenID Connect, optional email accounts and reset tokens, or a high-entropy loopback code. Mutations require CSRF protection, and the workspace owns resources server-side. Shared links grant explicit read-only access to a seven-day snapshot.

## Feature and verification checklist

| Area | Implementation and limits |
| --- | --- |
| Conversations | Search, pagination, pin, archive, rename, project moves, branch, export, share and revoke. Branches preserve alternatives as separate conversations. |
| Composer and responses | Multiline text, attachments, image paste, drag/drop, upload progress, model and tool modes, stop, retry, Markdown/GFM, KaTeX, syntax highlighting and Mermaid. |
| Files | PDF, DOCX, XLSX, text, CSV, JSON, images and source files. Spreadsheet extraction uses cached cell values and excerpts. The app does not execute formulas, macros or uploaded code. |
| Models | Provider adapters and discovery are implemented. Each external provider requires its own verified account/model configuration. Auto routing uses request heuristics and configured capabilities, rather than a separate routing model. |
| Search | Brave Search API or Bing public results, source links, available date metadata, and multi-query research. No background crawler or full-page extraction. |
| Media | Browser dictation and read aloud. Gemini image generation, edits, variations, and real-time voice require the corresponding enabled models. |
| Artifacts | Editable code, saved versions, download, a static HTML/CSS preview, and a time-limited JavaScript console in a browser worker. No React transpilation, DOM scripting in HTML previews or execution on the server. |
| Personalization | Explicit editable memories, custom instructions, temporary chats, project instructions, model/theme/voice preferences, private assistant builder. Explore lists assistants created by the current account. |
| Security and operations | Account-owned access, rate and file limits, timeouts, signed sessions, CSRF, safe errors, usage estimates and deletion. External billing, a public assistant marketplace, and multi-node operation are outside the included infrastructure. |

Run `venv/bin/python -m unittest discover -s tests -v` for the server checks and `node --check frontend/assets/workspace.js` for JavaScript syntax. Third-party rendering assets are served locally and carry their upstream licenses in `frontend/assets/vendor/licenses`.
