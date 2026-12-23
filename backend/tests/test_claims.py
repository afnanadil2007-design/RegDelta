"""Saved model output that passed quote and figure checks but contradicted its sources.

Each case replays prose a hosted run actually stored, over the same source wording, and
shows the source-anchored checks catch it. The second half uses differently worded
documents, so the checks are not tied to those fixtures.
"""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.ai.graph.hosted_analysis import CompactAssessment, compact_request, validate_compact
from app.ai.graph.nodes import RankedClause
from app.ai.verification import claims
from app.ai.verification.grounding import reported_quantities, unsupported_figures


def _run(duties, manual, findings, summary="Review the findings.", pool=None):
    """duties: [(text, context)], manual: [clause text], findings: model rows."""
    clauses = [RankedClause(100 + i, str(i), text, 0, 0.9, 1) for i, text in enumerate(manual, 1)]
    tasks = []
    for i, duty in enumerate(duties, 1):
        text, context = duty if isinstance(duty, tuple) else (duty, duty)
        task = {"obligation_id": i, "text": text, "actor": None, "char_start": 0, "char_end": 0}
        task["char_end"] = len(text)
        if context != text:
            task["regulatory_context"] = (context, 0, len(context))
        tasks.append(task)
    ctx = SimpleNamespace(
        settings=SimpleNamespace(postgres_db="synthetic"),
        run_id="replay",
        deadline=None,
        policy_pack_ids=(1,),
        hosted_candidates={t["obligation_id"]: clauses for t in tasks},
    )
    request, allowed = compact_request(ctx, tasks, 1800, 1)
    output = CompactAssessment.model_construct(
        findings=[
            CompactAssessment.model_fields["findings"]
            .annotation.__args__[0]
            .model_validate(
                {
                    "obligation_id": str(i),
                    "policy_ids": [f"p{100 + n}" for n in row[0]],
                    "impact": row[1],
                    "rationale": row[2],
                    "draft": row[3] if len(row) > 3 else "",
                }
            )
            for i, row in enumerate(findings, 1)
        ],
        summary=summary,
        finding_refs=[str(i) for i in range(1, len(findings) + 1)],
    )
    issues: list[str] = []
    drafts, narrative, unresolved = validate_compact(
        tasks, request, allowed, output, pool=pool or clauses, issues=issues
    )
    assert not unresolved
    return drafts, narrative or "", issues


# --- Case A: actor and exact cadence -------------------------------------------------

_A_DUTY = "Brokers shall archive liquidity reports monthly and retain them for two years."
_A_MANUAL = "1. Analysts shall archive liquidity reports weekly and retain them for two years."


def test_coverage_is_not_unconditional_when_actor_and_cadence_differ() -> None:
    saved = (
        "Obligation requires brokers to archive liquidity reports monthly and retain for two "
        "years. The current manual requires analysts to archive weekly and retain for two "
        "years, which is more frequent while meeting the same retention, thus already "
        "satisfies the requirement."
    )
    # The earlier check compared figures only, so this passed.
    assert reported_quantities(saved) <= reported_quantities(_A_DUTY + _A_MANUAL)
    drafts, narrative, _ = _run(
        [_A_DUTY],
        [_A_MANUAL],
        [([1], "ALREADY_COVERED", saved)],
        "The current policy mandates weekly archiving for two years, exceeding the frequency "
        "requirement, so the obligation is already covered. Confirm that the policy’s scope "
        "includes brokers.",
    )
    finding = drafts[0]
    assert finding["impact_type"] == "ALREADY_COVERED"
    assert "already satisfies" not in finding["rationale"]
    assert "“Brokers” and the manual names “Analysts”" in finding["rationale"]
    assert "“monthly” and the manual says “weekly”" in finding["rationale"]
    assert finding["analysis"]["needs_review"]
    assert "already covered" not in narrative
    assert finding["analysis"]["statement"].startswith("Covered, to confirm")


# --- Case B: a lost trigger in the summary -------------------------------------------

_B_DUTIES = [
    (
        "Broker security desks shall notify the operations controller when they confirm\n"
        "unauthorized production access, except for simulated test traffic."
    ),
    (
        "Broker security desks shall submit the incident record within 36 hours of confirming\n"
        "unauthorized production access."
    ),
    (
        "Broker security desks shall retain daily integrity attestations for 30 days after an\n"
        "incident is resolved."
    ),
]
_B_MANUAL = [
    "When an access violation is verified in the live system, the security desk sends an "
    "alert to\nthe operations controller.",
    "The alert routing requirement does not apply to simulation traffic.",
    "The security desk submits incident records within 48 hours after verifying unauthorized\n"
    "access in the live system.",
]


