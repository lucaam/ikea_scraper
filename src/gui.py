"""Admin GUI of IKEA Scraper (``uvicorn src.gui:app``).

The GUI runs as a separate process (its own pod) and shares state with the
scanner ONLY through the SQLite database:

* everything shown is read from the DB (:mod:`src.db`, :mod:`src.gui_queries`),
  including the scanner's liveness, which the scanner publishes as a
  heartbeat row (``db.get_scanner_status()``);
* every admin action is a DB write (watched products, stores, recipients,
  settings) or a request queued for the scanner (``db.queue_scan``,
  ``db.queue_command``: scan now, test message, store list refresh);
* live updates come from one background task that tails the DB event log and
  broadcasts each event once to the WebSocket clients (:mod:`src.ws_broadcast`).

Authentication (:mod:`src.gui_auth`): ``ADMIN_TOKEN`` (bearer header or
``POST /login``) and/or OAuth/OIDC. Admin rights are re-derived on every
request. Unsafe cookie-authenticated requests must be same-origin (CSRF).

DB-bound handlers are plain ``def`` (FastAPI runs them in its threadpool), so
the event loop serving WebSockets and ``/health`` is never blocked.
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import hashlib
import html
import io
import json
import logging
import re
import sqlite3
import string
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal
from urllib.parse import parse_qs

import anyio
import fastapi
import httpx
from authlib.common.errors import AuthlibBaseError
from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from joserfc.errors import JoseError
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StringConstraints,
)
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from . import __version__, config, db, gui_auth, gui_queries, ws_broadcast
from .gui_auth import AuthError, AuthMethod, AuthSettings, Principal

logger = logging.getLogger(__name__)

# authlib warns at every start that its httpx integration is deprecated (a
# notice for authlib's own maintainers: the console only uses its Starlette
# client). authlib.deprecate turns its warnings "always" on when imported, so
# this filter is added after it, in front of that one.
with contextlib.suppress(ImportError):
    import authlib.deprecate  # noqa: F401
warnings.filterwarnings(
    "ignore", message=r"The httpx module is deprecated", category=DeprecationWarning
)

SRC_DIR = Path(__file__).resolve().parent
STATIC_DIR = SRC_DIR / "static"
TEMPLATES_DIR = SRC_DIR / "templates"

# Every asset is self-hosted (src/static/vendor/): the policy allows only the
# console's own origin, plus the IKEA image host for the offer photos, and
# Trusted Types block string-to-DOM sinks. IKEA images carry no
# Cross-Origin-Resource-Policy header, so the embedder policy is
# "credentialless" (cross-origin images load without cookies) instead of
# "require-corp", which would block them.
IKEA_IMAGE_ORIGIN = "https://www.ikea.com"
_CSP_DIRECTIVES = (
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    f"img-src 'self' data: {IKEA_IMAGE_ORIGIN}",
    "font-src 'self'",
    "connect-src 'self'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    "require-trusted-types-for 'script'",
    "trusted-types 'none'",
)
CONTENT_SECURITY_POLICY = "; ".join(_CSP_DIRECTIVES)
PERMISSIONS_POLICY = ", ".join(
    f"{feature}=()"
    for feature in (
        "camera",
        "microphone",
        "geolocation",
        "payment",
        "usb",
        "serial",
        "hid",
        "midi",
        "display-capture",
        "sync-xhr",
    )
)
SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "credentialless",
    "Origin-Agent-Cluster": "?1",
    "Permissions-Policy": PERMISSIONS_POLICY,
}
HSTS = "max-age=31536000"
CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
ASSET_VERSION_PLACEHOLDER = "__ASSET_VERSION__"
VIEW_MODULES_PLACEHOLDER = "__VIEW_MODULES__"
_VIEW_STEM_RE = re.compile(r"^[a-z0-9-]+$")

MAX_PAGE_SIZE = 200
MAX_LOGIN_BODY = 4096
MAX_SETTINGS_KEYS = 32
WS_RECHECK_SECONDS = 30.0
WS_CLOSE_GOING_AWAY = 1001
WS_CLOSE_POLICY = 1008
WS_CLOSE_INTERNAL = 1011
WS_CLOSE_TRY_AGAIN = 1013
EXPORT_MAX_ROWS = 10000
EXPORT_CHUNK_ROWS = 100  # rows per streamed chunk of an export
MAX_LIST_ITEMS = 50
MAX_EVENT_TYPES = 16
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")
_EVENT_TYPE_RE = re.compile(r"^[a-z_]{1,64}$")
_STORE_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,16}$")
_CSV_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
EXPORT_EVENT = db.EventType.OFFERS_EXPORTED


# ---------------------------------------------------------------------------
# Application state
# ---------------------------------------------------------------------------
@dataclass
class GuiState:
    settings: AuthSettings
    oauth: Any  # authlib OAuth registry (or a test double)
    hub: ws_broadcast.Hub
    tailer: ws_broadcast.EventTailer
    limiter: gui_auth.FailureLimiter
    index_html: str | None
    index_error: str | None
    asset_version: str
    static_dir: Path
    ws_recheck_seconds: float
    startup_error: str | None = None  # set when the lifespan cannot start

    @property
    def oauth_client(self) -> Any | None:
        return gui_auth.get_oauth_client(self.oauth)


def _state(conn: HTTPConnection) -> GuiState:
    return conn.app.state.gui


def _resolve(conn: HTTPConnection) -> Principal:
    """The admin check (raises ``AuthError``); sync, may query the DB."""
    state = _state(conn)
    principal = gui_auth.resolve_principal(
        conn,
        state.settings,
        oauth_enabled=state.oauth_client is not None,
        limiter=state.limiter,
    )
    if not principal.authenticated:
        _drop_stale_session(conn)
    return principal


def _drop_stale_session(conn: HTTPConnection) -> None:
    """Forget an invalid/expired identity in the cookie.

    authlib's in-flight OAuth state (``_state_*`` keys) is kept.
    """
    session = conn.scope.get("session")
    if not isinstance(session, dict):
        return
    if not any(key in session for key in ("v", "sid")):
        return
    for key in [key for key in session if not key.startswith("_state_")]:
        session.pop(key, None)


def current_principal(request: Request) -> Principal:
    """FastAPI dependency (threadpool): the caller, possibly anonymous."""
    try:
        return _resolve(request)
    except AuthError as exc:
        raise HTTPException(exc.status_code, exc.detail, headers=exc.headers) from exc


async def require_admin(
    principal: Annotated[Principal, Depends(current_principal)],
) -> Principal:
    if not principal.authenticated:
        raise HTTPException(
            401, "Autenticazione richiesta", headers={"WWW-Authenticate": "Bearer"}
        )
    if not principal.is_admin:
        raise HTTPException(403, "Privilegi di amministratore richiesti")
    return principal


AdminPrincipal = Annotated[Principal, Depends(require_admin)]


def not_cross_site(request: Request) -> None:
    """GET routes with side effects (audit event, heavy query): refuse a
    request another site made the browser send (a link or a redirect carries
    the SameSite=Lax cookie). ``Sec-Fetch-Site`` is set by browsers and cannot
    be forged by a page; scripts send none."""
    fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site in ("cross-site", "same-site"):
        raise HTTPException(403, "Richiesta da un altro sito non consentita")


# ---------------------------------------------------------------------------
# HTML pages (no Jinja: tiny string templates, every value escaped)
# ---------------------------------------------------------------------------
@lru_cache(maxsize=8)
def _template(name: str) -> string.Template:
    return string.Template((TEMPLATES_DIR / name).read_text(encoding="utf-8"))


def _page(state: GuiState, name: str, status_code: int, **values: str) -> HTMLResponse:
    common = {"asset_version": state.asset_version}
    body = _template(name).substitute(common | values)
    return HTMLResponse(body, status_code=status_code)


def error_page(
    conn: HTTPConnection, status_code: int, title: str, message: str
) -> HTMLResponse:
    state = _state(conn)
    token_login = ""
    if state.settings.token_enabled:
        token_login = (
            '<a class="btn btn-outline-primary" href="login?method=token">'
            "Accedi con il token</a>"
        )
    return _page(
        state,
        "error.html",
        status_code,
        title=html.escape(title),
        message=html.escape(message),
        token_login=token_login,
    )


def login_form(
    conn: HTTPConnection, *, error: str | None = None, status_code: int = 200
) -> HTMLResponse:
    block = ""
    if error:
        block = (
            f'<div class="alert alert-danger" role="alert">{html.escape(error)}</div>'
        )
    return _page(_state(conn), "login.html", status_code, error_block=block)


def _wants_json(request: Request) -> bool:
    content_type = request.headers.get("content-type", "").lower()
    accept = request.headers.get("accept", "").lower()
    return "application/json" in content_type or (
        "application/json" in accept and "text/html" not in accept
    )


# ---------------------------------------------------------------------------
# Public routes: shell, health, auth
# ---------------------------------------------------------------------------
public = APIRouter()


@public.get("/", include_in_schema=False)
async def index(request: Request) -> HTMLResponse:
    state = _state(request)
    if state.index_html is None:
        return HTMLResponse(
            "<!doctype html><title>Console non disponibile</title>"
            "<p>La console non è installata correttamente"
            " (manca src/static/index.html).</p>",
            status_code=503,
        )
    return HTMLResponse(state.index_html)


@public.get("/health")
def health(request: Request) -> JSONResponse:
    """Readiness: the DB answers. Also reports the scanner heartbeat state."""
    state = _state(request)
    try:
        gui_queries.ping()
        scanner = gui_queries.load_scanner()
    except sqlite3.Error as exc:
        logger.warning("Health check failed: database error: %s", exc)
        return JSONResponse({"ok": False, "db": "error"}, status_code=503)
    body: dict[str, Any] = {"ok": True, "db": "ok", "scanner": scanner["state"]}
    if getattr(config, "HEALTH_DEBUG", False):
        body.update(
            {
                "version": __version__,
                "scanner_age_seconds": scanner["age_seconds"],
                "ws_clients": state.hub.client_count,
                "last_event_id": state.tailer.last_id,
                "tailer_running": state.tailer.running,
            }
        )
    return JSONResponse(body)


@public.get("/config")
async def public_config(request: Request) -> dict[str, Any]:
    """Login methods, needed by the browser before authenticating."""
    state = _state(request)
    return {
        "oauth_configured": state.oauth_client is not None,
        "admin_token_set": state.settings.token_enabled,
    }


@public.get("/api/me")
def api_me(
    principal: Annotated[Principal, Depends(current_principal)],
) -> dict[str, Any]:
    return principal.public()


def _oauth_timeout(state: GuiState) -> float:
    oauth = state.settings.oauth
    return oauth.timeout if oauth else gui_auth.DEFAULT_OAUTH_TIMEOUT


def callback_url(conn: HTTPConnection, settings: AuthSettings) -> str:
    if settings.oauth and settings.oauth.redirect_uri:
        return settings.oauth.redirect_uri
    return gui_auth.external_base_url(conn) + "/auth"


@public.get("/login", include_in_schema=False)
async def login_page(
    request: Request, method: Annotated[str | None, Query(max_length=16)] = None
) -> Response:
    """Start the OAuth flow, or show the admin-token form.

    ``?method=token`` shows the token form even when OAuth is configured (no
    JavaScript, or the identity provider is down).
    """
    state = _state(request)
    if method == "token":
        if state.settings.token_enabled:
            return login_form(request)
        return error_page(
            request,
            400,
            "Accesso con token non disponibile",
            "ADMIN_TOKEN non è configurato: accedi con il provider di identità.",
        )
    client = state.oauth_client
    if client is not None:
        try:
            async with asyncio.timeout(_oauth_timeout(state) * 2):
                return await client.authorize_redirect(
                    request, callback_url(request, state.settings)
                )
        except (
            AuthlibBaseError,
            httpx.HTTPError,
            TimeoutError,
            RuntimeError,
            ValueError,
        ) as exc:
            logger.warning("Cannot start the OAuth login: %r", exc)
            alternative = (
                " o accedi con il token amministratore"
                if state.settings.token_enabled
                else ""
            )
            return error_page(
                request,
                502,
                "Accesso non disponibile",
                "Il provider di identità non risponde o è configurato male."
                f" Riprova più tardi{alternative}.",
            )
    if state.settings.token_enabled:
        return login_form(request)
    raise HTTPException(400, "Nessun metodo di accesso configurato")


async def _read_login_token(request: Request) -> str | None:
    size = 0
    chunks: list[bytes] = []
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_LOGIN_BODY:
            raise HTTPException(413, "Richiesta troppo grande")
        chunks.append(chunk)
    body = b"".join(chunks)
    content_type = request.headers.get("content-type", "").split(";", 1)[0]
    content_type = content_type.strip().lower()
    token: Any = None
    if content_type == "application/json":
        try:
            data = json.loads(body or b"null")
        except ValueError:
            return None
        token = data.get("token") if isinstance(data, dict) else None
    elif content_type in ("application/x-www-form-urlencoded", ""):
        values = parse_qs(body.decode("utf-8", "replace")).get("token")
        token = values[0] if values else None
    return token.strip() if isinstance(token, str) else None


def _login_failure(
    request: Request,
    status_code: int,
    detail: str,
    *,
    as_json: bool,
    headers: Mapping[str, str] | None = None,
) -> Response:
    if as_json:
        return JSONResponse(
            {"detail": detail}, status_code=status_code, headers=headers
        )
    response = login_form(request, error=detail, status_code=status_code)
    if headers:
        response.headers.update(headers)
    return response


@public.post("/login", include_in_schema=False)
async def login_submit(request: Request) -> Response:
    """Admin-token login: creates a session (JSON for fetch, redirect for forms)."""
    state = _state(request)
    as_json = _wants_json(request)
    if not state.settings.token_enabled:
        return _login_failure(
            request, 400, "Accesso con token non configurato", as_json=as_json
        )
    key = gui_auth.client_key(request)
    token = await _read_login_token(request)
    try:
        gui_auth.check_admin_token(
            token, state.settings, key, state.limiter, what="admin-token login"
        )
    except AuthError as exc:
        if exc.status_code == 429:
            seconds = max(1, int((exc.retry_after or 0) + 0.999))
            return _login_failure(
                request,
                429,
                f"Troppi tentativi falliti: riprova tra {seconds} secondi",
                as_json=as_json,
                headers={"Retry-After": str(seconds)},
            )
        return _login_failure(request, 401, "Token non valido", as_json=as_json)
    session_id = await db.aio(
        gui_auth.start_token_session,
        request.session,
        state.settings,
        client=key,
        user_agent=request.headers.get("user-agent"),
    )
    logger.info("Admin-token login from %s (session %s)", key, session_id)
    plain_http = gui_auth.external_base_url(request).startswith("http://")
    if state.settings.cookie_secure is True and plain_http:
        logger.warning(
            "Admin-token login from %s over plain HTTP with SESSION_COOKIE_SECURE=true:"
            " the browser will not store the session cookie (serve the GUI over HTTPS"
            " or check X-Forwarded-Proto behind a proxy)",
            key,
        )
    if as_json:
        # the same answer as api/me, session metadata included
        principal = await db.aio(
            gui_auth.session_principal,
            request.session,
            state.settings,
            oauth_enabled=state.oauth_client is not None,
            record_activity=False,
        )
        if not principal.authenticated:  # the row cannot be read back: the basics
            principal = Principal(
                method=AuthMethod.TOKEN, is_admin=True, session_id=session_id
            )
        return JSONResponse({"ok": True, "me": principal.public()})
    return RedirectResponse("./", status_code=303)


@public.post("/logout", include_in_schema=False)
async def logout(request: Request) -> Response:
    """End the session for good: the server-side record is revoked, so even
    a copy of the cookie stops working."""
    try:
        principal = await db.aio(_resolve, request)
    except AuthError:
        principal = gui_auth.ANONYMOUS
    await db.aio(gui_auth.end_session, request.session, actor=principal.actor)
    if _wants_json(request):
        return JSONResponse({"ok": True})
    return RedirectResponse("./", status_code=303)


class LoginFailure(Exception):
    """An OAuth callback problem shown to the user as an error page."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


