"""Source-anchored facts for a regulation-to-policy comparison, and checks on model prose.

A located quote shows that text exists, not that a sentence about it is right. This module
reads the few facts that can be read mechanically (who acts, the period and the event it
runs from, cadence, exceptions), states them in the source's own words, and rejects prose
that contradicts them. It is not a legal parser: what it cannot establish it hands to the
analyst as a question.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.ai.verification.grounding import (
    PLAIN_CHARACTERS,
    SPELLED_AND_BRACKETED,
    quantity_matches,
)

_STOP = frozenset(
    """a an and any are as at be been being by can could did do does each even every for from
    further had has have if in into is it its may might more must no nor not of on only or other
    per shall should so such than that the their them then there these they this those to under
    upon was were when where whether which who will with within without would after before also
    all both within during""".split()
)
# Different words for one event or act, so a paraphrase is not read as a different trigger.
_SAME = {
    **dict.fromkeys(("verify", "verified", "verifies", "verifying", "verification"), "confirm"),
    **dict.fromkeys(("confirmation", "confirmed", "confirming", "confirms"), "confirm"),
    **dict.fromkeys(("resolution", "resolved", "resolving", "resolve", "resolves"), "resolv"),
    **dict.fromkeys(("approval", "approved", "approving", "approve", "approves"), "approv"),
    **dict.fromkeys(("reconciliation", "reconciled", "reconciling", "reconcile"), "reconcil"),
    **dict.fromkeys(("detection", "detected", "detecting", "detects"), "detect"),
    **dict.fromkeys(("keep", "keeps", "kept", "retention", "retained", "retaining"), "retain"),
    **dict.fromkeys(("submission", "submitted", "submits", "submitting"), "submit"),
    **dict.fromkeys(("notification", "notified", "notifies", "notifying", "alert"), "notify"),
    **dict.fromkeys(("alerts", "notifications"), "notify"),
    **dict.fromkeys(("failure", "failed", "fails"), "fail"),
    **dict.fromkeys(("completion", "completed", "completes"), "complet"),
    **dict.fromkeys(("occurrence", "occurred", "occurs"), "occur"),
    **dict.fromkeys(("closure", "closed", "closes"), "clos"),
    **dict.fromkeys(("receipt", "received", "receives", "receiving"), "receiv"),
    **dict.fromkeys(("simulated", "simulation", "simulations"), "simulat"),
    **dict.fromkeys(("found", "finds", "finding"), "find"),
    **dict.fromkeys(("informed", "informing", "informs"), "inform"),
    **dict.fromkeys(("discovered", "discovers", "discovery", "discovering"), "discover"),
}
# Words for the event a period runs from. Losing one changes when the clock starts.
_EVENTS = frozenset(
    "confirm resolv approv reconcil detect complet occur clos receiv report submit notify "
    "find inform discover".split()
)
# Words that widen or narrow the subject they follow.
_NARROWS = frozenset(
    """and or of who whose which that in at for with without on under within outside inside
    from near except excluding other only if when where as""".split()
)
_RETAINING = frozenset("retain preserv stor archiv maintain".split())
_VERBS = frozenset(
    """record report send submit notify retain archiv assign obtain maintain review log file
    preserv stor check confirm approv escalat inspect perform monitor include complet provide
    inform destroy reply respond count hold sign attest updat track issu deliver disclos publish
    lodg register reconcil clos return""".split()
)
# Shared so a comparison, a draft and the assessment context agree on what is excused.
EXCEPTION = re.compile(
    r"\b(?:except|unless|excluding|other than|provided that|exempt(?:ed|s)?|excluded|need not|"
    r"(?:do|does|shall|will|would) not (?:apply|require|extend to)|"
    r"(?:is|are) not (?:required|reportable))\b",
    re.I,
)
# These open a condition on the statement around them. The other forms excuse something.
_TRAILING = frozenset({"except", "unless", "excluding", "other than", "provided that"})
# Words that can stand between a modal and its verb.
_NOT_VERBS = frozenset(
    """not be also then only further have been to within no later than at least once every
    a an the of each all minute minutes hour hours day days week weeks month months year years
    business calendar working""".split()
)
# Saying the manual needs no change, in any of the usual ways.
_ENOUGH = re.compile(
    r"\bno (?:\w+ ){0,2}?(?:change|amendment|update|revision|action|edit)s? (?:is |are )?"
    r"(?:needed|required|necessary)\b|\bnothing (?:needs |has )?to (?:change|be changed)\b|"
    r"\b(?:does not|doesn['’]t|do not|don['’]t) (?:need|have) (?:to )?(?:change|updat|amend)\w*|"
    r"\b(?:is|are) (?:already )?(?:stricter|sufficient|adequate|compliant)\b|\bgoes further\b|"
    r"\balready (?:covers?|covered|meets?|met|satisf\w+|compli\w+)\b|"
    r"\b(?:meets|satisfies|covers|complies with) (?:the|this|these|that)\b|"
    r"\bexceeds (?:the|this) (?:frequency )?(?:requirement|obligation)\b",
    re.I,
)
_NOT_ENOUGH = re.compile(
    r"\b(?:not|never)\s+(?:yet |already |fully |entirely )?(?:meet|satisf|cover|compl|stricter|"
    r"sufficient|adequate|compliant|go(?:es)? further|exceed)\w*",
    re.I,
)
_SAYS_UPDATE = re.compile(
    r"\b(?:but|however|needs? (?:to be )?(?:updat|amend|chang)\w*|falls? short)\b", re.I
)
# A question about what we have to do. It is answered from the sources, not by the model.
ACTION_ASKED = re.compile(
    r"\b(?:comply|complying|compliant|in compliance)\b|"
    r"\b(?:we|our|us)\b[^.?!]*\b(?:change|update|amend|revise|add)\b|"
    r"\b(?:change|update|amend|revise|add)\b[^.?!]*\b(?:we|our|us|manual|polic(?:y|ies))\b",
    re.I,
)
_MODAL = re.compile(r"\b(?:shall|must|should|may|will|(?:is|are) required to)\b", re.I)
_MINIMUM = re.compile(r"\b(?:at least|minimum|no less than|not less than|or more often)\b", re.I)
_CADENCE = re.compile(
    r"\b(hourly|daily|weekly|fortnightly|monthly|quarterly|annually|yearly)\b|"
    r"\bevery\s+(hour|day|week|fortnight|month|quarter|year)\b",
    re.I,
)
_CYCLES = ("hourly", "daily", "weekly", "fortnightly", "monthly", "quarterly", "annually")
_CYCLE_WORDS = dict(
    zip(("hour", "day", "week", "fortnight", "month", "quarter", "year"), _CYCLES, strict=True)
)
_ANCHOR = re.compile(
    r"^[\s)\]]*((?:after|of|from|following|since|before|upon)\b[^.;,()]*?)"
    r"(?=\s*(?:[.;,()]|\bexcept\b|\bunless\b|\bwhich\b|\bbut\b|\bwhile\b|$))",
    re.I,
)
_POST = re.compile(r"\bpost[\s‐‑-]?[a-z]+", re.I)
_ABSENCE = re.compile(
    r"\b(?:no|none|nothing|lacks?|lacking|missing|omits?|omitted|absent|without)\b|"
    r"\b(?:does|do|did) not (?:require|include|mention|contain|address|cover|capture|state|"
    r"provide|record|specify)\b|\bonly (?:mandates|requires|covers|addresses|contains)\b|"
    r"\bnot (?:covered|addressed|required|captured|included)\b",
    re.I,
)
_HARMLESS = re.compile(
    r"\b(?:no|not) (?:later|more|less|fewer|earlier|longer) than\b|"
    r"\bno (?:\w+ )?(?:change|amendment|update|edit)s?\b",
    re.I,
)
_ABOUT_POLICY = re.compile(
    r"\b(?:manual|polic(?:y|ies)|clause|provision|procedure|control|exception)s?\b", re.I
)
_BOUNDED = re.compile(r"\b(?:reviewed|retrieved|supplied|passages?|excerpts?|cited)\b", re.I)
_CONCLUSION = re.compile(
    r"\bnon[\s‐‑-]?complian\w*|\bin breach\b|\bbreach(?:es|ed|ing)?\b|\bunlawful\b|"
    r"\billegal\b|\bviolat(?:es|ing) (?:the|this|these)\b|\bnot compliant\b",
    re.I,
)
_SHORTFALL = re.compile(r"\b(?:discrepanc\w+|shortfall|falls? short|mismatch\w*)\b", re.I)
# Wording that asks for a change, and wording that says none is needed.
CHANGE_ASKED = re.compile(
    r"\b(?:comply|complying|compliance|change[sd]?|update|amend|revise|we (?:must|need|have to))\b",
    re.I,
)
_PROPOSES = re.compile(
    r"\b(?:add|update|amend|revise|change|introduce|include|requires?d?|needs? to|must|should)\b",
    re.I,
)
_KEEPS = re.compile(
    r"\b(?:already|stricter|more (?:often|frequent\w*)|exceeds?|meets?|no change|sooner|longer|"
    r"covered|sufficient)\b",
    re.I,
)
# A numbered clause title on its own line, which would otherwise run into its first sentence.
# A line ending on a joining word is a wrapped sentence, not a title.
CLAUSE_TITLE = re.compile(
    r"(?m)^\d{1,3}\.\s+(?![^\n]*\b(?:shall|must|should|may|will)\b)"
    r"(?![^\n]*\b(?:of|the|and|or|to|a|an|for|in|on|by|with)[ \t]*\n)"
    r"[A-Z][^.\n]{0,58}\n(?=[A-Z])"
)
# "check" hedges only as a verb; a duty may be about a check.
_HEDGE = re.compile(
    r"\b(?:confirm|(?:to|should|must) (?:check|verify)|unclear|whether|assum\w+|if)\b", re.I
)
_SATISFIED = re.compile(
    r"\b(?:satisf\w+|already (?:covered|met)|is covered|are covered|meets|meeting|fulfil\w*|"
    r"compliant|exceed(?:s|ing)? the (?:frequency )?requirement|(?:is|are) met|"
    r"(?:matches|matching) the (?:obligation|requirement)|equivalent|identical|mirrors|"
    r"same (?:exception|exemption)|aligns? with|already (?:contains?|includes?))\b",
    re.I,
)


def plain(text: str) -> str:
    """One line, ordinary spaces and hyphens, without a leading list number."""
    text = text.translate(PLAIN_CHARACTERS)
    return re.sub(r"^\d{1,3}[.)]\s+", "", " ".join(text.split()))


def sentences(text: str) -> list[str]:
    parts = re.split(r'(?<=[.;?!])\s+(?=[A-Z0-9“"(])', " ".join(text.split()))
    merged: list[str] = []
    for part in parts:
        if merged and re.fullmatch(r"(?:\d{1,3}|No|Yes)[.)]?", merged[-1]):
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return [plain(part) for part in merged if plain(part)]


def _stem(word: str) -> str:
    if word in _SAME:
        return _SAME[word]
    for suffix, replacement in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3 and not word.endswith("ss"):
            word = word[: -len(suffix)] + replacement
            if suffix in ("ing", "ed") and re.search(r"([bdgmnprt])\1$", word):
                word = word[:-1]
            break
    word = word[:-1] if word.endswith("e") and len(word) > 4 else word
    return _SAME.get(word, word)


def stems(text: str) -> set[str]:
    return {_stem(word) for word in re.findall(r"[a-z]+", text.lower()) if word not in _STOP} - {""}


@dataclass(frozen=True)
class Period:
    key: str
    value: str
    unit: str
    text: str
    anchor: str
    before: str


def periods(text: str) -> list[Period]:
    text = plain(text)
    found = []
    for key, value, unit, start, end in quantity_matches(text):
        match = _ANCHOR.match(text[end:])
        found.append(
            Period(
                key,
                value,
                unit,
                text[start:end],
                match[1].strip() if match else "",
                text[max(0, start - 30) : start].lower(),
            )
        )
    return found


def _cycle(text: str) -> str | None:
    match = _CADENCE.search(text)
    if not match:
        return None
    word = match[1].lower() if match[1] else _CYCLE_WORDS[match[2].lower()]
    return "annually" if word == "yearly" else word


def _exception(sentence: str) -> str:
    """The words that say what is excused. "Drills are exempt" names it before the keyword."""
    match = EXCEPTION.search(sentence)
    if not match:
        return ""
    trailing = match.group().casefold() in _TRAILING
    return sentence[match.start() if trailing else 0 :].rstrip(" .;")


def _is_exemption(sentence: str) -> bool:
    """A sentence that only excuses something, not a duty with a carve-out in it."""
    match = EXCEPTION.search(sentence)
    if not match or match.group().casefold() in _TRAILING:
        return False
    return not _MODAL.search(sentence[: match.start()])


def _exceptions_for(duty: str, context: str) -> list[str]:
    """The sentences that excuse something from this duty, not from its neighbours."""
    parts, own_parts = sentences(context), sentences(duty)
    found = [s for s in own_parts if EXCEPTION.search(s)]
    start = next((i for i, s in enumerate(parts) if own_parts and s == own_parts[0]), None)
    if start is not None:
        for following in parts[start + len(own_parts) :]:
            if not _is_exemption(following):
                break
            found.append(following)
    if not found and sum(1 for s in parts if not _is_exemption(s) and _MODAL.search(s)) <= 1:
        found = [s for s in parts if EXCEPTION.search(s)]
    return list(dict.fromkeys(found))


def _excused(sentence: str) -> str:
    """The thing an exception sentence lets off."""
    match = EXCEPTION.search(sentence)
    if not match:
        return ""
    word = match.group().casefold()
    if word in _TRAILING:
        return sentence[match.end() :]
    if "apply" in word or "extend" in word:
        return re.sub(r"^\W*to\b", "", sentence[match.end() :])
    return re.sub(r"\s+(?:is|are|need)\s*$", "", sentence[: match.start()])


def _scope(exception: str) -> set[str]:
    words = stems(exception) - {"except", "exempt", "apply", "requir", "requirement"}
    return {"simulat" if word in {"exercis", "test", "drill"} else word for word in words}


def _actor(sentence: str) -> tuple[str, bool]:
    """(named subject, clause names nobody). ('', False) when the sentence does not say."""
    sentence = re.sub(r"^(?:when|if|where|upon|before|after)\b[^,]*,\s*", "", sentence, flags=re.I)
    modal = _MODAL.search(sentence)
    words = (sentence[: modal.start()] if modal else sentence).split()
    if not modal:
        for index, word in enumerate(words):
            token = word.lower().strip(".,;:")
            # A plural or third-person first word is a subject; a bare verb there is an order.
            if _stem(token) in _VERBS and (index > 0 or not token.endswith("s")):
                words = words[:index]
                break
        else:
            return "", False
        if not words:
            return "", True
    subject = re.sub(r"^(?:the|a|an|all|each|every)\s+", "", " ".join(words), flags=re.I).strip()
    if not subject or len(subject.split()) > 5:
        return "", False
    head = _stem(subject.split()[-1].lower())
    # "Retention of footage" and "Reporting of faults" name an activity, not a party.
    if " of " in subject and _stem(subject.split()[0].lower()) in _EVENTS | _RETAINING:
        return "", False
    if head in {"notify", "record", "report", "requirement", "register", "log", "it", "this"}:
        return "", False
    return subject, False


def _head(actor: str) -> str:
    return _stem(actor.split()[-1].lower()) if actor else ""


@dataclass(frozen=True)
class Facts:
    duty: str
    context: str
    policy: str
    clause: str
    duty_actor: str
    policy_actor: str
    exceptions: tuple[str, ...]
    notes: tuple[str, ...]
    unsettled: bool
    weaker: bool
    stricter: bool
    prior: tuple[str, ...] = ()

    def sources(self) -> tuple[str, ...]:
        return (self.context, self.policy, *self.exceptions, *self.prior)

    def changed_from(self) -> list[str]:
        """Earlier provisions whose stated periods differ from today's."""
        now = [period.key for period in periods(self.duty)]
        return [text for text in self.prior if [p.key for p in periods(text)] != now]


