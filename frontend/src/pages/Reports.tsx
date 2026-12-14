import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { API_BASE, errorMessage } from "@/api/client";
import { endpoints, reportUrl } from "@/api/endpoints";
import { ImpactTag, PageHeader } from "@/components/lexicon";
import { Pager } from "@/components/Pager";
import { Button, Field, Input, LinkButton, Select } from "@/components/ui/controls";
import { EmptyState, Notice, RequestError, Skeleton } from "@/components/ui/feedback";
import { useAssessment, useAssessments, useSetDecision } from "@/hooks/queries";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { formatDate, formatDateTime, plural } from "@/lib/format";
import { DECISION, methodLabel } from "@/lib/labels";
import type { Finding, ReportRevision } from "@/types/api";

const LIMIT = 25;
const STATUS: Record<ReportRevision["status"], string> = {
  DRAFT: "Draft",
  PARTIAL: "Partial",
  REVIEWED: "Reviewed",
};

export function Reports() {
  useDocumentTitle("Reports");
  const [params, setParams] = useSearchParams();
  const offset = Math.max(0, Number(params.get("offset")) || 0);
  const runs = useAssessments({ limit: LIMIT, offset });

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Reports"
        context="Open an assessment to preview its evidence and save a PDF revision."
        actions={<LinkButton to="/reports/actions">Action tracker</LinkButton>}
      />
      <section
        aria-label="Assessments with report previews"
        className="max-w-5xl border border-rule bg-paper p-5 sm:p-7"
      >
        {runs.isPending && <Skeleton label="assessments" />}
        {runs.isError && (
          <RequestError error={runs.error} what="assessments" onRetry={() => void runs.refetch()} />
        )}
        {runs.data?.total === 0 && (
          <EmptyState
            title="No assessment reports yet"
            action={<Link to="/assessments">Open assessments</Link>}
          >
            Reports are built from saved findings and analyst decisions.
          </EmptyState>
        )}
        <ul className="divide-y divide-rule">
          {runs.data?.items.map((run) => (
            <li key={run.run_id} className="flex flex-wrap items-baseline justify-between gap-2 py-3">
              <Link
                to={`/reports/${run.run_id}`}
                className="min-w-0 break-words font-serif text-lg font-bold"
              >
                {run.circular_title ?? "Untitled circular"}
              </Link>
              <span className="text-sm text-ink-soft">
                {run.counts.decision_accepted + run.counts.decision_rejected} of{" "}
                {plural(run.counts.total, "finding")} decided · {formatDateTime(run.created_at)}
              </span>
              <span className="w-full break-words text-sm text-ink-soft">
                {run.policy_pack_name ?? "Unknown manual"}
                {run.policy_pack_version ? ` (version ${run.policy_pack_version})` : ""} ·{" "}
                {methodLabel(run.provider, run.attempted_providers)}
              </span>
            </li>
          ))}
        </ul>
        {runs.data && (
          <Pager
            offset={offset}
            limit={LIMIT}
            total={runs.data.total}
            noun="assessments"
            onChange={(next) => setParams(next ? { offset: String(next) } : {})}
          />
        )}
      </section>
    </div>
  );
}

function ActionReview({ runId, finding }: { runId: string; finding: Finding }) {
  const save = useSetDecision(runId);
  // Only what has been typed or ticked. The rest follows the stored review.
  const [edits, setEdits] = useState<{ assignee?: string; closed?: boolean }>({});
  const assignee = edits.assignee ?? finding.action_assignee ?? "";
  const closed = edits.closed ?? Boolean(finding.action_closed);
  const canClose = finding.analyst_decision === "ACCEPTED";
  const trimmed = assignee.trim();
  const changed = trimmed !== (finding.action_assignee ?? "") || closed !== Boolean(finding.action_closed);

  return (
    <form
      className="space-y-2"
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate(
          {
            findingId: finding.id,
            decision: finding.analyst_decision,
            revision: finding.revision ?? 0,
            action_assignee: trimmed || null,
            action_closed: closed,
          },
          { onSuccess: () => setEdits({}) },
        );
      }}
    >
      <p className="text-sm font-semibold" role="status">
        {finding.action_closed ? "Action closed" : "Action open"}
        {finding.action_assignee ? ` · ${finding.action_assignee}` : " · Unassigned"}
      </p>
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Action owner">
          {({ id }) => (
            <Input
              id={id}
              maxLength={120}
              value={assignee}
              onChange={(event) => setEdits((now) => ({ ...now, assignee: event.target.value }))}
            />
          )}
        </Field>
        <label className="flex min-h-10 items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={closed}
            disabled={!closed && (!canClose || !trimmed)}
            onChange={(event) => setEdits((now) => ({ ...now, closed: event.target.checked }))}
          />
          Mark closed
        </label>
        <Button
          type="submit"
          busy={save.isPending}
          disabled={!changed || (closed && (!canClose || !trimmed))}
        >
          Save action
        </Button>
      </div>
      {!canClose && <p className="text-sm text-ink-soft">Accept the finding before closing its action.</p>}
      {save.isError && (
        <Notice title="Could not save action" tone="error">
          {errorMessage(save.error)}
        </Notice>
      )}
    </form>
  );
}

