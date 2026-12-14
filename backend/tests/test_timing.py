"""Stated deadlines, retention periods and conditions are read from the obligation's own words."""

import pytest

from app.ai.extraction.timing import stated_timing

_CASES = [
    (
        "Wardens shall notify the port officer within 4 hours after confirming a mooring "
        "fault, except during a planned survey announced by the port officer.",
        ["within 4 hours after confirming a mooring fault"],
        [],
        ["except during a planned survey announced by the port officer"],
    ),
    (
        "Wardens shall retain each fault notice for 18 months after the fault is\ncleared.",
        [],
        ["for 18 months after the fault is\ncleared"],
        [],
    ),
    (
        "Clerks shall keep a minimum copy for at least 7 years from the date of closure.",
        [],
        ["for at least 7 years from the date of closure"],
        [],
    ),
    (
        "Where a client is a company, brokers shall file the return no later than 30 days "
        "of the quarter end.",
        ["no later than 30 days of the quarter end"],
        [],
        ["Where a client is a company"],
    ),
    ("Crews shall inspect every exit every 30 days.", ["every 30 days"], [], []),
    ("Desks shall review the access list annually.", ["annually"], [], []),
    ("Desks shall retain daily integrity records for 30 days.", [], ["for 30 days"], []),
    ("Members shall pay the fee by T+1 day.", ["by T+1 day"], [], []),
    (
        "Entities shall file the plan on or before 31 March 2027.",
        ["on or before 31 March 2027"],
        [],
        [],
    ),
    ("Brokers shall suspend trading for 5 days.", [], [], []),
    ("Clerks shall record the decision.", [], [], []),
]


@pytest.mark.parametrize(("text", "deadline", "retention", "condition"), _CASES)
def test_timing_is_quoted_from_the_obligation(text, deadline, retention, condition) -> None:
    found = stated_timing(text)
    assert (found.deadline, found.retention, found.condition) == (deadline, retention, condition)
    assert all(phrase in text for phrase in [*found.deadline, *found.retention, *found.condition])


def test_an_exception_sentence_is_quoted_whole() -> None:
    text = (
        "Operators must report incidents within 12 hours of detection. "
        "Scheduled drills are exempt from this reporting requirement."
    )
    timing = stated_timing(text)
    assert timing.deadline == ["within 12 hours of detection"]
    assert timing.condition == ["Scheduled drills are exempt from this reporting requirement"]
