"""The rules extractor and the synthetic generator that feeds it."""

from __future__ import annotations

import pytest

from app.ai.extraction.rules import extract_obligations_by_rule
from ingestion.generate_corpus import TOPICS, GeneratedCircular, generate, write_pdf


def test_the_actor_is_the_whole_subject_phrase() -> None:
    """v1 kept only capitalised words, so this obligation began at "document"."""
    text = "2. The risk disclosure document shall be acknowledged by the client in writing."
    (item,) = extract_obligations_by_rule(text)
    assert item.actor == "The risk disclosure document"
    assert item.text == text[3:]
    assert text[item.char_start : item.char_end] == item.text


@pytest.mark.parametrize(
    "sentence",
    [
        "5. Intermediaries shall read this circular together with the KYC framework vide X.",
        "6. The provisions in X shall stand superseded from the date of this circular.",
        "7. This circular is issued in exercise of powers conferred under Section 11(1).",
        "8. The requirements in X are specified there and shall continue to apply.",
    ],
)
def test_sentences_without_a_requirement_are_excluded(sentence: str) -> None:
    assert extract_obligations_by_rule(sentence) == []


def test_every_planted_template_is_extracted_exactly() -> None:
    for topic in TOPICS:
        for template in topic.obligations:
            sentence = "3. " + template.format(n=7)
            (item,) = extract_obligations_by_rule(sentence)
            assert item.text == sentence[3:]


def test_offsets_slice_the_source_in_a_multi_paragraph_circular() -> None:
    circular = generate(12)[11]
    text = "\n\n".join(circular.pages)
    items = extract_obligations_by_rule(text)
    assert items
    for item in items:
        assert text[item.char_start : item.char_end] == item.text


def test_the_generator_refuses_text_its_pdf_font_cannot_encode(tmp_path) -> None:
    """PyMuPDF's base-14 Helvetica writes unencodable characters as "?"."""
    circular = generate(1)[0]
    broken = GeneratedCircular(
        circular.number,
        circular.title,
        circular.issue_date,
        circular.department,
        circular.topic,
        ["Fees of ₹10 — payable in advance."],
    )
    with pytest.raises(ValueError, match="not encodable"):
        write_pdf(broken, tmp_path)


def test_a_section_heading_is_not_part_of_the_actor() -> None:
    text = "2. Incident notification\nBuilding operators must report incidents within 12 hours."
    (item,) = extract_obligations_by_rule(text)
    assert item.actor == "Building operators"
    assert item.text == "Building operators must report incidents within 12 hours."
    assert text[item.char_start : item.char_end] == item.text


def test_a_wrapped_subject_is_not_mistaken_for_a_heading() -> None:
    text = "1. The registrar of\nCompanies Act filings shall keep a dated register."
    (item,) = extract_obligations_by_rule(text)
    assert item.actor.startswith("The registrar of")


@pytest.mark.parametrize(
    "exception",
    [
        "Scheduled evacuation drills are exempt from this reporting requirement.",
        "This requirement shall not apply to vacant buildings.",
        "Planned tests need not be reported.",
    ],
)
def test_an_exception_stays_with_its_obligation(exception: str) -> None:
    duty = "Building operators must report incidents to the board within 12 hours."
    text = f"2. {duty} {exception}"
    (item,) = extract_obligations_by_rule(text)
    assert item.text == f"{duty} {exception}"
    assert item.action.endswith("within 12 hours")
    assert text[item.char_start : item.char_end] == item.text


def test_a_following_sentence_that_is_not_an_exception_stays_separate() -> None:
    text = "Operators must keep a log. Operators must not exempt any building from the log."
    items = extract_obligations_by_rule(text)
    assert [item.text for item in items] == [
        "Operators must keep a log.",
        "Operators must not exempt any building from the log.",
    ]
