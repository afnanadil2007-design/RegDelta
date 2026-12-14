"""Suggest metadata from a document's own cover block.

A suggestion pre-fills the review form and is never stored until a person confirms it.
Only explicit labels, unambiguous dates and the lines directly above a labelled cover
block are read. Anything else stays blank: a wrong date changes which documents apply.

One line may carry several labels ("Reference: X. Issued D. Effective D."). A label
in the middle of a line counts only after a separator, and only with a colon or a
value of the right shape, so ordinary prose is not read as a field.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Literal

from app.ai.extraction.citations import find_references

_DATE_LABELS = ("issue_date", "effective_from")
_LABELS: tuple[tuple[str, str], ...] = (
    # Longer phrases first, so "issued by" is not read as "issued".
    ("regulator", r"issued by|issuing authority|issuer|regulator"),
    ("issue_date", r"date of issue|date issued|issue date|issued on|issued"),
    ("effective_from", r"effective date|effective from|in force from|effective"),
    (
        "circular_number",
        r"circular (?:number|no\.?)|reference (?:number|no\.?)|reference|ref\.? no\.?",
    ),
    ("version", r"version"),
    ("organization", r"organi[sz]ation|company"),
    ("title", r"subject|title|sub"),
    ("scope", r"scope|applicability"),
    ("department", r"department"),
)
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
_DATE = (
    rf"\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH},?\s+\d{{4}}|"
    rf"{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}|\d{{1,2}}[./]\d{{1,2}}[./]\d{{4}}"
)
_LABEL = re.compile(
    r"(?<![\w-])(?:"
    + "|".join(f"(?P<{field}>(?:{pattern}))" for field, pattern in _LABELS)
    + r")(?![\w-])(?P<colon>[ \t]*:)?",
    re.IGNORECASE,
)
# What may stand before a label that does not begin its line.
_SEPARATOR = re.compile(r"(?:[.;,|\u2013\u2014][ \t]*|[ \t]{2,}|\t|(?<=\d{4})[ \t]+)$")
_VERSION_NUMBER = r"v?\d+(?:\.\d+)*"
_DATE_LABEL_WORDS = "|".join(pattern for field, pattern in _LABELS if field in _DATE_LABELS)
# A date or version ends here, so what follows on the line is not part of it.
_END = (
    r"(?=[ \t]*(?:[.;|\u2013\u2014]|$)|[ \t]{2,}|\t"
    rf"|,?[ \t]+(?:{_DATE_LABEL_WORDS})\b)"
)
_TYPED = {
    field: re.compile(rf"[ \t]*(?P<value>{shape}){_END}", re.IGNORECASE)
    for field, shape in (
        ("issue_date", _DATE),
        ("effective_from", _DATE),
        ("version", _VERSION_NUMBER),
    )
}
# At the start of a line, a reference label may be followed directly by an identifier.
_IDENTIFIER_AHEAD = re.compile(r"[ \t]+(?=\S*\d)\S*/")
_DATED = re.compile(rf"^(?P<number>.*\d.*?),?[ \t]+dated[ \t:]+(?P<date>{_DATE})$", re.IGNORECASE)
_PARTIAL_DATE = (
    rf"(?:[ \t]+(?:\d{{1,2}}(?:st|nd|rd|th)?(?:[ \t]+{_MONTH},?)?"
    rf"|{_MONTH}(?:[ \t]+\d{{1,2}}(?:st|nd|rd|th)?,?)?))?"
)
# A line that stops between a date label and the end of its date.
_DANGLING_DATE = re.compile(
    rf"(?:^|[.;|:][ \t]*|[ \t]{{2,}}|\t)(?:{_DATE_LABEL_WORDS}){_PARTIAL_DATE}[ \t]*:?[ \t]*$",
    re.IGNORECASE,
)
_DATE_CONTINUES = re.compile(
    rf"^[ \t]*(?:\d{{4}}|\d{{1,2}}[./]\d|\d{{1,2}}(?:st|nd|rd|th)?[ \t]+{_MONTH}|{_MONTH}\b)",
    re.IGNORECASE,
)
# Words of a sentence about a document. Its dates and reference belong to that sentence.
_PROSE = re.compile(
    r"\b(?:this|these|which|hereby|vide|refers?|referred|modif(?:y|ies|ied|ying)|"
    r"amend(?:s|ed|ing)?|supersed(?:e|es|ed|ing)|replac(?:e|es|ed|ing)|rescind(?:s|ed|ing)?|"
    r"withdraw(?:s|n|ing)?|read with|in continuation|earlier|previous)\b",
    re.IGNORECASE,
)
# The cover block ends where numbered clauses begin.
_FIRST_CLAUSE = re.compile(r"^[ \t]*(?:1|1\.0|\(1\))[.)]?[ \t]+\S")
_BANNER = re.compile(r"\||synthetic|not a real|confidential|internal use only|^circular$", re.I)
_SCOPE = re.compile(r"\bThis\b[^.]{0,80}?\bappl(?:ies|y) to\b[^.]{3,400}\.")
_COVER_LINES = 40
_FIELDS = {
    "circular": (
        "title",
        "regulator",
        "circular_number",
        "issue_date",
        "effective_from",
        "scope",
        "department",
    ),
    "policy": ("title", "organization", "version", "effective_from", "scope", "department"),
}


def _date(value: str) -> str | None:
    """ISO form of a date that can only be read one way."""
    text = value.strip().rstrip(".")
    if not re.fullmatch(_DATE, text, re.IGNORECASE):
        return None
    if numeric := re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./](\d{4})", text):
        day, month, year = (int(part) for part in numeric.groups())
        # 03/04 could be either order.
        if day <= 12 and day != month:
            return None
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None
    cleaned = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", text).replace(",", "").replace(".", "")
    cleaned = re.sub(r"\bSept\b", "Sep", cleaned, flags=re.IGNORECASE)
    for pattern in ("%Y-%m-%d", "%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(cleaned, pattern).date().isoformat()
        except ValueError:
            continue
    return None


def _cover(page: str) -> list[str]:
    lines: list[str] = []
    for line in page.splitlines()[:_COVER_LINES]:
        previous = lines[-1] if lines else ""
        # Checked first: a wrapped "1 December 2026" looks like a numbered clause.
        if _DANGLING_DATE.search(previous) and _DATE_CONTINUES.match(line):
            lines[-1] = f"{previous.rstrip()} {line.strip()}"
            continue
        if _FIRST_CLAUSE.match(line):
            break
        if previous.endswith(("/", "-")) and _LABEL.search(previous) and line[:1].isalnum():
            lines[-1] = previous + line.strip()
        else:
            lines.append(line)
    return lines


def _is_label(line: str, match: re.Match[str]) -> bool:
    """Whether this use of a label word introduces a field."""
    before, after = line[: match.start()], line[match.end() :]
    leading = not before.strip()
    if not leading and not _SEPARATOR.search(before):
        return False
    if match.group("colon"):
        return True
    field = _field(match)
    if (typed := _TYPED.get(field)) and typed.match(after) and after[:1] in (" ", "\t"):
        return True
    if leading and field == "circular_number" and _IDENTIFIER_AHEAD.match(after):
        return True
    # At the start of a line a column gap, a tab or nothing may follow the label.
    return leading and bool(re.match(r"(?:[ \t]{2,}|[ \t]*\t|[ \t]*$)", after))


def _field(match: re.Match[str]) -> str:
    return next(name for name, _ in _LABELS if match.group(name))


def _segments(line: str) -> tuple[str, list[tuple[str, str]]]:
    """Text before the first label, then each labelled field with its value."""
    labels = [match for match in _LABEL.finditer(line) if _is_label(line, match)]
    if not labels:
        return "", []
    prefix = line[: labels[0].start()].strip()
    # A title may share its line with several labels. One label after prose is prose.
    if prefix and (len(labels) < 2 or prefix.endswith(",") or _PROSE.search(prefix)):
        return "", []
    found: list[tuple[str, str]] = []
    ends = [match.start() for match in labels[1:]] + [len(line)]
    for match, stop in zip(labels, ends, strict=True):
        field = _field(match)
        typed = _TYPED.get(field)
        if typed and (shaped := typed.match(line, match.end())):
            value = shaped.group("value")
        else:
            value = line[match.end() : stop].strip(" \t;,|\u2013\u2014")
        if field == "circular_number":
            value = value.rstrip(" .")
        found.append((field, value))
    return prefix, found


def _labelled(lines: list[str]) -> tuple[dict[str, set[str]], int | None, str]:
    """Values by field, the index of the first labelled cover line, and its leading text."""
    found: dict[str, set[str]] = {}
    first: int | None = None
    heading = ""
    for index, line in enumerate(lines):
        previous = lines[index - 1].rstrip() if index else ""
        if previous.endswith(",") and _PROSE.search(previous):
            continue
        prefix, fields = _segments(line)
        for field, value in fields:
            if not value and len(fields) == 1:
                value = next((later.strip() for later in lines[index + 1 :] if later.strip()), "")
            if field == "circular_number" and (dated := _DATED.match(value)):
                value = dated.group("number")
                if issued := _date(dated.group("date")):
                    found.setdefault("issue_date", set()).add(issued)
            if field in _DATE_LABELS:
                value = _date(value) or ""
            if not value or not value.isprintable():
                continue
            found.setdefault(field, set()).add(" ".join(value.split()))
            if field in (*_DATE_LABELS, "circular_number", "version") and first is None:
                first, heading = index, prefix.rstrip(" .;,|")
    return found, first, heading


def suggest_metadata(page: str, kind: Literal["circular", "policy"]) -> dict[str, str]:
    """Candidate metadata from the first page. Two different values suggest nothing."""
    lines = _cover(page)
    found, first, heading = _labelled(lines)
    values = {field: next(iter(seen)) for field, seen in found.items() if len(seen) == 1}

    number = values.get("circular_number", "")
    if number and not (any(ch.isdigit() for ch in number) and len(number) <= 255):
        del values["circular_number"]
    if "circular_number" not in values:
        own = "\n".join(line for line in lines[:8] if not _PROSE.search(line))
        references = {ref.normalised: ref.raw for ref in find_references(own)}
        if len(references) == 1:
            values["circular_number"] = next(iter(references.values()))

    if "title" not in found and heading and not _BANNER.search(heading):
        values["title"] = heading
    elif "title" not in found and first is not None:
        above = [
            " ".join(line.split())
            for line in lines[:first]
            if line.strip() and not _BANNER.search(line.strip())
        ]
        above = [
            line
            for line in above
            if len(line) <= 150 and not line.endswith((".", ",", ":")) and not find_references(line)
        ]
        if above:
            values["title"] = above[-1]
        if len(above) > 1:
            issuer = "regulator" if kind == "circular" else "organization"
            values.setdefault(issuer, above[-2])

    if "scope" not in values and (sentence := _SCOPE.search(" ".join(" ".join(lines).split()))):
        values["scope"] = sentence.group()

    limits = {"title": 255, "regulator": 120, "organization": 160, "scope": 500, "version": 32}
    return {
        field: values[field]
        for field in _FIELDS[kind]
        if field in values and len(values[field]) <= limits.get(field, 255)
    }