def load_facts(stored: dict) -> Facts:
    return Facts(
        **{
            **stored,
            "exceptions": tuple(stored["exceptions"]),
            "notes": tuple(stored["notes"]),
            "prior": tuple(stored.get("prior", ())),
        }
    )


def _policy_sentence(duty: str, clauses: Iterable[str]) -> str:
    wanted = stems(duty)
    options = [s for text in clauses for s in sentences(text) if not _is_exemption(s)]
    return max(options, key=lambda s: len(stems(s) & wanted), default="")


def _action(sentence: str) -> str:
    """The verb a sentence's limit applies to, or '' when it cannot be told."""
    modal = _MODAL.search(sentence)
    if modal:
        tail = re.sub(r",[^,]*,", " ", sentence[modal.end() :].lower())
        for word in re.findall(r"[a-z]+", tail):
            adverb = word.endswith("ly") and word not in {"reply", "comply", "apply", "supply"}
            if word not in _NOT_VERBS and not adverb:
                return _stem(word)
        return ""
    passive = re.search(r"\b(?:is|are|been)\s+([a-z]+(?:ed|pt|ent))\b", sentence, re.I)
    if passive:
        return _stem(passive[1].lower())
    for index, word in enumerate(re.findall(r"[a-z]+", sentence.lower())):
        # A bare verb in first place is an order; "Records" there is a subject.
        if (verb := _stem(word)) in _VERBS | _RETAINING and (index or not word.endswith("s")):
            return verb
    return ""


