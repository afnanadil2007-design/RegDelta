from datetime import date

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models.corpus import Chunk, Circular
from app.db.models.enums import RetrievalMode
from app.repositories.search import SearchFilters
from app.services import search as service


@pytest.mark.asyncio
async def test_hybrid_exact_reference_bypasses_the_models_and_respects_dates(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    number = "RD/EXACT/2026/47"
    text = "Retain the selected source span."
    circular = Circular(
        circular_number=number, issue_date=date(2026, 2, 3), title="RD03", full_text=text
    )
    session.add(circular)
    await session.flush()
    session.add(
        Chunk(
            circular_id=circular.id,
            order_index=0,
            paragraph_ids=[],
            text=text,
            char_start=0,
            char_end=len(text),
            token_count=8,
        )
    )
    await session.flush()

    async def unexpected_retrieval(*args: object, **kwargs: object) -> None:
        pytest.fail("exact identifier reached general retrieval")

    monkeypatch.setattr(service, "retrieve", unexpected_retrieval)
    for day, available in ((date(2026, 2, 2), False), (date(2026, 2, 3), True)):
        result = await service.search(
            session,
            number.lower(),
            mode=RetrievalMode.HYBRID,
            filters=SearchFilters(as_of=day),
        )
        assert result.score_kind == "exact_circular_number"
        assert result.threshold is None and result.top_score is None
        assert bool(result.hits) is available
        if available:
            [match] = result.hits
            assert match.circular_number == number
            assert match.hit.text == text
            assert match.hit.char_start == 0
            assert match.hit.char_end == len(text)
