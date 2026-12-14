"""Provider shapes and budget/consent boundaries using a named in-process transport."""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from app.ai import hosted_ledger
from app.ai.gateway import GatewayError, LLMGateway
from app.ai.hosted_dispatch import (
    AnalysisRequest,
    BudgetStage,
    EvidenceSlice,
    release_run,
    reserve_run,
    run_hosted,
)
from app.ai.hosted_ledger import HostedLedger
from app.ai.hosted_profile import CAPABILITIES, HostedProvider
from app.core.config import Settings


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claim: str


@pytest.fixture()
def profile(tmp_path, monkeypatch):
    path = tmp_path / "providers.json"
    settings = Settings(_env_file=None, postgres_db="regdelta_hosted_test", rd_hosted_config=path)
    path.write_text(
        json.dumps(
            {
                "groq": {"key": "groq-fixture-key"},
                "cloudflare": {"key": "cloudflare-fixture-key", "account": "a" * 32},
            }
        )
    )
    path.chmod(0o600)

    def set_budget(*, calls=None, **capabilities):
        if calls is not None:
            monkeypatch.setattr(hosted_ledger, "_DAILY_CALLS", calls)
        if capabilities:
            monkeypatch.setitem(
                CAPABILITIES,
                HostedProvider.GROQ,
                replace(CAPABILITIES[HostedProvider.GROQ], **capabilities),
            )

    return settings, HostedLedger(tmp_path / "ledger.sqlite3"), set_budget


@pytest.fixture()
def analysis():
    return AnalysisRequest(
        task="comparison",
        schema_version="comparison-v1",
        scope="regdelta_hosted_test",
        request_id="fictional-step-1",
        instructions="Respond with the supported claim.",
        evidence=(EvidenceSlice("policy-v2:10:74", "synthetic", "File a quarterly statement."),),
        output=Draft,
        max_output_tokens=400,
        allow_fallback=True,
    )


def response(request, content='{"claim":"Quarterly statement."}', *, finish="stop", model=None):
    return httpx.Response(
        200,
        json={
            "model": model if model is not None else json.loads(request.content)["model"],
            "choices": [{"finish_reason": finish, "message": {"content": content}}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 20},
        },
        headers={"x-request-id": "mock-provider-receipt-1"},
    )


def test_distinct_endpoints_with_strict_primary_and_validated_fallback(profile, analysis):
    settings, ledger, _ = profile
    calls = []

    def handle(request):
        calls.append(request)
        if request.url.host == "api.groq.com":
            return httpx.Response(429, headers={"retry-after": "32"})
        return response(request)

    result = run_hosted(settings, analysis, ledger=ledger, transport=httpx.MockTransport(handle))

    assert result.output == Draft(claim="Quarterly statement.")
    assert result.fallback_reason == "rate_limited"
    assert len(result.receipts) == 2
    primary, fallback = result.receipts
    assert primary.outcome == "rate_limited" and primary.http_status == 429
    assert fallback.outcome == "schema_validated" and fallback.tokens_out == 20
    assert fallback.upstream_request_id == "mock-provider-receipt-1"
    assert fallback.transport == "test_transport" and fallback.reserved_neurons > 0
    assert str(calls[0].url) == "https://api.groq.com/openai/v1/chat/completions"
    assert str(calls[1].url) == (
        f"https://api.cloudflare.com/client/v4/accounts/{'a' * 32}/ai/v1/chat/completions"
    )
    groq, cloudflare = (json.loads(item.content) for item in calls)
    assert groq["response_format"]["json_schema"]["strict"] is True
    assert groq["max_completion_tokens"] == cloudflare["max_tokens"] == 400
    assert cloudflare["options"] == {"rejectIfBusy": True}
    assert "Expected JSON schema" in cloudflare["messages"][0]["content"]
    assert all("tools" not in body and body["stream"] is False for body in (groq, cloudflare))


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"mode": "retrieval_only"}, "retrieval_only"),
        ({"mode": "rules"}, "rules_only"),
        ({"scope": "regdelta_other"}, "scope_not_authorized"),
        ({"query": "Please summarize this private message"}, "evidence_scope_blocked"),
        (
            {"evidence": (EvidenceSlice("private-v1", "private", "Private account records."),)},
            "evidence_scope_blocked",
        ),
        ({"evidence": ()}, "insufficient_evidence"),
    ],
)
def test_forbidden_requests_never_reach_transport(profile, analysis, updates, reason):
    settings, ledger, _ = profile
    fail = httpx.MockTransport(lambda _: pytest.fail("Unexpected outbound HTTP"))
    result = run_hosted(settings, replace(analysis, **updates), ledger=ledger, transport=fail)
    assert result.failure == reason and result.receipts == ()
    assert not ledger.path.exists()