def _rule(sentence: str) -> str:
    """The sentence without what it excuses."""
    text = " ".join(s for s in sentences(sentence) if not _is_exemption(s)) or plain(sentence)
    match = EXCEPTION.search(text)
    if match and match.start() and match.group().casefold() in _TRAILING:
        return text[: match.start()]
    return text


def _figures(sentence: str) -> str:
    """The rule of a sentence, written so its figure can be read."""
    # Bold markers in a manual would otherwise sit between a figure and "within".
    return SPELLED_AND_BRACKETED.sub(r"\1", _rule(sentence).replace("*", ""))


# "every 10 years for low risk, every 8 years for medium risk" sets one figure per case.
_LISTED = re.compile(r"\s*[;,]\s*(?:and\s+)?(?=(?:every|within|for)\b)", re.I)


def _matching_case(duty: str, policy: str) -> str:
    """The manual's figure for the case the duty names, when its sentence lists several."""
    parts = _LISTED.split(policy)
    if len(parts) < 2 or any(len(periods(part)) != 1 for part in parts):
        return policy
    wanted = plain(duty).casefold()
    named = [
        part for part in parts if " ".join(re.findall(r"[a-z]+", part.casefold())[-2:]) in wanted
    ]
    return named[0] if len(named) == 1 else policy


