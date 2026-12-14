"""Health endpoint.

Reports process liveness, database reachability, the applied schema revision,
and whether the configured assessment provider can run. Unreachable or
unconfigured dependencies are reportable states, not 500s, so the UI can say
what is missing.
"""

from __future__ import annotations

import asyncio
from functools import lru_cache
from pathlib import Path

from alembic.script import ScriptDirectory
from fastapi import APIRouter, Depends, Response
from huggingface_hub.constants import HF_HUB_CACHE
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.hosted_dispatch import hosted_status
from app.ai.retrieval import embeddings, reranker
from app.core.config import Settings, get_settings
from app.core.model_sources import APPROVED, Role
from app.db.session import get_session
from app.repositories.circulars import CircularRepository
from app.routers.schemas import HealthResponse, ProviderStatus
from app.routers.workspace import scope

router = APIRouter(tags=["health"])

_RETRIEVAL_INDEXES = (
    "ix_chunks_embedding_hnsw",
    "ix_chunks_tsv",
    "ix_policy_clauses_embedding_hnsw",
    "ix_policy_clauses_tsv",
)


@lru_cache(maxsize=1)
def _migration_head() -> str | None:
    return ScriptDirectory(str(Path(__file__).resolve().parents[2] / "alembic")).get_current_head()


def _model_state(role: Role, loaded: bool) -> dict[str, object]:
    model, revision = APPROVED[role]
    cache = Path(HF_HUB_CACHE) / f"models--{model.replace('/', '--')}" / "snapshots" / revision
    files = ["config.json", "model.safetensors", "tokenizer.json"]
    if role == "embedding":
        files.extend(["modules.json", "1_Pooling/config.json"])
    return {
        "model": model,
        "revision": revision,
        "cached": all((cache / name).is_file() for name in files),
        "warm": loaded,
    }


@router.get("/live")
async def liveness() -> dict[str, str]:
    return {"service": "regdelta", "status": "ok"}


@router.get("/ready")
async def readiness(
    response: Response,
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> dict[str, object]:
    repo = CircularRepository(session)
    revision = await repo.schema_revision() if await repo.ping() else None
    expected = _migration_head()
    database = await session.scalar(text("SELECT current_database()")) if revision else None
    profile = scope()
    models = {
        "embedding": _model_state("embedding", embeddings.model_is_loaded()),
        "reranker": _model_state("reranker", reranker.model_is_loaded()),
    }
    indexes_ok = False
    corpus: dict[str, int] = {}
    corpus_ok = False
    if revision and revision == expected:
        indexes_ok = await session.scalar(
            text(
                "SELECT count(*) FROM pg_index k JOIN pg_class i ON i.oid=k.indexrelid "
                "JOIN pg_namespace n ON n.oid=i.relnamespace WHERE n.nspname=current_schema() "
                "AND k.indisvalid AND i.relname=ANY(:names)"
            ),
            {"names": list(_RETRIEVAL_INDEXES)},
        ) == len(_RETRIEVAL_INDEXES)
        result = await session.execute(
            text("""
            SELECT
              (SELECT count(*) FROM circulars) AS circulars,
              (SELECT count(*) FROM circulars WHERE source_url LIKE 'synthetic://%') AS synthetic,
              (SELECT count(*) FROM policy_packs) AS policy_packs,
              (SELECT count(*) FROM policy_packs WHERE is_synthetic) AS synthetic_policy_packs,
              (SELECT count(*) FROM chunks) AS chunks,
              (SELECT count(embedding) FROM chunks) AS embedded_chunks,
              (SELECT count(*) FROM policy_clauses) AS clauses,
              (SELECT count(embedding) FROM policy_clauses) AS embedded_clauses
        """)
        )
        corpus = dict(result.mappings().one())
        corpus_ok = (
            profile == "legacy"
            or (
                profile == "sample"
                and corpus["circulars"] == corpus["synthetic"] > 0
                and corpus["policy_packs"] == corpus["synthetic_policy_packs"] > 0
                and corpus["chunks"] == corpus["embedded_chunks"] > 0
                and corpus["clauses"] == corpus["embedded_clauses"] > 0
            )
            or (
                profile in {"private", "synthetic"}
                and corpus["synthetic"] == corpus["synthetic_policy_packs"] == 0
            )
        )
    cached = all(model["cached"] for model in models.values())
    warm = all(model["warm"] for model in models.values())
    ready = bool(
        database == settings.postgres_db
        and indexes_ok
        and corpus_ok
        and (profile == "legacy" or (cached and (warm or not settings.warm_models_on_startup)))
    )
    providers = await asyncio.to_thread(hosted_status, settings, settings.postgres_db)
    local_available, _ = settings.provider_readiness()
    if not ready:
        response.status_code = 503
    return {
        "service": "regdelta",
        "ready": ready,
        "schema_revision": revision,
        "expected_schema_revision": expected,
        "database": database,
        "scope": profile,
        "corpus": corpus,
        "retrieval_indexes_ready": indexes_ok,
        "models": models,
        "provider": settings.llm_provider,
        "local_comparison_available": settings.llm_provider == "deterministic" and local_available,
        "hosted_providers": providers,
    }


@router.get("/health", response_model=HealthResponse)
async def health(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> HealthResponse:
    repo = CircularRepository(session)
    reachable = await repo.ping()
    ready, reason = settings.provider_readiness()
    return HealthResponse(
        status="ok",
        env=settings.env,
        database="up" if reachable else "down",
        schema_revision=await repo.schema_revision() if reachable else None,
        provider=ProviderStatus(
            name=settings.llm_provider,
            model=settings.effective_model,
            deterministic=settings.llm_provider == "deterministic",
            ready=ready,
            reason=reason,
        ),
    )
