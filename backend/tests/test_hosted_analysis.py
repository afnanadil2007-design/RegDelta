"""Grounding invariants evaluated locally without inference."""

from datetime import date

import pytest

from app.ai.graph.nodes import RankedClause
from app.ai.graph.state import ObligationTask
from app.ai.verification import claims
from app.db.models.enums import ImpactType

_TASK: ObligationTask = {
    "obligation_id": 17,
    "text": "Brokers shall retain records for 30 days.",
    "actor": "Brokers",
    "char_start": 41,
    "char_end": 81,
}
_CLAUSE = RankedClause(83, "5.2", "Retain records for 15 days.", 117, 0.9)


def test_deadline_requires_one_exact_calendar_date_in_obligation() -> None:
    from app.routers.assessments import _stated_deadline

    assert _stated_deadline("File no later than 2027-06-30.") == (
        date(2027, 6, 30),
        "no later than 2027-06-30",
    )
    assert _stated_deadline("File within 30 days of delivery.") == (None, None)
    assert _stated_deadline("File by 2027-02-30.") == (None, None)
    assert _stated_deadline("File by 2027-06-30 or by 2027-09-30.") == (None, None)


def test_source_date_and_quantity_cannot_be_reassembled_from_unrelated_numbers() -> None:
    from app.ai.verification.grounding import reported_quantities

    source = reported_quantities("Submit by 2027-06-30. Do not exceed 12 %. Clause 14.")
    assert source == {"2027-06-30", "12%"}
    assert not reported_quantities("Submit by 2027-06-14.") <= source
    assert not reported_quantities("An allowance of -12%.") <= source


def test_minute_release_distinguishes_empty_window(tmp_path) -> None:
    import time

    from app.ai.hosted_ledger import HostedLedger

    ledger = HostedLedger(tmp_path / "ledger.sqlite3")
    assert ledger.next_minute_release() is None
    now = time.time()
    with ledger._connect() as db:
        db.execute("INSERT INTO steps VALUES (?, ?)", ("step", now - 55))
        db.execute(
            "INSERT INTO attempts (step, provider, account, project, time, tokens, neurons) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("step", "groq", "account", "project", now - 55, 3000, 0),
        )
    assert 4 < ledger.next_minute_release() < 6