def _negated(sentence: str) -> bool:
    text = re.sub(
        r"\b(?:no|not) (?:later|more|less|longer|fewer|earlier) than\b", " ", sentence, flags=re.I
    )
    return bool(re.search(r"\b(?:no|not|never)\b", text, re.I))


def _limit(sentence: str, period: Period) -> str:
    """What a figure limits: a deadline, an interval, a time to keep something, or a maximum."""
    lead = r"(?:\s+(?:a\s+(?:minimum\s+)?period\s+of|of))?\s*(?:[a-z-]+\s*\(\s*)?$"
    before = period.before
    deadline = (
        r"(?:\bwithin(?:\s+(?:no|not)\s+(?:more|longer)\s+than)?|\b(?:no|not)\s+later\s+than)"
    )
    if re.search(deadline + lead, before):
        return "deadline"
    ceiling = r"\b(?:(?:no|not) (?:more|longer) than|up to|at most|maximum|exceed\w*)\b"
    if re.search(ceiling, before):
        return "" if "every" in before else "maximum"
    if re.search(r"\bevery" + lead, before):
        return "cycle"
    keeps = r"(?:\bfor|\bat least|\bminimum(?: period)? of|\b(?:no|not) less than)"
    if _action(sentence) in _RETAINING and re.search(keeps + lead, before):
        return "keep"
    return ""


def direction(duty: str, policy: str) -> str:
    """How the manual's figure compares: weaker, stricter, same, unclear or unrelated.

    A direction is claimed only where both sentences set the same kind of limit on the same
    action. '' means there are not two single figures to compare.
    """
    ours, theirs = _figures(duty), _figures(policy)
    mine, yours = _action(ours), _action(theirs)
    theirs = _matching_case(ours, theirs)
    required, current = periods(ours), periods(theirs)
    if len(required) != 1 or len(current) != 1:
        return ""
    need, have = required[0], current[0]
    if not yours and mine in stems(theirs):
        yours = mine
    if not mine or not yours or (mine != yours and not {mine, yours} <= _RETAINING):
        return "unrelated"
    # "7 calendar days" and "7 days" are one unit; business and working days are not.
    units = need.unit.removeprefix("calendar "), have.unit.removeprefix("calendar ")
    if units[0] != units[1] or _negated(ours) or _negated(theirs):
        same = need.key == have.key and _negated(ours) == _negated(theirs)
        return "same" if same else "unclear"
    try:
        a, b = float(need.value), float(have.value)
    except ValueError:
        return "unclear"
    kind, other = _limit(ours, need), _limit(theirs, have)
    if a == b:
        return "same" if kind == other else "unclear"
    if kind == other == "deadline":
        return "weaker" if b > a else "stricter"
    if kind == other == "cycle":
        # Without "at least" the caller asks whether a shorter cycle really meets it.
        return "weaker" if b > a else "stricter"
    if kind == other == "keep":
        return "weaker" if b < a else "stricter"
    if kind == "maximum" and other in ("maximum", "keep"):
        if b > a:
            return "weaker"
        return "stricter" if other == "maximum" else "unclear"
    if kind == "keep" and other == "maximum" and b < a:
        return "weaker"
    return "unclear"


def _clause_label(number: str) -> str:
    return (
        f"manual clause {number}" if number and not re.match(r"^[phr]\d", number) else "the manual"
    )


def _unlisted(duty: str, clauses: str) -> list[str]:
    """Items of a “shall include” list that the manual's own list never mentions."""
    wanted = re.search(r"\b(?:include|contain)s?\s+(.+?)\.?$", plain(duty))
    listing = [s for s in sentences(clauses) if re.search(r"\b(?:include|contain)s?\b", s)]
    if not wanted or not listing:
        return []
    items = [i for i in re.split(r",\s*(?:and\s+)?", wanted[1]) if i]
    if len(items) < 3:
        return []
    theirs = stems(" ".join(listing))
    filler = stems("relevant known whether any necessary involved applicable")
    return [item for item in items if (words := stems(item) - filler) and not words & theirs]


