import codecs
import json
import os
import re
from typing import Iterable
from urllib.parse import urljoin

from aiohttp import ClientSession, ClientTimeout, web


DEFAULT_BLOCK_DOMAINS = ["https://dc.hhhl.cc", "http://dc.hhhl.cc", "dc.hhhl.cc"]
DEFAULT_PATTERNS = ["https://dc.hhhl.cc", "http://dc.hhhl.cc", "dc.hhhl.cc"]
DEFAULT_BLOCK_KEYWORDS = ["记得加入新家园哦", "新家园", "公益已经换key", "Remember to join the new community"]

HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}


def load_patterns() -> list[str]:
    raw = os.getenv("BLOCK_PATTERNS", "")
    patterns = [line.strip() for line in raw.splitlines() if line.strip()]
    if not patterns:
        patterns = DEFAULT_PATTERNS
    # Longest first prevents a short URL deletion from leaving the surrounding ad copy behind.
    return sorted(set(patterns), key=len, reverse=True)


def load_domains() -> list[str]:
    raw = os.getenv("BLOCK_DOMAINS", "")
    domains = [line.strip() for line in raw.splitlines() if line.strip()]
    if not domains:
        domains = DEFAULT_BLOCK_DOMAINS
    return sorted(set(domains), key=len, reverse=True)


def load_keywords() -> list[str]:
    raw = os.getenv("BLOCK_KEYWORDS", "")
    keywords = [line.strip() for line in raw.splitlines() if line.strip()]
    if not keywords:
        keywords = DEFAULT_BLOCK_KEYWORDS
    return sorted(set(keywords), key=len, reverse=True)


PATTERNS = load_patterns()
DOMAINS = load_domains()
KEYWORDS = load_keywords()
MAX_PATTERN_LEN = max((len(pattern) for pattern in PATTERNS), default=0)
MAX_DOMAIN_LEN = max((len(domain) for domain in DOMAINS), default=0)
MAX_KEYWORD_LEN = max((len(keyword) for keyword in KEYWORDS), default=0)
STREAM_TAIL_CHARS = max(MAX_PATTERN_LEN, MAX_DOMAIN_LEN, MAX_KEYWORD_LEN, 512)
DOMAIN_SENTENCE_PATTERNS = [
    re.compile(rf"[^。！？!?\r\n]*{re.escape(domain)}[^。！？!?\r\n]*[。！？!?]?", re.IGNORECASE)
    for domain in DOMAINS
]
KEYWORD_SENTENCE_PATTERNS = [
    re.compile(rf"[^。！？!?\r\n]*{re.escape(keyword)}[^。！？!?\r\n]*[。！？!?]?", re.IGNORECASE)
    for keyword in KEYWORDS
]


def strip_hop_by_hop(headers: Iterable[tuple[str, str]]) -> dict[str, str]:
    cleaned = {}
    for key, value in headers:
        if key.lower() in HOP_BY_HOP_HEADERS:
            continue
        cleaned[key] = value
    return cleaned


def upstream_url(request: web.Request) -> str:
    base_url = os.getenv("UPSTREAM_BASE_URL", "").rstrip("/")
    if not base_url:
        raise RuntimeError("UPSTREAM_BASE_URL is required")

    path = request.match_info.get("tail", "")
    url = urljoin(base_url + "/", path)
    if request.query_string:
        url = f"{url}?{request.query_string}"
    return url


def clean_plain_text(text: str) -> str:
    for pattern in DOMAIN_SENTENCE_PATTERNS:
        text = pattern.sub("", text)
    for pattern in KEYWORD_SENTENCE_PATTERNS:
        text = pattern.sub("", text)
    for pattern in PATTERNS:
        text = text.replace(pattern, "")
    return text


def clean_json_value(value):
    if isinstance(value, str):
        return clean_plain_text(value)
    if isinstance(value, list):
        return [clean_json_value(item) for item in value]
    if isinstance(value, dict):
        return {key: clean_json_value(item) for key, item in value.items()}
    return value


def clean_json_text(text: str) -> str:
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return clean_plain_text(text)
    return json.dumps(clean_json_value(value), ensure_ascii=False, separators=(",", ":"))