export function Actions() {
  useDocumentTitle("Action tracker");
  const runs = useAssessments({ limit: LIMIT });
  const [params, setParams] = useSearchParams();
  const selected = params.get("run") ?? runs.data?.items[0]?.run_id ?? null;
  const status = params.get("decision") ?? "";
  const run = useAssessment(selected);
  const tracked = run.data?.findings.filter(
    (finding) =>
      finding.impact_type !== "ALREADY_COVERED" ||
      finding.proposed_text ||
      finding.draft_recommendation ||
      finding.target_date ||
      finding.source_deadline ||
      finding.action_assignee ||
      finding.action_closed,
  );
  const shown = tracked?.filter((finding) => !status || finding.analyst_decision === status);

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Action tracker"
        context="Assign an owner to each gap or change, set a target, and close it when the policy is updated."
        actions={<LinkButton to="/reports">Reports</LinkButton>}
      />
      <section
        aria-label="Saved actions"
        className="max-w-5xl space-y-4 border border-rule bg-paper p-5 sm:p-7"
      >
        {runs.isPending && <Skeleton label="assessments" />}
        {runs.isError && (
          <RequestError error={runs.error} what="assessments" onRetry={() => void runs.refetch()} />
        )}
        {runs.data?.total === 0 && (
          <EmptyState
            title="No assessments available"
            action={<Link to="/documents">Choose a circular</Link>}
          />
        )}
        {Boolean(runs.data?.items.length) && (
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Recent assessment">
              {({ id }) => (
                <Select
                  id={id}
                  value={selected ?? ""}
                  onChange={(event) => setParams({ run: event.target.value })}
                >
                  {selected && !runs.data?.items.some((item) => item.run_id === selected) && (
                    <option value={selected}>{run.data?.circular_title ?? "Linked assessment"}</option>
                  )}
                  {runs.data?.items.map((item) => (
                    <option key={item.run_id} value={item.run_id}>
                      {item.circular_title ?? "Untitled circular"} ·{" "}
                      {item.policy_pack_name ?? "Unknown manual"} · {formatDateTime(item.created_at)}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
            <Field label="Analyst decision">
              {({ id }) => (
                <Select
                  id={id}
                  value={status}
                  onChange={(event) =>
                    setParams({ ...(selected ? { run: selected } : {}), decision: event.target.value })
                  }
                >
                  <option value="">All decisions</option>
                  <option value="PENDING">Not yet decided</option>
                  <option value="ACCEPTED">Accepted</option>
                  <option value="REJECTED">Rejected</option>
                </Select>
              )}
            </Field>
          </div>
        )}
        {selected && run.isPending && <Skeleton label="actions" />}
        {run.isError && (
          <RequestError error={run.error} what="assessment actions" onRetry={() => void run.refetch()} />
        )}
        {selected && run.data && (
          <>
            <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-ink pb-2">
              <h2 className="font-serif text-xl font-bold">{plural(shown?.length ?? 0, "saved action")}</h2>
              <Link to={`/assessments/${selected}`} className="text-sm font-semibold">
                Review assessment
              </Link>
            </div>
            {shown?.length === 0 && (
              <EmptyState
                title={
                  status ? "No actions match this decision" : "No gaps, policy changes or dates to track"
                }
              />
            )}
            <ul className="divide-y divide-rule">
              {shown?.map((finding) => (
                <li key={finding.id} className="space-y-2 py-4">
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <ImpactTag impact={finding.impact_type} />
                    <span className="font-semibold">{DECISION[finding.analyst_decision]}</span>
                    {finding.target_date && <span>· Analyst target {formatDate(finding.target_date)}</span>}
                  </div>
                  {finding.source_deadline && (
                    <p className="text-sm">
                      <span className="font-semibold">Circular deadline</span>{" "}
                      {formatDate(finding.source_deadline)}
                      {finding.source_deadline_quote && (
                        <span className="text-muted"> · {finding.source_deadline_quote}</span>
                      )}
                    </p>
                  )}
                  <h3 className="break-words font-serif text-lg font-bold">
                    {finding.policy_clause_id === null
                      ? "No supporting policy clause"
                      : ["Policy clause", finding.clause_number, finding.clause_heading]
                          .filter(Boolean)
                          .join(" ")}
                  </h3>
                  <p className="text-sm text-ink-soft">
                    <span className="font-semibold">Requirement</span> {finding.obligation_text}
                  </p>
                  {(finding.proposed_text ?? finding.draft_recommendation) && (
                    <p className="doc-text whitespace-pre-wrap">
                      {finding.proposed_text ?? finding.draft_recommendation}
                    </p>
                  )}
                  <ActionReview key={finding.id} runId={selected} finding={finding} />
                  <Link
                    to={`/assessments/${selected}?finding=${finding.id}`}
                    className="text-sm font-semibold"
                  >
                    Open evidence and update review
                  </Link>
                  <details className="text-sm">
                    <summary className="font-semibold">Evidence path</summary>
                    <ol className="ml-2 mt-2 space-y-2 border-l-2 border-rule pl-4">
                      <li>
                        <Link
                          to={`/circulars/${finding.circular_id}?evidence=${finding.obligation_char_start}:${finding.obligation_char_end}`}
                        >
                          Circular · Obligation {finding.obligation_id}
                        </Link>
                      </li>
                      {finding.policy_clause_id !== null ? (
                        <li>
                          <Link
                            to={`/documents/policies/${finding.policy_pack_id ?? run.data!.policy_pack_id}#clause-${finding.policy_clause_id}`}
                          >
                            Compared policy clause {finding.clause_number ?? finding.policy_clause_id}
                          </Link>
                        </li>
                      ) : (
                        <li>No supporting policy clause</li>
                      )}
                      <li>
                        <Link to={`/assessments/${selected}?finding=${finding.id}`}>
                          Finding {finding.id} · {DECISION[finding.analyst_decision]}
                        </Link>
                      </li>
                    </ol>
                  </details>
                </li>
              ))}
            </ul>
          </>
        )}
      </section>
    </div>
  );
}

function previewUrl(runId: string, options: URLSearchParams) {
  return `${API_BASE}/assessments/${encodeURIComponent(runId)}/report.html?${options}`;
}

function ReportFrame({ src }: { src: string }) {
  const [loading, setLoading] = useState(true);
  return (
    <div className="relative">
      {loading && (
        <p
          role="status"
          className="pointer-events-none absolute inset-x-0 top-3 text-center text-sm text-ink-soft"
        >
          Loading report preview…
        </p>
      )}
      <iframe
        title="Management report preview"
        src={src}
        sandbox=""
        onLoad={() => setLoading(false)}
        className="h-[38rem] w-full border border-rule bg-paper print:h-screen"
      />
    </div>
  );
}

export function ReportPreview() {
  useDocumentTitle("Report preview");
  const { runId = "" } = useParams();
  const run = useAssessment(runId);
  const history = useQuery({
    queryKey: ["report-revisions", runId],
    queryFn: () => endpoints.reports(runId),
    // Decisions saved elsewhere change which revisions are current.
    refetchOnMount: "always",
  });
  const queryClient = useQueryClient();
  const [includeNotes, setIncludeNotes] = useState(false);
  const [includeSourceContent, setIncludeSourceContent] = useState(false);
  const save = useMutation({
    mutationFn: () => endpoints.createReport(runId, includeNotes, includeSourceContent),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ["report-revisions", runId] }),
  });
  const data = run.data;
  const currentPreview = previewUrl(
    runId,
    new URLSearchParams({
      include_notes: String(includeNotes),
      include_source_content: String(includeSourceContent),
    }),
  );

  return (
    <div className="flex flex-col gap-5">
      <Link to="/reports" className="self-start text-sm font-semibold">
        Reports
      </Link>
      <PageHeader
        title="Management report"
        context="Preview the current assessment. A saved PDF revision pins its findings and review decisions."
      />
      {run.isPending && <Skeleton label="assessment report" />}
      {run.isError && <RequestError error={run.error} what="the report" onRetry={() => void run.refetch()} />}
      {data && (
        <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_22rem]">
          <section
            className="min-w-0 space-y-3 border border-rule bg-paper p-4 sm:p-5"
            aria-labelledby="report-preview"
          >
            <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-ink pb-2">
              <h2 id="report-preview" className="break-words font-serif text-xl font-bold">
                {data.circular_title ?? "Untitled circular"}
              </h2>
              <a href={currentPreview} target="_blank" rel="noreferrer" className="text-sm font-semibold">
                Open HTML preview in a new tab
              </a>
            </div>
            <p className="text-sm text-ink-soft">Live preview: built from the latest saved decisions.</p>
            <ReportFrame key={currentPreview} src={currentPreview} />
          </section>
          <aside className="min-w-0 space-y-4 border border-rule bg-paper p-5" aria-labelledby="pdf-options">
            <h2 id="pdf-options" className="border-b border-ink pb-2 font-serif text-xl font-bold">
              Save PDF
            </h2>
            <p className="text-sm text-ink-soft">
              Check the preview before sharing. Private source text, analysis, and analyst notes are excluded
              by default.
            </p>
            <label className="flex items-start gap-2">
              <input
                className="mt-1"
                type="checkbox"
                checked={includeSourceContent}
                onChange={(event) => setIncludeSourceContent(event.target.checked)}
              />
              Include private source text and analysis
            </label>
            <label className="flex items-start gap-2">
              <input
                className="mt-1"
                type="checkbox"
                checked={includeNotes}
                onChange={(event) => setIncludeNotes(event.target.checked)}
              />
              Include analyst notes and draft edits, plus action owners
            </label>
            <p className="text-sm text-ink-soft">
              <Link to={`/reports/actions?run=${runId}`}>Open this assessment’s action tracker</Link>
            </p>
            <Button
              variant="primary"
              busy={save.isPending}
              onClick={() => save.mutate()}
              icon={<Download aria-hidden className="size-4" />}
            >
              Save a PDF revision
            </Button>
            {save.isError && <RequestError error={save.error} what="the PDF revision" />}
            {save.data && (
              <p role="status">
                <a className="font-semibold" href={reportUrl(runId, save.data.revision)}>
                  Download saved PDF
                </a>{" "}
                · {STATUS[save.data.status]}
              </p>
            )}
            <section aria-labelledby="pdf-revisions">
              <h3 id="pdf-revisions" className="border-b border-rule pb-2 font-serif text-lg font-bold">
                Saved revisions
              </h3>
              <p className="mt-2 text-sm text-ink-soft">
                Each revision is a fixed copy. A later decision does not change it, so save a new revision to
                include it.
              </p>
              {history.isPending && <Skeleton label="saved revisions" />}
              {history.isError && (
                <RequestError
                  error={history.error}
                  what="saved revisions"
                  onRetry={() => void history.refetch()}
                />
              )}
              {history.data?.length === 0 && (
                <p className="mt-2 text-sm text-ink-soft">No PDF revision saved.</p>
              )}
              <ul className="divide-y divide-rule">
                {history.data?.map((entry) => (
                  <li key={entry.revision} className="grid gap-1 py-2 text-sm">
                    <a
                      className="inline-flex min-h-8 items-center font-semibold"
                      href={reportUrl(runId, entry.revision)}
                    >
                      Download {STATUS[entry.status].toLowerCase()} PDF
                    </a>
                    <a
                      href={previewUrl(runId, new URLSearchParams({ revision: entry.revision }))}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex min-h-8 items-center"
                    >
                      Open revision HTML preview in a new tab
                    </a>
                    <time dateTime={entry.created_at} className="text-ink-soft">
                      {formatDateTime(entry.created_at)}
                    </time>
                    {entry.decisions_current !== undefined && (
                      <p className="font-semibold">
                        {entry.decisions_current
                          ? "Matches the current decisions"
                          : "Older: decisions have changed since"}
                      </p>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          </aside>
        </div>
      )}
    </div>
  );
}