def test_a_summary_cannot_move_a_period_to_another_event() -> None:
    drafts, narrative, issues = _run(
        _B_DUTIES,
        _B_MANUAL,
        [
            (
                [1, 2],
                "ALREADY_COVERED",
                "The manual mandates an alert for live‑system violations and the manual "
                "excludes simulation traffic, thus satisfying the obligation.",
            ),
            (
                [3],
                "MODIFIED",
                "The circular sets a 36‑hour deadline after confirming unauthorized production "
                "access. The manual allows 48 hours.",
                "The security desk submits incident records within 36 hours after verifying "
                "unauthorized access in the live system.",
            ),
            ([], "NO_MATCH", "No current policy provision addresses this requirement."),
        ],
        "Incident‑record submission exceeds the required 36‑hour window (the manual allows "
        "48 h) and should be tightened. No policy currently requires retaining daily "
        "integrity attestations for 30 days post‑incident; a new clause is needed.",
    )
    assert "post" not in narrative and "No policy" not in narrative
    assert "exceeds the required 36" in narrative
    assert any("30 days" in issue for issue in issues)
    # The alert finding stays covered with no question: the exception is the same.
    assert drafts[0]["analysis"]["needs_review"] is False
    assert drafts[1]["analysis"]["draft"].endswith(
        "after verifying unauthorized access in the live system."
    )
    assert drafts[2]["rationale"] == claims.GAP
    assert "30 days after an incident is resolved" in drafts[2]["analysis"]["statement"]


# --- Case C: trigger, invented artifact, unnamed owner -------------------------------

_C_NOTICE = (
    "5. Custodians shall notify the incident manager upon confirmed unauthorized access to "
    "the production\nrecords. This requirement does not apply to scheduled simulations\n"
    "using only mock records."
)
_C_DUTIES = [
    "Custodians shall submit a settlement exception record within 48 hours after confirming "
    "a failed\nsettlement.",
    "Custodians shall assign a backup verifier before opening each production shift.",
    (
        "Custodians shall notify the incident manager upon confirmed unauthorized access to "
        "the production\nrecords.",
        _C_NOTICE,
    ),
    "Custodians must record the clearance decision even when no further action is necessary.",
]
_C_MANUAL = [
    "1. Custodians submit settlement exception records within 60 hours after confirming a "
    "failed settlement.",
    "3. Assign a backup verifier before opening each production shift.",
    "2. Custodians notify the incident manager when illicit production-record access is confirmed.",
    "3. Scheduled exercises using only mock records are exempt from production access alerts.",
    "1. Custodians keep signed access review attestations for 180 days after approval.",
]


def test_settlement_trigger_owner_exception_and_invented_log() -> None:
    drafts, narrative, _ = _run(
        _C_DUTIES,
        _C_MANUAL,
        [
            (
                [1],
                "MODIFIED",
                "Obligation requires custodians to submit settlement exception records within "
                "48 hours of a failed settlement. The current manual permits submission within "
                "60 hours, which is later than required.",
                "Custodians submit settlement exception records within 48 hours after "
                "confirming a failed settlement.",
            ),
            ([2], "ALREADY_COVERED", "The current manual contains the identical requirement."),
            ([3], "ALREADY_COVERED", "The manual provides the same notification."),
            (
                [5],
                "NEW_REQUIREMENT",
                "The current manual only mandates retaining signed access review attestations "
                "and does not require recording the clearance decision.",
                "Custodians shall record the clearance decision for each incident, including "
                "a statement that no further action is required, in the incident log.",
            ),
        ],
        "All other referenced obligations—assignment of a backup verifier per production "
        "shift—are already satisfied by the manual. However, the manual does not capture "
        "clearance decisions for incidents, a new requirement.",
    )
    settlement, verifier, notice, clearance = drafts
    assert "48 hours of a failed settlement" not in settlement["rationale"]
    assert "after confirming a failed settlement" in settlement["rationale"]
    assert "does not say who is responsible" in verifier["rationale"]
    assert notice["analysis"]["needs_review"] is False
    assert [ref["clause_id"] for ref in notice["analysis"]["policy_evidence"]] == [103, 104]
    assert clearance["impact_type"] == "NO_MATCH"
    assert clearance["analysis"]["draft"] is None
    assert clearance["analysis"]["policy_evidence"] == []
    assert clearance["rationale"] == claims.GAP
    assert narrative == ""


# --- Verdant: an exception reported missing although it was in the evidence -----------

_U_DUTIES = [
    "Depot supervisors shall report a temperature excursion to the cold chain officer within "
    "2 hours\nof detecting it, except during a scheduled defrost cycle.",
    "Depot supervisors shall retain temperature excursion reports for 5 years after the "
    "report date.",
]
_U_MANUAL = [
    "2. Depot supervisors report a temperature excursion to the cold chain officer within 4 "
    "hours of\ndetecting it.",
    "3. A scheduled defrost cycle does not require an excursion report.",
    "4. Depot supervisors keep temperature excursion reports for 3 years after the report date.",
]


