"""Same-origin and Host-binding protection for trusted-mode HTTP and WebSocket endpoints."""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket

import server.db as db

WS_CLOSE_FORBIDDEN_ORIGIN = 4003
FORBIDDEN_ORIGIN_DETAIL = "Cross-origin request forbidden"
_SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})
_PORT_RE = re.compile(r"^[1-9]\d{0,4}$")
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")


def _has_non_printable_or_non_ascii(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) >= 0x7F for ch in value)


def _is_loopback_hostname(hostname: str) -> bool:
    host = hostname.lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_private_ip_hostname(hostname: str) -> bool:
    try:
        addr = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return (
        addr.is_private
        and not addr.is_loopback
        and not addr.is_unspecified
        and getattr(addr, "ipv4_mapped", None) is None
    )


def _parse_netloc(netloc: str, scheme: str) -> tuple[str, int] | None:
    if not netloc or "@" in netloc or any(ch.isspace() for ch in netloc):
        return None
    if netloc.startswith("["):
        end = netloc.find("]")
        if end < 0:
            return None
        inner = netloc[1:end]
        rest = netloc[end + 1:]
        if not inner or "%" in inner:
            return None
        try:
            hostname = str(ipaddress.IPv6Address(inner))
        except ValueError:
            return None
        if rest == "":
            port = 80 if scheme == "http" else 443
        elif rest.startswith(":"):
            port_str = rest[1:]
            if not _PORT_RE.fullmatch(port_str):
                return None
            port = int(port_str)
            if not 1 <= port <= 65535:
                return None
        else:
            return None
        return (hostname, port)

    if "]" in netloc or "%" in netloc:
        return None
    if ":" in netloc:
        host_part, port_str = netloc.rsplit(":", 1)
        if ":" in host_part or not _PORT_RE.fullmatch(port_str):
            return None
        port = int(port_str)
        if not 1 <= port <= 65535:
            return None
    else:
        host_part = netloc
        port = 80 if scheme == "http" else 443

    if not host_part:
        return None
    try:
        hostname = str(ipaddress.IPv4Address(host_part))
    except ValueError:
        lowered = host_part.lower()
        if len(lowered) > 253 or not _HOSTNAME_RE.fullmatch(lowered):
            return None
        hostname = lowered
    return (hostname, port)


def normalize_origin(raw: str | None, *, strict_origin: bool = True) -> tuple[str, str, int] | None:
    """Parse an http(s) origin into ``(scheme, hostname_lower, port)``, or ``None`` if invalid."""
    if not isinstance(raw, str):
        return None
    if _has_non_printable_or_non_ascii(raw):
        return None
    value = raw.strip(" ")
    if not value or value.lower() == "null":
        return None
    if strict_origin and any(ch in value for ch in ("?", "#", "\\")):
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if strict_origin and (parsed.path or parsed.query or parsed.fragment):
        return None
    host_port = _parse_netloc(parsed.netloc, scheme)
    if host_port is None:
        return None
    hostname, port = host_port
    return (scheme, hostname, port)


def _configured_public_origin() -> tuple[str, str, int] | None:
    return normalize_origin(getattr(db, "PUBLIC_URL", None), strict_origin=False)


def _is_allowed_request_host(hostname: str, connection: HTTPConnection) -> bool:
    """Reject arbitrary DNS-rebinding Host headers in trusted mode."""
    if _is_loopback_hostname(hostname):
        return True
    if "private" in db.TRUSTED_NETWORKS and _is_private_ip_hostname(hostname):
        return True
    configured = _configured_public_origin()
    if configured is not None and hostname == configured[1]:
        return True
    client_host = connection.client.host if connection.client else None
    server = connection.scope.get("server")
    server_host = server[0] if isinstance(server, (list, tuple)) and server else None
    if hostname == "testserver" and (client_host == "testclient" or server_host == "testserver"):
        return True
    return False


def request_origin(connection: HTTPConnection) -> tuple[str, str, int] | None:
    """Resolve and validate the target origin ``(scheme, host, port)`` of an HTTP/WS request."""
    hosts = connection.headers.getlist("host")
    if len(hosts) != 1:
        return None
    host_header = hosts[0]
    if not host_header or _has_non_printable_or_non_ascii(host_header) or any(ch.isspace() for ch in host_header):
        return None
    raw_scheme = (connection.url.scheme or "").lower()
    if raw_scheme in ("http", "ws"):
        http_scheme = "http"
    elif raw_scheme in ("https", "wss"):
        http_scheme = "https"
    else:
        return None
    origin = normalize_origin(f"{http_scheme}://{host_header}", strict_origin=True)
    if origin is None:
        return None
    if not _is_allowed_request_host(origin[1], connection):
        return None
    return origin


def _proxy_public_origin(req_origin: tuple[str, str, int]) -> tuple[str, str, int] | None:
    """Return configured non-loopback PUBLIC_URL origin for loopback or TLS-terminating proxies."""
    configured = _configured_public_origin()
    if configured is None or _is_loopback_hostname(configured[1]):
        return None
    if _is_loopback_hostname(req_origin[1]):
        return configured
    if req_origin[1] == configured[1] and configured[0] == "https":
        return configured
    return None