async def _has_userinfo_endpoint(client: Any) -> bool:
    load = getattr(client, "load_server_metadata", None)
    if load is None:
        return False
    metadata = await load()
    return bool(isinstance(metadata, Mapping) and metadata.get("userinfo_endpoint"))


async def _oauth_claims(
    client: Any, token: Mapping[str, Any], settings: AuthSettings
) -> dict[str, Any]:
    """Identity claims: verified ID-token claims, completed by userinfo.

    Userinfo is fetched through the provider client (timeout, status check)
    when OAUTH_USERINFO_URL is set or when there is no ID token; its ``sub``
    must match the ID token's.
    """
    claims = dict(token.get("userinfo") or {})
    wants_userinfo = bool(settings.oauth and settings.oauth.userinfo_url)
    if not wants_userinfo and not claims:
        wants_userinfo = await _has_userinfo_endpoint(client)
    if wants_userinfo and hasattr(client, "userinfo"):
        raw = await client.userinfo(token=token)
        if not isinstance(raw, Mapping):
            raise LoginFailure(502, "Il provider ha restituito un profilo non valido.")
        info = dict(raw)
        sub, info_sub = claims.get("sub"), info.get("sub")
        if sub is not None and info_sub is not None and str(sub) != str(info_sub):
            raise LoginFailure(
                400, "Il profilo restituito dal provider non corrisponde all'ID token."
            )
        info.update(claims)  # ID-token claims win
        claims = info
    if not claims:
        legacy = token.get("user") or token.get("id_token_claims")
        claims = dict(legacy) if isinstance(legacy, Mapping) else {}
    return claims