def compare(
    duty: str,
    context: str,
    policy: list[tuple[str, str]],
    pool: list[tuple[str, str]] | None = None,
) -> tuple[Facts, list[int]]:
    """Facts for one duty against its cited clauses.

    ``policy`` and ``pool`` are (clause number, clause text). The second result indexes the
    pool clauses whose exception bears on this duty and therefore belong in the evidence.
    """
    duty, context = plain(duty), plain(CLAUSE_TITLE.sub("", context))
    policy = [(number, CLAUSE_TITLE.sub("", text)) for number, text in policy]
    pool = None if pool is None else [(n, CLAUSE_TITLE.sub("", text)) for n, text in pool]
    sentence = _policy_sentence(duty, [text for _, text in policy])
    clause = next(
        (_clause_label(number) for number, text in policy if sentence in plain(text)),
        "the manual" if policy else "",
    )
    wanted = stems(context)
    excusing = _exceptions_for(duty, context)
    duty_exception = " ".join(_exception(s) for s in excusing)
    modal = _MODAL.search(duty)
    action = next(
        (
            _stem(word)
            for word in re.findall(r"[a-z]+", duty[modal.end() if modal else 0 :].lower())
            if _stem(word) in _VERBS | _RETAINING
        ),
        "",
    )
    # The manual clause's own carve-out travels with the sentence being compared.
    home = next((text for _, text in policy if sentence and sentence in plain(text)), "")
    exceptions: list[str] = _exceptions_for(sentence, home) if sentence else []
    attached: list[int] = []
    for index, (_, text) in enumerate(pool if pool is not None else policy):
        for candidate in sentences(text):
            if not EXCEPTION.search(candidate):
                continue
            shared = (stems(candidate) & wanted) - {"schedul", "requir", "apply", "requirement"}
            if len(shared) >= 2 and (duty_exception or action in stems(candidate)):
                exceptions.append(candidate)
                attached.append(index)
    notes: list[str] = []
    unsettled = weaker = stricter = False
    duty_actor = _actor(duty)[0]
    policy_actor, unnamed = _actor(sentence) if sentence else ("", False)
    # Without "shall", _actor stops at the first word that can be a verb, which cuts
    # "Cold store operators test" down to "Cold". The circular's whole actor opening the
    # manual's sentence is the same actor when a verb follows it: after a plural actor
    # that is any word not joining or narrowing it (no preposition or participle),
    # otherwise a known verb.
    duty_verb = re.search(rf"(?:{_MODAL.pattern})\s+(\w+)", duty, _MODAL.flags)
    named = duty_actor and re.match(
        rf"(?:\d+[.)]\s*)?(?:(?:the|a|an|all|each|every)\s+)?{re.escape(duty_actor)}\s+(\w+)",
        sentence,
        re.I,
    )
    own = {_stem(duty_verb[1].lower())} if duty_verb else set()
    following = named[1].lower() if named else ""
    narrows = following in _NARROWS or following.endswith(("ed", "ing"))
    verb = duty_actor.lower().endswith("s") or _stem(following) in _VERBS | _RETAINING | own
    if named and verb and not narrows:
        policy_actor, unnamed = duty_actor, False
    if duty_actor and policy_actor and _head(duty_actor) != _head(policy_actor):
        if _head(duty_actor) not in stems(policy_actor):
            unsettled = True
            notes.append(
                f"The circular names “{duty_actor}” and the manual names “{policy_actor}”; "
                "confirm who performs this duty."
            )
    elif duty_actor and unnamed:
        unsettled = True
        notes.append("The manual does not say who is responsible; confirm the assignment owner.")
    ours, theirs = _cycle(duty), _cycle(sentence)
    if ours and theirs and ours != theirs:
        if not _MINIMUM.search(duty):
            unsettled = True
            notes.append(
                f"The circular says “{ours}” and the manual says “{theirs}”. The circular does "
                "not say “at least”, so confirm that the manual's cycle meets it."
            )
        elif ours in _CYCLES and theirs in _CYCLES:
            weaker = _CYCLES.index(theirs) > _CYCLES.index(ours)
    verdict = direction(duty, sentence) if sentence else ""
    required = periods(_figures(duty))
    current = periods(_matching_case(_figures(duty), _figures(sentence))) if sentence else []
    if len(required) == 1 and len(current) == 1:
        need, have = required[0], current[0]
        start, end = stems(need.anchor) & _EVENTS, stems(have.anchor) & _EVENTS
        if start and end and start != end:
            # Counted from different events, neither figure is known to be the stricter one.
            verdict = ""
            unsettled = True
            notes.append(
                f"The circular counts {need.text} “{need.anchor}” and the manual counts "
                f"{have.text} “{have.anchor}”; confirm they are the same event."
            )
        both_cycles = "every" in need.before and "every" in have.before
        if verdict == "stricter" and both_cycles and not _MINIMUM.search(duty):
            unsettled = True
            notes.append(
                f"The circular says “every {need.text}” and the manual says “every "
                f"{have.text}”. The circular does not say “at least”, so confirm that the "
                "manual's cycle meets it."
            )
        elif verdict in ("unclear", "unrelated"):
            unsettled = True
            notes.append(
                f"The circular states {need.text} and the manual states {have.text}; the wording "
                "does not show which is stricter."
            )
    weaker = weaker or verdict == "weaker"
    stricter = verdict == "stricter" and not weaker
    for item in _unlisted(duty, " ".join(text for _, text in policy)):
        unsettled = True
        notes.append(f"The manual’s list does not mention “{item}”; confirm it is included.")
    if policy:
        if duty_exception and not exceptions:
            notes.append(
                f"The circular states an exception (“{duty_exception}”) that was not found in "
                "the manual passages reviewed."
            )
            unsettled = True
        elif duty_exception and (
            missing := min(
                (_scope(duty_exception) - _scope(found) for found in exceptions), key=len
            )
        ):
            unsettled = True
            # Leaving out two or more of the circular's conditions lets more cases through.
            weaker = weaker or len(missing) >= 2
            notes.append(
                f"The circular's exception applies only “{duty_exception}”; the manual's "
                "wording may be wider. Confirm it covers no further cases."
            )
        elif duty_exception and (
            _scope(" ".join(_excused(found) for found in exceptions))
            - _scope(" ".join(_excused(line) for line in excusing))
            - _scope(context)
        ):
            unsettled = True
            notes.append(
                "The manual's exception may be wider than the circular's: it also names "
                f"“{', '.join(sorted({_excused(found).strip(' .;') for found in exceptions}))}”."
            )
        elif exceptions and not duty_exception:
            notes.append(
                "The manual makes an exception that the circular does not state; confirm it "
                "is allowed."
            )
            unsettled = True
    return (
        Facts(
            duty,
            context,
            sentence,
            clause,
            duty_actor,
            policy_actor,
            tuple(dict.fromkeys(exceptions)),
            tuple(notes),
            unsettled,
            weaker,
            stricter,
        ),
        list(dict.fromkeys(attached)),
    )


def _absent(sentence: str, sources: Iterable[str]) -> bool:
    """Whether the sentence says something is missing, beyond words its sources use."""
    text = _HARMLESS.sub(" ", sentence.lower())
    stated = " ".join(plain(source).lower() for source in sources)
    for match in _ABSENCE.finditer(text):
        phrase = " ".join(text[match.start() :].split()[:3]).strip(" .,;:")
        if phrase not in stated:
            return True
    return False


