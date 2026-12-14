"""Regression checks for MCP search modes and explicit refusal."""

from contextlib import asynccontextmanager
from datetime import date
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from fastmcp.exceptions import ToolError
from starlette.responses import PlainTextResponse

from app.ai.retrieval.pipeline import SCORE_KIND
from app.db.models.enums import RetrievalMode
from app.repositories.search import SearchFilters
from app.services.search import SearchOutcome
from mcp_server import external, security, server, workspace
from mcp_server.workspace import read_staged_pdf


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("deeper", "mode", "reason"),
    [
        (False, RetrievalMode.HYBRID, "No candidate passage was found in scope."),
        (
            True,
            RetrievalMode.HYBRID_RERANK,
            "No passage cleared the relevance threshold.",
        ),
    ],
)
async def test_search_mode_and_refusal(
    monkeypatch: pytest.MonkeyPatch,
    deeper: bool,
    mode: RetrievalMode,
    reason: str,
) -> None:
    connection = object()
    as_of = date(2021, 6, 30)

    @asynccontextmanager
    async def session():
        yield connection

    search = AsyncMock(
        return_value=SearchOutcome(mode, [], deeper, None, None, SCORE_KIND[mode], [], 0)
    )
    monkeypatch.setattr(server, "get_sessionmaker", lambda: session)
    monkeypatch.setattr(server, "search", search)
    result = await server._search_circulars(" margin ", as_of, 3, deeper)

    search.assert_awaited_once_with(
        connection,
        "margin",
        mode=mode,
        filters=SearchFilters(as_of=as_of, shareable_only=True),
        top_k=3,
    )
    assert result["mode"] == mode.value
    assert result["score_kind"] == SCORE_KIND[mode]
    assert result["results"] == []
    assert result["refused"] is True
    assert result["reason"] == reason


@pytest.mark.asyncio
async def test_empty_query_and_unbounded_top_k_are_readable_errors() -> None:
    assert "error" in await server._search_circulars(" ", None, 5, False)
    assert "error" in await server._search_circulars("margin", None, 51, False)


@pytest.fixture()
def mcp_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    tmp_path.chmod(0o700)
    monkeypatch.setenv("REGDELTA_MCP_STATE", str(tmp_path))
    return tmp_path


def test_pinned_bundle_survives_new_client_and_rejects_tampering(mcp_workspace: Path) -> None:
    bundle = external.Bundle(
        run_id=uuid4(),
        circular_id=1,
        policy_ids=[2],
        as_of=date(2026, 4, 1),
        expires=int(external.time.time()) + 600,
        snapshot="fixture",
    )
    token = external.encode(bundle)
    assert external.decode(token) == bundle
    assert (mcp_workspace / "mcp-bundle.key").stat().st_mode & 0o777 == 0o600
    first = "A" if token[0] != "A" else "B"
    with pytest.raises(ToolError, match="invalid or expired"):
        external.decode(first + token[1:])
    with pytest.raises(ToolError, match="invalid or expired"):
        external.decode(external.encode(bundle.model_copy(update={"expires": 1})))


@pytest.mark.asyncio
async def test_loopback_token_permissions_rotation_and_revocation(mcp_workspace: Path) -> None:
    verifier = security.WorkspaceTokenVerifier(required_scopes=["regdelta:read"])
    read_key = security.issue_token("read").read_text()
    auth = await verifier.verify_token(read_key)
    assert auth is not None and auth.scopes == ["regdelta:read"]
    draft_key = security.issue_token("draft").read_text()
    assert await verifier.verify_token(read_key) is None
    auth = await verifier.verify_token(draft_key)
    assert auth is not None and sorted(auth.scopes) == ["regdelta:draft", "regdelta:read"]
    security.revoke_token()
    assert await verifier.verify_token(draft_key) is None
    assert not (mcp_workspace / "mcp-http.client-token").exists()


