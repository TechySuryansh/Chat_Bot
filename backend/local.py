"""Run Nexa on loopback with a private access code and optional Google sign-in."""

import json
import os
import secrets
from tempfile import NamedTemporaryFile

import uvicorn

from backend.security import ROOT


def main():
    origin = "http://localhost:8501"
    private_directory = ROOT / ".nexa"
    private_directory.mkdir(mode=0o700, exist_ok=True)
    code_file = private_directory / "local-access-code.txt"
    code = secrets.token_urlsafe(32)
    with NamedTemporaryFile(mode="w", dir=private_directory, delete=False, encoding="utf-8") as output:
        output.write(code + "\n")
    os.replace(output.name, code_file)

    try:
        client = json.loads((ROOT / "google_credentials.json").read_text(encoding="utf-8"))["web"]
        if origin in client.get("redirect_uris", ()):
            os.environ["NEXA_GOOGLE_CLIENT_ID"] = client["client_id"]
            os.environ["NEXA_GOOGLE_CLIENT_SECRET"] = client["client_secret"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass

    os.environ.update(
        NEXA_PUBLIC_URL=origin,
        NEXA_LOCAL_ROOT_CALLBACK="1",
        NEXA_LOCAL_ACCESS_CODE=code,
        NEXA_SESSION_SECRET=secrets.token_urlsafe(48),
    )
    print(f"Open {origin} and use the local access code in {code_file}.", flush=True)
    uvicorn.run(
        "backend.main:app", host="127.0.0.1", port=8501, access_log=False, proxy_headers=False,
        ws_max_size=16384,
    )


if __name__ == "__main__":
    main()
