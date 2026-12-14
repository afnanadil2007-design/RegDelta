"""Quote the time limits and conditions an obligation states, for display.

Every phrase returned is an exact substring of the obligation. A retention period
is kept apart from a deadline: "keep for 18 months" is not something to do by then.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.ai.verification.grounding import PLAIN_CHARACTERS, quantity_matches

_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
# Words that lead into a quantity, and so say what the quantity is for.
_LIMIT = re.compile(
    r"\b(?:within|no later than|not later than|not more than|by the end of|"
    r"(?:at least )?(?:once )?(?:in )?every)\s*$",
    re.I,
)
_HELD = re.compile(
    r"\b(?:for(?: a)?(?: minimum)?(?: period)?(?: of)?(?: at least| not less than)?|"
    r"for at least)\s*$",
    re.I,
)
_RETAINS = re.compile(r"\b(?:retain|preserve|store|archive|maintain|keep)\w*\b", re.I)
_UNTIL = re.compile(
    r"\s+(?:after|of|from|following|since|before|upon)\b[^.;,()]*?"
    r"(?=\s*(?:[.;,()]|$|\bexcept\b|\bunless\b|\bwhich\b|\bbut\b|\bwhile\b|"
    r"\band (?:shall|must)\b))",
    re.I,
)
# A date or T+n deadline carries no unit for quantity_matches to find.
_DATED = re.compile(
    rf"\b(?:no later than|on or before|by)\s+(?:\d{{4}}-\d{{2}}-\d{{2}}|"
    rf"\d{{1,2}}\s+(?:{_MONTHS})\s+\d{{4}}|T\s?\+\s?\d+(?:\s+(?:working\s+|business\s+)?days?)?)",
    re.I,
)
# An adverb of frequency; "daily records" names a thing and is not one.
_CADENCE = re.compile(
    r"\b(?:hourly|daily|weekly|fortnightly|monthly|quarterly|annually|yearly)\b"
    r"(?=\s*(?:[.;,]|$|\bor\b|\bafter\b|\bbefore\b|\bby\b|\band (?:shall|must)\b))",
    re.I,
)
_EXCEPTION = re.compile(
    r"\b(?:except|unless|excluding|only if|provided that|other than|exempt(?:ed)?|need not|"
    r"(?:do|does|shall|will) not apply|(?:is|are) not required)\b[^.;]*",
    re.I,
)
_NEXT_SENTENCE = re.compile(r"(?<=[.;])\s+(?=[A-Z])")
_PRECONDITION = re.compile(r"^(?:where|if|when|whenever|in case|in the event)\b[^,]+(?=,)", re.I)


@dataclass(frozen=True)
class Timing:
    deadline: list[str]
    retention: list[str]
    condition: list[str]


def stated_timing(obligation: str) -> Timing:
    # One character for one, so a match's offsets are offsets into the original.
    flat = re.sub(r"\s", " ", obligation.translate(PLAIN_CHARACTERS))

    def quoted(start: int, end: int) -> str:
        return obligation[start:end].rstrip(" .;")

    # A later sentence that carves something out is a condition, quoted whole, and any
    # figure in it limits the exception rather than the duty.
    starts = [0, *(match.end() for match in _NEXT_SENTENCE.finditer(flat))]
    later = zip(starts, [*starts[1:], len(flat)], strict=True)
    exceptions = [
        (start, end) for start, end in later if start and _EXCEPTION.search(flat, start, end)
    ]
    duty = flat[: exceptions[0][0]] if exceptions else flat

    deadline = [match.span() for match in _DATED.finditer(duty)]
    retention = []
    retains = bool(_RETAINS.search(duty))
    for *_, start, end in quantity_matches(duty):
        if any(first <= start < last for first, last in deadline):
            continue
        anchor = _UNTIL.match(flat, end)
        last = anchor.end() if anchor else end
        if held := retains and _HELD.search(flat[:start]):
            retention.append((held.start(), last))
        elif limit := _LIMIT.search(flat[:start]):
            deadline.append((limit.start(), last))
    for match in _CADENCE.finditer(duty):
        if not any(first <= match.start() < last for first, last in deadline + retention):
            deadline.append(match.span())
    conditions = [m.span() for m in (_PRECONDITION.search(duty), _EXCEPTION.search(duty)) if m]
    conditions += exceptions
    return Timing(
        [quoted(*span) for span in sorted(deadline)],
        [quoted(*span) for span in retention],
        [quoted(*span) for span in conditions],
    )
