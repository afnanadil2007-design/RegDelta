"""Build the citation and supersession graph over an ingested corpus.

Resolution is a two-pass process:

1. **Exact key match.** Every circular's number is normalised once into a
   lookup table; a reference that normalises to the same key binds directly.
2. **Date-qualified fallback.** A reference the table does not contain, but
   which sits beside a ``dated <date>`` phrase, binds to a circular issued on
   that date when exactly one exists.

Anything still unbound is stored with ``resolved=False``. Unresolved references
are evidence about corpus coverage — the gold-set builder reports the ratio —
and an LLM pass (``resolve_ambiguous``) can be run over just those.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.extraction.citations import (
    find_dated_references,
    find_references,
    normalise_reference,
    reference_relationship,
    reference_statement,
    relationship_effective_date,
)
from app.core.logging import get_logger
from app.db.models.corpus import Circular, Citation, Paragraph, Supersession
from app.db.models.enums import ResolutionMethod, SupersessionType
from app.repositories.circulars import CircularRepository, ParagraphRepository
from app.repositories.citations import CitationRepository, SupersessionRepository

log = get_logger("app.services.citation_graph")

# A reference must not resolve to the circular that contains it: circulars
# print their own number in the header, which would otherwise create a
# self-edge on every document.
_SELF_EDGE = "self"


@dataclass
class GraphReport:
    citations_found: int = 0
    citations_resolved: int = 0
    supersessions_found: int = 0
    supersessions_resolved: int = 0
    unresolved_examples: list[str] = field(default_factory=list)

    @property
    def resolution_rate(self) -> float:
        return self.citations_resolved / self.citations_found if self.citations_found else 0.0


async def source_lookup(
    session: AsyncSession,
) -> tuple[dict[str, int | None], dict[str, list[int]]]:
    """Normalised-number → circular id, and ISO issue date → circular ids."""
    rows = await session.execute(select(Circular.circular_number, Circular.id, Circular.issue_date))
    by_number: dict[str, int | None] = {}
    by_date: dict[str, list[int]] = {}
    for number, circular_id, issue_date in rows:
        key = normalise_reference(number)
        by_number[key] = None if key in by_number else circular_id
        if issue_date:
            by_date.setdefault(issue_date.isoformat(), []).append(circular_id)
    return by_number, by_date


def _resolve(
    normalised: str,
    paragraph_text: str,
    by_number: dict[str, int | None],
    by_date: dict[str, list[int]],
) -> tuple[int | None, ResolutionMethod]:
    """Bind one reference to a circular id, or report why it could not bind."""
    if normalised in by_number:
        target = by_number[normalised]
        method = ResolutionMethod.REGEX if target is not None else ResolutionMethod.UNRESOLVED
        return target, method

    # Date-qualified fallback: unambiguous only when one circular carries the date.
    for dated in find_dated_references(paragraph_text):
        if dated.parsed is None:
            continue
        candidates = by_date.get(dated.parsed.isoformat(), [])
        if len(candidates) == 1:
            return candidates[0], ResolutionMethod.DATE

    return None, ResolutionMethod.UNRESOLVED


async def build_graph_for_circular(
    session: AsyncSession,
    circular_id: int,
    by_number: dict[str, int | None],
    by_date: dict[str, list[int]],
    report: GraphReport,
    *,
    own_number: str | None = None,
    issue_date: date | None = None,
    pinned: dict[tuple[int, int], int] | None = None,
) -> None:
    """Extract citations and supersession edges from one circular's paragraphs."""
    paragraphs: list[Paragraph] = await ParagraphRepository(session).list_for_circular(circular_id)
    citations: list[Citation] = []
    supersessions: list[Supersession] = []

    for paragraph in paragraphs:
        refs = find_references(paragraph.text, offset=paragraph.char_start)
        if not refs:
            continue

        for ref in refs:
            historical = pinned.get((paragraph.id, ref.char_start)) if pinned else None
            if historical is not None:
                target, method = historical, ResolutionMethod.REGEX
            elif ref.normalised == own_number:
                continue
            else:
                target, method = _resolve(ref.normalised, paragraph.text, by_number, by_date)
            if target == circular_id:
                continue  # the document's own number in its header

            resolved = target is not None
            report.citations_found += 1
            report.citations_resolved += int(resolved)
            if not resolved and len(report.unresolved_examples) < 20:
                report.unresolved_examples.append(ref.raw)

            citations.append(
                Citation(
                    citing_circular_id=circular_id,
                    citing_paragraph_id=paragraph.id,
                    raw_reference=ref.raw,
                    normalised_reference=ref.normalised[:255],
                    cited_circular_id=target,
                    resolved=resolved,
                    resolution_method=method,
                    char_start=ref.char_start,
                    char_end=ref.char_end,
                )
            )

            statement = reference_statement(paragraph.text, ref.char_start - paragraph.char_start)
            cue = reference_relationship(statement)
            if cue is not None:
                relation_resolved = resolved and method is ResolutionMethod.REGEX
                effective_date, effective_date_source = (
                    relationship_effective_date(statement, issue_date, own_number)
                    if relation_resolved
                    else (None, None)
                )
                report.supersessions_found += 1
                report.supersessions_resolved += int(relation_resolved)
                supersessions.append(
                    Supersession(
                        superseding_circular_id=circular_id,
                        superseded_circular_id=target,
                        raw_reference=ref.raw,
                        evidence_paragraph_id=paragraph.id,
                        supersession_type=SupersessionType(cue),
                        effective_date=effective_date,
                        effective_date_source=effective_date_source,
                        resolved=relation_resolved,
                    )
                )

    if citations:
        await CitationRepository(session).add_all(citations)
    if supersessions:
        await SupersessionRepository(session).add_all(supersessions)


async def build_graph(session: AsyncSession) -> GraphReport:
    """Rebuild the citation graph across the whole corpus.

    A rebuild, not an append: existing edges are deleted in the same
    transaction, so running it twice yields the same graph rather than
    duplicate edges.
    """
    await CircularRepository(session).lock_corpus_writes()
    by_number, by_date = await source_lookup(session)
    ambiguous = [number for number, circular_id in by_number.items() if circular_id is None]
    pinned: dict[tuple[int, int], int] = {}
    if ambiguous:
        historical = await session.execute(
            select(
                Citation.citing_paragraph_id, Citation.char_start, Citation.cited_circular_id
            ).where(
                Citation.normalised_reference.in_(ambiguous),
                Citation.resolved.is_(True),
                Citation.resolution_method == ResolutionMethod.REGEX,
            )
        )
        pinned = {
            (paragraph_id, offset): target
            for paragraph_id, offset, target in historical
            if offset is not None and target is not None
        }
    await CitationRepository(session).delete_all()
    await SupersessionRepository(session).delete_all()
    report = GraphReport()

    circulars = await CircularRepository(session).list_circulars(
        limit=100_000, include_archived=True
    )
    for circular in circulars:
        await build_graph_for_circular(
            session,
            circular.id,
            by_number,
            by_date,
            report,
            own_number=normalise_reference(circular.circular_number),
            issue_date=circular.issue_date,
            pinned=pinned,
        )

    await session.commit()
    log.info(
        "citation_graph.built",
        extra={
            "circulars": len(circulars),
            "citations": report.citations_found,
            "resolved": report.citations_resolved,
            "resolution_rate": round(report.resolution_rate, 3),
            "supersessions": report.supersessions_found,
        },
    )
    return report