def test_an_uncited_exception_is_attached_and_cannot_be_reported_missing() -> None:
    drafts, narrative, _ = _run(
        _U_DUTIES,
        _U_MANUAL,
        [
            (
                [1],
                "MODIFIED",
                "The circular mandates reporting within 2 hours (except during defrost) while "
                "the manual allows 4 hours and has no exception.",
                "Depot supervisors must report a temperature excursion to the cold chain "
                "officer within 2 hours of detection, except during a scheduled defrost cycle.",
            ),
            ([3], "MODIFIED", "The manual keeps reports for only 3 years.", ""),
        ],
        "Reporting excursions is slower (4 h vs 2 h) and lacks the defrost exception; revise "
        "it. Record retention is only 3 years versus the required 5 years.",
    )
    report, retention = drafts
    assert "no exception" not in report["rationale"]
    assert "A scheduled defrost cycle does not require" in report["rationale"]
    assert [ref["clause_id"] for ref in report["analysis"]["policy_evidence"]] == [101, 102]
    assert "defrost" not in retention["rationale"]
    assert len(retention["analysis"]["policy_evidence"]) == 1
    # The report amendment keeps the exception when the model's draft is not used.
    assert "except during a scheduled defrost cycle" in report["analysis"]["draft"]
    assert retention["analysis"]["draft"] == (
        "Depot supervisors keep temperature excursion reports for 5 years after the report date."
    )
    assert "lacks the defrost" not in narrative and "5 years" in narrative


# --- Differently worded documents ----------------------------------------------------


@pytest.mark.parametrize(
    ("prose", "kept"),
    [
        ("No change to the manual is needed.", True),
        ("The manual must record the decision even when no further action is necessary.", True),
        ("The manual has no rule for this.", False),
        ("The policy does not cover the decision.", False),
        ("No supporting clause was found in the reviewed passages of the manual.", True),
    ],
)
def test_only_unbounded_absence_claims_are_dropped(prose, kept) -> None:
    duty = "Clerks must record the decision even when no further action is necessary."
    fact, _ = claims.compare(duty, duty, [("1", "Clerks record each decision.")])
    assert bool(claims.clean(prose, [fact])[0]) is kept


@pytest.mark.parametrize(
    ("prose", "drifts"),
    [
        ("Submit within 36 hours of confirmation.", False),
        ("Submit within 36 hours after verifying it.", False),
        ("Submit within 36 hours after a confirmed incident.", True),
        ("Submit within 36 hours of the incident.", True),
    ],
)
def test_naming_only_the_event_is_brief_but_another_object_is_not(prose, drifts) -> None:
    duty = "Desks shall submit a record within 36 hours of confirming unauthorized access."
    fact, _ = claims.compare(duty, duty, [("1", duty)])
    assert any("runs from" in found for found in claims.problems(prose, [fact])) is drifts


@pytest.mark.parametrize(
    ("source", "prose", "drifts"),
    [
        (
            "File within 10 days after delivery is accepted.",
            "File within 10 days of acceptance.",
            True,
        ),
        (
            "Retain for 7 years after the account is closed.",
            "Retain for 7 years after account closure.",
            False,
        ),
        (
            "Retain for 7 years after the account is closed.",
            "Keep a 7 years post-account record.",
            True,
        ),
        ("Retain for 7 years after the account is closed.", "Extend retention to 7 years.", False),
        (
            "Reply within 3 days of receiving a complaint.",
            "Reply within 3 days after receipt of a complaint.",
            False,
        ),
        (
            "Reply within 3 days of receiving a complaint.",
            "Reply within 3 days after the complaint is resolved.",
            True,
        ),
    ],
)
def test_trigger_paraphrases_pass_and_substitutions_fail(source, prose, drifts) -> None:
    fact, _ = claims.compare(source, source, [("1", source)])
    assert any("runs from" in found for found in claims.problems(prose, [fact])) is drifts


@pytest.mark.parametrize(
    ("duty", "clause", "weaker", "asks"),
    [
        ("Tellers shall count cash at least every day.", "Tellers count cash weekly.", True, False),
        (
            "Tellers shall count cash at least every week.",
            "Tellers count cash daily.",
            False,
            False,
        ),
        ("Tellers shall count cash every month.", "Tellers count cash daily.", False, True),
        ("Vendors shall reply within 5 days.", "Vendors reply within 3 days.", False, False),
        ("Vendors shall reply within 3 days.", "Vendors reply within 5 days.", True, False),
        ("Vendors shall retain logs for 7 years.", "Vendors keep logs for 2 years.", True, False),
        ("Vendors shall retain logs for 2 years.", "Vendors keep logs for 7 years.", False, False),
        ("Auditors shall reply within 3 days.", "Cashiers reply within 3 days.", False, True),
    ],
)
def test_direction_of_a_figure_and_open_questions(duty, clause, weaker, asks) -> None:
    fact, _ = claims.compare(duty, duty, [("1", clause)])
    assert (fact.weaker, fact.unsettled) == (weaker, asks)