def _drifted(sentence: str, sources: Iterable[str]) -> str:
    """The figure whose starting event a sentence changes, or ''.

    Leaving the event out is an omission, not a change. Naming a different one is a change.
    """
    anchors: dict[str, list[str]] = {}
    for source in sources:
        for period in periods(source):
            if period.anchor:
                anchors.setdefault(period.key, []).append(period.anchor)
    mentioned = stems(sentence)
    posted = bool(_POST.search(sentence))
    for period in periods(sentence):
        options = anchors.get(period.key)
        if not options or not (period.anchor or posted):
            continue
        for anchor in options:
            events = stems(anchor) & _EVENTS
            others = stems(anchor) - _EVENTS - {"date"}
            # "of confirmation" alone shortens the event; "of an incident" replaces it.
            brief = period.anchor and not stems(period.anchor) - _EVENTS - {"it"}
            if events <= mentioned and (
                brief or not others or len(others & mentioned) * 2 >= len(others)
            ):
                break
        else:
            return period.text
    return ""


def _about(sentence: str, fact: Facts) -> bool:
    actors = stems(f"{fact.duty_actor} {fact.policy_actor}")
    return len((stems(sentence) - actors) & stems(fact.duty)) >= 2


def _events(text: str) -> dict[str, set[str]]:
    """The event each stated period runs from."""
    return {p.key: stems(p.anchor) & _EVENTS for p in periods(text) if p.anchor}


def _claims_enough(sentence: str) -> bool:
    text = _NOT_ENOUGH.sub(" ", sentence)
    return bool(_ENOUGH.search(text)) and not _SAYS_UPDATE.search(text)


def problems(
    sentence: str,
    facts: list[Facts],
    extra_sources: Iterable[str] = (),
    *,
    changing: bool = False,
) -> list[str]:
    """Why a sentence of model prose cannot stand beside these sources."""
    sentence = plain(sentence)
    found = []
    sources = [source for fact in facts for source in fact.sources()] + list(extra_sources)
    if figure := _drifted(sentence, sources):
        found.append(f"it changes the event that the {figure} period runs from")
    if _CONCLUSION.search(sentence) and not re.search(r"\bnot (?:a )?(?:finding|show)", sentence):
        found.append("it states a compliance conclusion that source wording cannot support")
    if re.search(r"\b(?:supersed\w+|overrid\w+)\b", sentence, re.I) and re.search(
        r"\b(?:internal|manual|polic)", sentence, re.I
    ):
        found.append("a regulation does not supersede an internal policy; it leaves a gap")
    absence = _ABOUT_POLICY.search(sentence) and _absent(sentence, sources)
    if absence and re.search(r"\bexception", sentence, re.I):
        if any(fact.exceptions for fact in facts if len(facts) == 1 or _about(sentence, fact)):
            found.append("it says an exception is missing although the evidence contains one")
    elif absence and not _BOUNDED.search(sentence):
        found.append(
            "it claims the manual lacks something; say only that no supporting clause was found "
            "in the reviewed passages"
        )
    words = stems(sentence)
    # "No change is needed" names no duty, so it stands for every one in question.
    if (
        _claims_enough(sentence)
        and not any(_about(sentence, fact) for fact in facts)
        and any(fact.weaker for fact in facts)
    ):
        found.append("it says the manual is enough although one of its figures falls short")
    for fact in facts:
        if len(facts) > 1 and not _about(sentence, fact):
            continue
        theirs, ours = _head(fact.duty_actor), _head(fact.policy_actor)
        if (
            theirs
            and ours
            and theirs != ours
            and theirs in words
            and ours not in words
            and re.search(r"\b(?:both|manual|polic)", sentence, re.I)
        ):
            found.append(f"it attributes the manual's duty to the {fact.duty_actor.lower()}")
        # The manual's clock must not be described as starting at the circular's event.
        ours_from, said_from = _events(fact.policy), _events(sentence)
        if re.search(r"\b(?:both|manual|polic)", sentence, re.I) and any(
            ours_from.get(key)
            and said_from.get(key) == wanted
            and wanted
            and ours_from[key] != wanted
            and not ours_from[key] <= stems(sentence)
            for key, wanted in _events(fact.duty).items()
        ):
            found.append("it gives the manual the circular's starting event")
        if fact.weaker and _claims_enough(sentence):
            found.append("it says the manual is enough although its figure falls short")
        if fact.stricter and not fact.weaker and _SHORTFALL.search(sentence):
            found.append("it calls a stricter figure a shortfall")
        if (
            changing
            and fact.stricter
            and not fact.weaker
            and {p.key for p in periods(fact.duty)} & {p.key for p in periods(sentence)}
            and _PROPOSES.search(sentence)
            and not _KEEPS.search(sentence)
        ):
            found.append("it proposes relaxing a figure the manual already goes further than")
        settled = _SATISFIED.search(sentence) or _claims_enough(sentence)
        if fact.unsettled and settled and not _HEDGE.search(sentence):
            found.append("it records coverage as settled although a point needs confirmation")
    return list(dict.fromkeys(found))


def clean(
    text: str, facts: list[Facts], extra_sources: Iterable[str] = (), *, changing: bool = False
) -> tuple[str, list[str]]:
    """Keep the sentences that survive; report why the others did not."""
    kept, reasons = [], []
    extra = tuple(extra_sources)
    for sentence in sentences(text):
        found = problems(sentence, facts, extra, changing=changing)
        if found:
            reasons.extend(found)
        else:
            kept.append(sentence)
    if kept and re.fullmatch(r"(?:yes|no)[.!]?", kept[0], re.I) and reasons:
        kept = kept[1:]
    return " ".join(kept), list(dict.fromkeys(reasons))


def draft_problem(draft: str, fact: Facts, clauses: Iterable[str]) -> str:
    """Why proposed wording adds something that neither source states, or ''."""
    allowed = stems(" ".join([fact.context, *clauses, *fact.exceptions]))
    allowed |= stems("shall must should add amend require ensure also including")
    added = sorted(stems(draft) - allowed)
    if added:
        return f"the draft adds words neither source uses: {', '.join(added[:6])}"
    # Amended wording must run each period from the circular's event, not the manual's.
    events = {
        period.key: stems(period.anchor) & _EVENTS for period in periods(fact.duty) if period.anchor
    }
    for period in periods(draft):
        wanted = events.get(period.key)
        if period.anchor and wanted is not None and stems(period.anchor) & _EVENTS != wanted:
            return f"the draft changes the event that the {period.text} period runs from"
    if figure := _drifted(draft, [fact.context]):
        return f"the draft changes the event that the {figure} period runs from"
    for line in _exceptions_for(fact.duty, fact.context):
        if not _scope(_exception(line)) <= _scope(draft):
            return "the draft drops the circular's exception"
    return ""


