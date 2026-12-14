"""Workspace-mode revocation uses the same PostgreSQL lock as dispatch."""

import psycopg

from app.core.config import get_settings, psycopg_args
from app.services.hosted_mode import _MODE_LOCK, hold_dispatch_permission


def test_hosted_dispatch_holds_lock_and_observes_revoked_mode(migrated_database: str) -> None:
    settings = get_settings()
    args = psycopg_args(settings.database_target())
    with psycopg.connect(**args) as control:
        prior = control.execute(
            "SELECT value FROM workspace_state WHERE key = 'effective-mode'"
        ).fetchone()
        update = (
            "INSERT INTO workspace_state (key, value) VALUES ('effective-mode', %s::jsonb) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
        )
        control.execute(update, ('{"mode":"auto"}',))
        control.commit()
        try:
            sql = "SELECT pg_try_advisory_xact_lock(%s)"
            with hold_dispatch_permission(settings) as allowed:
                assert allowed
                assert control.execute(sql, (_MODE_LOCK,)).fetchone() == (False,)
            assert control.execute(sql, (_MODE_LOCK,)).fetchone() == (True,)
            control.execute(update, ('{"mode":"retrieval"}',))
            control.commit()
            with hold_dispatch_permission(settings) as allowed:
                assert not allowed
        finally:
            if prior is None:
                control.execute("DELETE FROM workspace_state WHERE key = 'effective-mode'")
            else:
                from psycopg.types.json import Jsonb

                control.execute(update, (Jsonb(prior[0]),))
            control.commit()
