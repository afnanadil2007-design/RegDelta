import { useQuery } from "@tanstack/react-query";
import { CalendarClock, CircleCheck, CircleSlash, Hourglass } from "lucide-react";
import { type ReactNode, useEffect, useId, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { endpoints } from "@/api/endpoints";
import { GuideHead, Ident, PageHeader, ShoulderArrow, SyntheticTag } from "@/components/lexicon";
import {
  isAbort,
  ModeControl,
  QueryField,
  SubmitOrCancel,
  useCancellableSearch,
  useElapsed,
} from "@/components/SearchForm";
import { SearchResults } from "@/components/SearchResults";
import { Button, Field, Input, Select } from "@/components/ui/controls";
import { EmptyState, Notice, RequestError, Skeleton } from "@/components/ui/feedback";
import { useCircular, useCirculars, useCircularsById, useWorkspace } from "@/hooks/queries";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { formatDate } from "@/lib/format";
import { applicabilityLabel, isIsoDate, today } from "@/lib/temporal";
import { queryTerms } from "@/lib/text";
import { cn } from "@/lib/utils";
import type { CircularApplicability, CircularDetail, RetrievalMode, Supersession } from "@/types/api";

/** An icon and its words; when the words wrap, the icon stays beside the first line. */
function Marked({ icon, className, children }: { icon: ReactNode; className?: string; children: ReactNode }) {
  return (
    <span className={cn("inline-flex items-start gap-1.5", className)}>
      <span className="flex h-[1.5em] shrink-0 items-center">{icon}</span>
      <span>{children}</span>
    </span>
  );
}

function StateLine({ reason, date }: { reason: string | null | undefined; date: string }) {
  const removed = reason === "source_superseded" || reason === "source_version_replaced";
  const Icon = reason === null ? CircleCheck : removed ? CircleSlash : Hourglass;
  return (
    <Marked
      icon={<Icon aria-hidden className="size-4" />}
      className={reason === null ? "font-semibold text-impact-covered" : "text-ink-soft"}
    >
      {applicabilityLabel(reason, formatDate(date))}
    </Marked>
  );
}

function relation(edge: Supersession, selectedId: number): string {
  const effective =
    edge.effective_date && edge.effective_date_source
      ? ` (source date ${formatDate(edge.effective_date)})`
      : " (effective date needs review)";
  if (edge.supersession_type === "partial") {
    return (
      (edge.superseding_circular_id === selectedId
        ? "Partly superseded by the selected circular"
        : "Partly supersedes the selected circular") + effective
    );
  }
  const amends = edge.supersession_type === "amends";
  if (edge.superseding_circular_id === selectedId) {
    return amends
      ? `Amended by the selected circular${effective}`
      : `Removal claimed by the selected circular${effective}`;
  }
  return amends
    ? `Amends the selected circular${effective}`
    : `Claims removal of the selected circular${effective}`;
}

function Relationships({ selected, pick }: { selected: CircularDetail; pick: (id: number) => void }) {
  const [view, setView] = useState<"map" | "list">("map");
  const [type, setType] = useState("");
  const edges = selected.supersessions.filter((edge) => !type || edge.supersession_type === type);
  const kinds = [...new Set(selected.supersessions.map((edge) => edge.supersession_type))];
  const verbs = {
    amends: "Amends",
    partial: "Partly supersedes",
    rescinds: "Rescinds",
    supersedes: "Supersedes",
  };
  return (
    <section
      aria-label="Regulatory relationships"
      className="space-y-4 border border-rule bg-paper p-5 sm:p-6"
    >
      <h2 className="border-b border-ink pb-2 font-serif text-xl font-bold">Regulatory relationships</h2>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <Field label="Relationship type" className="min-w-[11rem]">
          {({ id }) => (
            <Select id={id} value={type} onChange={(event) => setType(event.target.value)}>
              <option value="">All relationships</option>
              {kinds.map((kind) => (
                <option key={kind} value={kind}>
                  {verbs[kind]}
                </option>
              ))}
            </Select>
          )}
        </Field>
        <div className="flex gap-2">
          <Button aria-pressed={view === "map"} onClick={() => setView("map")}>
            Map
          </Button>
          <Button aria-pressed={view === "list"} onClick={() => setView("list")}>
            List
          </Button>
        </div>
      </div>
      {!edges.length ? (
        <p className="text-sm text-ink-soft">No recorded relations of this type.</p>
      ) : (
        <div>
          <p
            className={cn(
              "break-words text-sm font-semibold",
              view === "map" && "border border-ink bg-raised px-3 py-2",
            )}
          >
            {selected.circular.title}
          </p>
          <ul className={cn("divide-y divide-rule", view === "map" && "ml-3 border-l-2 border-rule pl-4")}>
            {edges.map((edge) => {
              const incoming = edge.direction === "incoming";
              const otherId = incoming ? edge.superseding_circular_id : edge.superseded_circular_id;
              const source =
                (incoming ? edge.superseding_number : edge.superseded_number) ?? edge.raw_reference;
              return (
                <li
                  key={`${edge.direction}-${edge.id}`}
                  className={cn(
                    "relative space-y-1 py-3",
                    view === "map" &&
                      "before:absolute before:-left-4 before:top-5 before:h-px before:w-3 before:bg-ink-faint",
                  )}
                >
                  <p className="text-xs font-semibold text-ink-soft">
                    {relation(edge, selected.circular.id)}
                  </p>
                  {otherId && edge.resolved ? (
                    <button
                      type="button"
                      onClick={() => pick(otherId)}
                      className="break-all text-left text-sm font-semibold underline"
                    >
                      <Ident value={source} />
                    </button>
                  ) : (
                    <p className="break-words text-sm">
                      Unresolved reference <Ident value={source} />
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </section>
  );
}

interface Node {
  detail: CircularDetail;
  edge: Supersession | null;
}

/** The selected circular and its direct predecessors and successors on one spine. */
function Timeline({
  selected,
  neighbours,
  date,
  applicability,
  children,
}: {
  selected: CircularDetail;
  neighbours: CircularDetail[];
  date: string;
  applicability: CircularApplicability | undefined;
  children?: React.ReactNode;
}) {
  const headId = useId();
  const nodes: Node[] = [
    { detail: selected, edge: null },
    ...neighbours.map((detail) => ({
      detail,
      edge:
        selected.supersessions.find(
          (s) =>
            s.superseded_circular_id === detail.circular.id ||
            s.superseding_circular_id === detail.circular.id,
        ) ?? null,
    })),
  ].sort((a, b) => (a.detail.circular.issue_date ?? "").localeCompare(b.detail.circular.issue_date ?? ""));
  const markerAt = nodes.findIndex((n) => (n.detail.circular.issue_date ?? "") > date);
  const rows: (Node | "marker")[] = [...nodes];
  rows.splice(markerAt === -1 ? rows.length : markerAt, 0, "marker");

  return (
    <section aria-labelledby={headId} className="flex flex-col gap-4 bg-paper px-4 py-4 sm:px-6">
      <GuideHead
        id={headId}
        first={formatDate(nodes[0]?.detail.circular.issue_date)}
        title="Timeline"
        last={formatDate(nodes[nodes.length - 1]?.detail.circular.issue_date)}
      />
      {neighbours.length === 0 && selected.supersessions.length === 0 ? (
        <p className="text-sm text-ink-soft">
          No other circular supersedes, rescinds, or amends this one, and it changes no other.
        </p>
      ) : null}
      <ol className="relative flex flex-col before:absolute before:bottom-3 before:left-[6.75rem] before:top-3 before:w-px before:bg-ink sm:before:left-[7.75rem]">
        {rows.map((row) => {
          if (row === "marker") {
            return (
              <li
                key="marker"
                className="grid grid-cols-[6.25rem_1rem_minmax(0,1fr)] items-center gap-x-2 py-2 sm:grid-cols-[7.25rem_1rem_minmax(0,1fr)]"
              >
                <span className="guide-words text-right text-ink">{formatDate(date)}</span>
                <span
                  aria-hidden
                  className="relative z-10 mx-auto size-3 rotate-45 border-[1.5px] border-ink bg-paper"
                />
                <span className="flex items-center gap-2 text-sm font-semibold text-ink">
                  <CalendarClock aria-hidden className="size-4" /> Chosen date
                  <span aria-hidden className="h-px flex-1 border-t-[1.5px] border-dashed border-ink" />
                </span>
              </li>
            );
          }
          const { detail, edge } = row;
          const isSelected = detail.circular.id === selected.circular.id;
          const reason = applicability?.reason_by_id[detail.circular.id];
          const undatedRemoval = detail.supersessions.some(
            (item) =>
              item.direction === "incoming" &&
              item.removes_from_force &&
              (!item.resolved || !item.effective_date_source),
          );
          return (
            <li
              key={detail.circular.id}
              className="grid grid-cols-[6.25rem_1rem_minmax(0,1fr)] gap-x-2 py-2 sm:grid-cols-[7.25rem_1rem_minmax(0,1fr)]"
            >
              <span
                className={cn(
                  "guide-words flex items-start justify-end gap-1.5 pt-3 text-right",
                  isSelected ? "text-ink" : "text-ink-soft",
                )}
              >
                {isSelected ? <ShoulderArrow className="mt-1 shrink-0" /> : null}
                {formatDate(detail.circular.issue_date)}
                {isSelected ? <span className="sr-only"> (selected circular)</span> : null}
              </span>
              <span aria-hidden className="relative mt-[1.1rem] h-[1.5px] bg-ink" />
              <div
                className={cn(
                  "flex min-w-0 flex-col gap-1 bg-raised px-3 py-2.5",
                  isSelected ? "border-2 border-ink" : "border-[1.5px]",
                  !isSelected &&
                    (reason === "source_superseded" ? "border-dashed border-ink-faint" : "border-ink-faint"),
                )}
              >
                <Link to={`/circulars/${detail.circular.id}`} className="font-semibold text-ink break-words">
                  <Ident value={detail.circular.circular_number} />
                </Link>
                <span className="text-sm">{detail.circular.title}</span>
                {detail.circular.effective_from && (
                  <span className="text-sm text-ink-soft">
                    Effective from {formatDate(detail.circular.effective_from)}
                  </span>
                )}
                {edge ? (
                  <span className="text-sm text-ink-soft">{relation(edge, selected.circular.id)}</span>
                ) : null}
                <span className="text-sm">
                  <StateLine reason={reason} date={date} />
                </span>
                {undatedRemoval ? (
                  <span className="text-xs text-ink-soft">
                    At least one removal claim needs source or effective-date review.
                  </span>
                ) : null}
              </div>
            </li>
          );
        })}
      </ol>
      {children}
    </section>
  );
}

const DAY_MS = 86_400_000;

function DateScrubber({
  date,
  milestones,
  onChange,
}: {
  date: string;
  milestones: string[];
  onChange: (date: string) => void;
}) {
  const days = milestones.map((day) => Date.parse(day) / DAY_MS).filter(Number.isFinite);
  if (new Set(days).size < 2) return null;
  const active = Date.parse(date) / DAY_MS;
  const min = Math.min(active, ...days);
  const max = Math.max(active, ...days);
  return (
    <Field label="Move along the timeline" className="w-full max-w-xs">
      {({ id }) => (
        <input
          id={id}
          type="range"
          min={min}
          max={max}
          value={active}
          aria-valuetext={formatDate(date)}
          className="min-h-9 w-full accent-ink"
          onChange={(event) =>
            onChange(new Date(Number(event.target.value) * DAY_MS).toISOString().slice(0, 10))
          }
        />
      )}
    </Field>
  );
}

function CircularLookup({ onPick }: { onPick: (id: number) => void }) {
  const [text, setText] = useState("");
  const [term, setTerm] = useState("");
  useEffect(() => {
    const timer = window.setTimeout(() => setTerm(text.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [text]);
  const matches = useCirculars({ q: term || undefined, limit: 6 });
  return (
    <div className="flex flex-col gap-2">
      <Field label="Find a circular" hint="Part of its number or title">
        {({ id, describedBy }) => (
          <Input
            id={id}
            type="search"
            value={text}
            aria-describedby={describedBy}
            onChange={(e) => setText(e.target.value)}
          />
        )}
      </Field>
      {matches.isError ? (
        <RequestError error={matches.error} what="circulars" onRetry={() => void matches.refetch()} />
      ) : null}
      {matches.data ? (
        matches.data.items.length === 0 ? (
          <p className="text-sm text-ink-soft">No circular matches “{term}”.</p>
        ) : (
          <ul className="flex flex-col" aria-label="Matching circulars">
            {matches.data.items.map((circular) => (
              <li key={circular.id}>
                <button
                  type="button"
                  onClick={() => onPick(circular.id)}
                  className="flex w-full flex-col items-start border-b border-rule px-1 py-2 text-left transition-colors duration-150 hover:bg-raised"
                >
                  <span className="text-sm font-semibold break-words">
                    <Ident value={circular.circular_number} />
                  </span>
                  <span className="text-sm text-ink-soft">
                    {circular.title} · {formatDate(circular.issue_date)}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )
      ) : null}
    </div>
  );
}

/** What was in force on a date: one circular's lineage, and a search limited to that date. */
export default function PointInTime() {
  useDocumentTitle("Point in time");
  const workspace = useWorkspace();
  const [params, setParams] = useSearchParams();
  const asOfParam = params.get("as_of");
  const date = isIsoDate(asOfParam) ? asOfParam : today();
  const compareParam = params.get("compare");
  const compareDate = isIsoDate(compareParam) ? compareParam : null;
  const circularParam = Number(params.get("circular"));
  const circularId = Number.isInteger(circularParam) && circularParam > 0 ? circularParam : null;

  const set = (changes: Record<string, string | null>) =>
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        for (const [key, value] of Object.entries(changes)) {
          if (value) next.set(key, value);
          else next.delete(key);
        }
        return next;
      },
      { replace: true },
    );

  const selected = useCircular(circularId);
  const neighbourIds = useMemo(() => {
    const ids = new Set<number>();
    for (const edge of selected.data?.supersessions ?? []) {
      const other =
        edge.direction === "outgoing" ? edge.superseded_circular_id : edge.superseding_circular_id;
      if (other && edge.resolved) ids.add(other);
    }
    return [...ids].slice(0, 15);
  }, [selected.data]);
  const neighbours = useCircularsById(neighbourIds);
  const neighbourDetails = neighbours.map((q) => q.data).filter((d): d is CircularDetail => Boolean(d));
  const neighboursLoading = neighbours.some((q) => q.isPending);
  const neighbourError = neighbours.find((q) => q.isError);
  const inspectedIds = circularId === null ? [] : [circularId, ...neighbourIds].slice(0, 50);
  const applicability = useQuery({
    queryKey: ["circular-applicability", inspectedIds, date],
    queryFn: () => endpoints.circularApplicability(inspectedIds, date),
    enabled: inspectedIds.length > 0,
  });
  const comparison = useQuery({
    queryKey: ["circular-applicability", circularId, compareDate],
    queryFn: () => endpoints.circularApplicability([circularId!], compareDate!),
    enabled: circularId !== null && compareDate !== null,
  });
  const latestIssue = applicability.data?.latest_indexed_issue_date;
  const comparisonLatestIssue = comparison.data?.latest_indexed_issue_date;
  const timelineDates = [
    selected.data?.circular.issue_date,
    selected.data?.circular.effective_from,
    ...(selected.data?.supersessions.map((edge) =>
      edge.effective_date_source ? edge.effective_date : null,
    ) ?? []),
    ...neighbourDetails.map((neighbour) => neighbour.circular.issue_date),
  ].filter((day): day is string => Boolean(day));

  const [text, setText] = useState(params.get("q") ?? "");
  const [mode, setMode] = useState<RetrievalMode>("hybrid");
  const [queryError, setQueryError] = useState<string | null>(null);
  const { search, run, cancel } = useCancellableSearch();
  const elapsed = useElapsed(search.isPending);

  const ask = (event: React.FormEvent) => {
    event.preventDefault();
    if (!text.trim()) {
      setQueryError("Type a question or a few words to search for.");
      return;
    }
    setQueryError(null);
    set({ q: text.trim() });
    run({ query: text.trim(), mode, as_of: date });
  };

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Point in time"
        context={
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <p>Compare indexed circulars by issue date and recorded effective dates.</p>
            {workspace.data?.scope === "sample" && <SyntheticTag>Fictional sample workspace</SyntheticTag>}
            {workspace.data?.scope === "private" && (
              <span className="text-sm font-semibold">Private local workspace</span>
            )}
          </div>
        }
      />
      <div className="flex flex-wrap items-end gap-3 bg-paper px-4 py-4 sm:px-6">
        <Field label="Date" hint="Applies to the timeline and evidence search.">
          {({ id, describedBy }) => (
            <Input
              id={id}
              type="date"
              className="w-48"
              value={date}
              aria-describedby={describedBy}
              onChange={(event) => isIsoDate(event.target.value) && set({ as_of: event.target.value })}
            />
          )}
        </Field>
        <Button variant="quiet" onClick={() => set({ as_of: null })} disabled={!asOfParam}>
          Today
        </Button>
        <Field label="Compare with another date">
          {({ id }) => (
            <Input
              id={id}
              type="date"
              className="w-48"
              value={compareDate ?? ""}
              onChange={(event) => set({ compare: event.target.value || null })}
            />
          )}
        </Field>
        <DateScrubber date={date} milestones={timelineDates} onChange={(day) => set({ as_of: day })} />
      </div>

      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <div className="flex flex-col gap-5">
          {circularId === null ? (
            <section
              aria-label="Choose a circular"
              className="flex flex-col gap-3 bg-paper px-4 py-4 sm:px-6"
            >
              <GuideHead title="Timeline" />
              <p className="text-base text-ink-soft">
                Pick a circular to see what it replaced, what replaced it, and which of them were in force on
                the date.
              </p>
              <CircularLookup onPick={(id) => set({ circular: String(id) })} />
            </section>
          ) : selected.isPending ? (
            <Skeleton lines={6} label="the timeline" />
          ) : selected.isError ? (
            <RequestError
              error={selected.error}
              what="the circular"
              onRetry={() => void selected.refetch()}
            />
          ) : selected.data ? (
            <>
              {neighbourError ? (
                <RequestError
                  error={neighbourError.error}
                  what="a related circular"
                  onRetry={() => void neighbourError.refetch()}
                />
              ) : null}
              {neighboursLoading ? <Skeleton lines={3} label="related circulars" /> : null}
              {applicability.isError ? (
                <RequestError
                  error={applicability.error}
                  what="date-specific applicability"
                  onRetry={() => void applicability.refetch()}
                />
              ) : null}
              {latestIssue && date > latestIssue ? (
                <Notice tone="info" title="Indexed source coverage">
                  The latest issue date in this workspace is {formatDate(latestIssue)}. Later publications may
                  be missing.
                </Notice>
              ) : null}
              <Timeline
                selected={selected.data}
                neighbours={neighbourDetails}
                date={date}
                applicability={applicability.data}
              >
                <div>
                  <Button variant="quiet" className="-ml-3" onClick={() => set({ circular: null })}>
                    Choose another circular
                  </Button>
                </div>
              </Timeline>
              {compareDate && circularId !== null ? (
                <section
                  aria-label="Two-date comparison"
                  className="space-y-3 border border-rule bg-paper p-5 sm:p-6"
                >
                  <h2 className="border-b border-ink pb-2 font-serif text-xl font-bold">Compare dates</h2>
                  {comparison.isError && (
                    <RequestError
                      error={comparison.error}
                      what="comparison date"
                      onRetry={() => void comparison.refetch()}
                    />
                  )}
                  <p className="font-semibold">{selected.data.circular.title}</p>
                  <div className="grid gap-2 sm:grid-cols-2">
                    {[date, compareDate].map((day, index) => (
                      <div key={index} className="border border-rule bg-raised p-3">
                        <p className="mb-1 text-sm font-semibold text-ink-soft">{formatDate(day)}</p>
                        {(index === 0 ? applicability : comparison).isPending ? (
                          <Skeleton lines={1} label="applicability" />
                        ) : (
                          <StateLine
                            reason={
                              (index === 0 ? applicability.data : comparison.data)?.reason_by_id[circularId]
                            }
                            date={day}
                          />
                        )}
                      </div>
                    ))}
                  </div>
                  {comparisonLatestIssue && compareDate > comparisonLatestIssue && (
                    <p className="text-sm text-ink-soft">
                      Indexed publications end on {formatDate(comparisonLatestIssue)}. Later publications may
                      be missing.
                    </p>
                  )}
                  <Link to={`/circulars/${selected.data.circular.id}`} className="text-sm font-semibold">
                    Open source circular
                  </Link>
                </section>
              ) : null}
              <Relationships
                key={selected.data.circular.id}
                selected={selected.data}
                pick={(id) => set({ circular: String(id) })}
              />
            </>
          ) : null}
        </div>

        <section aria-label="Search on this date" className="flex flex-col gap-4 bg-paper px-4 py-4 sm:px-6">
          <GuideHead title="Search on this date" last={formatDate(date)} />
          <form onSubmit={ask} className="flex flex-col gap-4" noValidate>
            <QueryField
              label="What were the rules on…"
              hint="Search uses issue dates, recorded effective intervals and resolved source relationships."
              value={text}
              onChange={setText}
              error={queryError}
            />
            <ModeControl mode={mode} onChange={setMode} />
            <SubmitOrCancel pending={search.isPending} elapsed={elapsed} onCancel={cancel} />
          </form>
          {search.isPending ? <Skeleton lines={4} label="results" /> : null}
          {search.isError && !isAbort(search.error) ? (
            <RequestError
              error={search.error}
              what="results"
              onRetry={() => run({ query: text.trim(), mode, as_of: date })}
            />
          ) : null}
          {search.data && !search.isPending ? (
            <SearchResults result={search.data} terms={queryTerms(text)} asOf={date} />
          ) : null}
          {search.isIdle && !search.data ? (
            <EmptyState title="Ask about a date">
              For example, search “margin collection” as of 30 June 2023, then move the date past a
              superseding circular and search again to see which circulars drop out.
            </EmptyState>
          ) : null}
          {search.data && date !== (search.variables?.body.as_of ?? date) ? (
            <Notice tone="info" title="The date changed after this search">
              Search again to apply {formatDate(date)}.
            </Notice>
          ) : null}
        </section>
      </div>
    </div>
  );
}