def _keeping_exception(wording: str, fact: Facts) -> str:
    """Carry the circular's exceptions into amended wording that does not already state them."""
    for sentence in _exceptions_for(fact.duty, fact.context):
        clause = _exception(sentence)
        if _scope(clause) <= _scope(wording):
            continue
        if re.match(r"(?:except|unless|excluding|other than)\b", clause, re.I):
            wording = f"{wording.rstrip(' .')}, {clause}."
        else:
            wording = f"{wording} {sentence}"
    return wording


def extractive_draft(fact: Facts) -> str:
    """The smallest wording change the sources themselves supply."""
    required, current = periods(fact.duty), periods(fact.policy)
    if fact.weaker and len(required) == len(current) == 1:
        changed = fact.policy.replace(current[0].text, required[0].text, 1)
        if changed != fact.policy:
            return _keeping_exception(changed, fact)
    missing = [s for s in _exceptions_for(fact.duty, fact.context) if s not in fact.duty]
    return " ".join([fact.duty, *missing])


def quoted(fact: Facts) -> str:
    text = f"The circular says: “{fact.duty}”"
    if fact.policy:
        label = fact.clause[:1].upper() + fact.clause[1:]
        text += f" {label} says: “{fact.policy}”"
    return text


GAP = (
    "No supporting clause was found in the manual passages reviewed. This is an evidence gap "
    "to confirm, not a finding of non-compliance."
)


def rationale(impact: str, fact: Facts, prose: str, *, narrowed: bool = False) -> str:
    """The model's supported sentences; with the sources' own words where some were not."""
    before = [f"The earlier regulation said: “{text}”" for text in fact.changed_from()]
    if impact == "NO_MATCH":
        return " ".join([GAP, *before])
    parts = [prose] if prose else []
    if narrowed or not prose:
        parts.insert(0, quoted(fact))
    parts.extend(before)
    parts.extend(
        f"The manual also says: “{found}”"
        for found in fact.exceptions
        if not (narrowed or not prose) or found != fact.policy
    )
    if fact.notes:
        parts.append("To confirm: " + " ".join(fact.notes))
    return " ".join(parts)


_HEADINGS = {
    "MODIFIED": "Change needed",
    "CONFLICT": "Conflict",
    "NEW_REQUIREMENT": "Missing from the cited control",
    "NO_MATCH": "Evidence gap",
    "ALREADY_COVERED": "Covered",
}


def statement(impact: str, fact: Facts) -> str:
    """One finding as the summary states it: the sources' own words plus open questions."""
    heading = _HEADINGS[impact]
    if impact == "ALREADY_COVERED" and fact.notes:
        heading = "Covered, to confirm"
    line = f"{heading}: “{fact.duty}”"
    for excused in _exceptions_for(fact.duty, fact.context):
        if excused not in fact.duty:
            line += f" Circular exception: “{excused}”"
    line += "".join(f" Earlier regulation: “{text}”" for text in fact.changed_from())
    if impact == "NO_MATCH":
        return f"{line} No supporting clause was found in the passages reviewed."
    if fact.policy:
        line += f" Manual now: “{fact.policy}”"
    line += "".join(
        f" Manual exception: “{found}”" for found in fact.exceptions if found != fact.policy
    )
    if fact.notes:
        line += " Confirm: " + " ".join(fact.notes)
    return line


def memo(narrative: str, statements: list[str]) -> str:
    """The stored summary: the model's supported narrative, then the facts as sourced."""
    opening = narrative or (
        "Assembled from the checked findings; the model's own narrative did not pass the "
        "source checks."
    )
    if not statements:
        return opening
    return "\n".join([opening, "", "From the sources:", *(f"• {line}" for line in statements)])


def _paragraph(text: str, sentence: str) -> str:
    return next(
        (part for part in re.split(r"\n\s*\n", text) if sentence in plain(part)),
        sentence,
    )


def _against(
    duty: str,
    context: str,
    policies: list[tuple[str, str, str]],
    others: list[tuple[str, str, str]] | None = None,
) -> list:
    """Each manual clause that concerns this duty, with what it says about it.

    ``others`` are further clauses of the same manuals, read only for exceptions.
    """
    pool = [(clause, text) for _, clause, text in [*policies, *(others or [])]]
    matched = []
    for label, clause, text in policies:
        fact, _ = compare(duty, context, [(clause, text)], pool)
        # Keeping records is its own duty: a clause that only inspects them does not set it.
        if stems(duty) & _RETAINING and not stems(fact.policy) & _RETAINING:
            continue
        shared = (stems(fact.policy) & stems(duty)) - stems(fact.duty_actor) - _NOT_VERBS
        if len(shared - {"day", "hour", "week", "month", "year"}) >= 2:
            matched.append((label, fact))
    return matched


