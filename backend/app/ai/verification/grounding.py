"""Layer-1 groundedness: a programmatic check that a judgement's quotes exist.

The judge quotes; this module re-locates both quotes in the source text and
converts them to offsets. A quote that cannot be found means the model cited
something the document does not say, so the finding is marked FAILED, never
stored with a guessed offset.

A located quote shows the quoted text exists. It does not show that the
impact or the rationale follows from it: that needs a person reading the
evidence (evaluation/support_review.py). No model judge of rationales is
implemented; see docs/evaluation.md.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any

from app.ai.extraction.schemas import JudgedImpact
from app.ai.extraction.spans import ResolvedSpan, resolve_span
from app.db.models.enums import ImpactType

_SMALL = dict(
    enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve "
        "thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
    )
)
_TENS = dict(enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2))
_CARDINALS = {word: number for number, word in _SMALL.items()}
_CARDINALS.update({word: number * 10 for number, word in _TENS.items()})
_CARDINALS.update(
    {
        f"{tens} {ones}": ten * 10 + one
        for ten, tens in _TENS.items()
        for one, ones in _SMALL.items()
        if 0 < one < 10
    }
)
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_DIGITS = r"[−-]?\d+(?:[.,]\d+)*"
_WORD_NUMBER = "|".join(key.replace(" ", r"[\s-]") for key in _CARDINALS)
_TYPED_QUANTITY = re.compile(
    rf"(?<!\w)(?P<sign>(?:negative|minus)\s+)?(?P<amount>{_DIGITS}|{_WORD_NUMBER})"
    r"(?:[\s-]+(?P<unit>percent|(?:(?:business|working|calendar)\s+)?"
    r"(?:hour|day|week|month|quarter|year)s?)|[\s-]*(?P<hours>hrs?|h))\b",
    re.IGNORECASE,
)


# A figure that carries a unit is a claim, even straight after "clause" or "section".
_NO_UNIT = (
    r"(?![\s-]*(?:%|percent\b|(?:(?:business|working|calendar)\s+)?"
    r"(?:hour|day|week|month|quarter|year)s?\b|hrs?\b|h\b))"
)
# Atomic, so "clause 48 hours" cannot be read as clause 4 followed by "8 hours".
_ITEM = rf"(?>\d+(?:\.\d+)*)(?!\d)(?:\([a-z0-9]{{1,4}}\))*{_NO_UNIT}"
_CLAUSE = re.compile(rf"\b(?:clause|section|paragraph)\s+{_ITEM}", re.I)
# The wider forms are read in narrative only, so no source loses a figure to them.
_CITATION = re.compile(
    r"(?:\b(?:clause|section|paragraph|para|regulation|rule|article|annexure|annex|schedule|"
    r"chapter)(?P<plural>s)?\b\.?|§§?)\s*"
    rf"{_ITEM}(?(plural)(?:\s*(?:,\s*(?:and\s+|or\s+)?|and\s+|or\s+|to\s+|&\s*|[-–]\s*){_ITEM})*)",
    re.I,
)

_MONTHS = (
    "January February March April May June July August September October November December"
).split()
_MONTH_NUMBER = {name[:3]: number for number, name in enumerate(_MONTHS, start=1)}
# Capitalised only: "3 may apply" is not a date.
_MONTH = "(?P<month>" + "|".join(f"{n[:3]}(?:{n[3:]})?" for n in _MONTHS) + "|Sept)"
_DAY = r"(?P<day>\d{1,2})(?:st|nd|rd|th)?"
_FULL_DATES = tuple(
    re.compile(pattern)
    for pattern in (
        rf"\b{_DAY}\s+(?:day\s+of\s+)?{_MONTH}\b\.?,?\s+(?P<year>\d{{4}})\b",
        rf"\b{_MONTH}\b\.?\s+{_DAY},?\s+(?P<year>\d{{4}})\b",
    )
)
_DAY_MONTH = (
    re.compile(rf"\b{_DAY}\s+{_MONTH}\b"),
    re.compile(rf"\b{_MONTH}\b\.?\s+{_DAY}\b{_NO_UNIT}"),
)
_MONTH_YEAR = re.compile(rf"\b{_MONTH}\b\.?,?\s+(?P<year>\d{{4}})\b")

# "fifteen (15) days" states one figure twice; comparisons read the digits.
SPELLED_AND_BRACKETED = re.compile(rf"\b(?:{_WORD_NUMBER})\s*\(\s*({_DIGITS})\s*\)", re.I)


# Narrow and non-breaking spaces and hyphens, which hosted models and PDFs write between a
# figure and its unit.
PLAIN_CHARACTERS = str.maketrans(
    {**dict.fromkeys("\u00a0\u2007\u2009\u202f", " "), **dict.fromkeys("\u2010\u2011", "-")}
)


def reported_quantities(text: str) -> set[str]:
    """Preserve dates, units and qualifiers used in common numerical claims."""
    text = text.translate(PLAIN_CHARACTERS)
    quantities = set(_DATE.findall(text))
    text = _DATE.sub(" ", text)
    text = _CLAUSE.sub(" ", text)

    def typed_quantity(match: re.Match[str]) -> str:
        amount = match["amount"].lower().replace("−", "-")
        value = _CARDINALS.get(" ".join(amount.replace("-", " ").split()), amount)
        unit = "hour" if match["hours"] else " ".join(match["unit"].lower().split())
        unit = unit.removesuffix("s")
        sign = "-" if match["sign"] else ""
        suffix = "%" if unit == "percent" else f" {unit}"
        quantities.add(f"{sign}{value}{suffix}")
        return " "

    remaining = _TYPED_QUANTITY.sub(typed_quantity, text)
    return quantities | {
        re.sub(r"\s+", "", match) for match in re.findall(rf"{_DIGITS}(?:\s*%)?", remaining)
    }


def quantity_matches(text: str) -> list[tuple[str, str, str, int, int]]:
    """(key, value, unit, start, end) for each stated quantity with a unit, in order.

    ``key`` is the same string ``reported_quantities`` produces for that quantity.
    """
    found = []
    for match in _TYPED_QUANTITY.finditer(text):
        amount = match["amount"].lower().replace("−", "-")
        value = str(_CARDINALS.get(" ".join(amount.replace("-", " ").split()), amount))
        unit = "hour" if match["hours"] else " ".join(match["unit"].lower().split())
        unit = unit.removesuffix("s")
        sign = "-" if match["sign"] else ""
        key = f"{sign}{value}%" if unit == "percent" else f"{sign}{value} {unit}"
        found.append((key, f"{sign}{value}", unit, match.start(), match.end()))
    return found


def _iso_dates(text: str) -> str:
    """Rewrite written dates as ISO, so a date is compared whole and not as loose numbers."""

    def iso(match: re.Match[str]) -> str:
        try:
            month = _MONTH_NUMBER[match["month"][:3]]
            return f" {date(int(match['year']), month, int(match['day'])).isoformat()} "
        except ValueError:
            return match[0]

    for pattern in _FULL_DATES:
        text = pattern.sub(iso, text)
    return text


def _without_identifiers(text: str, references: Iterable[str]) -> str:
    """Drop clause and circular identifiers, which name a place and state no quantity."""
    for reference in sorted({item.strip() for item in references if item}, key=len, reverse=True):
        name = re.escape(reference)
        # Distinctive forms only ("B.1", "ABC/2026/08"): a bare "12" could be a figure.
        if "/" in reference or (
            re.search(r"[A-Za-z]", reference) and re.search(r"[.-]", reference)
        ):
            text = re.sub(rf"(?<![\w./-]){name}(?![\w/-]|\.\w)", " ", text, flags=re.I)
        elif "." in reference:
            text = re.sub(rf"[(\[]\s*{name}\s*[)\]]", " ", text)
    return _CITATION.sub(" ", text)


def _without_partial_dates(text: str, known: set[date]) -> str:
    """Drop "1 December" or "December 2026" when it is part of a date the sources hold."""
    days = {(day.month, day.day) for day in known}
    months = {(day.month, day.year) for day in known}

    def day_month(match: re.Match[str]) -> str:
        found = (_MONTH_NUMBER[match["month"][:3]], int(match["day"]))
        return " " if found in days else match[0]

    def month_year(match: re.Match[str]) -> str:
        found = (_MONTH_NUMBER[match["month"][:3]], int(match["year"]))
        return " " if found in months else match[0]

    for pattern in _DAY_MONTH:
        text = pattern.sub(day_month, text)
    text = _MONTH_YEAR.sub(month_year, text)
    if known:
        years = "|".join(sorted({str(day.year) for day in known}))
        text = re.sub(
            rf"\b(?:{years})(?=\s+(?:circular|manual|policy|edition|revision|version)\b)",
            " ",
            text,
        )
    return text


def unsupported_figures(
    prose: str,
    sources: str,
    *,
    references: Iterable[str] = (),
    dates: Iterable[date | str] = (),
) -> set[str]:
    """Figures a narrative states that its sources do not.

    "from 60 to 48 hours" names 60 without its unit, so a bare number is supported when a
    source states that number with a unit. ``references`` and ``dates`` are the clause
    numbers, circular references and document dates the application holds for those sources.
    """
    sources = sources.translate(PLAIN_CHARACTERS)
    known = {str(day) for day in dates if day}
    known |= set(_DATE.findall(_iso_dates(sources)))
    stated = reported_quantities(sources) | known
    # "7 days" is a fair reading of "7 calendar days". Business and working days are not.
    stated |= {figure.replace(" calendar ", " ") for figure in stated}
    values = {value for _, value, *_ in quantity_matches(sources)}

    held: set[date] = set()
    for day in known:
        try:
            held.add(date.fromisoformat(day))
        except ValueError:
            continue
    claims = _without_identifiers(prose.translate(PLAIN_CHARACTERS), references)
    claims = _without_partial_dates(_iso_dates(claims), held)
    return reported_quantities(claims) - stated - values


@dataclass(frozen=True)
class GroundingResult:
    """The outcome of verifying one judged impact."""

    circular_span: ResolvedSpan | None
    clause_span: ResolvedSpan | None
    problem: str | None = None

    @property
    def grounded(self) -> bool:
        return self.problem is None


def verify_judgement(
    judged: JudgedImpact,
    obligation_text: str,
    obligation_char_start: int,
    clause_text: str,
    clause_char_start: int,
) -> GroundingResult:
    """Resolve both quoted spans against their sources.

    ``*_char_start`` are the source's own offsets, so the returned spans are in
    the same coordinate space every other span in the system uses.

    A ``NO_MATCH`` verdict is not required to quote a clause — there is, by
    definition, no clause text supporting it.
    """
    circular_span = None
    if judged.circular_span:
        circular_span = resolve_span(
            judged.circular_span, obligation_text, base_offset=obligation_char_start
        )
        if circular_span is None:
            return GroundingResult(
                None,
                None,
                "circular_span is not a verbatim quote of the obligation",
            )

    clause_span = None
    if judged.impact_type is not ImpactType.NO_MATCH and judged.clause_span:
        clause_span = resolve_span(judged.clause_span, clause_text, base_offset=clause_char_start)
        if clause_span is None:
            return GroundingResult(
                circular_span,
                None,
                "clause_span is not a verbatim quote of the policy clause",
            )

    return GroundingResult(circular_span, clause_span)


def spans_appear_in_context(spans: list[str], retrieved_texts: list[Any]) -> bool:
    """Whether every span text occurs in the retrieved context.

    The stricter half of layer 1: a finding must not only quote the source, it
    must quote something the retriever actually put in front of the model.
    Used by the groundedness evaluation over stored findings.
    """
    haystack = "\n".join(str(text) for text in retrieved_texts)
    return all(span and span in haystack for span in spans)