def test_private_file_survives_new_settings_and_fails_closed_on_permission_or_removal(
    profile, analysis, monkeypatch
):
    settings, ledger, _ = profile
    monkeypatch.setenv("RD_HOSTED_GROQ_KEY", "")
    first = run_hosted(
        Settings(rd_hosted_config=settings.rd_hosted_config, postgres_db=settings.postgres_db),
        analysis,
        ledger=ledger,
        transport=httpx.MockTransport(response),
    )
    assert first.output is not None
    analysis = replace(analysis, request_id="different-request", allow_fallback=False)
    fail = httpx.MockTransport(lambda _: pytest.fail("Unexpected outbound HTTP"))
    path = settings.rd_hosted_config
    assert path is not None
    path.chmod(0o644)
    assert (
        run_hosted(settings, analysis, ledger=ledger, transport=fail).failure
        == "credential_file_invalid"
    )
    path.chmod(0o600)
    path.unlink()
    assert (
        run_hosted(settings, analysis, ledger=ledger, transport=fail).failure
        == "credential_missing"
    )


@pytest.mark.parametrize("cancel", [True, False])
def test_withdrawal_before_fallback_prevents_second_dispatch(profile, analysis, cancel):
    settings, ledger, _ = profile
    stop = Event()

    def handle(request):
        assert request.url.host == "api.groq.com"
        if cancel:
            stop.set()
        else:
            assert settings.rd_hosted_config is not None
            settings.rd_hosted_config.unlink()
        return httpx.Response(503)

    result = run_hosted(
        settings,
        analysis,
        ledger=ledger,
        transport=httpx.MockTransport(handle),
        cancelled=stop.is_set,
    )
    assert result.failure == ("cancelled" if cancel else "authorization_changed")
    assert len(result.receipts) == 1


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        (
            {"content": '{"claim":"Example","extra":"must be rejected"}'},
            "invalid_structured_output",
        ),
        ({"content": "   "}, "incomplete_generation"),
        ({"model": "other-model"}, "unexpected_model"),
        ({"finish": "length"}, "incomplete_generation"),
    ],
)
def test_unusable_outputs_do_not_reach_product(profile, analysis, kwargs, expected):
    settings, ledger, _ = profile

    def handle(request):
        assert request.url.host == "api.groq.com"
        return response(request, **kwargs)

    result = run_hosted(settings, analysis, ledger=ledger, transport=httpx.MockTransport(handle))
    assert result.output is None
    assert result.failure == expected
    assert len(result.receipts) == 1


def test_400_quarantines_adapter_without_replaying_provider_body(profile, analysis):
    settings, ledger, _ = profile
    hosts = []

    def handle(request):
        hosts.append(request.url.host)
        if request.url.host == "api.groq.com":
            return httpx.Response(400, text="sensitive failed_generation body")
        return response(request)

    mock = httpx.MockTransport(handle)
    first = run_hosted(settings, analysis, ledger=ledger, transport=mock)
    replay = run_hosted(settings, analysis, ledger=HostedLedger(ledger.path), transport=mock)
    second = run_hosted(
        settings,
        replace(analysis, request_id="fictional-step-2"),
        ledger=ledger,
        transport=mock,
    )
    assert first.output is None
    assert first.failure == "invalid_request"
    assert second.failure == "invalid_request"
    assert "sensitive" not in str(first.receipts)
    assert replay.failure == "already_attempted"
    assert hosts == ["api.groq.com"]