def _duty_by_duty(
    rows: list[tuple[str, str, list[tuple[str, Facts]]]],
    policies: list[tuple[str, str, str]],
    scope: str,
    searched: bool | None = None,
) -> str:
    """One line per duty, in the sources' own words, saying whether the manual must change.

    ``rows`` are (duty, the passage holding it, matching clauses).
    """
    lines, placed = [], set()
    searched = bool(policies) if searched is None else searched
    if not searched:
        lines.append("No manual was in force on this date, so nothing was compared.")
    for duty, context, found in rows:
        excusing = _exceptions_for(duty, context)
        placed.update(excusing)
        excused = "".join(f" The circular's exception: “{s}”" for s in excusing if s not in duty)
        if not found:
            opening = (
                "No supporting clause was found in the manual passages reviewed for"
                if searched
                else "Requirement"
            )
            lines.append(f"{opening}: “{duty}”{excused}")
            continue
        # The clause that concerns the duty most closely speaks for it.
        label, fact = max(found, key=lambda row: len(stems(row[1].policy) & stems(duty)))
        placed.update(fact.exceptions)
        # Who performs it is a separate question from which figure goes further.
        roles = ("The circular names", "The manual does")
        who = [note for note in fact.notes if note.startswith(roles)]
        settled = not fact.unsettled or len(who) == len(fact.notes)
        if fact.weaker:
            line = f"Change needed. Circular: “{duty}” {label}: “{fact.policy}”"
        elif fact.stricter and settled:
            verdict = "The figure already goes further." if who else "No change needed."
            line = f"{verdict} Circular: “{duty}” {label} goes further: “{fact.policy}”"
        elif not settled:
            line = f"Check the wording. Circular: “{duty}” {label}: “{fact.policy}”"
        elif direction(duty, fact.policy) == "same":
            line = f"No change to the period: {label} says “{fact.policy}” Circular: “{duty}”"
        else:
            line = f"Check the wording. Circular: “{duty}” {label}: “{fact.policy}”"
        # An exception travels with its duty.
        line += excused
        line += "".join(
            f" The manual's exception: “{found}”"
            for found in fact.exceptions
            if found != fact.policy
        )
        if fact.notes:
            line += " To confirm: " + " ".join(fact.notes)
        lines.append(line)
    # Exceptions that could not be tied to one duty are still shown, never dropped or guessed.
    for name, texts in (
        ("circular", [context for _, context, _ in rows]),
        ("manual", [text for *_, text in policies]),
    ):
        loose = [
            s for text in texts for s in sentences(text) if _is_exemption(s) and s not in placed
        ]
        lines.extend(f"The {name} also says: “{s}”" for s in dict.fromkeys(loose))
    lines.append(scope)
    lines.append("This compares the documents’ wording, not what has happened in practice.")
    return "\n\n".join(lines)


def comparison(
    duties: list[tuple[str, str]],
    policies: list[tuple[str, str, str]],
    scope: str,
    *,
    others: list[tuple[str, str, str]] | None = None,
    searched: bool | None = None,
) -> str:
    """Requirement by requirement, from the sources alone.

    ``duties`` are (requirement, the passage holding it); ``policies`` are (document label,
    clause number, text). ``searched`` says whether any manual was in force to look in.
    """

    def untitled(rows: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
        return [(label, clause, CLAUSE_TITLE.sub("", text)) for label, clause, text in rows]

    policies, others = untitled(policies), untitled(others or [])
    rows = []
    for duty, context in duties:
        duty, context = plain(CLAUSE_TITLE.sub("", duty)), CLAUSE_TITLE.sub("", context)
        rows.append((duty, context, _against(duty, context, policies, others)))
    return _duty_by_duty(rows, policies, scope, searched)


def checked_answer(
    answer: str,
    question: str,
    circulars: list[tuple[str, str]],
    policies: list[tuple[str, str, str]],
) -> tuple[str, list[str]]:
    """Hold a research answer to the passages it cites.

    ``circulars`` are (number, passage); ``policies`` are (document label, clause number,
    text). An answer the sources contradict is replaced by their own words, compared.
    """
    changing = bool(CHANGE_ASKED.search(question))
    circulars = [(number, CLAUSE_TITLE.sub("", text)) for number, text in circulars]
    policies = [(label, clause, CLAUSE_TITLE.sub("", text)) for label, clause, text in policies]
    used = {period.key for period in periods(answer)}
    questioned = stems(question)
    asked = questioned | stems(" ".join(text for *_, text in policies))

    def rank(row: tuple[str, str]) -> tuple[bool, int, int]:
        # The question outranks the manual's words: a long clause about another duty
        # must not choose which duty gets quoted.
        words = stems(row[1])
        figures = bool(used & {p.key for p in periods(row[1])})
        return figures, len(words & questioned), len(words & asked)

    options = [
        (number, sentence)
        for number, text in circulars
        for sentence in sentences(text)
        if not _is_exemption(sentence)
    ]
    number, duty = max(options, key=rank, default=("", ""))

    def holding(number: str, duty: str) -> str:
        """The paragraph of this circular that states the duty."""
        texts = [text for n, text in circulars if n == number]
        text = next((t for t in texts if duty in sentences(t)), texts[0])
        return _paragraph(text, duty)

    found = _against(duty, holding(number, duty), policies) if duty else []
    # A change question is answered duty by duty, so every duty is checked, not only one.
    every = (
        [
            (s, holding(n, s), _against(s, holding(n, s), policies))
            for n, s in options
            if _MODAL.search(s)
        ]
        if changing
        else []
    )
    facts = [fact for _, fact in found] + [fact for _, _, rows in every for _, fact in rows]
    labels = [label for label, _ in found]
    sources = [text for _, text in circulars] + [text for *_, text in policies]
    kept, reasons = clean(answer, facts, sources, changing=changing)
    if not reasons:
        missing = [
            note
            for _, fact in found
            for note in fact.notes
            if note.startswith("The circular names")
            and not {_head(fact.duty_actor), _head(fact.policy_actor)} <= stems(answer)
        ]
        return (" ".join([answer, "To confirm:", *missing]) if missing else answer), []
    if changing and every:
        scope = "Only requirements in the passages found for this question are compared."
        return _duty_by_duty(every, policies, scope), reasons
    if not duty:
        return kept, reasons
    facts = [fact for _, fact in found]
    parts = [f"Circular {number}: “{duty}”"]
    for label, fact in zip(labels, facts, strict=True):
        parts.append(f"{label}: “{fact.policy}”")
        if fact.weaker:
            parts.append(
                "The manual’s figure does not meet the circular’s, so its wording needs updating."
            )
        elif fact.stricter and not fact.unsettled:
            parts.append("The manual’s figure is stricter than the circular requires.")
        elif not fact.unsettled and direction(duty, fact.policy) == "same":
            parts.append("The stated periods match.")
        if fact.notes:
            parts.append("To confirm: " + " ".join(fact.notes))
    if facts:
        parts.append("This compares the documents’ wording, not what has happened in practice.")
    elif policies:
        parts.append("No supporting clause was found in the manual passages reviewed.")
    return " ".join(parts), reasons
