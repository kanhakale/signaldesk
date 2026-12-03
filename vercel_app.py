"""Vercel ASGI adapter for the existing SignalDesk HTTP workflow."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import io
import json
import logging
import os
import queue
import threading
import time
from http.cookies import SimpleCookie
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from server import Handler

log = logging.getLogger("signaldesk.vercel")
app = FastAPI(title="SignalDesk", docs_url=None, redoc_url=None, openapi_url=None)
_SESSION_COOKIE = "signaldesk_session"
_SESSION_TTL = 8 * 60 * 60


def _auth_required() -> bool:
    default = "true" if os.environ.get("VERCEL") == "1" else "false"
    return os.environ.get("SIGNALDESK_AUTH_REQUIRED", default).strip().casefold() not in {"0", "false", "no", "off"}


def _reviewer_emails() -> set[str]:
    return {value.strip().casefold() for value in os.environ.get("SIGNALDESK_REVIEWER_EMAILS", "").split(",") if value.strip()}


def _session_secret() -> bytes:
    value = os.environ.get("SIGNALDESK_SESSION_SECRET", "")
    if len(value.encode("utf-8")) < 32:
        raise RuntimeError("SIGNALDESK_SESSION_SECRET must contain at least 32 bytes.")
    return value.encode("utf-8")


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _make_session(email: str) -> str:
    payload = _b64encode(json.dumps({"email": email, "exp": int(time.time()) + _SESSION_TTL}, separators=(",", ":")).encode())
    signature = _b64encode(hmac.new(_session_secret(), payload.encode(), hashlib.sha256).digest())
    return payload + "." + signature


def _read_session(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    try:
        payload, signature = token.rsplit(".", 1)
        expected = _b64encode(hmac.new(_session_secret(), payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(signature, expected):
            return None
        data = json.loads(_b64decode(payload))
        email = str(data.get("email", "")).casefold()
        if int(data.get("exp", 0)) <= int(time.time()) or email not in _reviewer_emails():
            return None
        return email
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, RuntimeError):
        return None


def _auth_ready() -> bool:
    return bool(os.environ.get("SIGNALDESK_GOOGLE_CLIENT_ID", "").strip() and _reviewer_emails() and len(os.environ.get("SIGNALDESK_SESSION_SECRET", "").encode()) >= 32)


def _set_session(response: Response, email: str) -> None:
    response.set_cookie(
        _SESSION_COOKIE,
        _make_session(email),
        max_age=_SESSION_TTL,
        httponly=True,
        secure=os.environ.get("VERCEL") == "1",
        samesite="strict",
        path="/",
    )


@app.get("/api/auth/config")
async def auth_config():
    required = _auth_required()
    return {
        "authRequired": required,
        "ready": not required or _auth_ready(),
        "googleClientId": os.environ.get("SIGNALDESK_GOOGLE_CLIENT_ID", "") if required else "",
    }


@app.get("/api/auth/me")
async def auth_me(request: Request):
    if not _auth_required():
        return {"authenticated": True, "authRequired": False, "email": "local reviewer"}
    email = _read_session(request.cookies.get(_SESSION_COOKIE))
    if not email:
        return JSONResponse({"authenticated": False}, status_code=401)
    return {"authenticated": True, "authRequired": True, "email": email}


@app.post("/api/auth/login")
async def auth_login(request: Request):
    if not _auth_required():
        return {"authenticated": True, "authRequired": False}
    if not _auth_ready():
        return JSONResponse({"error": "Reviewer sign-in is not configured. Set the Google client ID, reviewer allowlist, and session secret."}, status_code=503)
    try:
        payload = await request.json()
        credential = payload.get("credential", "") if isinstance(payload, dict) else ""
        if not isinstance(credential, str) or not credential or len(credential) > 16_000:
            return JSONResponse({"error": "Google sign-in did not return a valid credential."}, status_code=400)
        from google.auth.transport.requests import Request as GoogleRequest
        from google.oauth2 import id_token

        claims = await asyncio.to_thread(
            id_token.verify_oauth2_token,
            credential,
            GoogleRequest(),
            os.environ["SIGNALDESK_GOOGLE_CLIENT_ID"].strip(),
        )
        email = str(claims.get("email", "")).strip().casefold()
        if not claims.get("email_verified") or email not in _reviewer_emails():
            return JSONResponse({"error": "This Google account is not on the approved reviewer list."}, status_code=403)
        response = JSONResponse({"authenticated": True, "email": email})
        _set_session(response, email)
        return response
    except Exception:
        log.info("Google reviewer sign-in failed")
        return JSONResponse({"error": "Google sign-in could not be verified. Try again."}, status_code=401)


@app.post("/api/auth/logout")
async def auth_logout():
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(_SESSION_COOKIE, path="/", httponly=True, secure=os.environ.get("VERCEL") == "1", samesite="strict")
    return response


class _ResponsePipe:
    def __init__(self, streaming: bool):
        self.streaming = streaming
        self.status = 200
        self.headers: dict[str, str] = {}
        self.headers_ready = threading.Event()
        self.chunks: queue.Queue[bytes | None] = queue.Queue()
        self.body = bytearray()

    def write(self, data: bytes) -> int:
        if self.streaming:
            self.chunks.put(data)
        else:
            self.body.extend(data)
        return len(data)

    def flush(self) -> None:
        return None

    def finish(self) -> None:
        if not self.headers_ready.is_set():
            self.headers_ready.set()
        if self.streaming:
            self.chunks.put(None)


class _RequestHandler(Handler):
    """Supply the small BaseHTTPRequestHandler surface used by Handler routes."""

    def __init__(self, method: str, path: str, headers, body: bytes, pipe: _ResponsePipe, reviewer_email: str | None = None):
        self.command = method
        self.path = path
        self.request_version = "HTTP/1.1"
        self.requestline = f"{method} {path} HTTP/1.1"
        self.headers = headers
        self.rfile = io.BytesIO(body)
        self.wfile = pipe
        self._pipe = pipe
        self._response_headers: dict[str, str] = {}
        self.close_connection = False
        self.reviewer_email = reviewer_email

    def send_response(self, code: int, message: str | None = None) -> None:
        self._pipe.status = int(code)

    def send_header(self, keyword: str, value: str) -> None:
        self._response_headers[keyword] = value

    def end_headers(self) -> None:
        self._pipe.headers = dict(self._response_headers)
        self._pipe.headers_ready.set()


def _run_handler(handler: _RequestHandler) -> None:
    try:
        if handler.command == "GET":
            handler.do_GET()
        elif handler.command == "POST":
            handler.do_POST()
        elif handler.command == "DELETE":
            handler.do_DELETE()
        else:
            handler.send_error(405, "Method not allowed")
    except Exception:
        log.exception("Unhandled request error")
        if not handler._pipe.headers_ready.is_set():
            handler.send_response(500)
            handler.send_header("Content-Type", "application/json; charset=utf-8")
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            handler.wfile.write(b'{"error":"Internal server error."}')
    finally:
        handler._pipe.finish()


def _protected_path(path: str) -> bool:
    return path.startswith("/api/") and not path.startswith("/api/auth/")


@app.api_route("/", methods=["GET", "POST", "DELETE", "PUT", "PATCH", "OPTIONS"])
@app.api_route("/{path:path}", methods=["GET", "POST", "DELETE", "PUT", "PATCH", "OPTIONS"])
async def dispatch(request: Request, path: str = ""):
    route = request.url.path
    reviewer_email = None
    if _auth_required() and _protected_path(route):
        email = _read_session(request.cookies.get(_SESSION_COOKIE))
        if not email:
            return JSONResponse({"error": "Reviewer sign-in required."}, status_code=401)
        reviewer_email = email
        origin = request.headers.get("origin")
        if request.method in {"POST", "DELETE", "PUT", "PATCH"} and origin:
            if origin.rstrip("/") != str(request.base_url).rstrip("/"):
                return JSONResponse({"error": "Cross-origin request rejected."}, status_code=403)

    if request.method not in {"GET", "POST", "DELETE"}:
        return JSONResponse({"error": "Method not allowed."}, status_code=405)

    body = await request.body()
    path_with_query = route + ("?" + request.url.query if request.url.query else "")
    is_stream = request.method == "POST" and route == "/api/run"
    pipe = _ResponsePipe(streaming=is_stream)
    handler = _RequestHandler(request.method, path_with_query, request.headers, body, pipe, reviewer_email)
    worker = threading.Thread(target=_run_handler, args=(handler,), daemon=True)
    worker.start()

    if is_stream:
        ready = await asyncio.to_thread(pipe.headers_ready.wait, 35)
        if not ready:
            return JSONResponse({"error": "Research could not start in time."}, status_code=504)
        headers = {key: value for key, value in pipe.headers.items() if key.casefold() not in {"connection", "content-length", "transfer-encoding"}}

        async def events():
            while True:
                chunk = await asyncio.to_thread(pipe.chunks.get)
                if chunk is None:
                    break
                yield chunk

        return StreamingResponse(events(), status_code=pipe.status, headers=headers)

    await asyncio.to_thread(worker.join)
    headers = {key: value for key, value in pipe.headers.items() if key.casefold() not in {"connection", "transfer-encoding"}}
    return Response(content=bytes(pipe.body), status_code=pipe.status, headers=headers)