def test_access_denied_stops_instead_of_rerouting_scope(profile, analysis):
    settings, ledger, _ = profile

    def handle(request):
        assert request.url.host == "api.groq.com"
        return httpx.Response(403)

    result = run_hosted(settings, analysis, ledger=ledger, transport=httpx.MockTransport(handle))
    assert result.failure == "provider_access_denied"
    assert len(result.receipts) == 1


def test_concurrent_requests_cannot_overspend_headroom(profile, analysis):
    settings, ledger, write = profile
    write(calls=1)
    entered = Event()
    finish = Event()

    def handle(request):
        entered.set()
        assert finish.wait(timeout=4)
        return response(request)

    mock = httpx.MockTransport(handle)
    analysis = replace(analysis, allow_fallback=False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(run_hosted, settings, analysis, ledger=ledger, transport=mock)
        try:
            assert entered.wait(timeout=3)
            second = run_hosted(
                settings,
                replace(analysis, request_id="competing-step"),
                ledger=ledger,
                transport=mock,
            )
            assert second.failure == "shared_local_budget_exhausted"
        finally:
            finish.set()
        assert first.result(timeout=4).output is not None


def test_old_groq_and_anthropic_settings_cannot_authorize_unscoped_calls():
    for provider in ("groq", "anthropic"):
        settings = Settings(
            _env_file=None,
            llm_provider=provider,
            groq_api_key="fixture",
            anthropic_api_key="fixture",
        )
        with pytest.raises(GatewayError) as error:
            LLMGateway(settings).complete("Some unclassified raw material")
        assert error.value.code == "authorization_required"
        assert settings.provider_readiness()[0] is False


def _planned_stages(assessment):
    return (
        BudgetStage(assessment.request_id, "comparison", 2200, 400),
        BudgetStage("executive-summary", "summary", 2200, 400),
    )


def test_entire_plan_requires_synthesis_capacity_before_any_dispatch(profile, analysis):
    settings, ledger, write = profile
    write(calls=1)
    stages = _planned_stages(analysis)
    hold = reserve_run(
        settings,
        "complete-plan",
        analysis.scope,
        frozenset({"synthetic"}),
        stages,
        ledger=ledger,
    )
    assert hold.failure == "shared_local_budget_exhausted"
    transport = httpx.MockTransport(lambda _: pytest.fail("Provider called for denied plan"))
    result = run_hosted(settings, analysis, budget=hold, ledger=ledger, transport=transport)
    assert result.failure == "shared_local_budget_exhausted"
    assert result.receipts == ()


def test_run_preemption_and_direct_bypass_resist_new_ledger_instances(profile, analysis):
    settings, ledger, write = profile
    write(calls=2)
    stages = _planned_stages(analysis)
    analysis = replace(analysis, allow_fallback=False)
    hold = reserve_run(
        settings,
        "first-assessment",
        analysis.scope,
        frozenset({"synthetic"}),
        stages,
        ledger=ledger,
    )
    assert hold.key and hold.failure is None

    reopened = HostedLedger(ledger.path)
    fail = httpx.MockTransport(lambda _: pytest.fail("Outstanding hold was bypassed"))
    bypass = run_hosted(settings, analysis, ledger=reopened, transport=fail)
    assert bypass.failure == "stage_reserved_for_run"
    competing = run_hosted(
        settings,
        replace(analysis, request_id="competing-turn"),
        ledger=reopened,
        transport=fail,
    )
    assert competing.failure == "shared_local_budget_exhausted"
    claim = run_hosted(
        settings,
        analysis,
        budget=hold,
        ledger=reopened,
        transport=httpx.MockTransport(response),
    )
    assert claim.output is not None
    release_run(hold, reopened)
    comparison_replay = run_hosted(
        settings,
        analysis,
        ledger=reopened,
        transport=fail,
    )
    assert comparison_replay.failure == "already_attempted"
    released = run_hosted(
        settings,
        replace(analysis, request_id="released-headroom"),
        ledger=reopened,
        transport=httpx.MockTransport(response),
    )
    assert released.output is not None


def test_attempts_may_only_claim_their_held_output_cap(profile, analysis):
    settings, ledger, _ = profile
    analysis = replace(analysis, allow_fallback=False)
    hold = reserve_run(
        settings,
        "small-plan",
        analysis.scope,
        frozenset({"synthetic"}),
        _planned_stages(analysis),
        ledger=ledger,
    )
    result = run_hosted(
        settings,
        replace(analysis, max_output_tokens=500),
        budget=hold,
        ledger=ledger,
        transport=httpx.MockTransport(lambda _: pytest.fail("Unreserved output cap")),
    )
    assert result.failure == "run_stage_exceeds_hold"


def test_atomic_hold_allows_only_independently_budgeted_fallback(profile, analysis):
    settings, ledger, write = profile
    write(max_tpm=1500)
    plan = reserve_run(
        settings,
        "fallback-plan",
        analysis.scope,
        frozenset({"synthetic"}),
        _planned_stages(analysis),
        allow_fallback=True,
        ledger=ledger,
    )
    assert plan.key and plan.primary_reason == "local_rate_limit"

    def handle(request):
        assert request.url.host == "api.cloudflare.com"
        return response(request)

    result = run_hosted(
        settings,
        analysis,
        budget=plan,
        ledger=ledger,
        transport=httpx.MockTransport(handle),
    )
    assert result.output and result.fallback_reason == "local_rate_limit"
    assert result.receipts[0].provider == HostedProvider.CLOUDFLARE


def test_configured_key_applies_to_same_settings_new_workspace_without_a_proof(profile, analysis):
    settings, ledger, _ = profile
    other = settings.model_copy(update={"postgres_db": "another_demo", "postgres_port": 6550})
    result = run_hosted(
        other,
        replace(analysis, scope=other.postgres_db),
        ledger=ledger,
        transport=httpx.MockTransport(response),
    )
    assert result.output is not None


def test_confirmed_quota_headers_are_bound_to_receipt_and_used_on_next_step(profile, analysis):
    settings, ledger, _ = profile
    analysis = replace(analysis, allow_fallback=False)

    def handle(request):
        reply = response(request)
        reply.headers["x-ratelimit-remaining-requests"] = "45"
        reply.headers["x-ratelimit-remaining-tokens"] = "0"
        reply.headers["x-ratelimit-reset-tokens"] = "2m2.34s"
        return reply

    result = run_hosted(
        settings,
        analysis,
        ledger=ledger,
        transport=httpx.MockTransport(handle),
    )
    assert result.output is not None
    receipt = result.receipts[0]
    assert receipt.retry_at is not None and receipt.retry_at > datetime.now(UTC)
    assert receipt.reported_remaining_requests == 45
    assert receipt.reported_remaining_tokens == 0
    assert receipt.task == "comparison"
    assert len(receipt.attempt_id) == len(receipt.evidence_sha256) == 64
    next_result = run_hosted(
        settings,
        replace(analysis, request_id="after-quota-signal"),
        ledger=ledger,
        transport=httpx.MockTransport(lambda _: pytest.fail("Provider-advertised pause ignored")),
    )
    assert next_result.failure == "rate_limited"


@pytest.mark.parametrize(
    ("task", "effort"), [("comparison", "medium"), ("summary", "low"), ("research", "low")]
)
def test_only_the_compliance_judgement_reasons_at_medium_effort(profile, analysis, task, effort):
    settings, ledger, _ = profile
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        return response(request)

    run_hosted(
        settings,
        replace(analysis, task=task),
        ledger=ledger,
        transport=httpx.MockTransport(handle),
    )
    assert sent[0]["reasoning_effort"] == effort


def test_a_settled_call_counts_the_usage_the_provider_reported(profile, analysis):
    settings, ledger, _ = profile
    reply = httpx.MockTransport(response)
    first = run_hosted(settings, analysis, ledger=ledger, transport=reply)
    assert first.output is not None and first.receipts[0].reserved_tokens > 400

    with sqlite3.connect(ledger.path) as db:
        assert db.execute("SELECT tokens FROM attempts").fetchall() == [(50,)]


def test_a_call_without_reported_usage_keeps_its_reservation(profile, analysis):
    settings, ledger, _ = profile
    analysis = replace(analysis, allow_fallback=False)
    refused = httpx.MockTransport(lambda _: httpx.Response(500))
    first = run_hosted(settings, analysis, ledger=ledger, transport=refused)
    assert first.output is None

    with sqlite3.connect(ledger.path) as db:
        assert db.execute("SELECT tokens FROM attempts").fetchall() == [
            (first.receipts[0].reserved_tokens,)
        ]


def test_provider_usage_above_reservation_pauses_and_hides_result(profile, analysis):
    settings, ledger, _ = profile
    analysis = replace(analysis, allow_fallback=False)

    def inaccurate_usage(request):
        payload = response(request).json()
        payload["usage"]["completion_tokens"] = 900
        return httpx.Response(200, json=payload)

    first = run_hosted(
        settings,
        analysis,
        ledger=ledger,
        transport=httpx.MockTransport(inaccurate_usage),
    )
    assert first.output is None and first.failure == "usage_exceeded_reservation"
    second = run_hosted(
        settings,
        replace(analysis, request_id="unsafe-again"),
        ledger=ledger,
        transport=httpx.MockTransport(lambda _: pytest.fail("Provider exceeded reservation")),
    )
    assert second.failure == "usage_exceeded_reservation"


def test_nonzero_hosted_quota_can_block_new_reservations(profile, analysis):
    settings, ledger, _ = profile
    analysis = replace(analysis, allow_fallback=False)

    def handle(request):
        reply = response(request)
        reply.headers["x-ratelimit-remaining-tokens"] = "100"
        reply.headers["x-ratelimit-reset-tokens"] = "41.12s"
        return reply

    first = run_hosted(settings, analysis, ledger=ledger, transport=httpx.MockTransport(handle))
    assert first.output is not None
    next_attempt = run_hosted(
        settings,
        replace(analysis, request_id="lower-header-cap"),
        ledger=ledger,
        transport=httpx.MockTransport(lambda _: pytest.fail("Advertised token allowance ignored")),
    )
    assert next_attempt.failure == "provider_reported_rate_limit"


def test_provider_schema_failure_never_returns_failed_generation_or_falls_back(profile, analysis):
    settings, ledger, _ = profile

    def handle(request):
        assert request.url.host == "api.groq.com"
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": "json_validate_failed",
                    "failed_generation": "private-body-must-not-be-returned",
                }
            },
        )

    result = run_hosted(
        settings,
        analysis,
        ledger=ledger,
        transport=httpx.MockTransport(handle),
    )
    assert result.output is None
    assert result.failure == "invalid_structured_output"
    assert result.receipts[0].upstream_error_code == "json_validate_failed"
    assert "private-body" not in str(result)


