import { useEffect, useState } from "react";
import { Link, useLocation, useParams } from "react-router-dom";

import { DocumentNav, UploadLink } from "@/components/DocumentNav";
import { PageHeader, SyntheticTag } from "@/components/lexicon";
import { Button, Field, Input } from "@/components/ui/controls";
import { EmptyState, RequestError, Skeleton } from "@/components/ui/feedback";
import { usePolicyClauses, usePolicyPacks } from "@/hooks/queries";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { formatDate, plural } from "@/lib/format";

export function PolicyLibrary() {
  useDocumentTitle("Internal policies");
  const packs = usePolicyPacks();
  const [filter, setFilter] = useState("");
  const terms = filter.trim().toLowerCase();
  const matched = packs.data?.filter((pack) => `${pack.name} ${pack.version}`.toLowerCase().includes(terms));

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Internal policies"
        context="Browse manuals and their indexed clauses by version."
        actions={<UploadLink kind="policy" />}
      />
      <DocumentNav active="policies" />
      <section aria-label="Policy manuals" className="border border-rule bg-paper p-5 sm:p-7">
        <Field label="Filter by manual or version" className="mb-3 max-w-md">
          {({ id }) => (
            <Input id={id} type="search" value={filter} onChange={(event) => setFilter(event.target.value)} />
          )}
        </Field>
        {packs.isPending && <Skeleton label="policy manuals" />}
        {packs.isError && (
          <RequestError error={packs.error} what="policy manuals" onRetry={() => void packs.refetch()} />
        )}
        {matched?.length === 0 && (
          <EmptyState title={terms ? "No matching policy manuals" : "No internal policies indexed"}>
            {terms
              ? "Try a different title or version."
              : "Upload a policy PDF and review its text before indexing."}
          </EmptyState>
        )}
        {Boolean(matched?.length) && (
          <>
            <p className="text-sm text-ink-soft" role="status">
              {plural(matched?.length ?? 0, "policy version")}
            </p>
            <ul className="mt-2 divide-y divide-rule border-y border-rule">
              {matched?.map((pack) => (
                <li
                  key={pack.id}
                  className="grid items-baseline gap-1 py-3 sm:grid-cols-[minmax(10rem,1fr)_auto] sm:gap-x-4"
                >
                  <Link
                    to={`/documents/policies/${pack.id}`}
                    className="break-words font-serif text-lg font-bold"
                  >
                    {pack.name}
                  </Link>
                  <span className="text-sm text-ink-soft">
                    Version {pack.version} · {plural(pack.clause_count, "clause")}
                  </span>
                  <div className="flex flex-wrap items-center gap-2 text-sm text-ink-soft">
                    {pack.is_synthetic && <SyntheticTag>Fictional manual</SyntheticTag>}
                    <span>Added {formatDate(pack.created_at)}</span>
                  </div>
                </li>
              ))}
            </ul>
          </>
        )}
      </section>
    </div>
  );
}

export function PolicyDetail() {
  const { policyId } = useParams();
  const { hash } = useLocation();
  const packId = Number(policyId);
  const packs = usePolicyPacks();
  const pack = packs.data?.find((item) => item.id === packId);
  const [number, setNumber] = useState("");
  const [searched, setSearched] = useState("");
  const clauses = usePolicyClauses(Number.isInteger(packId) && packId > 0 ? packId : null, searched);
  useDocumentTitle(pack?.name ?? "Policy clauses");
  useEffect(() => {
    if (!clauses.data || !/^#clause-\d+$/.test(hash)) return;
    const clause = document.getElementById(hash.slice(1));
    clause?.focus({ preventScroll: true });
    clause?.scrollIntoView({ block: "start" });
  }, [clauses.data, hash]);

  return (
    <div className="flex flex-col gap-5">
      <Link to="/documents/policies" className="self-start text-sm font-semibold">
        Internal policies
      </Link>
      <PageHeader
        title={pack?.name ?? "Policy clauses"}
        context={pack ? `Version ${pack.version} · ${plural(pack.clause_count, "clause")}` : undefined}
      />
      {pack?.is_synthetic && (
        <div className="self-start">
          <SyntheticTag>Fictional manual</SyntheticTag>
        </div>
      )}
      {pack?.description && <p className="max-w-measure text-ink-soft">{pack.description}</p>}
      <section
        aria-label="Indexed policy clauses"
        className="max-w-4xl border border-rule bg-paper p-5 sm:p-7"
      >
        <form
          className="mb-4 flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            setSearched(number.trim());
          }}
        >
          <Field label="Exact clause number">
            {({ id }) => (
              <Input
                id={id}
                value={number}
                maxLength={32}
                onChange={(event) => setNumber(event.target.value)}
              />
            )}
          </Field>
          <Button type="submit">Find clause</Button>
          {searched && (
            <Button
              variant="quiet"
              onClick={() => {
                setNumber("");
                setSearched("");
              }}
            >
              Show all clauses
            </Button>
          )}
        </form>
        {clauses.isLoading && <Skeleton label="policy clauses" />}
        {clauses.isError && (
          <RequestError error={clauses.error} what="policy clauses" onRetry={() => void clauses.refetch()} />
        )}
        {clauses.data?.length === 0 && (
          <EmptyState
            title={
              searched ? "No clause with that number in this version" : "No indexed clauses in this version"
            }
          />
        )}
        <ol className="divide-y divide-rule">
          {clauses.data?.map((clause) => (
            <li
              id={`clause-${clause.id}`}
              key={clause.id}
              tabIndex={-1}
              className="scroll-mt-4 py-4 first:pt-0"
            >
              <h2 className="font-serif text-lg font-bold">
                {clause.clause_number}
                {clause.heading ? ` · ${clause.heading}` : ""}
              </h2>
              <p className="doc-text mt-1 whitespace-pre-wrap">{clause.text}</p>
            </li>
          ))}
        </ol>
      </section>
    </div>
  );
}
