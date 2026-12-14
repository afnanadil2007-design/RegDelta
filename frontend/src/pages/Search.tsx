import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { PageHeader } from "@/components/lexicon";
import {
  isAbort,
  isMode,
  ModeControl,
  QueryField,
  SubmitOrCancel,
  searchRequest,
  useCancellableSearch,
  useElapsed,
} from "@/components/SearchForm";
import { SearchResults } from "@/components/SearchResults";
import { Field, Input, Select } from "@/components/ui/controls";
import { EmptyState, RequestError, Skeleton } from "@/components/ui/feedback";
import { useDepartments } from "@/hooks/queries";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { isIsoDate } from "@/lib/temporal";
import { queryTerms } from "@/lib/text";
import type { RetrievalMode } from "@/types/api";

/** Passage search over the whole corpus. The query, mode, and filter live in the URL. */
export default function Search() {
  useDocumentTitle("Search");
  const [params, setParams] = useSearchParams();
  const urlQuery = params.get("q") ?? "";
  const urlMode = params.get("mode");
  const urlDepartment = params.get("department") ?? "";
  const urlDate = params.get("as_of");

  const [text, setText] = useState(urlQuery);
  const [mode, setMode] = useState<RetrievalMode>(isMode(urlMode) ? urlMode : "hybrid");
  const [department, setDepartment] = useState(urlDepartment);
  const [date, setDate] = useState(isIsoDate(urlDate) ? urlDate : "");
  const [error, setError] = useState<string | null>(null);
  const departments = useDepartments();
  const { search, run, cancel, isCurrent } = useCancellableSearch();
  const elapsed = useElapsed(search.isPending);

  // The URL describes a search: a shared, refreshed or edited link runs it.
  // A submit runs its search before writing the URL, so this sees it as
  // current and does not run it twice.
  useEffect(() => {
    if (!urlQuery.trim()) return;
    const request = {
      ...searchRequest(urlQuery, isMode(urlMode) ? urlMode : "hybrid", urlDepartment),
      ...(isIsoDate(urlDate) ? { as_of: urlDate } : {}),
    };
    if (!isCurrent(request)) run(request);
  }, [run, isCurrent, urlQuery, urlMode, urlDepartment, urlDate]);

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!text.trim()) {
      setError("Type what you are looking for.");
      return;
    }
    setError(null);
    const next: Record<string, string> = { q: text.trim(), mode };
    if (department) next.department = department;
    if (date) next.as_of = date;
    run({ ...searchRequest(text, mode, department), ...(date ? { as_of: date } : {}) });
    setParams(next, { replace: true });
  };

  const result = search.data;
  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Search"
        context="Find passages in the indexed circulars by topic, wording or circular number."
      />
      <nav
        aria-label="Research views"
        className="flex items-end gap-5 border-b border-ink-soft pb-2 text-sm font-semibold"
      >
        <Link to="/search" aria-current="page">
          Find evidence
        </Link>
        <Link to="/ask">Ask a question</Link>
      </nav>
      <form
        role="search"
        onSubmit={submit}
        className="flex flex-col gap-4 bg-paper px-4 py-4 sm:px-6"
        noValidate
      >
        <div className="flex flex-col gap-3 md:flex-row md:items-start">
          <QueryField
            label="Search the circulars"
            hint="For example: margin collection from clients, or 2024/306"
            value={text}
            onChange={setText}
            error={error}
          />
          <Field label="Department" className="md:w-48">
            {({ id }) => (
              <Select id={id} value={department} onChange={(event) => setDepartment(event.target.value)}>
                <option value="">All departments</option>
                {(departments.data ?? []).map((name) => (
                  <option key={name} value={name}>
                    {name}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        </div>
        <details
          open={Boolean(urlDate) || (isMode(urlMode) && urlMode !== "hybrid") || undefined}
          className="border-t border-rule pt-3"
        >
          <summary className="text-sm font-semibold">Advanced search</summary>
          <div className="mt-3 flex flex-col gap-3">
            <Field label="As of date" className="max-w-xs">
              {({ id }) => (
                <Input id={id} type="date" value={date} onChange={(event) => setDate(event.target.value)} />
              )}
            </Field>
            <ModeControl mode={mode} onChange={setMode} />
          </div>
        </details>
        <SubmitOrCancel pending={search.isPending} elapsed={elapsed} onCancel={cancel} />
      </form>

      <section aria-label="Search results" className="flex flex-col gap-4 bg-paper px-4 py-4 sm:px-6">
        {search.isPending ? (
          <>
            <p className="text-sm text-ink-soft">
              {mode === "hybrid_rerank"
                ? "Scoring candidate passages for relevance. Cancel stops your wait."
                : "Searching."}
            </p>
            <Skeleton lines={6} label="results" />
          </>
        ) : null}
        {search.isError && !isAbort(search.error) ? (
          <RequestError
            error={search.error}
            what="results"
            onRetry={() =>
              run({ ...searchRequest(text || urlQuery, mode, department), ...(date ? { as_of: date } : {}) })
            }
          />
        ) : null}
        {result && !search.isPending ? (
          <SearchResults result={result} terms={queryTerms(urlQuery || text)} asOf={urlDate} />
        ) : null}
        {search.isIdle && !result ? (
          <EmptyState title="Search by meaning or by number">
            Hybrid search combines meaning and exact wording. Choose hybrid + rerank to check the relevance of
            each candidate in a deeper search.
          </EmptyState>
        ) : null}
      </section>
    </div>
  );
}