def test_dispatch_guard_denial_keeps_transport_unused(profile, analysis):
    from contextlib import nullcontext

    config, ledger, _ = profile

    def fail_if_dispatched(request):
        raise AssertionError("An unauthorized dispatch reached the transport.")

    result = run_hosted(
        config,
        analysis,
        ledger=ledger,
        transport=httpx.MockTransport(fail_if_dispatched),
        dispatch_guard=lambda: nullcontext(False),
    )
    assert result.failure == "authorization_changed"
    assert result.receipts == ()


def test_single_stage_admission_checks_minute_window_before_retrieval(profile, analysis):
    settings, ledger, write = profile
    write(max_rpm=1)
    request = replace(analysis, allow_fallback=False)
    actual = run_hosted(settings, request, ledger=ledger, transport=httpx.MockTransport(response))
    assert actual.output is not None
    stage = BudgetStage("next-assessment", "comparison", 5500, 1800)
    denied = reserve_run(
        settings,
        "too-late",
        analysis.scope,
        frozenset({"synthetic"}),
        (stage,),
        deadline=datetime.now(UTC) + timedelta(seconds=10),
        ledger=ledger,
    )
    assert denied.key is None and denied.failure == "minute_window_exceeds_deadline"
    reserved = reserve_run(
        settings,
        "within-deadline",
        analysis.scope,
        frozenset({"synthetic"}),
        (stage,),
        deadline=datetime.now(UTC) + timedelta(seconds=90),
        ledger=ledger,
    )
    assert reserved.key and reserved.failure is None
    release_run(reserved, ledger)


