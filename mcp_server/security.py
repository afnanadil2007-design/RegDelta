"""Local workspace identity and transport-scoped access."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import tempfile
import time
from pathlib import Path
from typing import Literal

from fastmcp import Context
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.dependencies import get_access_token
from mcp.shared.exceptions import McpError
from starlette.responses import PlainTextResponse

_READ = "regdelta:read"
_DRAFT = "regdelta:draft"
_MANAGE = "regdelta:manage"
_CLIENT_ORIGINS = (b"https://claude.ai", b"https://claude.com")


def public_host() -> str | None:
    """The one internet hostname a tunnel presents, or None for loopback only."""
    value = os.environ.get("REGDELTA_MCP_PUBLIC_HOST", "")
    if not value:
        return None
    if not re.fullmatch(r"(?=.{4,200}$)[a-z0-9-]+(\.[a-z0-9-]+)+", value):
        raise SystemExit("RD_MCP_PUBLIC_HOST must be a bare lowercase hostname.")
    return value


def workspace_path() -> Path:
    state = os.environ.get("REGDELTA_MCP_STATE")
    if not state:
        raise ToolError("Use the named demo MCP launcher to access uploads and assessments.")
    path = Path(state)
    if not path.is_absolute() or not private_path(path, directory=True):
        raise ToolError("The demo workspace directory is unavailable.")
    return path


def private_path(path: Path, *, directory: bool = False) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if info.st_uid != os.getuid():
        return False
    if directory:
        return stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
    return stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1


def private_bytes(path: Path, limit: int) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_size > limit
        ):
            raise ValueError("Invalid private workspace file.")
        return stream.read(limit + 1)


def private_replace(path: Path, value: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def issue_token(capability: Literal["read", "draft", "manage"]) -> Path:
    token = secrets.token_urlsafe(32)
    state = workspace_path()
    private_replace(
        state / "mcp-http.token.json",
        json.dumps(
            {
                "digest": hashlib.sha256(token.encode()).hexdigest(),
                "expires": int(time.time()) + 3600,
                "scopes": [_READ] if capability == "read" else [_READ, f"regdelta:{capability}"],
            }
        ).encode(),
    )
    destination = state / "mcp-http.client-token"
    private_replace(destination, token.encode())
    return destination


def revoke_token() -> None:
    state = workspace_path()
    private_replace(state / "mcp-http.token.json", b"{}")
    (state / "mcp-http.client-token").unlink(missing_ok=True)


class WorkspaceTokenVerifier(TokenVerifier):
    async def verify_token(self, token: str) -> AccessToken | None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            return None
        try:
            stored = json.loads(private_bytes(workspace_path() / "mcp-http.token.json", 2048))
            if (
                isinstance(stored["expires"], int)
                and stored["expires"] > time.time()
                and hmac.compare_digest(
                    stored["digest"], hashlib.sha256(token.encode()).hexdigest()
                )
                and set(stored["scopes"]) <= {_READ, _DRAFT, _MANAGE}
            ):
                return AccessToken(
                    token=token,
                    client_id="regdelta-local",
                    scopes=stored["scopes"],
                    expires_at=stored["expires"],
                )
        except (OSError, ValueError, TypeError, KeyError, ToolError):
            return None
        return None


async def require_scope(capability: Literal["draft", "manage"]) -> None:
    workspace_path()
    if public_host():
        raise ToolError("The public endpoint is read-only. Make changes on this computer.")
    if os.environ.get("REGDELTA_MCP_HTTP") == "1":
        token = get_access_token()
        if token is not None:
            token = await WorkspaceTokenVerifier().verify_token(token.token)
        if token is None or f"regdelta:{capability}" not in token.scopes:
            raise ToolError("This session does not permit that operation.")


async def confirm(ctx: Context, action: str) -> None:
    try:
        answer = await ctx.elicit(action, bool, response_title="Confirm this one action")
    except (McpError, RuntimeError, NotImplementedError):
        raise ToolError("Client confirmation is unavailable. No change was made.") from None
    if answer.action != "accept" or answer.data is not True:
        raise ToolError("No change was approved.")


class LoopbackRequests:
    """Check Host and Origin, and bound JSON-RPC request bodies before reading them.

    Loopback only, unless one public hostname is configured for a tunnel.
    """

    def __init__(self, app, public: str | None = None):
        self.app = app
        self.public = public.encode() if public else None

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            host = headers.get(b"host", b"")
            local = re.fullmatch(rb"127\.0\.0\.1:[0-9]{1,5}", host)
            public = self.public is not None and host in (self.public, self.public + b":443")
            origin = headers.get(b"origin")
            if not (local or public) or (
                origin is not None and not (public and origin in _CLIENT_ORIGINS)
            ):
                await PlainTextResponse("Request not permitted.", status_code=403)(
                    scope, receive, send
                )
                return
            if scope.get("method") == "POST":
                length = headers.get(b"content-length", b"")
                if not re.fullmatch(rb"[0-9]{1,7}", length) or int(length) > 256 * 1024:
                    await PlainTextResponse("MCP request size limit.", status_code=413)(
                        scope, receive, send
                    )
                    return
        await self.app(scope, receive, send)