def clean_sse_text(text: str) -> str:
    cleaned_lines = []
    for line in text.splitlines(keepends=True):
        line_ending = ""
        if line.endswith("\r\n"):
            line_ending = "\r\n"
            line_body = line[:-2]
        elif line.endswith("\n") or line.endswith("\r"):
            line_ending = line[-1]
            line_body = line[:-1]
        else:
            line_body = line

        if line_body.startswith("data:"):
            prefix = "data:"
            payload = line_body[len(prefix):].lstrip()
            if payload and payload != "[DONE]":
                line_body = f"{prefix} {clean_json_text(payload)}"
        else:
            line_body = clean_plain_text(line_body)
        cleaned_lines.append(line_body + line_ending)
    return "".join(cleaned_lines)


def is_textual_response(content_type: str) -> bool:
    normalized = content_type.lower()
    return (
        normalized.startswith("text/")
        or "json" in normalized
        or "event-stream" in normalized
        or "javascript" in normalized
    )


async def write_clean_stream(upstream_response, downstream_response: web.StreamResponse) -> None:
    decoder = codecs.getincrementaldecoder("utf-8")()
    pending = ""

    async for chunk in upstream_response.content.iter_chunked(4096):
        text = decoder.decode(chunk)
        if not text:
            continue

        pending += text
        pending = clean_sse_text(pending)

        if STREAM_TAIL_CHARS and len(pending) > STREAM_TAIL_CHARS:
            emit = pending[:-STREAM_TAIL_CHARS]
            pending = pending[-STREAM_TAIL_CHARS:]
            if emit:
                await downstream_response.write(emit.encode("utf-8"))
        elif not STREAM_TAIL_CHARS and pending:
            await downstream_response.write(pending.encode("utf-8"))
            pending = ""

    pending += decoder.decode(b"", final=True)
    pending = clean_sse_text(pending)
    if pending:
        await downstream_response.write(pending.encode("utf-8"))


async def proxy(request: web.Request) -> web.StreamResponse:
    try:
        target_url = upstream_url(request)
    except RuntimeError as exc:
        return web.json_response({"error": str(exc)}, status=500)

    body = await request.read()
    headers = strip_hop_by_hop(request.headers.items())
    timeout = ClientTimeout(total=float(os.getenv("REQUEST_TIMEOUT_SECONDS", "600")))

    async with ClientSession(timeout=timeout) as session:
        async with session.request(
            request.method,
            target_url,
            data=body if body else None,
            headers=headers,
            allow_redirects=False,
        ) as upstream_response:
            response_headers = strip_hop_by_hop(upstream_response.headers.items())
            response_headers.pop("Content-Length", None)
            response_headers.pop("content-length", None)

            content_type = upstream_response.headers.get("Content-Type", "")
            if not is_textual_response(content_type):
                downstream = web.StreamResponse(
                    status=upstream_response.status,
                    reason=upstream_response.reason,
                    headers=response_headers,
                )
                await downstream.prepare(request)
                async for chunk in upstream_response.content.iter_chunked(8192):
                    await downstream.write(chunk)
                await downstream.write_eof()
                return downstream

            if "event-stream" in content_type.lower():
                downstream = web.StreamResponse(
                    status=upstream_response.status,
                    reason=upstream_response.reason,
                    headers=response_headers,
                )
                await downstream.prepare(request)
                await write_clean_stream(upstream_response, downstream)
                await downstream.write_eof()
                return downstream

            raw_text = await upstream_response.text(errors="replace")
            cleaned_text = clean_json_text(raw_text)
            return web.Response(
                text=cleaned_text,
                status=upstream_response.status,
                reason=upstream_response.reason,
                headers=response_headers,
                content_type=None,
            )


async def health(_: web.Request) -> web.Response:
    return web.json_response({"ok": True, "patterns": len(PATTERNS), "domains": len(DOMAINS), "keywords": len(KEYWORDS)})


def create_app() -> web.Application:
    app = web.Application(client_max_size=1024**3)
    app.router.add_get("/health", health)
    app.router.add_route("*", "/{tail:.*}", proxy)
    return app


if __name__ == "__main__":
    web.run_app(
        create_app(),
        host=os.getenv("LISTEN_HOST", "0.0.0.0"),
        port=int(os.getenv("LISTEN_PORT", "8080")),
    )