async def test_dispatch_waits_without_second_budget_charge(monkeypatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.ai.graph import hosted_analysis
    from app.ai.hosted_dispatch import AnalysisResult, RunBudget

    calls = []

    def complete(*args, **kwargs):
        calls.append(1)
        return AnalysisResult(None, "local_rate_limit" if len(calls) == 1 else "test_done")

    async def allowed():
        return True

    async def sleep(_):
        return None

    monkeypatch.setattr(hosted_analysis, "mode_allows_dispatch", allowed)
    monkeypatch.setattr(hosted_analysis.asyncio, "sleep", sleep)
    monkeypatch.setattr(hosted_analysis.HostedLedger, "next_minute_release", lambda _: 0.01)
    ctx = SimpleNamespace(
        dispatch_lock=__import__("asyncio").Lock(),
        cancel=__import__("threading").Event(),
        hosted_budget=RunBudget("run"),
        hosted_error=None,
        hosted_quota_wait_s=0,
        budget=SimpleNamespace(acquire=Mock(), record_hosted=Mock()),
        gateway=SimpleNamespace(complete_hosted=complete),
        deadline=None,
    )
    result = await hosted_analysis.dispatch(ctx, object())
    assert result.failure == "test_done"
    assert len(calls) == 2
    ctx.budget.acquire.assert_called_once()


def test_compact_uses_canonical_offsets_and_preserves_partial_valid_findings() -> None:
    from types import SimpleNamespace

    from app.ai.graph.hosted_analysis import CompactAssessment, compact_request, validate_compact

    second = {**_TASK, "obligation_id": 18}
    ctx = SimpleNamespace(
        settings=SimpleNamespace(postgres_db="synthetic"),
        run_id="test",
        deadline=None,
        hosted_candidates={17: [_CLAUSE], 18: []},
        policy_pack_ids=(1,),
    )
    tasks = [_TASK, second]
    request, allowed = compact_request(ctx, tasks, 200, 1)
    output = CompactAssessment.model_validate(
        {
            "findings": [
                {
                    "obligation_id": "17",
                    "policy_ids": ["p83"],
                    "impact": "MODIFIED",
                    "rationale": "Adopt the required 30 days.",
                    "draft": "Retain records for 30 days.",
                },
                {
                    "obligation_id": "18",
                    "policy_ids": ["p83"],
                    "impact": "ALREADY_COVERED",
                    "rationale": "An unrelated clause was cited.",
                    "draft": "",
                },
            ],
            "summary": "Retention needs review.",
            "finding_refs": ["17", "18"],
        },
    )
    drafts, summary, unresolved = validate_compact(tasks, request, allowed, output)
    assert [draft["obligation_id"] for draft in drafts] == [17]
    assert drafts[0]["clause_span_start"] == 117
    assert drafts[0]["circular_span_start"] == 41
    assert summary is None and unresolved == ["18"]
    output.findings[1].policy_ids = []
    output.findings[1].impact = ImpactType.NO_MATCH
    output.findings[1].rationale = "Review missing policy evidence."
    drafts, summary, unresolved = validate_compact(tasks, request, allowed, output)
    assert len(drafts) == 2 and summary and not unresolved
    # An obligation citing itself as earlier regulation adds nothing and drops nothing.
    output.findings[0].regulation_ids = ["17"]
    drafts, summary, unresolved = validate_compact(tasks, request, allowed, output)
    assert len(drafts) == 2 and summary and not unresolved
    assert drafts[0]["analysis"]["prior_regulatory_evidence"] == []
    output.findings[0].regulation_ids = ["18"]
    assert validate_compact(tasks, request, allowed, output)[2] == ["17"]
    output.findings[0].regulation_ids = []
    output.summary = "Retention needs to reach 45 days."
    assert validate_compact(tasks, request, allowed, output)[1] is None


def test_internal_ids_left_in_prose_become_words_and_figures_stay_checked() -> None:
    from types import SimpleNamespace

    from app.ai.graph.hosted_analysis import CompactAssessment, compact_request, validate_compact

    ctx = SimpleNamespace(
        settings=SimpleNamespace(postgres_db="synthetic"),
        run_id="test",
        deadline=None,
        hosted_candidates={17: [_CLAUSE]},
        policy_pack_ids=(1,),
    )
    request, allowed = compact_request(ctx, [_TASK], 200, 1)
    output = CompactAssessment.model_validate(
        {
            "findings": [
                {
                    "obligation_id": "17",
                    "policy_ids": ["p83"],
                    "impact": "MODIFIED",
                    "rationale": "Obligation 17 needs 30 days (ID 17); policy p83 differs (p83).",
                    "draft": "Retain records for 30 days.",
                }
            ],
            "summary": "Obligation 17 is only partly met by policies p83 and p83 (p83/p83).",
            "finding_refs": ["17"],
        },
    )
    drafts, summary, unresolved = validate_compact([_TASK], request, allowed, output)
    assert not unresolved
    assert drafts[0]["rationale"] == (
        "The first requirement needs 30 days; the manual differs. To confirm: The manual does "
        "not say who is responsible; confirm the assignment owner."
    )
    assert summary == "The first requirement is only partly met by the manual."
    # A figure that no cited source states is never published.
    output.findings[0].rationale = "Policy p83 allows 83 days."
    output.findings[0].draft = "Retain records for 83 days."
    issues: list[str] = []
    drafts, _, unresolved = validate_compact([_TASK], request, allowed, output, issues=issues)
    assert not unresolved and "83" not in drafts[0]["rationale"] + drafts[0]["analysis"]["draft"]
    assert any("figure" in issue for issue in issues)


def test_compact_prompt_defines_the_judgement_it_asks_for() -> None:
    from types import SimpleNamespace

    from app.ai.graph.hosted_analysis import CompactAssessment, compact_request

    tasks = [{**_TASK, "obligation_id": i} for i in (17, 18, 19, 20)]
    clauses = [RankedClause(80 + i, f"4.{i}", f"Policy clause {i}.", 5, 0.9) for i in range(8)]
    ctx = SimpleNamespace(
        settings=SimpleNamespace(postgres_db="synthetic"),
        run_id="test",
        deadline=None,
        hosted_candidates={task["obligation_id"]: clauses for task in tasks},
        policy_pack_ids=(1,),
    )
    request, _ = compact_request(ctx, tasks, 200, 1)
    text = request.instructions
    # The dispatcher refuses longer instructions.
    assert len(text) <= 3000
    assert "Obligation IDs: 17, 18, 19, 20" in text
    for label in ImpactType:
        assert f"{label.value}=" in text
    assert "(under 400 characters)" in text and "(under 300 characters" in text
    assert "required for MODIFIED, CONFLICT and NEW_REQUIREMENT" in text
    assert "regulation_ids holds only r IDs" in text
    assert "say what changed" in text and "no counts" in text

    # A sentence or two over the requested length must not discard the whole batch.
    long = {
        "findings": [
            {
                "obligation_id": "17",
                "policy_ids": ["p80"],
                "impact": "MODIFIED",
                "rationale": "r" * 460,
                "draft": "d" * 360,
            }
        ],
        "summary": "s" * 960,
        "finding_refs": ["17"],
    }
    assert CompactAssessment.model_validate(long).findings[0].impact == ImpactType.MODIFIED


def test_reported_durations_preserve_words_units_and_day_qualifiers():
    from app.ai.verification.grounding import reported_quantities

    source = reported_quantities(
        "Retain for two years. Submit within 36 hours and 13 business days."
    )
    assert reported_quantities("Keep for 2 years. Submit within thirty-six hours.") <= source
    assert reported_quantities("Within thirteen business days.") <= source
    assert not reported_quantities("Retain for seven years.") <= source
    assert not reported_quantities("Submit within 36 days.") <= source
    assert not reported_quantities("Within 13 calendar days.") <= source
    assert not reported_quantities("Within minus thirteen business days.") <= source
    assert reported_quantities("Five percent.") == reported_quantities("5%.")
    assert reported_quantities("Negative five percent.") != reported_quantities("5%.")


def test_batching_keeps_late_exceptions_and_every_obligation(monkeypatch):
    from types import SimpleNamespace

    from app.ai.graph.hosted_analysis import _fit_batches
    from app.core.config import Settings

    late = " Exceptions after simulated access do not apply to testing."
    text = ("A confirmed incident requires archiving and signed reporting. " * 8) + late
    tasks: list[ObligationTask] = [
        {**_TASK, "obligation_id": i, "text": text, "char_end": _TASK["char_start"] + len(text)}
        for i in range(1, 7)
    ]
    policy = RankedClause(7, "6.1", "Retain operational files. " * 12 + late, 5, 0.9)
    settings = Settings(_env_file=None, rd_hosted_groq_key="fixture-key")
    ctx = SimpleNamespace(
        settings=settings,
        deadline=None,
        run_id="long-batch",
        hosted_candidates={task["obligation_id"]: [policy] for task in tasks},
        policy_pack_ids=(2,),
    )
    batches, unresolved = _fit_batches(ctx, tasks, 1)
    assert len(batches) > 1 and not unresolved
    assert [o["obligation_id"] for group, _, _ in batches for o in group] == list(range(1, 7))
    for group, request, _ in batches:
        for task in group:
            evidence = {entry.source_id: entry.text for entry in request.evidence}
            assert evidence[str(task["obligation_id"])] == text
            assert evidence["p7"].endswith(late)
    task = {**tasks[0], "text": "A material provision. " * 1300}
    batches, unresolved = _fit_batches(ctx, [task, *tasks[1:]], 1)
    assert unresolved == ["1"] and batches


async def test_a_rejected_batch_summary_does_not_discard_checked_findings(monkeypatch):
    from types import SimpleNamespace

    from app.ai.graph import hosted_analysis as graph
    from app.ai.hosted_dispatch import AnalysisResult

    dispatched = []

    async def reserve(_, requests):
        assert [request.task for request in requests] == ["comparison", "comparison", "summary"]

    async def dispatch(_, request):
        dispatched.append(request)
        if request.task == "summary":
            return AnalysisResult(graph.ExecutiveSummary(summary="Review both requirements."))
        oid = request.reference_sets[0][0]
        return AnalysisResult(
            graph.CompactAssessment.model_validate(
                {
                    "findings": [
                        {
                            "obligation_id": oid,
                            "policy_ids": [],
                            "impact": "NO_MATCH",
                            "rationale": "No manual covers this duty.",
                            "draft": "",
                        }
                    ],
                    # The first batch summary states a figure no source supports.
                    "summary": "Act within 99 days." if oid == "17" else "Confirm coverage.",
                    "finding_refs": [oid],
                }
            )
        )

    monkeypatch.setattr(graph, "_reserve_batches", reserve)
    monkeypatch.setattr(graph, "dispatch", dispatch)
    monkeypatch.setattr(graph, "request_token_ceiling", lambda *_: 2500)
    monkeypatch.setattr(graph, "_MAX_BATCH_OBLIGATIONS", 1)
    ctx = SimpleNamespace(
        settings=SimpleNamespace(postgres_db="synthetic"),
        run_id="two-batches",
        deadline=None,
        hosted_error=None,
        hosted_candidates={17: [], 18: []},
        policy_pack_ids=(1,),
        memo_receipts=[],
    )
    tasks = [_TASK, {**_TASK, "obligation_id": 18}]
    drafts, summary, note = await graph.complete_assessment(ctx, tasks, 1)
    gap = (
        "Evidence gap: “Brokers shall retain records for 30 days.” No supporting clause was "
        "found in the passages reviewed."
    )
    assert len(drafts) == 2 and note is None
    assert summary == f"Review both requirements.\n\nFrom the sources:\n• {gap}\n• {gap}"
    # The synthesis reads the sourced facts, never a batch's own unchecked prose.
    assert [item.text for item in dispatched[-1].evidence] == [gap, gap]
    assert drafts[0]["rationale"] == claims.GAP


async def test_a_rejected_synthesis_keeps_the_validated_batch_summaries(monkeypatch):
    from types import SimpleNamespace

    from app.ai.graph import hosted_analysis as graph
    from app.ai.hosted_dispatch import AnalysisResult

    dispatched = []

    async def reserve(_, requests):
        assert [request.task for request in requests] == ["comparison", "comparison", "summary"]

    async def dispatch(_, request):
        dispatched.append(request)
        if request.task == "summary":
            return AnalysisResult(graph.ExecutiveSummary(summary="All 7 duties were reviewed."))
        oid = request.reference_sets[0][0]
        return AnalysisResult(
            graph.CompactAssessment.model_validate(
                {
                    "findings": [
                        {
                            "obligation_id": oid,
                            "policy_ids": [],
                            "impact": "NO_MATCH",
                            "rationale": "No manual covers this duty.",
                            "draft": "",
                        }
                    ],
                    # Both batch summaries validate; only the synthesis miscounts.
                    "summary": "Confirm the first duty." if oid == "17" else "Confirm coverage.",
                    "finding_refs": [oid],
                }
            )
        )

    monkeypatch.setattr(graph, "_reserve_batches", reserve)
    monkeypatch.setattr(graph, "dispatch", dispatch)
    monkeypatch.setattr(graph, "request_token_ceiling", lambda *_: 2500)
    monkeypatch.setattr(graph, "_MAX_BATCH_OBLIGATIONS", 1)
    ctx = SimpleNamespace(
        settings=SimpleNamespace(postgres_db="synthetic"),
        run_id="two-batches",
        deadline=None,
        hosted_error=None,
        hosted_candidates={17: [], 18: []},
        policy_pack_ids=(1,),
        memo_receipts=[],
    )
    tasks = [_TASK, {**_TASK, "obligation_id": 18}]
    drafts, summary, note = await graph.complete_assessment(ctx, tasks, 1)
    assert len(drafts) == 2 and note is None
    assert summary.startswith("Confirm the first duty.\n\nConfirm coverage.\n\nFrom the sources:")


def test_hyphenated_duration_preserves_scope_and_quantity():
    from app.ai.verification.grounding import reported_quantities

    assert reported_quantities("a 30-day period covered by clause 7.2") == {"30 day"}


async def test_resuming_checked_findings_uses_summary_without_replaying_comparisons(monkeypatch):
    from types import SimpleNamespace

    from app.ai.graph import hosted_analysis as graph
    from app.ai.hosted_dispatch import AnalysisResult

    dispatched = []

    async def reserve(_, requests):
        assert [request.task for request in requests] == ["summary"]

    async def dispatch(_, request):
        dispatched.append(request)
        return AnalysisResult(graph.ExecutiveSummary(summary="Retain the records for 30 days."))

    monkeypatch.setattr(graph, "_reserve_batches", reserve)
    monkeypatch.setattr(graph, "dispatch", dispatch)
    monkeypatch.setattr(graph, "request_token_ceiling", lambda *_: 2500)
    ctx = SimpleNamespace(
        settings=SimpleNamespace(postgres_db="synthetic"),
        run_id="resume:retry1",
        deadline=None,
        hosted_error=None,
        hosted_candidates={},
        previous_findings={17: ("Adopt the required 30 days.", (2,), (5,))},
        policy_pack_ids=(4,),
        memo_receipts=[],
    )
    drafts, summary, note = await graph.complete_assessment(ctx, [], 1)
    assert drafts == [] and summary == "Retain the records for 30 days." and note is None
    assert dispatched[0].source_ids == ((1, 2), (4, 5))


async def test_cancelling_while_queued_stops_without_a_second_request(monkeypatch) -> None:
    import asyncio
    import threading
    from types import SimpleNamespace
    from unittest.mock import Mock

    from app.ai.graph import hosted_analysis
    from app.ai.hosted_dispatch import AnalysisResult, RunBudget

    cancel = threading.Event()
    calls = []

    def complete(*args, **kwargs):
        calls.append(1)
        return AnalysisResult(None, "local_rate_limit")

    async def allowed():
        return True

    async def sleep(_):
        cancel.set()

    monkeypatch.setattr(hosted_analysis, "mode_allows_dispatch", allowed)
    monkeypatch.setattr(hosted_analysis.asyncio, "sleep", sleep)
    monkeypatch.setattr(hosted_analysis.HostedLedger, "next_minute_release", lambda _: 30.0)
    ctx = SimpleNamespace(
        dispatch_lock=asyncio.Lock(),
        cancel=cancel,
        hosted_budget=RunBudget("run"),
        hosted_error=None,
        hosted_quota_wait_s=0,
        budget=SimpleNamespace(acquire=Mock(), record_hosted=Mock()),
        gateway=SimpleNamespace(complete_hosted=complete),
        deadline=None,
    )
    result = await hosted_analysis.dispatch(ctx, object())
    assert result.failure == "authorization_changed" and len(calls) == 1
    ctx.budget.record_hosted.assert_not_called()


@pytest.mark.parametrize(
    ("failures", "attempts", "narrative", "completes"),
    [
        (["invalid_structured_output"], 2, True, True),
        (["invalid_structured_output", "incomplete_generation"], 2, False, True),
        (["timeout"], 1, False, False),
    ],
)
async def test_an_unusable_summary_is_retried_once_without_repeating_findings(
    monkeypatch, failures, attempts, narrative, completes
) -> None:
    from types import SimpleNamespace

    from app.ai.graph import hosted_analysis as graph
    from app.ai.hosted_dispatch import AnalysisResult

    summaries: list[str] = []
    pending = list(failures)

    async def reserve(_, requests):
        return None

    async def dispatch(_, request):
        summaries.append(request.request_id)
        if pending:
            return AnalysisResult(None, pending.pop(0))
        return AnalysisResult(graph.ExecutiveSummary(summary="Retain the records for 30 days."))

    monkeypatch.setattr(graph, "_reserve_batches", reserve)
    monkeypatch.setattr(graph, "dispatch", dispatch)
    monkeypatch.setattr(graph, "request_token_ceiling", lambda *_: 2500)
    released: list[str] = []
    ctx = SimpleNamespace(
        settings=SimpleNamespace(postgres_db="synthetic"),
        run_id="resume:retry1",
        deadline=None,
        hosted_error=None,
        hosted_budget="assessment hold",
        hosted_candidates={},
        gateway=SimpleNamespace(
            reserve_hosted_run=lambda key, *_, **__: SimpleNamespace(key=key, failure=None),
            release_hosted_run=lambda held: released.append(held.key),
        ),
        previous_findings={17: ("Adopt the required 30 days.", (2,), (5,))},
        previous_statements=["Change needed: “Retain records for 30 days.”"],
        policy_pack_ids=(4,),
        memo_receipts=[],
    )
    _, summary, note = await graph.complete_assessment(ctx, [], 1)
    assert len(summaries) == attempts and len(set(summaries)) == attempts
    assert len(released) == attempts - 1 and ctx.hosted_budget == "assessment hold"
    assert (summary is not None) is completes
    if completes:
        assert summary.startswith("Retain the records") is narrative
        assert "Change needed" in summary
        assert (note is None) is narrative


@pytest.mark.parametrize(("memo", "note"), [("m", None), ("m", "fell back"), (None, "failed")])
async def test_the_summary_step_records_values_the_timeline_can_serve(
    monkeypatch, memo, note
) -> None:
    from contextlib import asynccontextmanager
    from datetime import datetime
    from types import SimpleNamespace

    from app.ai.graph import nodes
    from app.routers.schemas import AgentStepOut

    step = SimpleNamespace()

    @asynccontextmanager
    async def traced(*_):
        yield step

    async def complete(*_):
        return [], memo, note

    monkeypatch.setattr(nodes, "complete_assessment", complete)
    ctx = SimpleNamespace(
        tracer=SimpleNamespace(step=traced),
        cancel=SimpleNamespace(is_set=lambda: False),
        hosted=True,
        hosted_error="sources changed",
        memo_receipts=[],
        hosted_quota_wait_s=0.0,
    )
    await nodes.synthesize_memo({"circular_id": 1}, ctx)
    served = AgentStepOut.model_validate(
        dict(
            seq=1,
            node="synthesize_memo",
            status="OK",
            summary=step.summary,
            tokens=0,
            cost_usd=None,
            latency_ms=1,
            error=None,
            obligation_id=None,
            clause_number=None,
            attempt=None,
            started_at=datetime(2026, 1, 1),
            finished_at=datetime(2026, 1, 1),
            validation=step.outputs["validation"],
        )
    )
    assert served.validation == ("passed" if memo and not note else "incomplete")


@pytest.mark.parametrize(
    ("written", "read"),
    [
        (
            "Obligations 17, 18, and 19 need work.",
            "The first, second and third requirements need work.",
        ),
        ("Requirements 18 and 19 are met.", "The second and third requirements are met."),
        ("Two gaps remain (IDs 18 and 19).", "Two gaps remain."),
        ("Keep records for 17 or 18 days.", "Keep records for 17 or 18 days."),
    ],
)
def test_lists_of_internal_ids_do_not_read_as_figures(written, read) -> None:
    from app.ai.graph.hosted_analysis import plain_prose

    assert plain_prose(written, set(), {"17": 1, "18": 2, "19": 3}) == read


def test_a_stored_fallback_step_can_still_be_read() -> None:
    from app.routers.schemas import AgentStepOut

    field = AgentStepOut.__pydantic_validator__.validate_assignment(
        AgentStepOut.model_construct(), "validation", "fallback"
    )
    assert field.validation == "incomplete"


@pytest.mark.parametrize(
    ("clause", "expected"),
    [
        # Low-ranked context that does not concern the duty never becomes support.
        ("Visitors sign in at reception before entering.", ImpactType.NO_MATCH),
        ("Building managers inspect each passenger lift every 14 days.", ImpactType.NO_MATCH),
        # The same duty stays usable when the manual words it differently.
        ("Lift inspection records are preserved by us for 7 years.", ImpactType.ALREADY_COVERED),
        ("Building managers keep lift inspection logs for 3 years.", ImpactType.MODIFIED),
    ],
)
def test_coverage_needs_a_clause_about_the_same_duty(clause: str, expected: ImpactType) -> None:
    from types import SimpleNamespace

    from app.ai.graph.hosted_analysis import CompactAssessment, compact_request, validate_compact

    duty = "Building managers shall retain lift inspection logs for 7 years."
    task = {**_TASK, "text": duty, "actor": "Building managers", "char_end": 41 + len(duty)}
    offered = RankedClause(83, "2", clause, 117, 0.01)  # far below the relevance threshold
    ctx = SimpleNamespace(
        settings=SimpleNamespace(postgres_db="synthetic"),
        run_id="test",
        deadline=None,
        hosted_candidates={17: [offered]},
        policy_pack_ids=(1,),
    )
    request, allowed = compact_request(ctx, [task], 400, 1)
    output = CompactAssessment.model_validate(
        {
            "findings": [
                {
                    "obligation_id": "17",
                    "policy_ids": ["p83"],
                    "impact": "ALREADY_COVERED",
                    "rationale": "The manual already covers this duty.",
                    "draft": "",
                }
            ],
            "summary": "Retention was compared.",
            "finding_refs": ["17"],
        }
    )
    drafts, _, unresolved = validate_compact([task], request, allowed, output)
    assert not unresolved
    [draft] = drafts
    assert draft["impact_type"] == expected.value
    assert (draft["policy_clause_id"] is None) is (expected == ImpactType.NO_MATCH)