def test_compact_four_obligation_request_fits_both_pinned_adapters(profile):
    from types import SimpleNamespace

    from app.ai.graph.hosted_analysis import (
        _POLICY_EXCERPT_LIMIT,
        ASSESSMENT_TOKENS,
        compact_request,
    )
    from app.ai.graph.nodes import RankedClause
    from app.ai.graph.state import ObligationTask
    from app.ai.hosted_dispatch import request_token_ceiling

    settings, _, _ = profile
    tasks: list[ObligationTask] = [
        {
            "obligation_id": i,
            "text": "s" * length,
            "char_start": 0,
            "char_end": length,
            "actor": None,
        }
        for i, length in enumerate((96, 94, 92, 76), 1)
    ]
    ctx = SimpleNamespace(
        settings=settings,
        run_id="four-obligation-example",
        deadline=None,
        policy_pack_ids=(1,),
        hosted_candidates={
            i: [
                RankedClause(2 * i, "1", "s" * 200, 0, 1),
                RankedClause(2 * i + 1, "2", "s" * 200, 200, 1),
            ]
            for i in range(1, 5)
        },
    )
    request, _ = compact_request(ctx, tasks, _POLICY_EXCERPT_LIMIT, 1)
    for provider in ("groq", "cloudflare"):
        ceiling = request_token_ceiling(settings, replace(request, preferred_provider=provider))
        assert request.max_output_tokens < ceiling <= ASSESSMENT_TOKENS, (provider, ceiling)


