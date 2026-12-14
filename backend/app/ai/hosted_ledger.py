"""Local, cross-workspace reservation ledger. Only hashes and receipts are stored."""

from __future__ import annotations

import os
import sqlite3
import stat
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from app.ai.hosted_profile import HostedProvider, ProviderConfig

_DAILY_CALLS = 60
_DAILY_TOKENS = 100_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS steps (step TEXT PRIMARY KEY, time REAL NOT NULL);
CREATE TABLE IF NOT EXISTS attempts (
    step TEXT NOT NULL REFERENCES steps(step),
    provider TEXT NOT NULL,
    account TEXT NOT NULL,
    project TEXT NOT NULL,
    time REAL NOT NULL,
    tokens INTEGER NOT NULL,
    neurons INTEGER NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0,
    receipt TEXT,
    PRIMARY KEY (step, provider)
);
CREATE INDEX IF NOT EXISTS attempts_account_time ON attempts(account, time);
CREATE INDEX IF NOT EXISTS attempts_time ON attempts(time);
CREATE TABLE IF NOT EXISTS pauses (
    scope TEXT PRIMARY KEY,
    until REAL NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reported_windows (
    account TEXT NOT NULL,
    counter TEXT NOT NULL,
    remaining INTEGER NOT NULL,
    until REAL NOT NULL,
    PRIMARY KEY (account, counter)
);
CREATE TABLE IF NOT EXISTS run_holds (run TEXT PRIMARY KEY, until REAL NOT NULL);
CREATE TABLE IF NOT EXISTS held_attempts (
    run TEXT NOT NULL REFERENCES run_holds(run),
    step TEXT NOT NULL,
    provider TEXT NOT NULL,
    account TEXT NOT NULL,
    revision TEXT NOT NULL,
    tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    neurons INTEGER NOT NULL,
    PRIMARY KEY (run, step, provider)
);
CREATE INDEX IF NOT EXISTS held_step ON held_attempts(step);

CREATE VIEW IF NOT EXISTS active_holds AS
    SELECT a.* FROM held_attempts a JOIN run_holds h USING (run)
    WHERE h.until > (julianday('now') - 2440587.5) * 86400;
"""


@dataclass(frozen=True)
class Reservation:
    config: ProviderConfig
    input_tokens: int
    output_tokens: int
    adapter_revision: str

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def neurons(self) -> int:
        return self.neurons_for(self.input_tokens, self.output_tokens)

    def neurons_for(self, input_tokens: int, output_tokens: int) -> int:
        if self.config.provider != HostedProvider.CLOUDFLARE:
            return 0
        # Current per-million rates, rounded upward. The Free plan remains the hard cap.
        units = input_tokens * 31818 + output_tokens * 68182
        return (units + 999999) // 1000000


class HostedLedger:
    def __init__(self, path: Path | None = None) -> None:
        state = os.environ.get("XDG_STATE_HOME")
        root = Path(state) if state and Path(state).is_absolute() else Path.home() / ".local/state"
        self.path = path if path is not None else root / "regdelta" / "hosted.sqlite3"

    def _connect(self) -> sqlite3.Connection:
        directory = self.path.parent
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise OSError("Ledger directory must be owner-controlled")
        flags = os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        handle = os.open(self.path, flags, 0o600)
        try:
            info = os.fstat(handle)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise OSError("Ledger file must be private")
        finally:
            os.close(handle)
        db = sqlite3.connect(self.path, timeout=2)
        try:
            db.executescript(_SCHEMA)
            return db
        except sqlite3.Error:
            db.close()
            raise

    def reserve(
        self, step: str, options: list[Reservation], run: str | None = None
    ) -> tuple[list[Reservation], dict[HostedProvider, str]]:
        """Claim the step and reserve all authorized paths before the first HTTP call."""
        reserved: list[Reservation] = []
        denied: dict[HostedProvider, str] = {}
        now = time.time()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM steps WHERE step = ?", (step,)).fetchone():
                return [], {item.config.provider: "already_attempted" for item in options}
            for item in options:
                if run is not None:
                    status = self._held_reason(db, run, step, item)
                else:
                    status = self._period_reason(db, [item], now)
                    if db.execute("SELECT 1 FROM active_holds WHERE step=?", (step,)).fetchone():
                        status = "stage_reserved_for_run"
                status = status or self._dispatch_reason(db, item, now)
                config = item.config
                if status:
                    denied[config.provider] = status
                    continue
                if not reserved:
                    db.execute("INSERT INTO steps VALUES (?, ?)", (step, now))
                db.execute(
                    """INSERT INTO attempts
                           (step, provider, account, project, time, tokens, neurons)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        step,
                        config.provider,
                        config.account_key,
                        config.account_key,
                        now,
                        item.tokens,
                        item.neurons,
                    ),
                )
                if run is not None:
                    db.execute(
                        "DELETE FROM held_attempts WHERE run=? AND step=? AND provider=?",
                        (run, step, config.provider),
                    )
                reserved.append(item)
        return reserved, denied

    @staticmethod
    def _held_reason(db: sqlite3.Connection, run: str, step: str, item: Reservation) -> str | None:
        row = db.execute(
            "SELECT revision, tokens, output_tokens, neurons FROM active_holds "
            "WHERE run=? AND step=? AND provider=?",
            (run, step, item.config.provider),
        ).fetchone()
        if row is None:
            return "run_stage_unreserved"
        if row[0] != item.config.revision:
            return "authorization_changed"
        if item.tokens > row[1] or item.output_tokens > row[2] or item.neurons > row[3]:
            return "run_stage_exceeds_hold"
        return None

    @staticmethod
    def _dispatch_reason(db: sqlite3.Connection, item: Reservation, now: float) -> str | None:
        config = item.config
        row = db.execute(
            "SELECT reason FROM pauses WHERE scope IN (?, ?, ?) AND until > ? ORDER BY until DESC",
            (config.account_key, config.revision, item.adapter_revision, now),
        ).fetchone()
        if row:
            return str(row[0])
        # Future stages hold period headroom; only current attempts enter the minute window.
        rpm, tpm = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(tokens), 0) FROM attempts WHERE provider=? AND time>?",
            (config.provider, now - 60),
        ).fetchone()
        if rpm >= config.capabilities.max_rpm:
            return "local_rate_limit"
        if tpm + item.tokens > config.capabilities.max_tpm:
            return "local_rate_limit"
        return HostedLedger._reported_reason(db, item, now)

    @staticmethod
    def _reported_reason(db: sqlite3.Connection, item: Reservation, now: float) -> str | None:
        windows = dict(
            db.execute(
                "SELECT counter, remaining FROM reported_windows WHERE account=? AND until>?",
                (item.config.account_key, now),
            )
        )
        if windows.get("requests", 1) < 1 or windows.get("tokens", item.tokens) < item.tokens:
            return "provider_reported_rate_limit"
        return None

    @staticmethod
    def _period_reason(db: sqlite3.Connection, stages: list[Reservation], now: float) -> str | None:
        config = stages[0].config
        planned_tokens = sum(item.tokens for item in stages)
        daily_neurons = config.capabilities.max_daily_neurons
        if daily_neurons is not None:
            used = db.execute(
                """SELECT COALESCE(SUM(neurons), 0) FROM (
                       SELECT neurons FROM attempts WHERE provider=? AND time>?
                       UNION ALL SELECT neurons FROM active_holds WHERE provider=?
                   )""",
                (config.provider, now - 86400, config.provider),
            ).fetchone()[0]
            if used + sum(item.neurons for item in stages) > daily_neurons:
                return "local_budget_exhausted"
        reported_calls = db.execute(
            "SELECT remaining FROM reported_windows WHERE account=? AND counter='requests' "
            "AND until>?",
            (config.account_key, now),
        ).fetchone()
        if reported_calls is not None:
            held = db.execute(
                "SELECT COUNT(*) FROM active_holds WHERE account=?", (config.account_key,)
            ).fetchone()[0]
            if held + len(stages) > reported_calls[0]:
                return "provider_reported_rate_limit"
        calls, tokens = db.execute(
            """SELECT COUNT(*), COALESCE(SUM(tokens), 0) FROM (
                   SELECT tokens FROM attempts WHERE time>?
                   UNION ALL SELECT tokens FROM active_holds
               )""",
            (now - 86400,),
        ).fetchone()
        if calls + len(stages) > _DAILY_CALLS or tokens + planned_tokens > _DAILY_TOKENS:
            return "shared_local_budget_exhausted"
        return None

    @staticmethod
    def _last_stage_ready_at(
        db: sqlite3.Connection, stages: list[Reservation], now: float
    ) -> float:
        config = stages[0].config
        rpm = config.capabilities.max_rpm
        tpm = config.capabilities.max_tpm
        attempts = list(
            db.execute(
                "SELECT time, tokens FROM attempts WHERE provider=? AND time>? ORDER BY time",
                (config.provider, now - 60),
            )
        )
        ready = now
        for item in stages:
            if item.tokens > tpm:
                return float("inf")
            while attempts and (
                len(attempts) >= rpm or sum(row[1] for row in attempts) + item.tokens > tpm
            ):
                ready = max(ready, attempts[0][0] + 60)
                attempts = [row for row in attempts[1:] if row[0] + 60 > ready]
            attempts.append((ready, item.tokens))
        return ready

    def hold_run(
        self,
        run: str,
        groups: list[list[tuple[str, Reservation]]],
        until: float,
        *,
        check_only: bool = False,
    ) -> tuple[bool, dict[HostedProvider, str]]:
        """A provider route must cover all planned stages before any stage can dispatch."""
        now = time.time()
        allowed = False
        denied: dict[HostedProvider, str] = {}
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM run_holds WHERE run = ?", (run,)).fetchone():
                return False, {group[0][1].config.provider: "already_reserved" for group in groups}
            for group in groups:
                first = group[0][1]
                provider = first.config.provider
                stages = [item for _, item in group]
                status = self._period_reason(db, stages, now)
                if any(item.tokens > item.config.capabilities.max_tpm for _, item in group):
                    status = "local_rate_limit"
                if status is None and self._last_stage_ready_at(db, stages, now) >= until:
                    status = "minute_window_exceeds_deadline"
                if status:
                    denied[provider] = status
                    continue
                if check_only:
                    return True, denied
                if not allowed:
                    steps = [step for step, _ in group]
                    placeholders = ",".join("?" for _ in steps)
                    used = db.execute(
                        f"SELECT 1 FROM steps WHERE step IN ({placeholders}) "
                        f"UNION SELECT 1 FROM active_holds WHERE step IN ({placeholders})",
                        (*steps, *steps),
                    ).fetchone()
                    if used:
                        return False, {provider: "already_reserved"}
                    db.execute("INSERT INTO run_holds VALUES (?, ?)", (run, until))
                    allowed = True
                db.executemany(
                    """INSERT INTO held_attempts
                       (run, step, provider, account, revision, tokens, output_tokens, neurons)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    [
                        (
                            run,
                            step,
                            provider,
                            item.config.account_key,
                            item.config.revision,
                            item.tokens,
                            item.output_tokens,
                            item.neurons,
                        )
                        for step, item in group
                    ],
                )
        return allowed, denied

    def next_minute_release(self) -> float | None:
        """Seconds until the oldest active reservation leaves the local minute window."""
        now = time.time()
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT MIN(time) FROM attempts WHERE time > ?", (now - 60,)
            ).fetchone()
        return max(0.05, row[0] + 60 - now + 0.05) if row and row[0] else None

    def provider_state(self, config: ProviderConfig) -> tuple[str, str | None, float | None]:
        now = time.time()
        with closing(self._connect()) as db:
            pause = db.execute(
                "SELECT reason, until FROM pauses WHERE scope IN (?, ?) AND until>? "
                "ORDER BY until DESC LIMIT 1",
                (config.account_key, config.revision, now),
            ).fetchone()
            if pause:
                reason, until = pause
                if reason == "provider_access_denied":
                    return "invalid_key", reason, None
                return "limited", reason, until
            ready = db.execute(
                "SELECT 1 FROM attempts WHERE provider=? AND json_valid(receipt) "
                "AND json_extract(receipt, '$.outcome')='schema_validated' "
                "AND json_extract(receipt, '$.transport')='hosted_http' "
                "AND json_extract(receipt, '$.consent_revision')=? LIMIT 1",
                (config.provider, config.revision),
            ).fetchone()
            return ("ready" if ready else "configured"), None, None

    def release_run(self, run: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("UPDATE run_holds SET until=0 WHERE run=?", (run,))
            db.execute("DELETE FROM held_attempts WHERE run=?", (run,))

    def sent(self, step: str, item: Reservation) -> str | None:
        """Keep a one-way marker even if the transport or process loses the result."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            reason = db.execute(
                "SELECT reason FROM pauses WHERE scope IN (?, ?, ?) "
                "AND until > ? ORDER BY until DESC",
                (item.config.account_key, item.config.revision, item.adapter_revision, now),
            ).fetchone()
            if reason:
                return str(reason[0])
            if reported := self._reported_reason(db, item, now):
                return reported
            changed = db.execute(
                "UPDATE attempts SET sent=1 WHERE step=? AND provider=? AND sent=0",
                (step, item.config.provider),
            ).rowcount
            if not changed:
                return "already_attempted"
            db.execute(
                "UPDATE reported_windows "
                "SET remaining=remaining-CASE counter WHEN 'requests' THEN 1 ELSE ? END "
                "WHERE account=? AND until>?",
                (item.tokens, item.config.account_key, now),
            )
            return None

    def finish(
        self,
        step: str,
        item: Reservation,
        receipt: str,
        pause: tuple[str, float, str] | None,
        tokens_in: int | None,
        tokens_out: int | None,
        windows: tuple[tuple[str, int, float], ...],
    ) -> None:
        # The reservation governs admission. Once settled, count what the provider says it
        # used, and keep the reservation when it says nothing.
        input_tokens = item.input_tokens if tokens_in is None else tokens_in
        output_tokens = item.output_tokens if tokens_out is None else tokens_out
        with closing(self._connect()) as db, db:
            db.execute(
                "UPDATE attempts SET receipt=?, tokens=?, neurons=? "
                "WHERE step=? AND provider=? AND sent=1",
                (
                    receipt,
                    input_tokens + output_tokens,
                    item.neurons_for(input_tokens, output_tokens),
                    step,
                    item.config.provider,
                ),
            )
            if pause:
                db.execute(
                    """INSERT INTO pauses VALUES (?, ?, ?)
                       ON CONFLICT(scope) DO UPDATE SET until=excluded.until, reason=excluded.reason
                       WHERE excluded.until > pauses.until""",
                    pause,
                )
            for counter, remaining, until in windows:
                db.execute(
                    """INSERT INTO reported_windows VALUES (?, ?, ?, ?)
                       ON CONFLICT(account, counter) DO UPDATE SET
                         remaining=CASE WHEN reported_windows.until <= ?
                           THEN excluded.remaining
                           ELSE min(reported_windows.remaining, excluded.remaining) END,
                         until=max(reported_windows.until, excluded.until)""",
                    (item.config.account_key, counter, remaining, until, time.time()),
                )

    def release_unused(self, step: str) -> None:
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM attempts WHERE step=? AND sent=0", (step,))
