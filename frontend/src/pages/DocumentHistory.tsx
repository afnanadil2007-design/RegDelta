import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";

import { documentsApi, type DocumentKind } from "@/api/documents";
import { DocumentNav, UploadLink } from "@/components/DocumentNav";
import { PageHeader } from "@/components/lexicon";
import { Pager } from "@/components/Pager";
import { Field, Select } from "@/components/ui/controls";
import { EmptyState, RequestError, Skeleton } from "@/components/ui/feedback";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { formatDateTime } from "@/lib/format";
import { DOCUMENT_STATUS } from "@/pages/DocumentUpload";

export default function DocumentHistory() {
  useDocumentTitle("Upload history");
  const [params, setParams] = useSearchParams();
  const selected = params.get("kind");
  const kind: DocumentKind | undefined =
    selected === "policy" || selected === "circular" ? selected : undefined;
  const offset = Math.max(0, Number(params.get("offset")) || 0);
  const uploads = useQuery({
    queryKey: ["document-uploads", kind, offset],
    queryFn: () => documentsApi.list(offset, kind),
    refetchInterval: (query) =>
      query.state.data?.items.some((item) => item.status === "indexing") ? 2000 : false,
  });

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Upload history"
        context="Resume a review or check indexing and archived documents."
        actions={<UploadLink kind={kind} />}
      />
      <DocumentNav active="uploads" />
      <section aria-label="Document uploads" className="border border-rule bg-paper p-5 sm:p-7">
        <Field label="Collection" className="mb-3 max-w-xs">
          {({ id }) => (
            <Select
              id={id}
              value={kind ?? ""}
              onChange={(event) => setParams(event.target.value ? { kind: event.target.value } : {})}
            >
              <option value="">All uploads</option>
              <option value="circular">Regulatory circulars</option>
              <option value="policy">Internal policies</option>
            </Select>
          )}
        </Field>
        {uploads.isPending && <Skeleton label="upload history" />}
        {uploads.isError && (
          <RequestError error={uploads.error} what="upload history" onRetry={() => void uploads.refetch()} />
        )}
        {uploads.data?.total === 0 && (
          <EmptyState title="No uploads in this collection">
            PDFs added through RegDelta appear here.
          </EmptyState>
        )}
        {Boolean(uploads.data?.items.length) && (
          <ul className="divide-y divide-rule border-y border-rule">
            {uploads.data?.items.map((item) => (
              <li
                key={item.id}
                className="grid items-baseline gap-1 py-3 sm:grid-cols-[minmax(10rem,1fr)_auto] sm:gap-x-4"
              >
                <Link
                  to={`/documents/uploads/${item.id}`}
                  className="break-words font-serif text-lg font-bold"
                >
                  {item.metadata?.title ?? item.filename}
                </Link>
                <span className="text-sm font-semibold">{DOCUMENT_STATUS[item.status]}</span>
                <span className="text-sm text-ink-soft">
                  {item.kind === "policy" ? "Internal policy" : "Regulatory circular"} ·{" "}
                  {formatDateTime(item.created_at)}
                </span>
              </li>
            ))}
          </ul>
        )}
        {uploads.data && (
          <Pager
            offset={offset}
            total={uploads.data.total}
            limit={25}
            noun="uploads"
            onChange={(next) => {
              const updated = new URLSearchParams(params);
              if (next) updated.set("offset", String(next));
              else updated.delete("offset");
              setParams(updated);
            }}
          />
        )}
      </section>
    </div>
  );
}