@pytest.mark.parametrize(
    ("duty", "clauses", "attached", "note"),
    [
        (  # the same exception
            "Guards shall log each visitor badge, except during a fire drill.",
            ["Guards log each visitor badge.", "Fire drills are exempt from visitor badge logs."],
            [1],
            "",
        ),
        (  # broader than the circular allows
            "Guards shall log each visitor badge, except during a night fire drill.",
            ["Guards log each visitor badge.", "Drills are exempt from visitor badge logs."],
            [1],
            "may be wider",
        ),
        (  # similar words about another activity
            "Guards shall log each visitor badge.",
            ["Guards log each visitor badge.", "Contractor parking does not require a badge."],
            [],
            "",
        ),
        (  # truly absent
            "Guards shall log each visitor badge, except during a fire drill.",
            ["Guards log each visitor badge."],
            [],
            "was not found",
        ),
        (  # only the manual has it
            "Guards shall log each visitor badge.",
            ["Guards log each visitor badge.", "Staff do not require a logged visitor badge."],
            [1],
            "circular does not state",
        ),
    ],
)
def test_exceptions_present_broader_irrelevant_and_absent(duty, clauses, attached, note) -> None:
    pool = [(str(i), text) for i, text in enumerate(clauses)]
    fact, found = claims.compare(duty, duty, pool[:1], pool)
    assert found == attached
    assert (note in " ".join(fact.notes)) if note else not fact.notes


# --- Ask -----------------------------------------------------------------------------


def test_ask_does_not_give_both_documents_the_same_actor() -> None:
    answer, reasons = claims.checked_answer(
        "Both the regulator circular and the internal policy require brokers to retain "
        "liquidity reports for two years. The regulator mandates monthly archiving, while "
        "the internal policy specifies weekly archiving, but the retention period is the same.",
        "How long should brokers retain those liquidity reports?",
        [("RD-FICTIONAL/2026/01", "1. " + _A_DUTY)],
        [("Meridian manual, version 2", "1", _A_MANUAL)],
    )
    assert reasons
    assert "Both" not in answer and "two years" in answer
    assert "“Brokers” and the manual names “Analysts”" in answer


def test_ask_does_not_call_a_gap_supersession_or_noncompliance() -> None:
    answer, reasons = claims.checked_answer(
        "No. The latest SEBI circular requires custodians to submit settlement exception "
        "records within 48 hours, which supersedes the internal policy’s 60‑hour timeframe, "
        "making the 60‑hour turnaround non‑compliant with the current regulatory requirement.",
        "Is a 60 hour turnaround still acceptable for settlement exception records?",
        [("982", "1. " + _C_DUTIES[0])],
        [("Settlement manual, version 1", "1", _C_MANUAL[0])],
    )
    assert reasons
    assert "supersede" not in answer and "compliant" not in answer
    assert "48 hours after confirming" in answer and "does not meet" in answer


def test_ask_keeps_the_confirmation_event_and_leaves_a_sound_answer_alone() -> None:
    circular = (
        "NQ-FICTIONAL/2026/07",
        "\n\n".join(f"{i}. {d}" for i, d in enumerate(_B_DUTIES, 1)),
    )
    question = "How long after a confirmed incident is allowed for the incident record?"
    answer, reasons = claims.checked_answer(
        "The circular permits the incident record to be submitted within 36 hours after a "
        "confirmed incident.",
        question,
        [circular],
        [],
    )
    assert reasons and "36 hours of confirming unauthorized production access" in answer
    sound = (
        "The circular requires incident records to be submitted within 36 hours of confirming "
        "unauthorized production access, while the manual specifies 48 hours after "
        "verification of unauthorized access in the live system."
    )
    policy = [("North Quay manual, version 2", "p1-9", _B_MANUAL[2])]
    assert claims.checked_answer(sound, question, [circular], policy) == (sound, [])


@pytest.mark.parametrize("label", ["ALREADY_COVERED", "MODIFIED", "NEW_REQUIREMENT"])
def test_an_unrelated_clause_supports_no_label(label) -> None:
    drafts, _, issues = _run(
        ["Couriers shall photograph each sealed parcel before loading."],
        ["Visitors sign the reception register on arrival."],
        [([1], label, "The manual handles this.")],
    )
    assert drafts[0]["impact_type"] == "NO_MATCH" and drafts[0]["policy_clause_id"] is None
    assert any("evidence gap" in issue for issue in issues)


def test_a_changed_period_is_stated_and_settled_wording_is_dropped() -> None:
    duty = "Custodians shall submit a record within 48 hours after confirming a failed settlement."
    fact, _ = claims.compare(duty, duty, [("1", "Custodians submit records within 60 hours.")])
    earlier = duty.replace("48", "72")
    changed = replace(fact, prior=(earlier,))
    assert f"The earlier regulation said: “{earlier}”" in claims.rationale(
        "MODIFIED", changed, "Shorten the period."
    )
    assert "Earlier regulation" in claims.statement("MODIFIED", changed)
    assert replace(fact, prior=(duty,)).changed_from() == []
    owner, _ = claims.compare(
        "Custodians shall assign a backup verifier before each shift.",
        "Custodians shall assign a backup verifier before each shift.",
        [("3", "Assign a backup verifier before each shift.")],
    )
    assert claims.clean("The policy requires this, so the obligation is met.", [owner])[0] == ""