@public.get("/auth", include_in_schema=False)
async def oauth_callback(request: Request) -> Response:
    """OAuth/OIDC redirect target: verify, then start a fresh session."""
    state = _state(request)
    client = state.oauth_client
    if client is None:
        return error_page(
            request, 400, "Accesso non disponibile", "OAuth non è configurato."
        )
    try:
        async with asyncio.timeout(_oauth_timeout(state) * 2):
            token = await client.authorize_access_token(request)
            claims = await _oauth_claims(client, token, state.settings)
    except LoginFailure as exc:
        return error_page(request, exc.status_code, "Accesso non riuscito", exc.message)
    except (AuthlibBaseError, JoseError) as exc:
        logger.warning("OAuth callback refused: %r", exc)
        return error_page(
            request,
            400,
            "Accesso non riuscito",
            "Il provider ha rifiutato l'accesso o la risposta non è valida"
            " (sessione scaduta?). Riprova.",
        )
    except TimeoutError:
        logger.warning("OAuth callback timed out")
        return error_page(
            request,
            504,
            "Accesso non riuscito",
            "Il provider non ha risposto in tempo.",
        )
    except httpx.HTTPError as exc:
        logger.warning("OAuth provider request failed: %r", exc)
        return error_page(
            request,
            502,
            "Accesso non riuscito",
            "Impossibile contattare il provider di identità o risposta di errore.",
        )
    except RuntimeError as exc:  # e.g. 'Missing "jwks_uri" in metadata'
        logger.error("OAuth/OIDC is misconfigured: %s", exc)
        return error_page(
            request,
            500,
            "Configurazione OAuth incompleta",
            "Impossibile verificare l'ID token: imposta OAUTH_JWKS_URI oppure"
            " OAUTH_SERVER_METADATA_URL.",
        )
    except ValueError as exc:
        logger.warning("Invalid OAuth provider response: %r", exc)
        return error_page(
            request, 502, "Accesso non riuscito", "Risposta del provider non valida."
        )
    identity = gui_auth.OAuthIdentity.from_claims(claims)
    if identity is None:
        return error_page(
            request,
            400,
            "Accesso non riuscito",
            "Il provider non ha restituito un'identità utilizzabile.",
        )
    session_id = await db.aio(
        gui_auth.start_oauth_session,
        request.session,
        identity,
        state.settings,
        client=gui_auth.client_key(request),
        user_agent=request.headers.get("user-agent"),
    )
    logger.info(
        "OAuth login: %s (session %s)",
        identity.email or identity.username or identity.subject,
        session_id,
    )
    _warn_unusable_email(identity, state.settings)
    return RedirectResponse("./", status_code=302)


def _warn_unusable_email(
    identity: gui_auth.OAuthIdentity, settings: AuthSettings
) -> None:
    """Tell the operator why an OAuth e-mail will not map to its DB role."""
    if not identity.email or settings.email_trusted(identity.email_verified):
        return
    if identity.email_verified is False:
        logger.warning(
            "OAuth login %s: the provider marks the e-mail as unverified,"
            " so it does not map to a DB user role",
            identity.email,
        )
        return
    logger.warning(
        "OAuth login %s: the provider sent no email_verified claim, so the e-mail"
        " does not map to a DB user role; set OAUTH_ASSUME_EMAIL_VERIFIED=true if"
        " the provider only returns verified addresses (e.g. GitHub)",
        identity.email,
    )


# ---------------------------------------------------------------------------
# WebSocket: live updates
# ---------------------------------------------------------------------------
@public.websocket("/ws/updates")
async def ws_updates(websocket: WebSocket) -> None:
    """Authenticated (before accept) stream of event-log batches."""
    state = _state(websocket)
    principal = await _ws_principal(websocket)
    if principal is None or not principal.is_admin:
        await websocket.close(code=WS_CLOSE_POLICY)
        return
    if principal.method is not AuthMethod.BEARER and not gui_auth.origin_allowed(
        websocket.headers, state.settings
    ):
        logger.warning(
            "Refused a cross-origin WebSocket (Origin=%r)",
            websocket.headers.get("origin"),
        )
        await websocket.close(code=WS_CLOSE_POLICY)
        return
    await websocket.accept()
    subscription = state.hub.subscribe()
    try:
        try:
            scanner = await db.aio(gui_queries.load_scanner)
        except sqlite3.Error as exc:
            logger.warning("WebSocket hello without scanner status: %s", exc)
            scanner = gui_queries.scanner_view(None)
        await websocket.send_json(
            {
                "type": "hello",
                "last_event_id": state.tailer.last_id,
                "scanner": scanner,
                "server_time": db.now_iso(),
                "version": __version__,
                "asset_version": state.asset_version,
            }
        )
        code = await _serve_ws(websocket, subscription, state)
    except (WebSocketDisconnect, OSError, RuntimeError):
        code = None  # the client went away during the hello
    finally:
        state.hub.unsubscribe(subscription)
    await _close_ws(websocket, code)


async def _ws_principal(websocket: WebSocket) -> Principal | None:
    try:
        return await db.aio(_resolve, websocket)
    except AuthError:
        return None
    except sqlite3.Error as exc:
        logger.warning("WebSocket auth failed: database error: %s", exc)
        return None


async def _ws_receive(websocket: WebSocket) -> None:
    """Read (and ignore) client frames so a disconnect is noticed at once."""
    while True:
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            return


async def _ws_send(
    websocket: WebSocket, subscription: ws_broadcast.Subscription
) -> None:
    while True:
        message = await subscription.get()
        if message is None:
            return
        await websocket.send_json(message)


async def _ws_watch(websocket: WebSocket, state: GuiState) -> None:
    """Re-check authorization periodically; return when it is gone."""
    while True:
        await asyncio.sleep(state.ws_recheck_seconds)
        try:
            principal = await db.aio(_resolve, websocket)
        except AuthError:
            return
        except sqlite3.Error as exc:
            logger.warning("WebSocket re-authorization skipped: %s", exc)
            continue
        if not principal.is_admin:
            return


async def _serve_ws(
    websocket: WebSocket, subscription: ws_broadcast.Subscription, state: GuiState
) -> int | None:
    """Run receiver, sender and watcher until one ends; the close code to send.

    An anyio task group (not bare asyncio tasks) so that cancellation from the
    server (shutdown) or the client propagates through the cancel scopes.
    """
    finished: list[str] = []
    async with anyio.create_task_group() as group:

        async def run(
            name: str, job: Callable[..., Awaitable[None]], *args: Any
        ) -> None:
            try:
                await job(*args)
            except (WebSocketDisconnect, OSError, RuntimeError):
                name = "gone"  # the client went away while we were talking to it
            except Exception:  # connection boundary: log it and close with 1011
                logger.exception("Live-update connection failed")
                name = "error"
            finished.append(name)
            group.cancel_scope.cancel()

        group.start_soon(run, "receiver", _ws_receive, websocket)
        group.start_soon(run, "sender", _ws_send, websocket, subscription)
        group.start_soon(run, "watcher", _ws_watch, websocket, state)
    reason = finished[0] if finished else "gone"
    if reason == "sender":
        return WS_CLOSE_TRY_AGAIN if subscription.dropped else WS_CLOSE_GOING_AWAY
    return {"watcher": WS_CLOSE_POLICY, "error": WS_CLOSE_INTERNAL}.get(reason)


async def _close_ws(websocket: WebSocket, code: int | None) -> None:
    if code is None:
        return
    if (
        websocket.application_state is WebSocketState.CONNECTED
        and websocket.client_state is WebSocketState.CONNECTED
    ):
        with contextlib.suppress(RuntimeError, OSError):
            await websocket.close(code=code)


# ---------------------------------------------------------------------------
# Admin API (every route requires an administrator)
# ---------------------------------------------------------------------------
api = APIRouter(dependencies=[Depends(require_admin)])

