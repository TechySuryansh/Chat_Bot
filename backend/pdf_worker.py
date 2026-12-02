"""Extract a bounded amount of text in a disposable process."""

import json
import sys

MAX_PAGES = 80
MAX_TEXT = 180_000


def main():
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
        if sys.platform.startswith("linux"):
            resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024,) * 2)

    from pypdf import PdfReader

    with open(sys.argv[1], "rb") as source:
        reader = PdfReader(source)
        if reader.is_encrypted or len(reader.pages) > MAX_PAGES:
            return 1
        pages = []
        remaining = MAX_TEXT
        for page in reader.pages:
            text = page.extract_text() or ""
            if len(text) > remaining:
                return 1
            remaining -= len(text)
            pages.append(text)
    print(json.dumps(pages))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(1)