# --- Replayed from the first held-out run --------------------------------------------


def test_an_unstated_minimum_a_wider_exception_and_a_later_trigger() -> None:
    inspect = "Fleet supervisors shall inspect the exits on each bus every 30 days."
    walk = (
        "Drivers shall check for remaining pupils at the end of every run, except where a "
        "passenger assistant has completed and signed that check for the same run."
    )
    tell = (
        "Leads shall notify the parent within 2 hours of a pupil being found unattended on a bus."
    )
    manual = [
        "Fleet supervisors inspect the exits on each bus every 21 days.",
        "Drivers check for remaining pupils at the end of every run.",
        "The check is not required when a passenger assistant is on board.",
        "Managers notify the parent within 2 hours of being informed that a pupil was found "
        "unattended on a bus.",
    ]
    later = tell.replace("a pupil being found", "being informed that a pupil was found")
    drafts, narrative, _ = _run(
        [inspect, walk, tell],
        manual,
        [
            ([1], "ALREADY_COVERED", "The manual inspects more often, thus already meeting it."),
            ([2, 3], "ALREADY_COVERED", "The manual provides the same exception."),
            ([4], "MODIFIED", "The manual names another role.", later),
        ],
        "Both require the check for remaining pupils at the end of every run; the wording "
        "differs but coverage appears equivalent.",
    )
    cycle, exception, trigger = drafts
    assert "does not say “at least”" in cycle["rationale"]
    assert "already meeting" not in cycle["rationale"]
    assert exception["impact_type"] == "MODIFIED"
    assert "same exception" not in exception["rationale"]
    assert "completed and signed" in exception["analysis"]["draft"]
    assert "confirm they are the same event" in trigger["rationale"]
    assert "being informed" not in trigger["analysis"]["draft"]
    assert narrative == ""


def test_an_unsupported_figure_drops_its_sentence_and_draft_not_the_finding() -> None:
    drafts, _, issues = _run(
        ["Desks shall submit the incident record within 36 hours of confirming access."],
        ["The desk submits incident records within 48 hours after confirming access."],
        [
            (
                [1],
                "MODIFIED",
                "The manual is slower. Shorten it by 12 hours.",
                "Desks shall submit the incident record within 24 hours of confirming access.",
            )
        ],
    )
    (finding,) = drafts
    text = finding["rationale"] + finding["analysis"]["draft"]
    assert "12 hours" not in text and "24 hours" not in text
    assert "within 36 hours" in finding["analysis"]["draft"]
    assert any("figure that the cited sources do not" in issue for issue in issues)


def test_the_manual_is_not_given_the_circulars_starting_event() -> None:
    duty = "Leads shall notify the parent within 2 hours of a pupil being found on a bus."
    manual = "Managers notify the parent within 2 hours of being informed that a pupil was found."
    fact, _ = claims.compare(duty, duty, [("2", manual)])
    wrong = (
        "Both the circular and the manual require notice within 2 hours of the pupil being "
        "found on a bus."
    )
    assert claims.clean(wrong, [fact])[0] == ""
    right = "The circular requires notice within 2 hours of the pupil being found on a bus."
    assert claims.clean(right, [fact])[0] == right


def test_a_required_list_item_missing_from_the_manual_is_asked_about() -> None:
    duty = (
        "The notice shall include the case number, date of discovery, goods involved, the "
        "approving manager, and whether manual recovery was needed."
    )
    listed = "Staff must include the case number, discovery date, affected goods and manager."
    fact, _ = claims.compare(duty, duty, [("2", f"{listed} Record any manual recovery.")])
    assert fact.unsettled
    assert [n for n in fact.notes if "does not mention" in n] == [
        "The manual’s list does not mention “whether manual recovery was needed”; "
        "confirm it is included."
    ]
    complete = listed.replace("and manager", "manager and manual recovery")
    fact, _ = claims.compare(duty, duty, [("2", complete)])
    assert not [n for n in fact.notes if "does not mention" in n]


def test_a_stricter_figure_is_not_called_a_shortfall() -> None:
    duty = "Crews shall inspect exits every 30 days."
    fact, _ = claims.compare(duty, duty, [("1", "Crews inspect exits every 21 days.")])
    assert claims.clean("The manual says every 21 days, a frequency discrepancy.", [fact])[0] == ""


def test_a_figure_split_from_its_unit_by_a_pdf_line_break_is_still_supported():
    source = "Operators must report incidents within 12\nhours, and keep twenty\nfour month logs."
    assert unsupported_figures("Report within 12 hours and keep 24 months.", source) == set()


def test_calendar_days_may_be_said_as_days_but_business_days_may_not():
    assert unsupported_figures("File within 7 days.", "File within 7 calendar days.") == set()
    assert unsupported_figures("File within 7 days.", "File within 7 business days.") == {"7 day"}
    assert unsupported_figures("File within 7 calendar days.", "File within 7 days.") == {
        "7 calendar day"
    }


