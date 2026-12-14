import { Play } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { ApiRequestError, errorMessage } from "@/api/client";
import { UploadLink } from "@/components/DocumentNav";
import { Button, Field, Input, LinkButton, Select } from "@/components/ui/controls";
import { Notice, Skeleton } from "@/components/ui/feedback";
import { usePolicyPacks, useStartAssessment, useWorkspace } from "@/hooks/queries";
import { formatDate, plural } from "@/lib/format";
import { assessmentDateProblem, defaultAssessmentDate, policyChoices, today } from "@/lib/temporal";
import type { CircularSummary } from "@/types/api";

function runningRunId(error: unknown): string | null {
  if (!(error instanceof ApiRequestError) || error.code !== "assessment_in_progress") return null;
  const detail = error.detail as { run_id?: unknown } | undefined;
  return typeof detail?.run_id === "string" ? detail.run_id : null;
}

/** Start an assessment of one circular against the policy manuals a person picks. */
export function StartAssessment({
  circular,
  obligationCount,
  documentId,
}: {
  circular: CircularSummary;
  obligationCount: number;
  documentId?: string | null;
}) {
  const navigate = useNavigate();
  const workspace = useWorkspace();
  const start = useStartAssessment();
  const hintId = useId();
  const [chosenDate, setChosenDate] = useState<string | null>(null);
  const [selection, setSelection] = useState<"rules" | "auto" | null>(null);
  const [picked, setPicked] = useState<string[] | null>(null);
  const [filter, setFilter] = useState("");

  const date = chosenDate ?? defaultAssessmentDate(circular, today());
  const all = usePolicyPacks();
  const applicable = usePolicyPacks({ applicable: true, as_of: date || undefined });
  const manuals = policyChoices(all.data ?? [], applicable.data ?? [], date);
  const ready = manuals.filter((manual) => manual.blocked === null);
  // A single usable manual is the only possible answer; with several, the person chooses.
  const selectedNames = picked ?? (ready.length === 1 ? [ready[0].name] : []);
  const selected = ready.filter((manual) => selectedNames.includes(manual.name));
  const shown = manuals.filter((manual) => manual.name.toLowerCase().includes(filter.trim().toLowerCase()));

  const mode = selection ?? (workspace.data?.mode === "auto" ? "auto" : "rules");
  const unavailable = mode === "auto" && workspace.data !== undefined && !workspace.data.ai_available;
  const problem = assessmentDateProblem(circular, date);
  const loading = all.isPending || applicable.isPending || workspace.isPending;
  const running = runningRunId(start.error);
  const missing =
    obligationCount === 0
      ? "No obligations were found in this circular, so there is nothing to assess."
      : problem
        ? "Resolve the date problem above first."
        : !selected.length
          ? "Choose at least one policy manual."
          : null;

  // A server message is about the choices that were sent; changing them clears it.
  const { reset } = start;
  const choices = `${date}|${mode}|${selectedNames.join(",")}`;
  useEffect(() => reset(), [choices, reset]);

  const toggle = (name: string, on: boolean) =>
    setPicked(on ? [...selectedNames, name] : selectedNames.filter((item) => item !== name));

  const submit = () => {
    if (missing || unavailable || loading) return;
    const [primary, ...others] = selected.map((manual) => manual.pack.id);
    start.mutate(
      { circular_id: circular.id, policy_pack_id: primary, policy_pack_ids: others, mode, as_of: date },
      { onSuccess: ({ run_id }) => navigate(`/assessments/${run_id}`) },
    );
  };

  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      {all.data && all.data.length === 0 ? (
        <Notice tone="unavailable" title="No policy manual is uploaded yet">
          <p>Add your internal policy, then come back to compare it with this circular.</p>
          <div className="mt-2">
            <UploadLink kind="policy" />
          </div>
        </Notice>
      ) : (
        <fieldset className="flex min-w-0 flex-col gap-2">
          <legend className="mb-1 text-sm font-semibold text-ink">Policy manuals to compare</legend>
          {all.isError || applicable.isError ? (
            <p role="alert" className="text-sm text-error">
              The manuals could not be loaded. {errorMessage(all.error ?? applicable.error)}
            </p>
          ) : null}
          {loading ? <Skeleton lines={3} label="policy manuals" /> : null}
          {manuals.length > 6 ? (
            <Input
              type="search"
              aria-label="Find a manual"
              placeholder="Find a manual"
              value={filter}
              onChange={(event) => setFilter(event.target.value)}
            />
          ) : null}
          {!loading && manuals.length > 0 ? (
            <ul className="max-h-72 divide-y divide-rule overflow-y-auto border-y border-rule">
              {shown.map((manual) => (
                <li key={manual.name}>
                  <label className="flex items-start gap-2 py-2">
                    <input
                      type="checkbox"
                      className="mt-1 size-4 shrink-0 accent-current"
                      checked={selected.includes(manual)}
                      disabled={manual.blocked !== null}
                      onChange={(event) => toggle(manual.name, event.target.checked)}
                    />
                    <span className="min-w-0">
                      <span
                        className={
                          manual.blocked
                            ? "block break-words text-sm text-ink-soft"
                            : "block break-words text-sm font-semibold"
                        }
                      >
                        {manual.name}
                      </span>
                      <span className="block text-xs text-ink-soft">
                        Version {manual.pack.version} · {plural(manual.pack.clause_count, "clause")}
                        {manual.pack.effective_from
                          ? ` · effective ${formatDate(manual.pack.effective_from)}`
                          : ""}
                        {manual.blocked ? ` · ${manual.blocked}` : ""}
                      </span>
                    </span>
                  </label>
                </li>
              ))}
              {shown.length === 0 ? (
                <li className="py-2 text-sm text-ink-soft">No manual matches that name.</li>
              ) : null}
            </ul>
          ) : null}
          <p className="text-xs text-ink-soft" role="status">
            {plural(selected.length, "manual")} selected
          </p>
        </fieldset>
      )}

      <Field
        label="Assessment date"
        hint={`The circular and your policy are compared as they stood on this day.${
          circular.effective_from ? ` The circular takes effect ${formatDate(circular.effective_from)}.` : ""
        }`}
      >
        {({ id, describedBy }) => (
          <Input
            id={id}
            aria-describedby={describedBy}
            type="date"
            required
            value={date}
            onChange={(event) => setChosenDate(event.target.value)}
          />
        )}
      </Field>
      {problem ? (
        <Notice tone="warning" title={problem.title}>
          <p>{problem.detail}</p>
          <div className="mt-2 flex flex-wrap gap-2">
            {problem.use ? (
              <Button onClick={() => setChosenDate(problem.use!)}>Use {formatDate(problem.use)}</Button>
            ) : null}
            {problem.edit && documentId ? (
              <LinkButton to={`/documents/uploads/${documentId}?edit=1`}>Add the issue date</LinkButton>
            ) : null}
          </div>
        </Notice>
      ) : null}

      <Field
        label="Analysis mode"
        hint={
          mode === "auto"
            ? "Sends the relevant excerpts to the hosted model approved for this workspace."
            : "A local word-matching demo. It is not an AI judgement."
        }
      >
        {({ id, describedBy }) => (
          <Select
            id={id}
            aria-describedby={describedBy}
            value={mode}
            onChange={(event) => setSelection(event.target.value as "rules" | "auto")}
          >
            <option value="auto">AI Auto</option>
            <option value="rules">Rule-based comparison (demo)</option>
          </Select>
        )}
      </Field>
      {unavailable ? (
        <Notice tone="unavailable" title="AI Auto is unavailable">
          {workspace.data?.reason ?? "The workspace has no eligible hosted provider."}{" "}
          <Link to="/settings">Open workspace settings</Link>
        </Notice>
      ) : null}

      <div className="flex flex-col gap-1.5">
        <Button
          variant="primary"
          type="submit"
          busy={start.isPending}
          disabled={Boolean(missing) || unavailable || loading}
          aria-describedby={missing ? hintId : undefined}
          icon={<Play aria-hidden className="size-4" />}
          className="self-start"
        >
          {start.isPending ? "Starting" : "Start assessment"}
        </Button>
        {missing && !loading ? (
          <p id={hintId} className="text-sm text-ink-soft">
            {missing}
          </p>
        ) : null}
      </div>

      {running ? (
        <Notice
          tone="info"
          title="This comparison is already running"
          action={
            <Link to={`/assessments/${running}`} className="font-semibold text-ink">
              Open it
            </Link>
          }
        >
          Only one run per circular and manual can be in progress. Follow the running one instead.
        </Notice>
      ) : start.isError ? (
        <Notice tone="error" title="The assessment did not start">
          {errorMessage(start.error)}
        </Notice>
      ) : null}
    </form>
  );
}