# SQLite integers are 64-bit: binding a larger id raises OverflowError (a 500),
# so every id and offset that reaches SQL is range-checked (422).
INT64_MAX = 2**63 - 1
DbId = Annotated[int, Field(ge=1, le=INT64_MAX)]
DbIdPath = Annotated[int, fastapi.Path(ge=1, le=INT64_MAX)]
DbIdQuery = Annotated[int | None, Query(ge=1, le=INT64_MAX)]
OffsetQuery = Annotated[int, Query(ge=0, le=INT64_MAX)]
PageQuery = Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)]
StoreId = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9A-Za-z_-]{1,16}$")
]
StoreIdPath = Annotated[str, fastapi.Path(pattern=r"^[0-9A-Za-z_-]{1,16}$")]
ChatId = Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)]


class _Body(BaseModel):
    # Strict: "yes" is not a boolean and "12" is not a price.
    model_config = ConfigDict(extra="forbid", strict=True)


class WatchCreateBody(_Body):
    query: Annotated[str, StringConstraints(max_length=200)]
    match_mode: Literal["exact", "words", "any"] = "words"
    max_price: float | None = None
    store_ids: list[StoreId] | None = Field(default=None, max_length=200)
    enabled: bool = True
    note: Annotated[str, StringConstraints(max_length=1000)] | None = None


class WatchUpdateBody(_Body):
    query: Annotated[str, StringConstraints(max_length=200)] | None = None
    match_mode: Literal["exact", "words", "any"] | None = None
    max_price: float | None = None
    store_ids: list[StoreId] | None = Field(default=None, max_length=200)
    enabled: bool | None = None
    note: Annotated[str, StringConstraints(max_length=1000)] | None = None


# Fields of WatchUpdateBody whose ``null`` means "clear" (the others: "keep").
_NULLABLE_WATCH_FIELDS = frozenset({"max_price", "store_ids", "note"})


class StoreUpdateBody(_Body):
    enabled: bool


class ScanBody(_Body):
    watch_ids: list[DbId] | None = Field(default=None, max_length=db.MAX_WATCHES)


class RecipientCreateBody(_Body):
    chat_id: ChatId
    label: Annotated[str, StringConstraints(max_length=200)] | None = None


class RecipientUpdateBody(_Body):
    label: Annotated[str, StringConstraints(max_length=200)] | None = None
    enabled: bool | None = None


class RecipientTestBody(_Body):
    chat_id: ChatId


class UserCreateBody(_Body):
    email: Annotated[str, StringConstraints(max_length=320)]
    role: Annotated[str, StringConstraints(max_length=16)] = "user"
    username: Annotated[str, StringConstraints(max_length=128)] | None = None


class UserRoleBody(_Body):
    role: Annotated[str, StringConstraints(max_length=16)]


# db raises ValueError with English messages: the console shows Italian ones.
SETTING_LABELS: dict[str, str] = {
    "scan_interval_seconds": "Intervallo di scansione",
    "scans_paused": "Scansioni in pausa",
    "notify_new_offers": "Notifiche delle nuove offerte",
    "notify_price_drops": "Notifiche dei ribassi",
    "send_photos": "Invio delle foto",
}


def _setting_label(key: str) -> str:
    return SETTING_LABELS.get(key, key)


_VALUE_ERRORS: tuple[
    tuple[re.Pattern[str], int, Callable[[re.Match[str]], str]], ...
] = (
    (
        re.compile(r"^the product name needs at least (\d+) characters$"),
        400,
        lambda m: f"Il nome del prodotto deve avere almeno {m[1]} caratteri",
    ),
    (
        re.compile(r"^the product name is longer than (\d+)$"),
        400,
        lambda m: f"Il nome del prodotto supera i {m[1]} caratteri",
    ),
    (
        re.compile(r"^invalid match mode"),
        400,
        lambda m: "Modalità di confronto non valida",
    ),
    (
        re.compile(r"^the maximum price must be"),
        400,
        lambda m: "Il prezzo massimo deve essere un numero maggiore di 0",
    ),
    (
        re.compile(r"^(store_ids must be a list|choose at least one store)"),
        400,
        lambda m: "Scegli almeno un negozio, oppure tutti i negozi",
    ),
    (
        re.compile(r"^invalid store list$"),
        400,
        lambda m: "Elenco dei negozi non valido",
    ),
    (
        re.compile(r"^unknown stores: (.+)$"),
        400,
        lambda m: f"Negozi sconosciuti: {m[1]}",
    ),
    (
        re.compile(r"^at most (\d+) watched products$"),
        409,
        lambda m: f"Hai raggiunto il numero massimo di prodotti monitorati ({m[1]})",
    ),
    (
        re.compile(r"^this product is already watched with the same criteria$"),
        409,
        lambda m: "Questo prodotto è già monitorato con gli stessi criteri",
    ),
    (
        re.compile(r"^invalid chat id"),
        400,
        lambda m: "ID chat non valido: un numero (negativo per i gruppi) oppure"
        " @nomecanale",
    ),
    (
        re.compile(r"^at most (\d+) recipients$"),
        409,
        lambda m: f"Hai raggiunto il numero massimo di destinatari ({m[1]})",
    ),
    (
        re.compile(r"^this chat is already a recipient$"),
        409,
        lambda m: "Questa chat è già tra i destinatari",
    ),
    (
        re.compile(r"^unknown setting '?([^']*)'?$"),
        400,
        lambda m: f"Impostazione sconosciuta: {m[1]}",
    ),
    (
        re.compile(r"^(\w+) must be true or false$"),
        400,
        lambda m: f"{_setting_label(m[1])}: il valore deve essere vero o falso",
    ),
    (
        re.compile(r"^(\w+) must be a (whole )?number$"),
        400,
        lambda m: f"{_setting_label(m[1])}: il valore deve essere un numero intero",
    ),
    (
        re.compile(r"^(\w+) must be at least (\d+)$"),
        400,
        lambda m: f"{_setting_label(m[1])}: il valore minimo è {m[2]}",
    ),
    (
        re.compile(r"^(\w+) must be at most (\d+)$"),
        400,
        lambda m: f"{_setting_label(m[1])}: il valore massimo è {m[2]}",
    ),
    (
        re.compile(r"^choose at least one product$"),
        400,
        lambda m: "Scegli almeno un prodotto",
    ),
    (
        re.compile(r"^too many products$"),
        400,
        lambda m: "Troppi prodotti selezionati",
    ),
    (
        re.compile(r"^too many requests waiting for the scanner$"),
        409,
        lambda m: "Troppe richieste in attesa dello scanner: riprova tra poco",
    ),
    (
        re.compile(r"^a user with email .* already exists$"),
        409,
        lambda m: "Esiste già un utente con questa e-mail",
    ),
    (
        re.compile(r"^invalid role"),
        400,
        lambda m: "Ruolo non valido: usa 'admin' oppure 'user'",
    ),
)


def italian_error(exc: ValueError) -> tuple[int, str]:
    """HTTP status and Italian text for a db validation error."""
    text = str(exc)
    for pattern, status, render in _VALUE_ERRORS:
        match = pattern.match(text)
        if match:
            return status, render(match)
    logger.info("Unmapped validation error: %s", text)
    return 400, "Dati non validi"


def _invalid(exc: ValueError) -> HTTPException:
    status, detail = italian_error(exc)
    return HTTPException(status, detail)


def _not_found(detail: str = "Non trovato") -> HTTPException:
    return HTTPException(404, detail)


def _csv_param(
    raw: str | None, pattern: re.Pattern[str], what: str
) -> list[str] | None:
    """A comma-separated query parameter (each item checked), or None."""
    if raw is None:
        return None
    items = [item.strip() for item in raw.split(",") if item.strip()]
    if not items:
        return None
    if len(items) > MAX_LIST_ITEMS:
        raise HTTPException(400, f"Troppi valori in {what}")
    for item in items:
        if not pattern.match(item):
            raise HTTPException(400, f"Valore non valido in {what}: {item[:32]}")
    return list(dict.fromkeys(items))


def _since(raw: str | None) -> str | None:
    if raw is None or not raw.strip():
        return None
    try:
        return db.canonical_iso(raw.strip())
    except (ValueError, OverflowError):
        raise HTTPException(400, "Data non valida (usa il formato ISO 8601)") from None


def offer_filters(
    status: Annotated[Literal["available", "gone", "all"], Query()] = "available",
    store: Annotated[str | None, Query(max_length=1000)] = None,
    watch: DbIdQuery = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    since: Annotated[str | None, Query(max_length=64)] = None,
) -> db.OfferFilters:
    """The filters shared by the offer list and its export."""
    text = (q or "").strip() or None
    return db.OfferFilters(
        status=status,
        store_ids=_csv_param(store, _STORE_ID_RE, "store"),
        watch_id=watch,
        q=text,
        since=_since(since),
    )


