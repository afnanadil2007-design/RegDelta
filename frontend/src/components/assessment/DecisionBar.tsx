import { useQuery } from "@tanstack/react-query";
import { Check, LoaderCircle, Undo2, X, type LucideIcon } from "lucide-react";
import { useRef, useState } from "react";

import { ApiRequestError, errorMessage } from "@/api/client";
import { endpoints } from "@/api/endpoints";
import { DecisionMark } from "@/components/lexicon";
import { Button, Field, Input } from "@/components/ui/controls";
import { Notice } from "@/components/ui/feedback";
import { useSetDecision } from "@/hooks/queries";
import { formatDate, formatDateTime } from "@/lib/format";
import { DECISION } from "@/lib/labels";
import type { AnalystDecision, Finding } from "@/types/api";

type Action = "accept" | "reject" | "clarify" | "clear" | "save";
type Edits = { notes?: string; draft?: string; target?: string };

// Stays focusable while saving: a disabled button drops keyboard focus to the page.
const BUSY = "aria-disabled:cursor-not-allowed aria-disabled:opacity-50";

/**
 * Accept or reject one finding. The saved decision is shown only after the
 * server confirms it, with a visible "Saved" line; a failure says so and keeps
 * the previous decision.
 * Render it with ``key={finding.id}`` so each finding starts clean.
 */
export function DecisionBar({ finding, runId }: { finding: Finding; runId: string }) {
  const mutation = useSetDecision(runId);
  const [announcement, setAnnouncement] = useState("");
  const [action, setAction] = useState<Action>("accept");
  // Only what the analyst has typed. Untouched fields follow the stored review.
  const [edits, setEdits] = useState<Edits>({});
  // The revision that typing started from, so a change made elsewhere is reported.
  const [editedFrom, setEditedFrom] = useState<number>();
  const inFlight = useRef(false);

  const stored = {
    notes: finding.notes ?? "",
    draft: finding.proposed_text ?? finding.draft_recommendation ?? "",
    target: finding.target_date ?? "",
  };
  const { notes, draft, target } = { ...stored, ...edits };
  const dirty = notes !== stored.notes || draft !== stored.draft || target !== stored.target;

  const edit = (change: Edits) => {
    if (editedFrom === undefined) setEditedFrom(finding.revision);
    // "Saved" must not linger beside text that has not been saved.
    setAnnouncement("");
    setEdits((current) => ({ ...current, ...change }));
  };
  const discardEdits = () => {
    setEdits({});
    setEditedFrom(undefined);
  };

  const decide = (next: Action, decision: AnalystDecision, clarification?: boolean) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setAction(next);
    setAnnouncement("");
    mutation.mutate(
      {
        findingId: finding.id,
        decision,
        revision: dirty ? (editedFrom ?? finding.revision) : finding.revision,
        notes: notes.trim() || null,
        proposed_text: draft.trim() || null,
        target_date: target || null,
        ...(clarification === undefined ? {} : { clarification_requested: clarification }),
      },
      {
        onSuccess: (saved) => {
          discardEdits();
          setAnnouncement(
            next === "clarify"
              ? "Clarification requested. Saved."
              : next === "clear"
                ? "Decision cleared. Saved."
                : next === "save"
                  ? "Notes and draft saved."
                  : `${DECISION[saved.analyst_decision]}. Saved.`,
          );
        },
        onSettled: () => {
          inFlight.current = false;
        },
      },
    );
  };

  const current = finding.analyst_decision;
  const clarifying = Boolean(finding.clarification_requested);
  const saving = mutation.isPending;
  const status = saving ? "Saving…" : dirty ? "Unsaved changes." : announcement;
  const isConflict = mutation.error instanceof ApiRequestError && mutation.error.status === 409;
  const state = (name: Action) => ({
    "aria-disabled": saving || undefined,
    "aria-busy": (saving && action === name) || undefined,
    className: BUSY,
  });
  const icon = (name: Action, Icon?: LucideIcon) =>
    saving && action === name ? (
      <LoaderCircle aria-hidden className="size-4 animate-spin" />
    ) : Icon ? (
      <Icon aria-hidden className="size-4" />
    ) : undefined;
  return (
    <div className="flex flex-col gap-3 border-t-[1.5px] border-ink pt-3">
      <div>
        <p className="text-sm font-semibold text-ink">Your decision</p>
        <DecisionMark decision={current} decidedAt={finding.decided_at} />
        {clarifying && <p className="text-sm">Clarification requested</p>}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button
          {...state("accept")}
          variant={current === "ACCEPTED" ? "primary" : "secondary"}
          aria-pressed={current === "ACCEPTED"}
          icon={icon("accept", Check)}
          onClick={() => decide("accept", "ACCEPTED")}
        >
          Accept
        </Button>
        <Button
          {...state("reject")}
          variant={current === "REJECTED" ? "primary" : "secondary"}
          aria-pressed={current === "REJECTED"}
          icon={icon("reject", X)}
          onClick={() => decide("reject", "REJECTED")}
        >
          Reject
        </Button>
        <Button
          {...state("clarify")}
          variant={clarifying ? "primary" : "quiet"}
          aria-pressed={clarifying}
          icon={icon("clarify")}
          onClick={() => decide("clarify", "PENDING", true)}
        >
          Request clarification
        </Button>
        {current !== "PENDING" || clarifying ? (
          <Button
            {...state("clear")}
            variant="quiet"
            icon={icon("clear", Undo2)}
            onClick={() => decide("clear", "PENDING", false)}
          >
            Clear
          </Button>
        ) : null}
      </div>
      {/* Always mounted, so a screen reader hears the change; shown once there is one. */}
      <p
        role="status"
        aria-live="polite"
        className={status ? "flex items-center gap-1.5 text-sm font-semibold text-ink" : "sr-only"}
      >
        {!saving && !dirty && announcement && <Check aria-hidden className="size-4" />}
        {status}
      </p>
      {finding.revision !== undefined && (
        <details className="border-t border-rule pt-2">
          <summary className="font-semibold">Proposed policy change and review notes</summary>
          <div className="mt-3 flex flex-col gap-3">
            {draft.trim() && draft !== finding.clause_text && (
              <section className="space-y-3 border border-rule p-3" aria-label="Policy redline">
                {finding.clause_text && (
                  <div className="space-y-1">
                    <p className="text-sm font-semibold">Original wording · removed</p>
                    <p className="doc-text whitespace-pre-wrap">
                      <del className="bg-error-tint">{finding.clause_text}</del>
                    </p>
                  </div>
                )}
                <div className="space-y-1">
                  <p className="text-sm font-semibold">
                    {finding.clause_text ? "Draft replacement · added" : "Draft insertion · added"}
                  </p>
                  <p className="doc-text whitespace-pre-wrap">
                    <ins className="bg-impact-covered-tint">{draft}</ins>
                  </p>
                </div>
              </section>
            )}
            <Field
              label={finding.clause_text ? "Proposed replacement text" : "Proposed insertion"}
              hint="Saved to this finding as a draft. The original policy remains in the source library."
            >
              {({ id, describedBy }) => (
                <textarea
                  id={id}
                  aria-describedby={describedBy}
                  value={draft}
                  maxLength={4000}
                  disabled={mutation.isPending}
                  onChange={(event) => edit({ draft: event.target.value })}
                  rows={4}
                  className="doc-text w-full max-w-none rounded-control border border-ink-faint bg-raised px-3 py-2"
                />
              )}
            </Field>
            <Field label="Review notes">
              {({ id }) => (
                <textarea
                  id={id}
                  value={notes}
                  maxLength={4000}
                  onChange={(event) => edit({ notes: event.target.value })}
                  rows={3}
                  disabled={mutation.isPending}
                  className="w-full rounded-control border border-ink-faint bg-raised px-3 py-2"
                />
              )}
            </Field>
            <Field label="Analyst target date" hint="Internal target for follow-up.">
              {({ id, describedBy }) => (
                <Input
                  id={id}
                  aria-describedby={describedBy}
                  type="date"
                  value={target}
                  disabled={mutation.isPending}
                  onChange={(event) => edit({ target: event.target.value })}
                />
              )}
            </Field>
            <Button
              onClick={() => decide("save", current)}
              disabled={!dirty || saving}
              busy={saving && action === "save"}
              className="self-start"
            >
              Save draft and notes
            </Button>
          </div>
        </details>
      )}
      {mutation.isError ? (
        <Notice
          tone="error"
          title="The decision was not saved"
          action={
            isConflict ? (
              <Button
                onClick={() => {
                  discardEdits();
                  mutation.reset();
                }}
              >
                Load current review
              </Button>
            ) : (
              <Button
                onClick={() =>
                  mutation.variables &&
                  decide(action, mutation.variables.decision, mutation.variables.clarification_requested)
                }
              >
                Try again
              </Button>
            )
          }
        >
          {errorMessage(mutation.error)} The finding still shows its last saved decision.
        </Notice>
      ) : null}
      {(finding.revision ?? 0) > 1 && <PreviousReviews finding={finding} />}
    </div>
  );
}

