import { Link } from "react-router-dom";

import { UploadLink } from "@/components/DocumentNav";
import { Ident, ImpactTag, PageHeader, SyntheticTag } from "@/components/lexicon";
import { EmptyState, RequestError, Skeleton } from "@/components/ui/feedback";
import { useAssessments, useCirculars, useWorkspace } from "@/hooks/queries";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { formatDate, formatDateTime, plural } from "@/lib/format";
import { IMPACT_ORDER, providerLabel, RUN_STATUS } from "@/lib/labels";
import type { AssessmentSummary } from "@/types/api";

/** The desk surfaces recent work and the next analyst decision. */
export default function Overview() {
  useDocumentTitle("Overview");
  const runs = useAssessments({ limit: 20 });
  const latest = useCirculars({ limit: 5 });
  const workspace = useWorkspace();
  // Newest first: only the latest run of each comparison is still waiting for a person.
  const current = new Map<string, AssessmentSummary>();
  for (const run of runs.data?.items ?? []) {
    const key = [run.circular_id, run.policy_pack_id, ...(run.policy_pack_ids ?? [])].join(":");
    if (!current.has(key)) current.set(key, run);
  }
  const queue = [...current.values()]
    .filter((run) => run.status === "RUNNING" || run.status === "PENDING" || run.counts.decision_pending > 0)
    .slice(0, 6);
  const completed = runs.data?.items.find((run) => run.status === "COMPLETED" && run.counts.total > 0);
  const hasUploads = workspace.data?.scope !== "sample";

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Overview"
        context={
          <>
            <p>
              Add a circular and your policy, compare them, check each finding against its source, then export
              a report.
            </p>
            {workspace.data?.scope === "sample" && (
              <p className="mt-1">
                To upload PDFs, open your private workspace with <code>scripts/demo start private</code>.
              </p>
            )}
          </>
        }
        actions={<UploadLink />}
      />
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-ink-soft">
        {workspace.data?.scope === "sample" && <SyntheticTag>Fictional sample workspace</SyntheticTag>}
        {workspace.data?.scope === "private" && (
          <span className="font-semibold">Private local workspace</span>
        )}
        <Link to="/settings" className="font-semibold text-ink">
          {workspace.data?.mode === "auto"
            ? workspace.data.ai_available
              ? "AI Auto"
              : "AI Auto unavailable"
            : "Retrieval only for research"}
        </Link>
      </div>
      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1.55fr)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-5">
          <section aria-labelledby="review-queue" className="border border-rule bg-paper p-5 sm:p-6">
            <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-ink pb-2">
              <h2 id="review-queue" className="font-serif text-xl font-bold">
                Review queue
              </h2>
              <Link to="/assessments" className="text-sm font-semibold text-ink">
                All assessments
              </Link>
            </div>
            {runs.isPending && <Skeleton lines={5} label="review queue" />}
            {runs.isError && (
              <RequestError error={runs.error} what="assessments" onRetry={() => void runs.refetch()} />
            )}
            {runs.data && runs.data.total === 0 && (
              <EmptyState title="Start your first comparison">
                <ol className="ml-4 list-decimal space-y-1">
                  <li>
                    {hasUploads ? (
                      <Link to="/documents/upload?kind=policy">Add a policy manual</Link>
                    ) : (
                      <Link to="/documents/policies">Review the fictional policy manual</Link>
                    )}
                    .
                  </li>
                  <li>
                    <Link to="/documents">Open an indexed circular</Link> and start an assessment.
                  </li>
                  <li>Review each finding before using it in a report.</li>
                </ol>
              </EmptyState>
            )}
            {runs.data && runs.data.total > 0 && queue.length === 0 && (
              <EmptyState title="No recent findings awaiting review" />
            )}
            <ul className="divide-y divide-rule">
              {queue.map((item) => (
                <li
                  key={item.run_id}
                  className="grid items-baseline gap-1 py-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-x-3"
                >
                  <Link
                    to={`/assessments/${item.run_id}`}
                    className="break-words font-serif text-lg font-bold"
                  >
                    {item.circular_title ?? "Untitled circular"}
                  </Link>
                  <span className="text-sm font-semibold">
                    {item.counts.decision_pending
                      ? `${item.counts.decision_pending} to review`
                      : RUN_STATUS[item.status].label}
                  </span>
                  <p className="text-sm text-ink-soft">
                    {item.policy_pack_name ?? "Policy version unavailable"}
                    {item.policy_pack_version && ` · Version ${item.policy_pack_version}`} · run{" "}
                    {formatDateTime(item.created_at)}
                  </p>
                </li>
              ))}
            </ul>
          </section>
          {completed && (
            <section aria-labelledby="last-assessment" className="border border-rule bg-paper p-5 sm:p-6">
              <h2 id="last-assessment" className="border-b border-ink pb-2 font-serif text-xl font-bold">
                Latest completed assessment
              </h2>
              <Link
                to={`/assessments/${completed.run_id}`}
                className="mt-3 block break-words font-serif text-lg font-bold"
              >
                {completed.circular_title ?? "Untitled circular"}
              </Link>
              <p className="mt-1 text-sm text-ink-soft">
                {plural(completed.counts.total, "finding")} across{" "}
                {plural(completed.counts.assessed_obligations, "obligation")} ·{" "}
                {providerLabel(completed.provider, completed.attempted_providers)}
              </p>
              <ul className="mt-3 flex flex-wrap gap-x-3 gap-y-2">
                {IMPACT_ORDER.filter((impact) => completed.counts.by_impact[impact] > 0).map((impact) => (
                  <li key={impact}>
                    <Link
                      to={`/assessments/${completed.run_id}?impact=${impact}`}
                      className="inline-flex items-center gap-1 text-sm font-semibold"
                    >
                      <ImpactTag impact={impact} />
                      {completed.counts.by_impact[impact]}
                    </Link>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
        <section
          aria-labelledby="recent-circulars"
          className="min-w-0 border border-rule bg-paper p-5 sm:p-6"
        >
          <div className="flex flex-wrap items-baseline justify-between gap-2 border-b border-ink pb-2">
            <h2 id="recent-circulars" className="font-serif text-xl font-bold">
              Recent circulars
            </h2>
            <Link to="/documents" className="text-sm font-semibold text-ink">
              Document library
            </Link>
          </div>
          {latest.isPending && <Skeleton lines={5} label="circulars" />}
          {latest.isError && (
            <RequestError error={latest.error} what="circulars" onRetry={() => void latest.refetch()} />
          )}
          {latest.data?.total === 0 && (
            <EmptyState title="No indexed circulars">
              Upload a PDF to review its text and obligations.
            </EmptyState>
          )}
          <ul className="divide-y divide-rule">
            {latest.data?.items.map((circular) => (
              <li key={circular.id} className="space-y-1 py-3 last:pb-0">
                <Link
                  to={`/circulars/${circular.id}`}
                  className="block break-words font-serif text-lg font-bold"
                >
                  {circular.title}
                </Link>
                <p className="break-words text-xs text-ink-soft">
                  <Ident value={circular.circular_number} />
                </p>
                <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-ink-soft">
                  <span>{formatDate(circular.issue_date, "Issue date not confirmed")}</span>
                  <span>· {plural(circular.obligation_count, "obligation")}</span>
                  {circular.is_synthetic && <SyntheticTag />}
                </p>
              </li>
            ))}
          </ul>
        </section>
      </div>
    </div>
  );
}
