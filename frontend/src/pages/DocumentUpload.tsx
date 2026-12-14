import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileUp } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import {
  documentsApi,
  PDF_LIMIT,
  type DocumentDetail,
  type DocumentKind,
  type DocumentMetadata,
} from "@/api/documents";
import { DocumentFacts, DocumentFields, readDocumentForm } from "@/components/DocumentFields";
import { PageHeader } from "@/components/lexicon";
import { Button, Field, LinkButton, Select } from "@/components/ui/controls";
import { Notice, RequestError, Skeleton } from "@/components/ui/feedback";
import { useWorkspace } from "@/hooks/queries";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { formatDate, formatDateTime, plural } from "@/lib/format";

export const DOCUMENT_STATUS = {
  review: "Review required",
  indexing: "Indexing",
  ready: "Indexed",
  partial: "Partial extraction",
  failed: "Indexing failed",
  archived: "Archived",
  canceled: "Canceled",
} as const;

export default function DocumentUpload() {
  const { documentId } = useParams();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const cache = useQueryClient();
  const workspace = useWorkspace();
  const [kind, setKind] = useState<DocumentKind>(params.get("kind") === "policy" ? "policy" : "circular");
  const [syntheticConsent, setSyntheticConsent] = useState(false);
  const [publicConsent, setPublicConsent] = useState(false);
  const syntheticWorkspace = workspace.data?.scope === "synthetic";
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const document = useQuery({
    queryKey: ["document-upload", documentId],
    queryFn: () => documentsApi.read(documentId!),
    enabled: Boolean(documentId),
    refetchInterval: (query) => (query.state.data?.status === "indexing" ? 1500 : false),
  });
  const preview = useMutation({
    mutationFn: (pdf: File) =>
      documentsApi.preview(
        kind,
        pdf,
        syntheticWorkspace && syntheticConsent,
        syntheticWorkspace && kind === "circular" && publicConsent,
      ),
    onSuccess: (draft) => {
      cache.setQueryData(["document-upload", draft.id], draft);
      void cache.invalidateQueries({ queryKey: ["document-uploads"] });
      navigate(`/documents/uploads/${draft.id}`);
    },
  });

  const activeKind = document.data?.kind ?? kind;
  const noun = activeKind === "circular" ? "circular" : "internal policy";
  useDocumentTitle(documentId ? "Document review" : `Upload ${noun}`);

  function choose(selected: File | undefined) {
    setFile(null);
    setSyntheticConsent(false);
    setPublicConsent(false);
    setFileError(null);
    preview.reset();
    if (!selected) return;
    if (!selected.name.toLowerCase().endsWith(".pdf")) {
      setFileError("Choose a PDF file.");
    } else if (selected.size === 0 || selected.size > PDF_LIMIT) {
      setFileError("The PDF must contain data and be no larger than 10 MiB.");
    } else {
      setFile(selected);
    }
  }

  return (
    <div className="flex flex-col gap-5">
      <Link to="/documents" className="self-start text-sm font-semibold text-ink">
        Documents
      </Link>
      <PageHeader
        title={documentId ? (document.data?.metadata?.title ?? "Check the details") : `Upload ${noun}`}
        context={
          syntheticWorkspace
            ? "Extraction and indexing run locally. Approve fictional documents or verified public SEBI circulars for hosted analysis."
            : "Uploaded documents are private and processed in this local workspace."
        }
      />
      {documentId ? (
        <>
          {document.isPending ? <Skeleton lines={5} label="document" /> : null}
          {document.isError ? (
            <RequestError
              error={document.error}
              what="this document"
              onRetry={() => void document.refetch()}
            />
          ) : null}
          {document.data ? (
            <>
              <p className="text-sm text-ink-soft">
                {document.data.classification === "public"
                  ? "Public circular consent recorded. Confirm the official source in metadata."
                  : document.data.classification === "synthetic"
                    ? "Fictional PDF consent recorded."
                    : "Private PDF. Local processing only."}
              </p>
              <DocumentReview key={document.data.id} document={document.data} />
            </>
          ) : null}
        </>
      ) : workspace.data?.scope === "sample" ? (
        <Notice tone="unavailable" title="Open your private workspace to upload PDFs">
          The sample workspace contains the fictional corpus. Start the private workspace with{" "}
          <code>scripts/demo start private</code> to add your own documents.
        </Notice>
      ) : (
        <form
          className="flex max-w-3xl flex-col gap-5 border border-rule bg-paper p-5 sm:p-7"
          onSubmit={(event) => {
            event.preventDefault();
            if (file) preview.mutate(file);
          }}
        >
          <Field label="Collection">
            {({ id }) => (
              <Select
                id={id}
                value={kind}
                disabled={preview.isPending}
                onChange={(event) => {
                  setKind(event.target.value as DocumentKind);
                  setPublicConsent(false);
                }}
              >
                <option value="circular">Regulatory circulars</option>
                <option value="policy">Internal policies</option>
              </Select>
            )}
          </Field>
          <div
            className="border border-dashed border-ink-faint bg-raised p-5"
            onDragOver={(event) => event.preventDefault()}
            onDrop={(event) => {
              event.preventDefault();
              if (!preview.isPending) choose(event.dataTransfer.files[0]);
            }}
          >
            <Field
              label="Choose a PDF"
              hint="Drop a PDF here or use the file picker. Up to 10 MiB and 80 pages."
              error={fileError}
            >
              {({ id, describedBy, invalid }) => (
                <input
                  id={id}
                  type="file"
                  accept="application/pdf,.pdf"
                  disabled={preview.isPending}
                  aria-describedby={describedBy}
                  aria-invalid={invalid}
                  className="block w-full min-w-0 text-sm text-ink file:mr-3 file:min-h-10 file:rounded-control file:border file:border-rule file:bg-paper file:px-3 file:font-semibold file:text-ink"
                  onChange={(event) => choose(event.currentTarget.files?.[0])}
                />
              )}
            </Field>
            {file && (
              <p className="mt-2 break-all text-sm font-semibold" role="status">
                Selected: {file.name}
              </p>
            )}
          </div>
          {syntheticWorkspace && (
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                checked={syntheticConsent}
                disabled={!file || preview.isPending}
                onChange={(event) => {
                  setSyntheticConsent(event.target.checked);
                  if (event.target.checked) setPublicConsent(false);
                }}
              />
              <span>
                This PDF is fictional. Send relevant excerpts to the approved AI provider.
                <span className="block text-ink-soft">
                  Needed for AI Auto assessments, and it cannot be changed after upload. Leave unchecked to
                  keep the file local.
                </span>
              </span>
            </label>
          )}
          {syntheticWorkspace && kind === "circular" && (
            <label className="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                checked={publicConsent}
                disabled={!file || preview.isPending}
                onChange={(event) => {
                  setPublicConsent(event.target.checked);
                  if (event.target.checked) setSyntheticConsent(false);
                }}
              />
              <span>
                I verified this PDF against the official public SEBI source and approve sharing excerpts. I
                will record the source URL in metadata.
              </span>
            </label>
          )}
          {preview.isError && <RequestError error={preview.error} what="the PDF text" />}
          {preview.isPending && (
            <p role="status" className="text-ink-soft">
              Uploading the PDF and extracting text.
            </p>
          )}
          <Button
            type="submit"
            variant="primary"
            busy={preview.isPending}
            disabled={!file}
            className="self-start"
            icon={<FileUp aria-hidden className="size-4" />}
          >
            Review extracted text
          </Button>
        </form>
      )}
    </div>
  );
}