function PreviousReviews({ finding }: { finding: Finding }) {
  const [open, setOpen] = useState(false);
  const [offset, setOffset] = useState(0);
  const history = useQuery({
    queryKey: ["review-history", finding.id, finding.revision, offset],
    queryFn: () => endpoints.reviewHistory(finding.id, offset),
    enabled: open,
  });
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)} className="border-t border-rule pt-3">
      <summary className="text-sm font-semibold">Previous reviews</summary>
      {open && history.isPending && (
        <p role="status" className="mt-2 text-sm">
          Loading previous reviews
        </p>
      )}
      {history.isError && (
        <p role="alert" className="mt-2 text-sm">
          {errorMessage(history.error)}
        </p>
      )}
      {history.data && (
        <>
          <ol className="my-2 divide-y divide-rule">
            {history.data.items.map((item) => (
              <li key={item.revision} className="space-y-2 py-3 text-sm">
                <p>
                  <strong>
                    {item.clarification_requested
                      ? "Clarification requested"
                      : item.decision
                        ? DECISION[item.decision]
                        : "Review recorded"}
                  </strong>
                  {" · "}
                  {item.changed_at ? formatDateTime(item.changed_at) : "Time unrecorded"}
                  {" · Local operator"}
                </p>
                {item.target_date && <p>Analyst target {formatDate(item.target_date)}</p>}
                {item.action_assignee && (
                  <p>
                    {item.action_closed ? "Action closed" : "Action open"} · {item.action_assignee}
                  </p>
                )}
                {item.proposed_text && <p className="doc-text whitespace-pre-wrap">{item.proposed_text}</p>}
                {item.notes && <p className="whitespace-pre-wrap">{item.notes}</p>}
              </li>
            ))}
          </ol>
          {history.data.total > 10 && (
            <div className="flex flex-wrap gap-2">
              <Button disabled={offset === 0} onClick={() => setOffset(offset - 10)}>
                Newer reviews
              </Button>
              <Button disabled={offset + 10 >= history.data.total} onClick={() => setOffset(offset + 10)}>
                Older reviews
              </Button>
            </div>
          )}
        </>
      )}
    </details>
  );
}