OfferFiltersDep = Annotated[db.OfferFilters, Depends(offer_filters)]
OfferSort = Annotated[
    Literal["first_seen", "last_seen", "price", "discount", "title", "store"], Query()
]
SortOrder = Annotated[Literal["asc", "desc"], Query()]


# Overview ------------------------------------------------------------------
@api.get("/api/overview")
def overview(tz: Annotated[str | None, Query(max_length=64)] = None) -> dict[str, Any]:
    return gui_queries.overview(tz)


# Offers --------------------------------------------------------------------
@api.get("/api/offers")
def list_offers(
    filters: OfferFiltersDep,
    sort: OfferSort = "first_seen",
    order: SortOrder = "desc",
    limit: PageQuery = 50,
    offset: OffsetQuery = 0,
) -> dict[str, Any]:
    rows = db.list_offers(filters, sort=sort, order=order, limit=limit, offset=offset)
    return {
        "items": [gui_queries.offer_view(row) for row in rows],
        "total": db.count_offers(filters),
        "limit": limit,
        "offset": offset,
    }


def _csv_cell(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str) and value.startswith(_CSV_FORMULA_START):
        return "'" + value  # never a formula in a spreadsheet
    return value


def _consume(rows: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    """``rows`` in chunks of EXPORT_CHUNK_ROWS, in order, emptying the list
    as it goes: a row streamed to the client is no longer held."""
    rows.reverse()
    while rows:
        yield [rows.pop() for _ in range(min(EXPORT_CHUNK_ROWS, len(rows)))]


def _export_csv(
    rows: list[dict[str, Any]], columns: tuple[str, ...]
) -> Iterator[bytes]:
    yield "\ufeff".encode()  # BOM: spreadsheets read the file as UTF-8
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(columns)
    for chunk in _consume(rows):
        for row in chunk:
            writer.writerow([_csv_cell(row.get(column)) for column in columns])
        yield buffer.getvalue().encode("utf-8")
        buffer.seek(0)
        buffer.truncate()
    tail = buffer.getvalue()
    if tail:  # no rows: the header line only
        yield tail.encode("utf-8")


def _export_json(meta: dict[str, Any], rows: list[dict[str, Any]]) -> Iterator[bytes]:
    """``{**meta, "items": rows}`` as JSON, streamed like the CSV."""
    head = json.dumps(meta, ensure_ascii=False)
    yield (head[:-1] + (", " if meta else "") + '"items": [').encode("utf-8")
    first = True
    for chunk in _consume(rows):
        text = ", ".join(json.dumps(item, ensure_ascii=False) for item in chunk)
        yield (text if first else ", " + text).encode("utf-8")
        first = False
    yield b"]}"


@api.get("/api/offers/export", dependencies=[Depends(not_cross_site)])
def export_offers(
    filters: OfferFiltersDep,
    principal: AdminPrincipal,
    sort: OfferSort = "first_seen",
    order: SortOrder = "desc",
    export_format: Annotated[Literal["csv", "json"], Query(alias="format")] = "csv",
) -> Response:
    """The filtered offers as CSV or JSON (at most EXPORT_MAX_ROWS rows)."""
    rows = gui_queries.export_rows(
        filters, sort=sort, order=order, limit=EXPORT_MAX_ROWS + 1
    )
    truncated = len(rows) > EXPORT_MAX_ROWS
    rows = rows[:EXPORT_MAX_ROWS]
    count = len(rows)
    echoed = {
        "status": filters.status,
        "store": list(filters.store_ids or []) or None,
        "watch": filters.watch_id,
        "q": filters.q,
        "since": filters.since,
        "sort": sort,
        "order": order,
    }
    echoed = {key: value for key, value in echoed.items() if value is not None}
    now = datetime.now(UTC)
    body: Iterator[bytes]
    if export_format == "csv":
        body = _export_csv(rows, gui_queries.EXPORT_COLUMNS)
        media_type = "text/csv; charset=utf-8"
    else:
        meta = {
            "generated_at": db.canonical_iso(now),
            "filters": echoed,
            "truncated": truncated,
            "count": count,
        }
        body = _export_json(meta, rows)
        media_type = "application/json"
    db.add_event(
        EXPORT_EVENT,
        actor=principal.actor,
        rows=count,
        format=export_format,
        truncated=truncated,
        filters=echoed,
    )
    logger.info(
        "%s exported %d offer(s) as %s%s",
        principal.actor,
        count,
        export_format,
        " (truncated)" if truncated else "",
    )
    filename = f"offerte-{now.strftime('%Y%m%d-%H%M%S')}.{export_format}"
    return StreamingResponse(
        body,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Export-Rows": str(count),
            "X-Export-Truncated": "true" if truncated else "false",
        },
    )


@api.get("/api/offers/{offer_id}")
def offer_detail(offer_id: DbIdPath) -> dict[str, Any]:
    offer = db.get_offer(offer_id)
    if offer is None:
        raise _not_found("Offerta non trovata")
    return gui_queries.offer_view(offer)


# Watches -------------------------------------------------------------------
def _watch_or_404(watch_id: int) -> dict[str, Any]:
    watch = db.get_watch(watch_id)
    if watch is None:
        raise _not_found("Prodotto non trovato")
    return gui_queries.watch_with_stats(watch)


@api.get("/api/watches")
def list_watches() -> dict[str, Any]:
    return {"items": gui_queries.watches_with_stats()}


@api.post("/api/watches", status_code=201)
def create_watch(body: WatchCreateBody, principal: AdminPrincipal) -> dict[str, Any]:
    try:
        watch_id = db.create_watch(
            body.query,
            match_mode=body.match_mode,
            max_price=body.max_price,
            store_ids=body.store_ids,
            enabled=body.enabled,
            note=body.note,
            actor=principal.actor,
        )
    except ValueError as exc:
        raise _invalid(exc) from None
    logger.info("%s added the watched product %s", principal.actor, watch_id)
    return {"watch": _watch_or_404(watch_id)}


@api.get("/api/watches/{watch_id}")
def watch_detail(watch_id: DbIdPath) -> dict[str, Any]:
    detail = gui_queries.watch_detail(watch_id)
    if detail is None:
        raise _not_found("Prodotto non trovato")
    return detail


@api.patch("/api/watches/{watch_id}")
def update_watch(
    watch_id: DbIdPath, body: WatchUpdateBody, principal: AdminPrincipal
) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for name in body.model_fields_set:
        value = getattr(body, name)
        if value is None and name not in _NULLABLE_WATCH_FIELDS:
            raise HTTPException(400, f"Il campo {name} non può essere vuoto")
        fields[name] = value
    try:
        found = db.update_watch(watch_id, actor=principal.actor, **fields)
    except ValueError as exc:
        raise _invalid(exc) from None
    if not found:
        raise _not_found("Prodotto non trovato")
    return {"watch": _watch_or_404(watch_id)}


@api.delete("/api/watches/{watch_id}")
def delete_watch(watch_id: DbIdPath, principal: AdminPrincipal) -> dict[str, Any]:
    if not db.delete_watch(watch_id, actor=principal.actor):
        raise _not_found("Prodotto non trovato")
    logger.info("%s deleted the watched product %s", principal.actor, watch_id)
    return {"ok": True}


# Stores --------------------------------------------------------------------
@api.get("/api/stores")
def list_stores() -> dict[str, Any]:
    return gui_queries.stores_with_stats()


@api.patch("/api/stores/{store_id}")
def update_store(
    store_id: StoreIdPath, body: StoreUpdateBody, principal: AdminPrincipal
) -> dict[str, Any]:
    if not db.set_store_enabled(store_id, body.enabled, actor=principal.actor):
        raise _not_found("Negozio non trovato")
    store = gui_queries.store_with_stats(store_id)
    if store is None:
        raise _not_found("Negozio non trovato")
    return {"store": store}


@api.post("/api/stores/refresh", status_code=202)
def refresh_stores(principal: AdminPrincipal) -> dict[str, Any]:
    try:
        command_id = db.queue_command(
            db.CommandKind.REFRESH_STORES, {}, actor=principal.actor
        )
    except ValueError as exc:
        raise _invalid(exc) from None
    return {"command_id": command_id}


# Scans ---------------------------------------------------------------------
@api.get("/api/scans")
def list_scans(
    status: Annotated[
        Literal["queued", "running", "done", "partial", "failed", "cancelled"] | None,
        Query(),
    ] = None,
    trigger: Annotated[Literal["schedule", "startup", "manual"] | None, Query()] = None,
    limit: PageQuery = 50,
    offset: OffsetQuery = 0,
) -> dict[str, Any]:
    return {
        "items": db.list_scans(
            status=status, trigger=trigger, limit=limit, offset=offset
        ),
        "total": db.count_scans(status=status, trigger=trigger),
        "limit": limit,
        "offset": offset,
    }