_ALARM = "Clubs shall report a failed alarm within 4 hours and keep records for 6 years."
_NAMED = {
    "references": ("LSB-FICTIONAL/2026/08", "B.1", "4.2", "p2-5"),
    "dates": ("2026-11-09", "2026-12-01", "2026-12-14"),
}


@pytest.mark.parametrize(
    "narrative",
    [
        "Circular LSB-FICTIONAL/2026/08 requires a report within 4 hours.",
        "Clause 4.2 and clause B.1 differ.",
        "B.1 is silent on it.",
        "The manual (4.2) applies.",
        "Clauses 4.2, 4.3 and 5.1 apply.",
        "See para. 3 and § 7.",
        "Under p2-5 records are kept for 6 years.",
        "Issued on 9 November 2026 and effective December 1, 2026.",
        "It applies from 1 December.",
        "It has applied since December 2026.",
        "The 2026 circular keeps records for 6 years.",
    ],
)
def test_identifiers_and_document_dates_are_not_numerical_claims(narrative: str) -> None:
    assert unsupported_figures(narrative, _ALARM, **_NAMED) == set()


@pytest.mark.parametrize(
    "narrative",
    [
        "Report within 12 hours.",
        "Under this clause 48 hours is allowed.",
        "Keep records for 5 years.",
        "Clauses 4.2 and 30 days apply.",
        "The limit is 4.2 hours.",
        "Circular LSB-FICTIONAL/2026/99 applies.",
        "It is effective 2 December 2026.",
        "It was issued 9 November 2025.",
        "It applies from 3 March.",
        "A penalty of 500 applies.",
    ],
)
def test_wrong_figures_and_dates_are_still_refused(narrative: str) -> None:
    assert unsupported_figures(narrative, _ALARM, **_NAMED)


def test_a_date_written_in_the_source_supports_the_same_date_written_another_way() -> None:
    source = "File the return by 31st March, 2027."
    assert unsupported_figures("File by March 31, 2027.", source) == set()
    assert unsupported_figures("File by 2027-03-31.", source) == set()
    assert unsupported_figures("File by 30 March 2027.", source) == {"2027-03-30"}


_GALLEY_CIRCULAR = [
    (
        "GH-FICTIONAL/2026/1",
        "1. Probe checks\n"
        "Caterers shall calibrate probe thermometers at least once every 30 days.\n\n"
        "2. Chiller faults\n"
        "Caterers shall report a failed chiller to the inspector within 2 hours. "
        "Planned defrost cycles are exempt.\n\n"
        "3. Records\n"
        "Caterers shall keep chiller temperature logs for at least 12 months.",
    )
]
_GALLEY_MANUAL = [
    (
        "Galley Handbook, version 1",
        "1",
        "1. Calibration\n"
        "Kitchen leads shall calibrate probe thermometers at least once every 7 days.",
    ),
    (
        "Galley Handbook, version 1",
        "2",
        "2. Faults\nKitchen leads shall report a failed chiller to the inspector within 6 hours.",
    ),
]


def test_advice_to_relax_a_stricter_rule_is_replaced_by_a_duty_by_duty_comparison():
    answer, reasons = claims.checked_answer(
        "Update the manual so that:\n- probe thermometers are calibrated every 30 days, "
        "since it currently requires 7 days.\n- failed chillers are reported within 2 hours.",
        "What changes must we make to our internal policy to comply?",
        _GALLEY_CIRCULAR,
        _GALLEY_MANUAL,
    )
    assert reasons
    lines = answer.split("\n\n")
    calibration = next(line for line in lines if "7 days" in line)
    # The manual names a different role, so only the figure is settled.
    assert calibration.startswith("The figure already goes further")
    assert "confirm who performs this duty" in calibration
    fault = next(line for line in lines if line.startswith("Change needed"))
    assert "within 6 hours" in fault and "Planned defrost cycles are exempt." in fault
    assert any(line.startswith("No supporting clause") and "12 months" in line for line in lines)
    assert "Probe checks Caterers" not in answer


def test_saying_the_manual_already_goes_further_is_left_alone():
    text = "The manual already calibrates every 7 days, more often than the 30 days required."
    kept, reasons = claims.checked_answer(
        text, "What must we change to comply?", _GALLEY_CIRCULAR, _GALLEY_MANUAL
    )
    assert not reasons and kept.startswith(text)


def test_a_clause_that_inspects_records_does_not_cover_keeping_them():
    circular = [("GH/2", "1. Caterers shall keep chiller temperature logs for 12 months.")]
    manual = [
        ("Galley Handbook", "1", "Kitchen leads shall inspect chiller temperature logs daily.")
    ]
    answer, reasons = claims.checked_answer(
        "Add a rule that chiller temperature logs are inspected for 12 months; "
        "the manual lacks it.",
        "What must we change to comply?",
        circular,
        manual,
    )
    assert reasons and answer.startswith("No supporting clause was found")