/** The confirmed details of an indexed document, with a way to correct them. */
function IndexedDetails({
  document,
  onSaved,
}: {
  document: DocumentDetail;
  onSaved: (updated: DocumentDetail) => void;
}) {
  const [params, setParams] = useSearchParams();
  const editing = params.get("edit") === "1";
  const stop = () => setParams({}, { replace: true });
  const correct = useMutation({
    mutationFn: (metadata: DocumentMetadata) => {
      // Version links and the version label are fixed once a source is indexed.
      const { version, previous_circular_id, previous_policy_pack_id, accept_partial, previous_id, ...body } =
        metadata;
      void [version, previous_circular_id, previous_policy_pack_id, accept_partial, previous_id];
      return documentsApi.correct(document.id, body);
    },
    onSuccess: (updated) => {
      onSaved(updated);
      stop();
    },
  });
  const undated =
    document.kind === "circular" && document.status !== "archived" && !document.metadata?.issue_date;
  const latest = document.corrections?.[document.corrections.length - 1];

  if (editing && document.status !== "archived") {
    return (
      <form
        className="flex flex-col items-start gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          correct.mutate(readDocumentForm(event.currentTarget));
        }}
      >
        <p className="text-sm text-ink-soft">
          The source text and earlier assessments are not changed. RegDelta keeps a record of what you edit.
        </p>
        <DocumentFields document={document} correcting />
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="primary" busy={correct.isPending}>
            Save details
          </Button>
          <Button variant="quiet" onClick={stop}>
            Cancel
          </Button>
        </div>
        {correct.isError && <RequestError error={correct.error} what="the details" />}
      </form>
    );
  }
  return (
    <div className="flex flex-col items-start gap-3">
      {undated && (
        <Notice tone="warning" title="This circular cannot be assessed yet">
          It has no confirmed issue date.
          {document.suggestions?.issue_date
            ? ` The PDF says ${formatDate(document.suggestions.issue_date)}.`
            : ""}
        </Notice>
      )}
      <DocumentFacts document={document} />
      {correct.isSuccess && (
        <p role="status" className="text-sm font-semibold">
          Details saved.
          {latest?.changed.obligations ? " Obligations were read again from the text." : ""}
        </p>
      )}
      {document.status !== "archived" && (
        <Button variant={undated ? "primary" : "secondary"} onClick={() => setParams({ edit: "1" })}>
          {undated ? "Add the missing details" : "Edit details"}
        </Button>
      )}
      {document.corrections?.length ? (
        <details className="w-full border-t border-rule pt-2 text-sm">
          <summary className="font-semibold">
            {plural(document.corrections.length, "earlier correction")}
          </summary>
          <ul className="mt-2 space-y-1 text-ink-soft">
            {document.corrections.map((record) => (
              <li key={record.at} className="break-words">
                {formatDateTime(record.at)}: {Object.keys(record.changed).join(", ").replaceAll("_", " ")}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

function DocumentReview({ document }: { document: DocumentDetail }) {
  const cache = useQueryClient();
  const navigate = useNavigate();
  const heading = useRef<HTMLHeadingElement>(null);
  const [confirmArchive, setConfirmArchive] = useState(false);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [showRetention, setShowRetention] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const isStaged = document.status === "review" || document.status === "failed";
  const canCancel = isStaged || document.status === "indexing";
  const isIndexed = document.status === "ready" || document.status === "partial";
  const loaded = document.circular_id !== null || document.policy_pack_id !== null;

  const apply = (updated: DocumentDetail) => {
    cache.setQueryData(["document-upload", updated.id], updated);
    // "circular" is the open circular page: a corrected date must show there at once.
    for (const key of ["document-uploads", "circulars", "circular", "departments", "policy-packs"]) {
      void cache.invalidateQueries({ queryKey: [key] });
    }
  };

  useEffect(() => {
    heading.current?.focus();
  }, []);

  const publish = useMutation({
    mutationFn: (metadata: DocumentMetadata) => documentsApi.publish(document.id, metadata),
    onSuccess: apply,
  });
  const save = useMutation({
    mutationFn: (metadata: DocumentMetadata) => documentsApi.saveReview(document.id, metadata),
    onSuccess: apply,
  });
  const update = useMutation({
    mutationFn: (operation: "archive" | "cancel") => documentsApi.update(document.id, operation),
    onSuccess: apply,
  });
  const retention = useQuery({
    queryKey: ["document-retention", document.id, document.status],
    queryFn: () => documentsApi.retention(document.id),
    enabled: showRetention || confirmArchive,
  });
  const erase = useMutation({
    mutationFn: () => documentsApi.deleteDraft(document.id, document.sha256),
    onSuccess: () => {
      void cache.invalidateQueries({ queryKey: ["document-uploads"] });
      cache.removeQueries({ queryKey: ["document-upload", document.id] });
      navigate("/documents/uploads", { replace: true });
    },
  });

  useEffect(() => {
    if (!publish.isPending) return;
    const interval = window.setInterval(
      () => void cache.invalidateQueries({ queryKey: ["document-upload", document.id] }),
      1000,
    );
    return () => window.clearInterval(interval);
  }, [cache, document.id, publish.isPending]);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const intent = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value");
    const mutation = intent === "save" ? save : publish;
    mutation.mutate(readDocumentForm(event.currentTarget));
  }

  return (
    <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <section
        className="flex min-w-0 flex-col gap-4 border border-rule bg-paper p-5"
        aria-labelledby="document-review"
      >
        <h2
          id="document-review"
          ref={heading}
          tabIndex={-1}
          className="font-serif text-xl font-bold outline-none"
        >
          Document details
        </h2>
        <p role="status" className="text-sm font-semibold">
          {DOCUMENT_STATUS[document.status]} ·{" "}
          {document.classification === "synthetic"
            ? "Fictional"
            : document.classification === "public"
              ? "Public"
              : "Private"}{" "}
          · {plural(document.page_count, "page")}
          {document.circular_version_number ? ` · Version ${document.circular_version_number}` : ""}
        </p>
        {document.status === "indexing" && (
          <Notice tone="info" title="Indexing in progress">
            RegDelta is preparing excerpts for search. You can leave this page and return from upload history.
          </Notice>
        )}
        {document.warnings.length > 0 && (
          <Notice tone="warning" title="Extraction warnings">
            <ul className="list-disc pl-4">
              {document.warnings.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          </Notice>
        )}
        {document.error && (
          <Notice tone="error" title="Document processing stopped">
            {document.error}
          </Notice>
        )}
        {isStaged && (
          <form onSubmit={submit} className="flex min-w-0 flex-col items-start gap-4">
            <p className="text-sm text-ink-soft">
              Confirm these against the original on the right. Nothing is saved until you do.
            </p>
            <DocumentFields document={document} />
            {document.warnings.length > 0 && (
              <label className="flex items-start gap-2">
                <input type="checkbox" name="accept_partial" className="mt-1" />
                Index the extracted text despite these warnings
              </label>
            )}
            <div className="flex flex-wrap gap-2">
              <Button
                type="submit"
                variant="primary"
                busy={publish.isPending}
                disabled={update.isPending || save.isPending}
              >
                {document.status === "failed" ? "Retry indexing" : "Confirm and index"}
              </Button>
              <Button
                type="submit"
                value="save"
                busy={save.isPending}
                disabled={publish.isPending || update.isPending}
              >
                Save review
              </Button>
            </div>
            {save.isSuccess && <p role="status">Review saved.</p>}
          </form>
        )}
        {loaded && <IndexedDetails document={document} onSaved={apply} />}
        {document.indexed_at && (
          <p className="text-sm text-ink-soft">
            Indexed {formatDateTime(document.indexed_at)} ·{" "}
            {plural(document.item_count, document.kind === "policy" ? "clause" : "obligation")}
          </p>
        )}
        <div className="flex flex-wrap items-center gap-3">
          {loaded && document.circular_id !== null && (
            <LinkButton
              to={`/circulars/${document.circular_id}`}
              variant={isIndexed && document.metadata?.issue_date ? "primary" : "secondary"}
            >
              {isIndexed ? "Open circular and assess" : "Open circular"}
            </LinkButton>
          )}
          {loaded && document.policy_pack_id !== null && (
            <>
              {isIndexed && (
                <LinkButton to="/documents" variant="primary">
                  Choose a circular to compare
                </LinkButton>
              )}
              <LinkButton to={`/documents/policies/${document.policy_pack_id}`}>
                Open policy clauses
              </LinkButton>
            </>
          )}
          {document.previous_id && (
            <Link to={`/documents/uploads/${document.previous_id}`}>Previous source version</Link>
          )}
          {!document.previous_id && document.previous_policy_pack_id !== null && (
            <Link to={`/documents/policies/${document.previous_policy_pack_id}`}>
              Previous policy version
            </Link>
          )}
          {!document.previous_id && document.previous_circular_id && (
            <Link to={`/circulars/${document.previous_circular_id}`}>Previous circular version</Link>
          )}
        </div>
        {canCancel &&
          (confirmCancel ? (
            <div className="border-t border-rule pt-3">
              <p>Cancel this upload and remove its draft PDF and extracted text?</p>
              <div className="mt-2 flex flex-wrap gap-2">
                <Button busy={update.isPending} onClick={() => update.mutate("cancel")}>
                  Cancel and discard upload
                </Button>
                <Button variant="quiet" onClick={() => setConfirmCancel(false)}>
                  Keep upload
                </Button>
              </div>
            </div>
          ) : (
            <Button
              variant="quiet"
              disabled={publish.isPending && document.status !== "indexing"}
              className="self-start"
              onClick={() => setConfirmCancel(true)}
            >
              Discard upload
            </Button>
          ))}
        {isIndexed &&
          (confirmArchive ? (
            <div className="border-t border-rule pt-3">
              <p>
                Archive this document? RegDelta keeps prior assessment evidence and excludes the source from
                new retrieval.
              </p>
              {retention.data && (
                <p className="mt-1 text-sm text-ink-soft">
                  {plural(retention.data.assessments, "assessment")} and{" "}
                  {plural(retention.data.reports, "report revision")} reference this source.
                </p>
              )}
              <div className="mt-2 flex flex-wrap gap-2">
                <Button busy={update.isPending} onClick={() => update.mutate("archive")}>
                  Confirm archive
                </Button>
                <Button variant="quiet" onClick={() => setConfirmArchive(false)}>
                  Keep active
                </Button>
              </div>
            </div>
          ) : (
            <Button variant="quiet" className="self-start" onClick={() => setConfirmArchive(true)}>
              Archive document
            </Button>
          ))}
        {publish.isError && <RequestError error={publish.error} what="the index request" />}
        {save.isError && <RequestError error={save.error} what="the saved review" />}
        {update.isError && <RequestError error={update.error} what="the document update" />}
        <details
          className="border-t border-rule pt-3"
          onToggle={(event) => setShowRetention(event.currentTarget.open)}
        >
          <summary className="text-sm font-semibold">Source retention</summary>
          {retention.isFetching && <p className="mt-2 text-sm">Checking source references…</p>}
          {retention.isError && <RequestError error={retention.error} what="source references" />}
          {retention.data && (
            <div className="mt-2 space-y-2 text-sm">
              <p>{retention.data.reason}</p>
              <p>
                {plural(retention.data.assessments, "assessment")} ·{" "}
                {plural(retention.data.reports, "report revision")}
              </p>
              {retention.data.delete_allowed &&
                (confirmDelete ? (
                  <>
                    <p>Permanently delete this unpublished upload and its stored file?</p>
                    <div className="flex flex-wrap gap-2">
                      <Button busy={erase.isPending} onClick={() => erase.mutate()}>
                        Delete draft permanently
                      </Button>
                      <Button variant="quiet" onClick={() => setConfirmDelete(false)}>
                        Keep draft
                      </Button>
                    </div>
                  </>
                ) : (
                  <Button variant="quiet" onClick={() => setConfirmDelete(true)}>
                    Delete draft
                  </Button>
                ))}
              {erase.isError && <RequestError error={erase.error} what="the draft deletion" />}
            </div>
          )}
        </details>
        <details className="border-t border-rule pt-3">
          <summary className="text-sm font-semibold">File record</summary>
          <dl className="mt-2 space-y-2 text-sm text-ink-soft">
            <div>
              <dt>File</dt>
              <dd className="break-all">{document.filename}</dd>
            </div>
            <div>
              <dt>File SHA-256</dt>
              <dd className="break-all">{document.sha256}</dd>
            </div>
            <div>
              <dt>Content SHA-256</dt>
              <dd className="break-all">{document.content_sha256}</dd>
            </div>
            <div>
              <dt>Parser</dt>
              <dd>{document.parser_version}</dd>
            </div>
          </dl>
        </details>
      </section>
      <section aria-labelledby="extracted-pages" className="min-w-0 border border-rule bg-paper p-5">
        <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2 border-b border-ink pb-2">
          <h2 id="extracted-pages" className="font-serif text-xl font-bold">
            Extracted text
          </h2>
          {document.status !== "canceled" && (
            <a href={documentsApi.source(document.id)} className="text-sm font-semibold">
              Download original PDF
            </a>
          )}
        </div>
        {document.pages.length === 0 && <p className="text-ink-soft">No extracted text is available.</p>}
        {document.pages.map(({ page_number, text }) => (
          <details key={page_number} open={page_number === 1} className="border-b border-rule last:border-0">
            <summary className="py-2.5 text-sm font-semibold">Page {page_number}</summary>
            <div className="doc-text mb-4 whitespace-pre-wrap break-words">
              {text || "No text was found on this page."}
            </div>
          </details>
        ))}
      </section>
    </div>
  );
}