@api.post("/api/scans", status_code=202)
def queue_scan(
    principal: AdminPrincipal, body: ScanBody | None = None
) -> dict[str, Any]:
    watch_ids = body.watch_ids if body is not None else None
    if watch_ids is not None:
        missing = sorted(set(watch_ids) - gui_queries.existing_watch_ids(watch_ids))
        if missing:
            shown = ", ".join(str(i) for i in missing[:10])
            raise HTTPException(400, f"Prodotti sconosciuti: {shown}")
    try:
        run_id, created = db.queue_scan(watch_ids=watch_ids, actor=principal.actor)
    except ValueError as exc:
        raise _invalid(exc) from None
    if created:
        logger.info("%s queued scan %s", principal.actor, run_id)
    return {"run_id": run_id, "created": created}


@api.get("/api/scans/{run_id}")
def scan_detail(run_id: DbIdPath) -> dict[str, Any]:
    scan = db.get_scan(run_id)
    if scan is None:
        raise _not_found("Scansione non trovata")
    return scan


@api.post("/api/scans/{run_id}/cancel")
def cancel_scan(run_id: DbIdPath, principal: AdminPrincipal) -> dict[str, Any]:
    if db.cancel_scan(run_id, actor=principal.actor):
        return {"ok": True}
    if db.get_scan(run_id) is None:
        raise _not_found("Scansione non trovata")
    return {"ok": False}


# Notifications and recipients ---------------------------------------------
@api.get("/api/notifications")
def list_notifications(
    status: Annotated[Literal["sent", "failed"] | None, Query()] = None,
    kind: Annotated[Literal["new", "price_drop", "test"] | None, Query()] = None,
    limit: PageQuery = 50,
    offset: OffsetQuery = 0,
) -> dict[str, Any]:
    return {
        "items": db.list_notifications(
            status=status, kind=kind, limit=limit, offset=offset
        ),
        "total": db.count_notifications(status=status, kind=kind),
        "limit": limit,
        "offset": offset,
    }


def _recipient_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {**row, "source": "console"}


def _recipient_or_404(recipient_id: int) -> dict[str, Any]:
    row = db.get_recipient(recipient_id)
    if row is None:
        raise _not_found("Destinatario non trovato")
    return _recipient_view(row)


@api.get("/api/recipients")
def list_recipients() -> dict[str, Any]:
    scanner = gui_queries.load_scanner()
    return {
        "items": [_recipient_view(row) for row in db.list_recipients()],
        "env": [
            {"chat_id": chat_id, "source": "environment"}
            for chat_id in gui_queries.env_recipients(scanner)
        ],
        "telegram_configured": bool(scanner.get("telegram_configured")),
    }


@api.post("/api/recipients", status_code=201)
def create_recipient(
    body: RecipientCreateBody, principal: AdminPrincipal
) -> dict[str, Any]:
    try:
        recipient_id = db.create_recipient(
            body.chat_id, label=body.label, actor=principal.actor
        )
    except ValueError as exc:
        raise _invalid(exc) from None
    return {"recipient": _recipient_or_404(recipient_id)}


@api.patch("/api/recipients/{recipient_id}")
def update_recipient(
    recipient_id: DbIdPath, body: RecipientUpdateBody, principal: AdminPrincipal
) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    if "label" in body.model_fields_set:
        changes["label"] = body.label
    if "enabled" in body.model_fields_set:
        if body.enabled is None:
            raise HTTPException(400, "Il campo enabled non può essere vuoto")
        changes["enabled"] = body.enabled
    if not db.update_recipient(recipient_id, actor=principal.actor, **changes):
        raise _not_found("Destinatario non trovato")
    return {"recipient": _recipient_or_404(recipient_id)}


@api.delete("/api/recipients/{recipient_id}")
def delete_recipient(
    recipient_id: DbIdPath, principal: AdminPrincipal
) -> dict[str, Any]:
    if not db.delete_recipient(recipient_id, actor=principal.actor):
        raise _not_found("Destinatario non trovato")
    return {"ok": True}


@api.post("/api/recipients/test", status_code=202)
def test_recipient(
    body: RecipientTestBody, principal: AdminPrincipal
) -> dict[str, Any]:
    if not config.CHAT_ID_RE.match(body.chat_id):
        raise _invalid(ValueError("invalid chat id"))
    try:
        command_id = db.queue_command(
            db.CommandKind.TEST_NOTIFICATION,
            {"chat_id": body.chat_id},
            actor=principal.actor,
        )
    except ValueError as exc:
        raise _invalid(exc) from None
    return {"command_id": command_id}


# Commands ------------------------------------------------------------------
@api.get("/api/commands")
def list_commands(limit: Annotated[int, Query(ge=1, le=100)] = 20) -> dict[str, Any]:
    return {"items": db.list_commands(limit)}


@api.get("/api/commands/{command_id}")
def command_detail(command_id: DbIdPath) -> dict[str, Any]:
    command = db.get_command(command_id)
    if command is None:
        raise _not_found("Richiesta non trovata")
    return command


# Settings ------------------------------------------------------------------
@api.get("/api/settings")
def get_settings() -> dict[str, Any]:
    return {"settings": db.get_settings_detail()}


@api.put("/api/settings")
def put_settings(
    principal: AdminPrincipal,
    body: Annotated[dict[str, StrictBool | StrictInt | StrictFloat | None], Body()],
) -> dict[str, Any]:
    if len(body) > MAX_SETTINGS_KEYS:
        raise HTTPException(400, "Troppe impostazioni in una richiesta")
    try:
        changed = db.update_settings(body, actor=principal.actor)
    except ValueError as exc:
        raise _invalid(exc) from None
    if changed:
        logger.info("%s changed the settings %s", principal.actor, sorted(changed))
    return {"settings": db.get_settings_detail(), "changed": changed}


# Activity ------------------------------------------------------------------
@api.get("/api/events")
def list_events(
    event_type: Annotated[str | None, Query(alias="type", max_length=1100)] = None,
    before_id: DbIdQuery = None,
    limit: PageQuery = 50,
) -> dict[str, Any]:
    types = _csv_param(event_type, _EVENT_TYPE_RE, "type")
    if types is not None and len(types) > MAX_EVENT_TYPES:
        raise HTTPException(400, "Troppi valori in type")
    items = db.list_events(types=types, before_id=before_id, limit=limit)
    return {
        "items": [gui_queries.event_view(item) for item in items],
        "total": db.count_events(types=types),
        "limit": limit,
    }


# System --------------------------------------------------------------------
@api.get("/api/system")
def system(request: Request) -> dict[str, Any]:
    settings = _state(request).settings
    return {
        "version": __version__,
        "gui": {
            "token_login": settings.token_enabled,
            "oauth": _state(request).oauth_client is not None,
            "session_max_age": settings.session_max_age,
            "session_idle_timeout": settings.session_idle_timeout,
            "cookie_secure": (
                "auto" if settings.cookie_secure is None else settings.cookie_secure
            ),
            "admin_groups": len(settings.admin_groups),
            "secret_key_ephemeral": settings.secret_key_ephemeral,
        },
        "scanner": gui_queries.load_scanner(),
        "db": db.db_info(),
        "config_warnings": list(
            dict.fromkeys([*config.CONFIG_WARNINGS, *settings.warnings])
        ),
        "commands": db.list_commands(10),
    }


# Sessions ------------------------------------------------------------------
@api.get("/api/sessions")
def list_sessions(
    principal: AdminPrincipal,
    include_all: Annotated[bool, Query(alias="all")] = False,
    limit: PageQuery = 100,
    offset: OffsetQuery = 0,
) -> dict[str, Any]:
    """Admin GUI sessions, newest first (the caller's is marked ``current``);
    ``all=1`` adds the revoked and expired ones still kept."""
    rows = db.list_gui_sessions(active_only=not include_all, limit=limit, offset=offset)
    now_iso = db.now_iso()
    return {
        "items": [
            gui_queries.session_view(
                row, current_id=principal.session_id, now_iso=now_iso
            )
            for row in rows
        ],
        "current_session_id": principal.session_id,
        "total": db.count_gui_sessions(active_only=not include_all),
        "limit": limit,
        "offset": offset,
    }