@pytest.mark.parametrize(
    "exempting",
    [
        "Planned flushing runs are exempt from this reporting requirement.",
        "This reporting rule does not apply to planned flushing runs.",
        "A planned flushing run is not required to be reported.",
    ],
)
def test_an_exception_that_names_what_is_excused_stays_in_the_draft(exempting):
    duty = "Plant leads shall report a discharge alarm to the river warden within 2 hours."
    manual = "Plant leads shall report a discharge alarm to the river warden within 6 hours."
    fact, _ = claims.compare(duty, f"{duty} {exempting}", [("1", manual)])
    bare = duty
    assert claims.draft_problem(bare, fact, [manual]) == "the draft drops the circular's exception"
    amended = claims.extractive_draft(fact)
    assert "within 2 hours" in amended and exempting in amended


def test_a_clause_heading_does_not_run_into_the_drafted_sentence():
    duty = "Plant leads shall report a discharge alarm to the river warden within 2 hours."
    manual = (
        "2. Alarm reporting\n"
        "Plant leads shall report a discharge alarm to the river warden within 6 hours."
    )
    fact, _ = claims.compare(duty, f"2. Alarms\n{duty}", [("2", manual)])
    assert claims.extractive_draft(fact) == duty.replace("2 hours", "6 hours").replace(
        "6 hours", "2 hours"
    )
    assert fact.policy.startswith("Plant leads")


def test_a_wrapped_sentence_is_not_mistaken_for_a_heading():
    duty = "The Keeper of the Harbour shall report a discharge alarm within 2 hours."
    manual = "2. The Keeper of the\nHarbour shall report a discharge alarm within 6 hours."
    fact, _ = claims.compare(duty, duty, [("2", manual)])
    assert "The Keeper of the Harbour" in fact.policy


# --- A direction is claimed only where the two sentences can be ranked --------------


@pytest.mark.parametrize(
    ("duty", "manual", "verdict"),
    [
        (
            "Employers shall retain applicant records for no more than 6 months.",
            "Employers retain applicant records for 24 months.",
            "weaker",
        ),
        (
            "Depots shall archive inspection sheets no later than 2 days after the inspection.",
            "Depots archive inspection sheets 14 days after the inspection.",
            "unclear",
        ),
        (
            "Lenders shall maintain exposure to a borrower below 5 percent of capital.",
            "Lenders maintain exposure to a borrower below 25 percent of capital.",
            "unclear",
        ),
        (
            "Clinics shall not bill a patient within 14 days of discharge.",
            "Clinics bill a patient within 3 days of discharge.",
            "unclear",
        ),
        (
            "Clinics shall report adverse vaccine reactions within 5 days.",
            "Clinics delete adverse vaccine reaction photographs within 2 days.",
            "unrelated",
        ),
        (
            "Vendors shall reply to a recall within 5 days.",
            "Vendors reply to a recall within fifteen (15) calendar days.",
            "weaker",
        ),
    ],
)
def test_figures_are_ranked_only_when_they_limit_the_same_thing(duty, manual, verdict) -> None:
    assert claims.direction(duty, manual) == verdict


def _ask(circular: str, manual: list[str], answer: str = "This supersedes the manual.") -> str:
    said, _ = claims.checked_answer(
        answer,
        "What must we change to comply?",
        [("C1", circular)],
        [("Manual, version 1", str(n), text) for n, text in enumerate(manual, 1)],
    )
    return said


@pytest.mark.parametrize(
    "answer",
    [
        "The manual already covers this requirement, so no change is needed.",
        "The manual is stricter: it allows 72 hours while the circular asks for 24 hours.",
        "No change is needed to the manual.",
        "The manual already meets the 24 hours deadline.",
    ],
)
def test_a_model_cannot_say_a_weaker_manual_is_enough(answer) -> None:
    said = _ask(
        "Insurers shall report cyber incidents within 24 hours.",
        ["Insurers report cyber incidents within 72 hours."],
        answer,
    )
    assert said.startswith("Change needed.") and answer not in said


def test_a_duty_with_its_own_exception_is_still_compared() -> None:
    said = _ask(
        "Insurers shall report cyber incidents within 24 hours, except for simulated tests. "
        "Insurers shall retain incident files for 3 years.",
        [
            "Insurers report cyber incidents within 72 hours.",
            "Insurers retain incident files for 5 years.",
        ],
    )
    reporting, keeping = said.split("\n\n")[:2]
    assert reporting.startswith("Change needed.") and "except for simulated tests" in reporting
    assert keeping.startswith("No change needed.") and "simulated" not in keeping


def test_an_exception_stays_with_the_duty_it_follows() -> None:
    said = _ask(
        "Insurers shall report cyber incidents within 24 hours. Insurers shall retain marketing "
        "leaflets for 1 year. Leaflets used only internally are exempt.",
        ["Insurers report cyber incidents within 12 hours."],
    )
    reporting, leaflets = said.split("\n\n")[:2]
    assert "exempt" not in reporting
    assert "Leaflets used only internally are exempt." in leaflets