def test_permitted_key_stays_outside_repository():
    from pathlib import Path

    from app.ai.provider_secrets import checked_config_path

    checkout = Path(__file__).resolve().parents[2]
    with pytest.raises(ValueError, match="outside the checkout"):
        checked_config_path(checkout / ".local" / "providers.json")


def test_all_stages_fit_rolling_minute_before_admission(profile, analysis):
    settings, ledger, _ = profile
    stages = (
        BudgetStage(analysis.request_id, "comparison", 4200, 1000),
        BudgetStage("summary-step", "summary", 4200, 1000),
    )
    denied = reserve_run(
        settings,
        "time-boxed",
        analysis.scope,
        frozenset({"synthetic"}),
        stages,
        deadline=datetime.now(UTC) + timedelta(seconds=30),
        ledger=ledger,
    )
    assert denied.failure == "minute_window_exceeds_deadline"
    checked = reserve_run(
        settings,
        "time-boxed",
        analysis.scope,
        frozenset({"synthetic"}),
        stages,
        deadline=datetime.now(UTC) + timedelta(seconds=90),
        ledger=ledger,
        check_only=True,
    )
    held = reserve_run(
        settings,
        "time-boxed",
        analysis.scope,
        frozenset({"synthetic"}),
        stages,
        deadline=datetime.now(UTC) + timedelta(seconds=90),
        ledger=ledger,
    )
    assert checked.failure is None and held.key is not None