@api.delete("/api/sessions/{session_id}")
def revoke_session(session_id: DbIdPath, principal: AdminPrincipal) -> dict[str, Any]:
    """End one session (it is logged out at its next request)."""
    revoked = db.revoke_gui_sessions(session_ids=[session_id], actor=principal.actor)
    if not revoked:
        raise _not_found("Sessione non trovata o già terminata")
    logger.warning("%s revoked GUI session %s", principal.actor, session_id)
    return {
        "ok": True,
        "revoked": revoked,
        "current": session_id == principal.session_id,
    }


@api.post("/api/sessions/revoke-others")
def revoke_other_sessions(principal: AdminPrincipal) -> dict[str, Any]:
    """End every session but the caller's (all of them for a bearer token)."""
    revoked = db.revoke_gui_sessions(
        all_except=principal.session_id or 0, actor=principal.actor
    )
    logger.warning("%s revoked %d other GUI session(s)", principal.actor, len(revoked))
    return {"ok": True, "revoked": revoked}


# Users ---------------------------------------------------------------------
def _valid_role(raw: str) -> str:
    role = raw.strip().lower()
    if role not in db.ROLES:
        raise HTTPException(400, "Ruolo non valido: usa 'admin' oppure 'user'")
    return role


def _change_user(
    state: GuiState, user_id: int, role: str | None, *, actor: str
) -> None:
    """Set the role of (None: delete) a user; 404 if missing, 409 if last admin.

    Without ADMIN_TOKEN and OAUTH_ADMIN_GROUPS only DB admins can administer
    the GUI, so the last one is never demoted or deleted.
    """
    if state.settings.token_enabled or state.settings.admin_groups:
        if role is None:
            found = db.delete_user(user_id, actor=actor)
        else:
            found = db.set_user_role(user_id, role, actor=actor)
    else:
        try:
            found = gui_queries.write_user_keeping_an_admin(user_id, role, actor=actor)
        except gui_queries.LastAdminError as exc:
            raise HTTPException(
                409,
                "È l'ultimo amministratore: aggiungine un altro prima di rimuoverlo"
                " (oppure configura ADMIN_TOKEN o OAUTH_ADMIN_GROUPS)",
            ) from exc
    if not found:
        raise _not_found("Utente non trovato")


def _self_email(state: GuiState, principal: Principal) -> str | None:
    """The caller's e-mail when it is trusted for a DB role (OAuth only)."""
    if principal.method is not AuthMethod.OAUTH or not principal.email:
        return None
    email, verified = gui_queries.session_identity(principal.session_id)
    if email is None or not state.settings.email_trusted(verified):
        return None
    return email


@api.get("/api/users")
def list_users(
    request: Request,
    principal: AdminPrincipal,
    limit: PageQuery = 100,
    offset: OffsetQuery = 0,
    q: Annotated[str | None, Query(max_length=128)] = None,
) -> dict[str, Any]:
    """DB users; ``q`` searches e-mail and username (``total`` counts them)."""
    text = (q or "").strip() or None
    rows = gui_queries.list_users(q=text, limit=limit, offset=offset)
    self_email = _self_email(_state(request), principal)
    return {
        "items": [gui_queries.user_view(row, self_email=self_email) for row in rows],
        "total": gui_queries.count_users(text),
        "admins": gui_queries.count_admins(),
        "offset": offset,
        "limit": limit,
    }


@api.post("/api/users", status_code=201)
def create_user(body: UserCreateBody, principal: AdminPrincipal) -> dict[str, Any]:
    email = body.email.strip()
    if not _EMAIL_RE.match(email):
        raise HTTPException(400, "Indirizzo e-mail non valido")
    role = _valid_role(body.role)
    username = (body.username or "").strip() or None
    if db.get_user_by_email(email) is not None:
        raise HTTPException(409, "Esiste già un utente con questa e-mail")
    try:
        user_id = db.add_user(
            username=username, email=email, role=role, actor=principal.actor
        )
    except ValueError as exc:  # the role is valid: a concurrent duplicate
        raise HTTPException(409, "Esiste già un utente con questa e-mail") from exc
    logger.info("%s created user %s with role %s", principal.actor, email, role)
    user = gui_queries.get_user(user_id)
    if user is None:  # deleted in the meantime
        raise _not_found("Utente non trovato")
    return user


@api.put("/api/users/{user_id}")
def set_user_role(
    user_id: DbIdPath, body: UserRoleBody, request: Request, principal: AdminPrincipal
) -> dict[str, Any]:
    role = _valid_role(body.role)
    _change_user(_state(request), user_id, role, actor=principal.actor)
    logger.info("%s set the role of user %s to %s", principal.actor, user_id, role)
    user = gui_queries.get_user(user_id)
    if user is None:  # deleted in the meantime
        raise _not_found("Utente non trovato")
    return user


@api.delete("/api/users/{user_id}")
def delete_user(
    user_id: DbIdPath, request: Request, principal: AdminPrincipal
) -> dict[str, Any]:
    _change_user(_state(request), user_id, None, actor=principal.actor)
    logger.info("%s deleted user %s", principal.actor, user_id)
    return {"ok": True, "id": user_id}


# ---------------------------------------------------------------------------
# Middleware, errors, lifespan
# ---------------------------------------------------------------------------
class SecurityHeadersMiddleware:
    """CSP and hardening headers on every HTTP response (500s included).

    Cache-Control: ``no-store`` for everything but ``/static/``; static files
    requested with ``?v=<asset version>`` are immutable, the others are
    revalidated (``no-cache``, ETag). HSTS only on HTTPS requests.
    """

    def __init__(self, app: ASGIApp, *, asset_version: str) -> None:
        self.app = app
        self.asset_version = asset_version

    def _cache_control(self, scope: Scope) -> str:
        if not str(scope.get("path", "")).startswith("/static/"):
            return "no-store"
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        if query.get("v") == [self.asset_version]:
            return CACHE_IMMUTABLE
        return "no-cache"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cache_control = self._cache_control(scope)
        https = scope.get("scheme") == "https"
        static = cache_control != "no-store"

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if https:
                    headers.setdefault("Strict-Transport-Security", HSTS)
                if static:
                    headers["Cache-Control"] = cache_control
                else:
                    headers.setdefault("Cache-Control", cache_control)
            await send(message)

        await self.app(scope, receive, send_with_headers)


class GuiApp(FastAPI):
    """FastAPI with :class:`SecurityHeadersMiddleware` outside everything,
    Starlette's ``ServerErrorMiddleware`` included (unhandled 500s get the
    headers too)."""

    def build_middleware_stack(self) -> ASGIApp:
        return StartupErrorMiddleware(
            SecurityHeadersMiddleware(
                super().build_middleware_stack(),
                asset_version=self.state.gui.asset_version,
            ),
            state=self.state.gui,
        )


