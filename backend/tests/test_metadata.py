"""Metadata suggestions read from a document's own cover block."""

from __future__ import annotations

import pytest

from app.ai.extraction.metadata import suggest_metadata

CIRCULAR = """SYNTHETIC TEST DOCUMENT | NOT A REAL REGULATION
Fictional Harborlight Facilities Standards Board
Facility safety and records circular


Circular number          HFSB-FICTIONAL/2026/12
Issued                    2026-11-20
Effective                  2026-12-01


This fictional circular applies to operators of occupied commercial buildings \
from its effective date.

1. Routine inspections
Building operators must inspect emergency lighting at least once every 30 days.
"""

POLICY = """SYNTHETIC TEST DOCUMENT | NOT A REAL REGULATION
Fictional Harborlight Property Services
Building safety operations manual

Reference              HPS-SAFETY-001
Version                  1
Effective                  2026-09-01

This fictional manual applies to all occupied commercial buildings \
managed by Harborlight Property Services.
"""


def test_a_labelled_circular_cover_block_is_read() -> None:
    assert suggest_metadata(CIRCULAR, "circular") == {
        "title": "Facility safety and records circular",
        "regulator": "Fictional Harborlight Facilities Standards Board",
        "circular_number": "HFSB-FICTIONAL/2026/12",
        "issue_date": "2026-11-20",
        "effective_from": "2026-12-01",
        "scope": "This fictional circular applies to operators of occupied commercial "
        "buildings from its effective date.",
    }


def test_a_labelled_policy_cover_block_is_read() -> None:
    assert suggest_metadata(POLICY, "policy") == {
        "title": "Building safety operations manual",
        "organization": "Fictional Harborlight Property Services",
        "version": "1",
        "effective_from": "2026-09-01",
        "scope": "This fictional manual applies to all occupied commercial buildings "
        "managed by Harborlight Property Services.",
    }


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Date of issue: 3 March 2027", "2027-03-03"),
        ("Issued on: March 3, 2027", "2027-03-03"),
        ("Issue date\n25/03/2027", "2027-03-25"),
    ],
)
def test_written_and_unambiguous_dates_are_read(line: str, expected: str) -> None:
    assert suggest_metadata(line, "circular")["issue_date"] == expected


@pytest.mark.parametrize(
    "line",
    [
        "Issued: 03/04/2027",
        "Issued: 2027-02-30",
        "Issued: soon",
        "Issued: 2027-01-01\nIssued: 2027-02-01",
        "The licence was issued 2027-01-01 to each operator.",
    ],
)
def test_ambiguous_or_invalid_dates_are_not_guessed(line: str) -> None:
    assert "issue_date" not in suggest_metadata(line, "circular")


def test_a_subject_line_names_the_title_and_no_cover_block_means_no_guess() -> None:
    letter = "CIRCULAR\nTo all brokers,\nSub: Gold inventory review\nDear Sir,"
    assert suggest_metadata(letter, "circular") == {"title": "Gold inventory review"}
    assert suggest_metadata("Brokers shall check gold daily.\nThank you.", "circular") == {}


def test_body_text_is_never_read_as_a_cover_field() -> None:
    body = "Staff handbook\n\n1. Records\nEffective: 2027-01-01 is when desks must comply."
    assert suggest_metadata(body, "policy") == {}


@pytest.mark.parametrize(
    "header",
    [
        "Reference: LSB-FICTIONAL/2026/08. Issued 1 October 2026. Effective 1 December 2026.",
        "Reference: LSB-FICTIONAL/2026/08; Issued: 2026-10-01; Effective: 2026-12-01",
        "Reference: LSB-FICTIONAL/2026/08 | Date of issue: 1 Oct 2026 | In force from: 1 Dec 2026",
        "Reference LSB-FICTIONAL/2026/08     Issued on 1 October 2026"
        "     Effective date 1 December 2026",
        "Reference: LSB-FICTIONAL/2026/08. Issued 1 October 2026. Effective 1\nDecember 2026.",
        "Reference: LSB-FICTIONAL/2026/\n08. Issued 1 October 2026. Effective\n1 December 2026.",
        "Reference: LSB-FICTIONAL/2026/08 dated 1 October 2026\nEffective: 1 December 2026",
        "Reference: LSB-FICTIONAL/2026/08\nIssued 1 October 2026\nEffective 1 December 2026",
    ],
)
def test_several_labels_on_one_line_stay_in_their_own_fields(header: str) -> None:
    found = suggest_metadata(f"Lift safety circular\n\n{header}\n\n1. Inspect lifts.", "circular")
    assert found["circular_number"] == "LSB-FICTIONAL/2026/08"
    assert found["issue_date"] == "2026-10-01"
    assert found["effective_from"] == "2026-12-01"
    assert found["title"] == "Lift safety circular"


def test_a_title_line_that_also_carries_labels_is_split() -> None:
    heading = "Fictional Lumen Tower Maintenance Manual. Version 1. Effective 1 September 2026."
    page = f"{heading}\n\n1. Inspect."
    assert suggest_metadata(page, "policy") == {
        "title": "Fictional Lumen Tower Maintenance Manual",
        "version": "1",
        "effective_from": "2026-09-01",
    }


@pytest.mark.parametrize(
    "number",
    ["SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/12", "RBI/2026-27/14 DOR.No.5", "No. 15/2026 (Rev. 2)"],
)
def test_punctuation_inside_an_identifier_is_kept(number: str) -> None:
    assert suggest_metadata(f"Reference: {number}", "circular")["circular_number"] == number


@pytest.mark.parametrize(
    "line",
    [
        "Reference: X/2026/1. Effective 03/04/2027.",
        "Reference: X/2026/1. Effective from a date to be notified.",
        "Reference: X/2026/1. Effective 1 March 2027. Effective 1 April 2027.",
        "The earlier rule is withdrawn. Effective 1 March 2027.",
        "Desks must reconcile daily; this was effective 1 March 2027 for brokers.",
    ],
)
def test_an_unclear_date_on_a_shared_line_is_left_blank(line: str) -> None:
    assert "effective_from" not in suggest_metadata(line, "circular")


@pytest.mark.parametrize(
    "sentence",
    [
        "This modifies circular SEBI/HO/AB/CIR/2019/1, issued 3 May 2019, effective 1 June 2019.",
        "This modifies circular SEBI/HO/AB/CIR/2019/1,\nissued 3 May 2019, effective 1 June 2019.",
        "It supersedes SEBI/HO/AB/CIR/2019/1. Issued 3 May 2019. Effective 1 June 2019.",
        "See the earlier circular SEBI/HO/AB/CIR/2019/1, issued 3 May 2019, effective 1 June 2019.",
    ],
)
def test_a_sentence_about_another_circular_fills_nothing(sentence: str) -> None:
    page = f"Master Circular on Cyber Resilience\n{sentence}\n1. Text"
    values = suggest_metadata(page, "circular")
    assert not {"circular_number", "issue_date", "effective_from"} & values.keys()
