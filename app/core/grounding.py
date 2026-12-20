"""Eligibility for the crawled evidence corpus; this does not prove claim entailment."""

from urllib.parse import urlsplit

JUNK_SIGNATURES = (
    "404", "page not found", "not found", "oops!",
    "403", "forbidden", "access denied", "just a moment",
)
PAGE_CHROME_SIGNATURES = (
    "this website stores cookies", "these cookies are used to collect information",
    "company partner investor resources careers", "resources careers contact sign in",
    "skip to main content", "search docs or ask ai", "investors contact sales log in",
)


def is_valid_corpus_content(text: str, min_len: int = 40) -> bool:
    clean = " ".join((text or "").lower().split())
    return len(clean) >= min_len and not any(
        sig in clean for sig in JUNK_SIGNATURES + PAGE_CHROME_SIGNATURES
    )


def is_grounded_source(creator, source_url) -> bool:
    if creator not in ("grounded_crawler", "verified_internal") or not isinstance(source_url, str):
        return False
    if not source_url or any(ch.isspace() or ord(ch) < 32 for ch in source_url):
        return False
    try:
        parsed = urlsplit(source_url)
        # Evaluating port also rejects malformed/non-numeric port values.
        port = parsed.port
        return bool(
            parsed.scheme in ("http", "https") and parsed.hostname
            and parsed.username is None and parsed.password is None
            and (port is None or 0 < port <= 65535)
        )
    except ValueError:
        return False