class GuiStaticFiles(StaticFiles):
    """``/static``: no index.html (the shell is served by ``/``), no dotfiles
    and no source maps."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        parts = PurePosixPath(path.replace("\\", "/")).parts
        if (
            not parts
            or parts[-1] == "index.html"
            or any(part.startswith(".") for part in parts)
            or parts[-1].endswith(".map")
        ):
            raise StarletteHTTPException(status_code=404)
        return await super().get_response(path, scope)


async def _database_error(request: Request, exc: Exception) -> JSONResponse:
    busy = isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()
    logger.warning("Database error on %s %s: %s", request.method, request.url.path, exc)
    detail = "Database occupato: riprova tra poco" if busy else "Errore del database"
    return JSONResponse(
        {"detail": detail}, status_code=503, headers={"Retry-After": "2"}
    )


_TOKEN_QUERY_RE = re.compile(r"(?i)(token=)[^&\s\"']*")


def _redact_tokens(value: Any) -> Any:
    if isinstance(value, str) and "token=" in value.lower():
        return _TOKEN_QUERY_RE.sub(r"\1[REDACTED]", value)
    return value


class _UvicornLogFilter(logging.Filter):
    """Redact ``token=`` query values in every string argument; optionally
    hide the /health probe lines.

    ``uvicorn.access`` logs ``(client, method, path, ...)``; ``uvicorn.error``
    logs WebSocket handshakes as ``'%s - "WebSocket %s" 403'`` with
    ``(client, path)``.
    """

    def __init__(self, *, hide_health: bool) -> None:
        super().__init__()
        self.hide_health = hide_health

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, Mapping):
            record.args = {key: _redact_tokens(value) for key, value in args.items()}
        elif args:
            path = args[2] if len(args) >= 3 else None
            if (
                self.hide_health
                and isinstance(path, str)
                and path.split("?", 1)[0] == "/health"
            ):
                return False
            record.args = tuple(_redact_tokens(arg) for arg in args)
        elif isinstance(record.msg, str):  # no arguments: the text is final
            record.msg = _redact_tokens(record.msg)
        return True


_LOG_FILTERS = {
    "uvicorn.access": _UvicornLogFilter(
        hide_health=not getattr(config, "HEALTH_DEBUG", False)
    ),
    "uvicorn.error": _UvicornLogFilter(hide_health=False),
}
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


def _configure_logging() -> None:
    """Our filters on uvicorn's loggers, and LOG_LEVEL above INFO for them
    too (uvicorn sets them to INFO itself, whatever the root level)."""
    for name, log_filter in _LOG_FILTERS.items():
        uvicorn_logger = logging.getLogger(name)
        if log_filter not in uvicorn_logger.filters:
            uvicorn_logger.addFilter(log_filter)
    level = logging.getLevelNamesMapping().get(
        str(getattr(config, "LOG_LEVEL", "INFO")).upper(), logging.INFO
    )
    if level > logging.INFO:
        for name in UVICORN_LOGGERS:
            target = logging.getLogger(name)
            if target.level < level:
                target.setLevel(level)
    root = logging.getLogger()
    if not root.handlers:  # plain uvicorn: give our loggers a handler
        logging.basicConfig(
            level=getattr(config, "LOG_LEVEL", "INFO"),
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )


class GuiStartupError(RuntimeError):
    """The console cannot start; the message says why and what to check.

    Logged as one ERROR line, without a traceback (see
    :class:`StartupErrorMiddleware`)."""


DB_PERMISSION_HINT = (
    "la directory deve essere scrivibile dall'utente uid 1000 (controlla il"
    " volume / fsGroup; su NFS imposta SQLITE_JOURNAL_MODE=delete)"
)
DB_LOCKED_HINT = (
    "un altro processo tiene bloccato il database (un aggiornamento dello schema"
    " ancora in corso?): riavvia la console tra poco"
)


def _database_startup_error(exc: sqlite3.Error | OSError) -> GuiStartupError:
    path = db.db_path()
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        busy = code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    else:  # the message may quote the path, which may contain "locked"
        busy = "locked" in str(exc).replace(path, "").lower()
    hint = DB_LOCKED_HINT if busy else DB_PERMISSION_HINT
    return GuiStartupError(
        f"Impossibile aprire il database DB_PATH={path} ({exc}): {hint}"
    )


def _fail_startup(state: GuiState, error: GuiStartupError) -> GuiStartupError:
    logger.error("%s", error)
    state.startup_error = str(error)
    return error


class StartupErrorMiddleware:
    """A :class:`GuiStartupError` ends the startup with one ERROR line.

    Starlette reports any lifespan error to the server with its traceback,
    which uvicorn logs. Our own startup errors are already logged as one line
    (:func:`_fail_startup`): the server gets an empty message instead, and
    still exits with an error.
    """

    def __init__(self, app: ASGIApp, *, state: GuiState) -> None:
        self.app = app
        self.state = state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan":
            await self.app(scope, receive, send)
            return

        async def quiet_send(message: Message) -> None:
            if (
                message["type"] == "lifespan.startup.failed"
                and self.state.startup_error is not None
            ):
                message = {"type": message["type"], "message": ""}
            await send(message)

        await self.app(scope, receive, quiet_send)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    state: GuiState = app.state.gui
    state.startup_error = None
    _configure_logging()
    for warning in [*config.CONFIG_WARNINGS, *state.settings.warnings]:
        logger.warning("GUI configuration: %s", warning)
    if state.index_html is None:
        raise _fail_startup(state, GuiStartupError(state.index_error or "no index"))
    if not state.settings.token_enabled and state.oauth_client is None:
        raise _fail_startup(
            state,
            GuiStartupError(
                "The admin GUI needs ADMIN_TOKEN or a complete OAuth configuration"
                " (OAUTH_CLIENT_ID, OAUTH_CLIENT_SECRET and OAUTH_SERVER_METADATA_URL"
                " or OAUTH_AUTHORIZE_URL + OAUTH_TOKEN_URL)"
            ),
        )
    try:
        await db.aio(db.init_db)
    except (sqlite3.OperationalError, OSError) as exc:  # OSError: makedirs
        raise _fail_startup(state, _database_startup_error(exc)) from None
    await state.tailer.start()
    logger.info(
        "Admin GUI v%s started (token login: %s, OAuth: %s, database: %s)",
        __version__,
        state.settings.token_enabled,
        state.oauth_client is not None,
        db.db_path(),
    )
    try:
        yield
    finally:
        await state.tailer.stop()
        state.hub.close_all()


def _asset_version(static_dir: Path) -> str:
    """Hash of every file under ``static_dir`` (paths and bytes), 12 hex chars."""
    digest = hashlib.sha256()
    if static_dir.is_dir():
        files = sorted(
            (path.relative_to(static_dir).as_posix(), path)
            for path in static_dir.rglob("*")
            if path.is_file()
        )
        for relative, path in files:
            digest.update(relative.encode("utf-8") + b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()[:12]


def _view_modules(views_dir: Path) -> str:
    """Comma-separated stems of ``static/views/*.js`` (the lazily loaded views)."""
    if not views_dir.is_dir():
        return ""
    stems = sorted(path.stem for path in views_dir.glob("*.js") if path.is_file())
    for stem in stems:
        if not _VIEW_STEM_RE.match(stem):
            raise ValueError(f"invalid view module name {stem!r}")
    return ",".join(stems)


def render_index(static_dir: Path, asset_version: str) -> str:
    """The SPA shell with the asset version and the view list filled in.

    Raises FileNotFoundError (with the path) when ``index.html`` is missing.
    """
    index_file = static_dir / "index.html"
    if not index_file.is_file():
        raise FileNotFoundError(f"the console shell {index_file} is missing")
    text = index_file.read_text(encoding="utf-8")
    views = _view_modules(static_dir / "views")
    return text.replace(ASSET_VERSION_PLACEHOLDER, asset_version).replace(
        VIEW_MODULES_PLACEHOLDER, views
    )


def create_app(
    settings: AuthSettings | None = None,
    *,
    oauth_registry: Any = None,
    poll_interval: float | None = None,
    ws_recheck_seconds: float = WS_RECHECK_SECONDS,
    static_dir: Path | None = None,
) -> GuiApp:
    """Build the GUI application (settings default to the environment)."""
    settings = settings or AuthSettings.from_env()
    registry = (
        oauth_registry
        if oauth_registry is not None
        else gui_auth.build_oauth_registry(settings)
    )
    root = Path(static_dir) if static_dir is not None else STATIC_DIR
    heartbeat = float(getattr(config, "SCANNER_HEARTBEAT_SECONDS", 5.0))
    hub = ws_broadcast.Hub()
    tailer = ws_broadcast.EventTailer(
        hub,
        poll_interval=(
            poll_interval
            if poll_interval is not None
            else float(getattr(config, "GUI_DB_POLL_SECONDS", 1.0))
        ),
        status_interval=max(1.0, min(5.0, heartbeat)),
        status_source=gui_queries.load_scanner,
        shape_event=gui_queries.event_view,
    )
    asset_version = _asset_version(root)
    index_html: str | None = None
    index_error: str | None = None
    try:
        index_html = render_index(root, asset_version)
    except (OSError, ValueError) as exc:
        index_error = f"The admin GUI cannot start: {exc}"
    state = GuiState(
        settings=settings,
        oauth=registry,
        hub=hub,
        tailer=tailer,
        limiter=gui_auth.FailureLimiter(),
        index_html=index_html,
        index_error=index_error,
        asset_version=asset_version,
        static_dir=root,
        ws_recheck_seconds=ws_recheck_seconds,
    )
    # SecurityHeadersMiddleware wraps the whole stack (GuiApp).
    middleware = [Middleware(gui_auth.CSRFMiddleware, settings=settings)]
    if settings.cookie_secure is None:  # auto: Secure on HTTPS requests
        middleware.append(Middleware(gui_auth.SecureCookieMiddleware))
    middleware.append(
        Middleware(
            SessionMiddleware,
            secret_key=settings.secret_key,
            session_cookie=gui_auth.SESSION_COOKIE_NAME,
            max_age=settings.session_max_age,
            same_site="lax",
            https_only=settings.cookie_secure is True,
        )
    )
    application = GuiApp(
        title="IKEA Scraper - Admin GUI",
        version=__version__,
        lifespan=_lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        middleware=middleware,
    )
    application.state.gui = state
    application.add_exception_handler(sqlite3.Error, _database_error)
    application.include_router(public)
    application.include_router(api)
    application.mount(
        "/static", GuiStaticFiles(directory=root, check_dir=False), name="static"
    )
    return application


app = create_app()
# The OAuth registry of ``app`` (tests may inject a provider client on it).
oauth = app.state.gui.oauth