def test_staged_pdf_requires_local_regular_file_with_exact_hash(mcp_workspace: Path) -> None:
    stage = mcp_workspace / "mcp-imports"
    stage.mkdir(mode=0o700)
    pdf = stage / "fictional.pdf"
    data = b"%PDF-demo"
    pdf.write_bytes(data)
    digest = sha256(data).hexdigest()
    assert read_staged_pdf(pdf.name, digest) == data
    with pytest.raises(ToolError, match="hash changed"):
        read_staged_pdf(pdf.name, "0" * 64)
    with pytest.raises(ToolError, match="basename"):
        read_staged_pdf("../fictional.pdf", digest)
    link = stage / "link.pdf"
    link.symlink_to(pdf)
    with pytest.raises(ToolError, match="Unable"):
        read_staged_pdf(link.name, digest)


@pytest.mark.asyncio
async def test_mcp_staging_requires_approval_and_rechecks_mode(
    mcp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = mcp_workspace / "mcp-imports"
    stage.mkdir(mode=0o700)
    pdf = stage / "fictional.pdf"
    data = b"%PDF-demo"
    pdf.write_bytes(data)
    preference = AsyncMock()
    api = AsyncMock()

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr(server, "get_sessionmaker", lambda: session)
    monkeypatch.setattr(server, "check_external_preference", preference)
    monkeypatch.setattr(server, "application", api)
    args = {"filename": pdf.name, "kind": "policy", "sha256": sha256(data).hexdigest()}

    async def decline(message, *args):
        assert "fictional.pdf" in message
        return ElicitResult(action="decline")

    async with Client(server.mcp, elicitation_handler=decline) as client:
        result = await client.call_tool("import_document", args, raise_on_error=False)
        assert result.is_error
        assert "No change was approved" in result.content[0].text
    api.assert_not_awaited()

    async def accept(message, *args):
        return ElicitResult(action="accept", content=True)

    preference.side_effect = [None, ToolError("External source access is disabled.")]
    async with Client(server.mcp, elicitation_handler=accept) as client:
        result = await client.call_tool("import_document", args, raise_on_error=False)
        assert result.is_error
        assert "External source access is disabled" in result.content[0].text
    api.assert_not_awaited()


@pytest.mark.asyncio
async def test_mcp_import_refuses_a_file_changed_while_approval_was_open(
    mcp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage = mcp_workspace / "mcp-imports"
    stage.mkdir(mode=0o700)
    pdf = stage / "fictional.pdf"
    data = b"%PDF-demo"
    pdf.write_bytes(data)
    api = AsyncMock()

    @asynccontextmanager
    async def session():
        yield object()

    monkeypatch.setattr(server, "get_sessionmaker", lambda: session)
    monkeypatch.setattr(server, "check_external_preference", AsyncMock())
    monkeypatch.setattr(server, "application", api)

    async def swap_then_accept(message, *args):
        assert sha256(data).hexdigest()[:12] in message
        pdf.write_bytes(b"%PDF-other")
        return ElicitResult(action="accept", content=True)

    args = {"filename": pdf.name, "kind": "policy", "sha256": sha256(data).hexdigest()}
    async with Client(server.mcp, elicitation_handler=swap_then_accept) as client:
        result = await client.call_tool("import_document", args, raise_on_error=False)
    assert result.is_error and "hash changed" in result.content[0].text
    api.assert_not_awaited()


@pytest.mark.asyncio
async def test_public_endpoint_checks_host_and_origin_and_never_writes(
    mcp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def app(scope, receive, send):
        await PlainTextResponse("ok")(scope, receive, send)

    async def status(public: str | None, **headers: str) -> int:
        transport = httpx.ASGITransport(app=security.LoopbackRequests(app, public=public))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8064") as c:
            return (await c.get("/mcp", headers=headers)).status_code

    name = "demo.example.com"
    claude = "https://claude.ai"
    assert await status(None) == 200
    assert await status(None, host=name) == 403
    assert await status(name, host=name) == 200
    assert await status(name, host=f"{name}:443", origin=claude) == 200
    assert await status(name, host=name, origin="https://attacker.example") == 403
    assert await status(name, host="attacker.example") == 403
    assert await status(name, origin=claude) == 403  # a browser page aimed at loopback

    monkeypatch.setenv("REGDELTA_MCP_PUBLIC_HOST", name)
    with pytest.raises(ToolError, match="read-only"):
        await security.require_scope("draft")
    monkeypatch.setenv("REGDELTA_MCP_PUBLIC_HOST", "https://demo.example.com/mcp")
    with pytest.raises(SystemExit):
        security.public_host()


@pytest.mark.asyncio
async def test_every_tool_declares_whether_it_writes(mcp_workspace: Path) -> None:
    writes = {
        "import_document",
        "publish_document",
        "start_assessment",
        "submit_assessment",
        "export_report",
    }
    async with Client(server.mcp) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
    assert writes <= tools.keys()
    for name, tool in tools.items():
        assert tool.annotations.readOnlyHint is (name not in writes), name
        assert tool.annotations.openWorldHint is False, name
    for name in ("prepare_assessment", "start_assessment", "preview_policy_evidence"):
        assert "policy_pack_ids" in tools[name].inputSchema["required"], name


@pytest.mark.asyncio
async def test_assessment_egress_rechecks_supplemental_historical_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = SimpleNamespace(id=10, circular_id=2, analysis=None, policy_pack_id=8, as_of_date=None)
    monkeypatch.setattr(
        workspace.AssessmentRepository, "get_by_run_id", AsyncMock(return_value=run)
    )
    monkeypatch.setattr(workspace, "eligible_sources", AsyncMock())
    session = SimpleNamespace(
        scalars=AsyncMock(side_effect=[[{"prior_regulatory_evidence": [{"circular_id": 1}]}], []])
    )
    with pytest.raises(ToolError, match="historical source is no longer approved"):
        await workspace.approved_run(session, uuid4(), with_evidence=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (404, {"detail": "Not Found"}, "no such endpoint (HTTP 404)"),
        (405, {"detail": "Method Not Allowed"}, "no such endpoint (HTTP 405)"),
        (
            404,
            {"error": {"code": "report_not_found", "message": "secret excerpt"}},
            "could not find that record (HTTP 404, report_not_found)",
        ),
        (403, {"error": {"code": "forbidden", "message": "/home/x"}}, "refused permission"),
        (422, {"error": {"code": "invalid_request", "message": "secret"}}, "invalid (HTTP 422"),
        (409, {"error": {"code": "hosted_capacity_blocked"}}, "current state (HTTP 409"),
        (500, "Traceback: secret at /home/x", "failed internally (HTTP 500)"),
    ],
)
async def test_application_errors_keep_their_status_without_private_text(
    status, body, expected
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(respond), base_url="http://127.0.0.1"
    ) as client:
        with pytest.raises(ToolError) as failure:
            await workspace._response_json(client, "POST", "/api/reports")
    message = str(failure.value)
    assert expected in message
    assert "secret" not in message and "/home" not in message and "Traceback" not in message


@pytest.mark.asyncio
async def test_publish_approval_shows_what_it_would_replace_or_expire(
    mcp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = AsyncMock()

    class Session:
        async def scalar(self, _):
            return SimpleNamespace(sha256="a" * 64, status="review")

    @asynccontextmanager
    async def session():
        yield Session()

    monkeypatch.setattr(server, "get_sessionmaker", lambda: session)
    monkeypatch.setattr(server, "check_external_preference", AsyncMock())
    monkeypatch.setattr(server, "application", api)

    async def decline(message, *args):
        for shown in ("replacing policy manual 7", "expiring 2027-01-01", "incomplete text"):
            assert shown in message
        return ElicitResult(action="decline")

    review = {
        "title": "Operations manual",
        "version": "3",
        "effective_from": "2026-09-01",
        "effective_to": "2027-01-01",
        "previous_policy_pack_id": 7,
        "accept_partial": True,
    }
    args = {"document_id": str(uuid4()), "review": review}
    async with Client(server.mcp, elicitation_handler=decline) as client:
        result = await client.call_tool("publish_document", args, raise_on_error=False)
    assert result.is_error and "No change was approved" in result.content[0].text
    api.assert_not_awaited()