def requires_trusted_origin_check(connection: HTTPConnection) -> bool:
    """Return True when the connection targets a protected endpoint in trusted mode."""
    if db.AUTH_MODE != "trusted":
        return False
    scope_type = connection.scope.get("type")
    if scope_type == "websocket":
        return True
    if scope_type != "http":
        return False
    path = connection.url.path or ""
    method = str(connection.scope.get("method") or "GET").upper()
    return (
        path == "/api"
        or path.startswith("/api/")
        or path == "/mcp"
        or path.startswith("/mcp/")
        or method not in _SAFE_HTTP_METHODS
    )


_NON_KEY_AUTH_EXACT_PATHS = frozenset({
    "/api/local/shutdown",
    "/api/events",
    "/api/config",
})
_NON_KEY_AUTH_PREFIXES = (
    "/api/boot/",
    "/api/auth/",
    "/api/setup/",
)


def _exempt_explicit_key_cli_host_check(connection: HTTPConnection) -> bool:
    """Allow non-browser X-API-Key callers (no Origin/Sec-Fetch-Site) on key-authenticated routes.

    Routes that ignore ``X-API-Key`` (shutdown, registration, SSE, public metadata, WS) are never
    exempted; on key-authenticated routes, an invalid ``X-API-Key`` always fails closed with 401
    instead of falling back to trusted-mode ``human:operator``.
    """
    if connection.scope.get("type") != "http":
        return False
    api_key = connection.headers.get("x-api-key")
    if not api_key or not api_key.strip():
        return False
    path = (connection.url.path or "").rstrip("/") or "/"
    method = str(connection.scope.get("method") or "GET").upper()
    if path in _NON_KEY_AUTH_EXACT_PATHS or any(path.startswith(prefix) for prefix in _NON_KEY_AUTH_PREFIXES):
        return False
    if path == "/api/members" and method == "POST":
        return False
    return path == "/mcp" or path.startswith("/mcp/") or path == "/api" or path.startswith("/api/")


def is_trusted_origin_allowed(connection: HTTPConnection, *, allow_public_url: bool = True) -> bool:
    """Validate Host, Origin, and Sec-Fetch-Site headers for browser-originated requests.

    Non-browser callers (CLI, SDK, MCP bridge, curl) send neither ``Origin`` nor
    ``Sec-Fetch-Site`` and remain unaffected when targeting an allowed Host (or using
    an explicit ``X-API-Key`` on a key-authenticated endpoint). Any browser request
    carrying either header must target an allowed trusted Host and pass strict same-origin checks.
    """
    headers: Headers = connection.headers
    origins = headers.getlist("origin")
    fetch_sites = headers.getlist("sec-fetch-site")
    if len(origins) > 1 or len(fetch_sites) > 1:
        return False
    if not origins and not fetch_sites and _exempt_explicit_key_cli_host_check(connection):
        return True
    # Enforce Host-binding before returning, even for keyless GETs without Origin/Sec-Fetch-Site
    # (blocks plain-HTTP DNS rebinding reads in modern browsers).
    req_origin = request_origin(connection)
    if req_origin is None:
        return False
    if not origins and not fetch_sites:
        return True

    site: str | None = None
    if fetch_sites:
        raw_site = fetch_sites[0]
        if _has_non_printable_or_non_ascii(raw_site):
            return False
        site = raw_site.strip(" ").lower()
        if site not in _ALLOWED_FETCH_SITES:
            return False

    if origins:
        parsed_origin = normalize_origin(origins[0], strict_origin=True)
        if parsed_origin is None:
            return False
        if parsed_origin != req_origin:
            if not allow_public_url:
                return False
            proxy_origin = _proxy_public_origin(req_origin)
            if proxy_origin is None or parsed_origin != proxy_origin:
                return False
            # Reverse-proxy HTTPS origin must also be backed by browser Fetch Metadata same-origin.
            if proxy_origin[0] == "https" and site != "same-origin":
                return False
            if site is not None and site != "same-origin":
                return False
    return True


class TrustedOriginMiddleware:
    """Pure ASGI middleware blocking cross-site browser access in trusted mode (HTTP + WS)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope_type = scope.get("type")
        if scope_type not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        connection = HTTPConnection(scope)
        allow_public_url = (connection.url.path or "").rstrip("/") != "/api/local/shutdown"
        if requires_trusted_origin_check(connection) and not is_trusted_origin_allowed(
            connection, allow_public_url=allow_public_url
        ):
            if scope_type == "websocket":
                ws = WebSocket(scope, receive=receive, send=send)
                await ws.close(code=WS_CLOSE_FORBIDDEN_ORIGIN, reason=FORBIDDEN_ORIGIN_DETAIL)
                return
            response = JSONResponse({"detail": FORBIDDEN_ORIGIN_DETAIL}, status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