def test_a_wider_manual_exception_is_shown_and_left_open() -> None:
    said = _ask(
        "Operators shall report incidents within 12 hours. Scheduled drills are exempt.",
        [
            "Operators report incidents within 12 hours. Scheduled drills, false alarms and "
            "unstaffed sites are exempt."
        ],
    )
    assert said.startswith("Check the wording.")
    assert "unstaffed sites" in said and "may be wider" in said


def test_with_no_manual_nothing_is_said_to_have_been_searched() -> None:
    said = _ask("Insurers shall report cyber incidents within 24 hours.", [])
    assert said.startswith("No manual was in force") and "passages reviewed" not in said


@pytest.mark.parametrize(
    "exempting",
    [
        "Drills are excluded from this requirement.",
        "Drills need not be reported.",
        "The duty will not apply to drills.",
        "Drills are not reportable.",
        "Drills do not require a report.",
    ],
)
def test_every_way_of_excusing_something_reaches_the_draft(exempting) -> None:
    duty = "Operators shall report incidents within 12 hours."
    fact, _ = claims.compare(duty, f"{duty} {exempting}", [("1", duty)])
    assert claims.draft_problem(duty, fact, [duty]) == "the draft drops the circular's exception"
    assert exempting in claims.extractive_draft(fact)


_TIERS = (
    "Re-KYC shall be carried out every **ten (10) years** for clients categorised as\n"
    "low risk, every eight years for medium risk, and every two years for high risk."
)


@pytest.mark.parametrize(
    ("years", "tier", "verdict"),
    [(5, "low", "weaker"), (10, "medium", "stricter"), (1, "high", "weaker")],
)
def test_a_tiered_manual_sentence_is_read_for_the_tier_the_duty_names(years, tier, verdict) -> None:
    duty = (
        f"Re-KYC shall be carried out at least once every {years} years "
        f"for clients categorised as {tier} risk."
    )
    assert claims.direction(duty, _TIERS) == verdict


# --- an actor containing a word that is also a verb -----------------------------------


@pytest.mark.parametrize(
    ("actor", "manual_verb"),
    [("Cold store operators", "test"), ("Trade report officers", "maintain")],
)
def test_the_same_actor_is_not_cut_short_at_a_word_that_is_also_a_verb(actor, manual_verb) -> None:
    fact, _ = claims.compare(
        f"{actor} shall {manual_verb} each detector log every 30 days.",
        "",
        [("1", f"1. {actor} {manual_verb} each detector log every 30 days.")],
    )
    assert not any("the manual names" in note for note in fact.notes)


def test_a_different_actor_sharing_the_opening_words_is_still_questioned() -> None:
    fact, _ = claims.compare(
        "Cold store operators shall test each detector every 30 days.",
        "",
        [("1", "1. Cold store contractors test each detector every 30 days.")],
    )
    assert any("the manual names" in note for note in fact.notes)


def test_a_replaced_answer_quotes_the_duty_that_was_asked_about() -> None:
    circular = (
        "X-1",
        "1. Cold store operators shall test each ammonia leak detector at least once every "
        "30 days.\n\n2. Cold store operators shall report an ammonia release to the safety "
        "board within 2 hours of detection.",
    )
    policy = [
        ("Manual", "1", "1. Cold store operators test each ammonia leak detector every 30 days."),
        (
            "Manual",
            "2",
            "2. Cold store operators report an ammonia release to the safety board within "
            "6 hours of detection.",
        ),
    ]
    answer, reasons = claims.checked_answer(
        "The manual already satisfies every requirement, so no change is needed.",
        "What must cold store operators do about ammonia leak detectors?",
        [circular],
        policy,
    )
    assert reasons
    assert "test each ammonia leak detector" in answer
    assert "report an ammonia release" not in answer


def test_the_same_plural_actor_is_recognised_beside_a_different_duty() -> None:
    fact, _ = claims.compare(
        "Cold store operators shall retain detector test records for 5 years.",
        "",
        [("1", "1. Cold store operators test each detector every 30 days.")],
    )
    assert not any("the manual names" in note for note in fact.notes)


def test_a_wider_group_than_the_circular_names_is_still_questioned() -> None:
    fact, _ = claims.compare(
        "Cold store operators shall retain detector test records for 5 years.",
        "",
        [("1", "1. Cold store operators and contractors test each detector every 30 days.")],
    )
    assert any("the manual names" in note for note in fact.notes)


@pytest.mark.parametrize(
    "narrowed",
    ["licensed before 2020", "holding a bulk permit", "under contract", "except hauliers"],
)
def test_a_narrower_group_than_the_circular_names_is_still_questioned(narrowed) -> None:
    fact, _ = claims.compare(
        "Cold store operators shall retain detector test records for 5 years.",
        "",
        [("1", f"1. Cold store operators {narrowed} test each detector every 30 days.")],
    )
    assert any("the manual names" in note for note in fact.notes)
