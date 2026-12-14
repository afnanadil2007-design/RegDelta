"""Serialize hosted mode changes with the authorization immediately before dispatch."""

import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress

import psycopg
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import DatabaseConfigError, Settings
from app.db.models.assessment import WorkspaceState
from app.db.models.corpus import Circular
from app.db.models.documents import LibraryDocument
from app.db.models.policy import PolicyPack
from app.db.session import get_sessionmaker

# Shared by the only mode mutation and both hosted dispatch paths.
_MODE_LOCK = 817590340883013201


def synthetic_sources_allowed(
    circulars: Iterable[Circular],
    packs: Iterable[PolicyPack],
    uploads: Iterable[LibraryDocument],
) -> bool:
    """An uploaded version always takes precedence over seeded provenance markers."""
    workspace = os.environ.get("REGDELTA_WORKSPACE")
    versions = list(uploads)
    if workspace == "sample":
        return (
            not versions
            and all((c.source_url or "").startswith("synthetic://") for c in circulars)
            and all(p.is_synthetic for p in packs)
        )
    if workspace != "synthetic":
        return False
    if any(
        d.status != "ready"
        or not (
            d.classification == "synthetic"
            or (
                d.classification == "public"
                and d.kind == "circular"
                and bool((d.reviewed_metadata or {}).get("source_url"))
            )
        )
        for d in versions
    ):
        return False
    circular_ids = {d.circular_id for d in versions}
    pack_ids = {d.policy_pack_id for d in versions}
    return all(c.id in circular_ids for c in circulars) and all(p.id in pack_ids for p in packs)


async def assessment_sources_allowed(
    session: AsyncSession, circular_id: int, policy_ids: tuple[int, ...]
) -> bool:
    circular = await session.get(Circular, circular_id)
    packs = list(await session.scalars(select(PolicyPack).where(PolicyPack.id.in_(policy_ids))))
    uploads = list(
        await session.scalars(
            select(LibraryDocument).where(
                (LibraryDocument.circular_id == circular_id)
                | LibraryDocument.policy_pack_id.in_(policy_ids)
            )
        )
    )
    return bool(
        circular
        and len(packs) == len(policy_ids)
        and synthetic_sources_allowed([circular], packs, uploads)
    )


async def lock_mode_update(session: AsyncSession) -> None:
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _MODE_LOCK})


async def mode_allows_dispatch() -> bool:
    async with get_sessionmaker()() as session:
        await session.execute(
            text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": _MODE_LOCK}
        )
        mode = await session.get(WorkspaceState, "effective-mode")
        return mode is None or mode.value.get("mode") == "auto"


@contextmanager
def hold_dispatch_permission(
    settings: Settings,
    source_ids: tuple[tuple[int, ...], tuple[int, ...]] | None = None,
) -> Iterator[bool]:
    """Keep the mode decision ordered with the outbound dispatch and revocation."""
    connection = None
    try:
        target = settings.database_target()
        connection = psycopg.connect(
            host=target.host,
            port=target.port,
            user=target.username,
            password=target.password,
            dbname=target.database,
            connect_timeout=3,
        )
        connection.execute("SET LOCAL statement_timeout = '8s'")
        connection.execute("SELECT pg_advisory_xact_lock_shared(%s)", (_MODE_LOCK,))
        stored = connection.execute(
            "SELECT value->>'mode' FROM workspace_state WHERE key = %s", ("effective-mode",)
        ).fetchone()
        eligible = True
        if source_ids is not None:
            circular_ids, policy_ids = source_ids
            rows = connection.execute(
                "SELECT circular_id, policy_pack_id, classification, status, kind, "
                "reviewed_metadata->>'source_url' FROM library_documents "
                "WHERE circular_id = ANY(%s) OR policy_pack_id = ANY(%s)",
                (list(circular_ids), list(policy_ids)),
            ).fetchall()
            workspace = os.environ.get("REGDELTA_WORKSPACE")
            if workspace == "sample" and not rows:
                count_c = connection.execute(
                    "SELECT count(*) FROM circulars WHERE id=ANY(%s) AND source_url LIKE 'synthetic://%%'",
                    (list(circular_ids),),
                ).fetchone()
                count_p = connection.execute(
                    "SELECT count(*) FROM policy_packs WHERE id=ANY(%s) AND is_synthetic",
                    (list(policy_ids),),
                ).fetchone()
                eligible = bool(
                    count_c
                    and count_c[0] == len(set(circular_ids))
                    and count_p
                    and count_p[0] == len(set(policy_ids))
                )
            else:
                eligible = (
                    workspace == "synthetic"
                    and all(
                        state == "ready"
                        and (
                            category == "synthetic"
                            or (category == "public" and kind == "circular" and bool(url))
                        )
                        for _, _, category, state, kind, url in rows
                    )
                    and set(circular_ids) <= {row[0] for row in rows}
                    and set(policy_ids) <= {row[1] for row in rows}
                )
    except (psycopg.Error, DatabaseConfigError):
        if connection is not None:
            connection.close()
        yield False
        return

    try:
        yield eligible and (stored is None or stored[0] == "auto")
    finally:
        with suppress(psycopg.Error):
            connection.rollback()
        connection.close()
