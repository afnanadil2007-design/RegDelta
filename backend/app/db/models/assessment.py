"""Assessments, their findings, and the persisted agent trace.

An assessment pairs one circular with one policy pack. Its agent run records
every graph-node execution as an ``AgentStep``; the SSE stream and the
evaluation's latency report both read those rows.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    UUID,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models.enums import (
    AnalystDecision,
    AssessmentStatus,
    ImpactType,
    QuoteStatus,
    StepStatus,
    db_enum,
)


class Assessment(Base):
    __tablename__ = "assessments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Public identifier used in URLs and the SSE stream.
    run_id: Mapped[uuid.UUID] = mapped_column(UUID, unique=True, index=True, default=uuid.uuid4)
    circular_id: Mapped[int] = mapped_column(
        ForeignKey("circulars.id", ondelete="CASCADE"), index=True
    )
    policy_pack_id: Mapped[int] = mapped_column(
        ForeignKey("policy_packs.id", ondelete="CASCADE"), index=True
    )
    as_of_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[AssessmentStatus] = mapped_column(
        db_enum(AssessmentStatus, "assessment_status"),
        index=True,
        default=AssessmentStatus.PENDING,
    )
    error_reason: Mapped[str | None] = mapped_column(Text)
    memo: Mapped[str | None] = mapped_column(Text)
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    cancel_requested: Mapped[bool] = mapped_column(default=False, server_default="false")
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    # Estimated list-price cost of the calls whose model has a known price.
    total_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    # Calls whose model has no list price; when non-zero the cost is partial.
    unpriced_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Obligation tasks that failed outright (not counting quote failures).
    failed_tasks: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Finding(Base):
    """One obligation judged against one policy clause (or against none)."""

    __tablename__ = "findings"
    __table_args__ = (Index("ix_findings_assessment_impact", "assessment_id", "impact_type"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("assessments.id", ondelete="CASCADE"), index=True
    )
    obligation_id: Mapped[int] = mapped_column(
        ForeignKey("obligations.id", ondelete="CASCADE"), index=True
    )
    policy_clause_id: Mapped[int | None] = mapped_column(
        ForeignKey("policy_clauses.id", ondelete="SET NULL"), index=True
    )
    impact_type: Mapped[ImpactType] = mapped_column(db_enum(ImpactType, "impact_type"), index=True)
    rationale: Mapped[str] = mapped_column(Text)
    # The judge's self-reported 0–1 score: uncalibrated, and null when no
    # judgement was made.
    confidence: Mapped[float | None] = mapped_column(Float)
    # Offsets into Circular.full_text and into the policy pack source.
    circular_span_start: Mapped[int | None] = mapped_column(Integer)
    circular_span_end: Mapped[int | None] = mapped_column(Integer)
    clause_span_start: Mapped[int | None] = mapped_column(Integer)
    clause_span_end: Mapped[int | None] = mapped_column(Integer)
    quote_status: Mapped[QuoteStatus] = mapped_column(
        db_enum(QuoteStatus, "quote_status"), index=True
    )
    # Why the last verification attempt failed, when quote_status is FAILED.
    verification_note: Mapped[str | None] = mapped_column(Text)
    # The judge's quote that was not found in its source (FAILED only). Which
    # side it belongs to follows from the spans: the side without offsets.
    unlocated_quote: Mapped[str | None] = mapped_column(Text)
    verification_attempts: Mapped[int] = mapped_column(Integer, default=0)
    analyst_decision: Mapped[AnalystDecision] = mapped_column(
        db_enum(AnalystDecision, "analyst_decision"),
        index=True,
        default=AnalystDecision.PENDING,
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WorkspaceState(Base):
    __tablename__ = "workspace_state"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB)


class ReportRevision(Base):
    __tablename__ = "report_revisions"
    __table_args__ = (
        UniqueConstraint("assessment_id", "digest", name="uq_report_assessment_digest"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID, primary_key=True, default=uuid.uuid4)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("assessments.id", ondelete="CASCADE"), index=True
    )
    digest: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID, unique=True, index=True, default=uuid.uuid4)
    assessment_id: Mapped[int] = mapped_column(
        ForeignKey("assessments.id", ondelete="CASCADE"), index=True
    )
    # app.ai.graph.build.GRAPH_VERSION of the code that ran it.
    graph_version: Mapped[str] = mapped_column(String(32))
    # What produced the run's judgements, e.g. ("groq", "openai/gpt-oss-20b")
    # or ("deterministic", "rules-v1"). Null for runs recorded before 0004.
    provider: Mapped[str | None] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[AssessmentStatus] = mapped_column(
        db_enum(AssessmentStatus, "assessment_status"), default=AssessmentStatus.PENDING
    )
    error: Mapped[str | None] = mapped_column(Text)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Last step sequence handed out; claimed atomically with UPDATE … RETURNING
    # (migration 0003) so concurrent workers never collide on uq_agent_step_seq.
    next_step_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class AgentStep(Base):
    __tablename__ = "agent_steps"
    __table_args__ = (
        UniqueConstraint("agent_run_id", "seq", name="uq_agent_step_seq"),
        Index("ix_agent_steps_run_seq", "agent_run_id", "seq"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    agent_run_id: Mapped[int] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
    node: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[StepStatus] = mapped_column(
        db_enum(StepStatus, "step_status"), default=StepStatus.RUNNING
    )
    summary: Mapped[str | None] = mapped_column(Text)
    inputs: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    outputs: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    # Null when a call in this step used a model with no list price.
    cost_usd: Mapped[float | None] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
