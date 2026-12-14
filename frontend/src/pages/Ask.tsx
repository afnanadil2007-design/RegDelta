import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { errorMessage } from "@/api/client";
import { endpoints } from "@/api/endpoints";
import { PageHeader } from "@/components/lexicon";
import { Button, Field, Input } from "@/components/ui/controls";
import { EmptyState, Notice } from "@/components/ui/feedback";
import { useWorkspace } from "@/hooks/queries";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { formatDate } from "@/lib/format";
import type { AskResult } from "@/types/api";

const CONVERSATION_KEY = "regdelta:ask:conversation";

export default function Ask() {
  useDocumentTitle("Ask RegDelta");
  const workspace = useWorkspace();
  const [params] = useSearchParams();
  const [draft, setDraft] = useState(params.get("q") ?? "");
  const [date, setDate] = useState(params.get("as_of") ?? "");
  const [scopedCircular, setScopedCircular] = useState(() => Number(params.get("circular")) || undefined);
  const [turns, setTurns] = useState<{ question: string; asOf: string; result: AskResult }[]>([]);
  const [initialConversation] = useState(() =>
    params.has("q") ? null : sessionStorage.getItem(CONVERSATION_KEY),
  );
  const [conversationId, setConversationId] = useState<string>();
  const [restoring, setRestoring] = useState(Boolean(initialConversation));
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const request = useRef<AbortController | null>(null);
  const mode = workspace.data?.mode ?? "retrieval";
  const last = useRef<HTMLLIElement>(null);

  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (!initialConversation) return;
    const controller = new AbortController();
    endpoints
      .askHistory(initialConversation, controller.signal)
      .then(({ turns: saved }) => {
        setTurns(
          saved.map((turn) => ({ question: turn.query, asOf: turn.as_of || "", result: turn.result })),
        );
        setConversationId(initialConversation);
        setScopedCircular(saved[saved.length - 1]?.circular_id || undefined);
      })
      .catch((cause) => {
        if (controller.signal.aborted) return;
        sessionStorage.removeItem(CONVERSATION_KEY);
        setError(errorMessage(cause));
      })
      .finally(() => {
        if (!controller.signal.aborted) setRestoring(false);
      });
    return () => controller.abort();
  }, [initialConversation]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const question = draft.trim();
    if (!question || request.current || restoring) return;
    const controller = new AbortController();
    request.current = controller;
    setPending(true);
    setError(null);
    setAnnouncement("");
    try {
      const result = await endpoints.ask(
        {
          query: question,
          as_of: date || undefined,
          mode,
          conversation_id: conversationId,
          circular_id: scopedCircular ?? null,
        },
        controller.signal,
      );
      if (controller.signal.aborted) return;
      setTurns((history) => [...history, { question, asOf: date, result }]);
      setConversationId(result.conversation_id ?? undefined);
      if (result.conversation_id) sessionStorage.setItem(CONVERSATION_KEY, result.conversation_id);
      setDraft("");
      setAnnouncement(result.status === "answered" ? "Answer available." : "Research result available.");
    } catch (cause) {
      if (!controller.signal.aborted) setError(errorMessage(cause));
    } finally {
      if (request.current === controller) {
        request.current = null;
        setPending(false);
      }
    }
  }

  function cancel() {
    request.current?.abort();
    request.current = null;
    setPending(false);
    setAnnouncement("Stopped waiting for this response. Your question is still in the composer.");
  }

  function reset() {
    setTurns([]);
    setConversationId(undefined);
    setConfirmDelete(false);
    setError(null);
    sessionStorage.removeItem(CONVERSATION_KEY);
  }

  async function deleteConversation() {
    if (!conversationId) return;
    try {
      await endpoints.deleteAskHistory(conversationId);
      reset();
      setAnnouncement("Conversation deleted.");
    } catch (cause) {
      setError(errorMessage(cause));
    }
  }

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Ask RegDelta"
        context="Research a regulatory requirement and inspect the source passages behind the response."
      />
      <nav
        aria-label="Research views"
        className="flex items-end gap-5 border-b border-ink-soft pb-2 text-sm font-semibold"
      >
        <Link to="/search">Find evidence</Link>
        <Link to="/ask" aria-current="page">
          Ask a question
        </Link>
      </nav>
      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <section
          aria-label="Research conversation"
          className="min-w-0 space-y-4 border border-rule bg-paper p-5 sm:p-7"
        >
          {restoring && <p role="status">Loading the saved conversation.</p>}
          {scopedCircular && (
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span>Research scope</span>
              <Link to={`/circulars/${scopedCircular}`}>Selected circular</Link>
              <Button variant="quiet" onClick={() => setScopedCircular(undefined)}>
                Search all circulars
              </Button>
            </div>
          )}
          {!restoring && turns.length === 0 && (
            <EmptyState title="What are you researching?">
              Include the circular number or subject and a specific question. Choose an as-of date for
              historical research.
            </EmptyState>
          )}
          {turns.length > 0 && (
            <div className="flex justify-between gap-2">
              <Button variant="quiet" onClick={() => last.current?.focus()}>
                Jump to latest
              </Button>
              <Button
                variant="quiet"
                disabled={pending}
                onClick={() => {
                  reset();
                  setAnnouncement("New conversation.");
                }}
              >
                New conversation
              </Button>
            </div>
          )}
          {conversationId && !pending && (
            <div className="flex flex-wrap items-center gap-2">
              {confirmDelete ? (
                <>
                  <span>Delete this saved conversation?</span>
                  <Button onClick={() => void deleteConversation()}>Confirm deletion</Button>
                  <Button variant="quiet" onClick={() => setConfirmDelete(false)}>
                    Keep conversation
                  </Button>
                </>
              ) : (
                <Button variant="quiet" onClick={() => setConfirmDelete(true)}>
                  Delete conversation
                </Button>
              )}
            </div>
          )}
          <ol className="divide-y divide-rule">
            {turns.map(({ question, asOf, result }, index) => (
              <li
                key={index}
                ref={index === turns.length - 1 ? last : undefined}
                tabIndex={-1}
                className="min-w-0 space-y-3 py-4"
              >
                <div className="border-l-2 border-ink-soft pl-4">
                  <p className="text-xs font-semibold text-ink-soft">
                    Your question{(result.as_of || asOf) && ` · As of ${formatDate(result.as_of || asOf)}`}
                  </p>
                  <p className="break-words font-serif text-lg font-bold">{question}</p>
                </div>
                <p className="text-sm font-semibold">
                  {result.mode === "retrieval" ? "Retrieval only" : "AI Auto"}
                  {result.status === "unavailable" ? " · Hosted answer unavailable" : ""}
                </p>
                {result.answer && <p className="doc-text whitespace-pre-wrap">{result.answer}</p>}
                {result.reason && <p className="text-sm text-ink-soft">{result.reason}</p>}
                {result.latest_indexed_issue_date &&
                  result.as_of &&
                  result.as_of > result.latest_indexed_issue_date && (
                    <p className="text-sm text-ink-soft">
                      Latest indexed issue date {formatDate(result.latest_indexed_issue_date)}.
                    </p>
                  )}
                {result.receipts?.map((receipt, receiptIndex) => (
                  <p key={receiptIndex} className="break-words text-xs text-ink-soft">
                    {[receipt.provider, receipt.model, receipt.fallback_reason].filter(Boolean).join(" · ")}
                  </p>
                ))}
                {result.citations.length > 0 && (
                  <section aria-label="Source passages" className="space-y-2">
                    <h3 className="font-serif text-lg font-bold">Source passages</h3>
                    {result.citations.map((hit) => (
                      <details
                        key={hit.chunk_id}
                        open={result.status === "evidence"}
                        className="border-t border-rule py-2"
                      >
                        <summary className="break-words font-semibold">
                          {hit.circular_title} · {hit.circular_number}
                        </summary>
                        <div className="mt-2 space-y-2">
                          <Link
                            to={`/circulars/${hit.circular_id}?evidence=${hit.char_start}:${hit.char_end}`}
                            className="text-sm font-semibold"
                          >
                            Open cited passage
                          </Link>
                          <p className="doc-text whitespace-pre-wrap">{hit.text}</p>
                        </div>
                      </details>
                    ))}
                  </section>
                )}
                {!!result.policy_citations?.length && (
                  <section aria-label="Internal policy passages" className="space-y-2">
                    <h3 className="font-serif text-lg font-bold">Internal policy passages</h3>
                    {result.policy_citations.map((hit) => (
                      <details key={hit.clause_id} className="border-t border-rule py-2">
                        <summary className="font-semibold">
                          {hit.title} · Version {hit.version} · Clause {hit.clause_number}
                        </summary>
                        <Link
                          to={`/documents/policies/${hit.policy_pack_id}#clause-${hit.clause_id}`}
                          className="text-sm font-semibold"
                        >
                          Open policy clause
                        </Link>
                        <p className="doc-text whitespace-pre-wrap">{hit.text}</p>
                      </details>
                    ))}
                  </section>
                )}
              </li>
            ))}
          </ol>
          <form onSubmit={(event) => void submit(event)} className="space-y-3 border-t border-ink pt-4">
            <Field label="Question">
              {({ id }) => (
                <textarea
                  id={id}
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                  required
                  maxLength={2000}
                  rows={3}
                  disabled={pending}
                  className="w-full rounded-control border border-ink-faint bg-raised px-3 py-2 text-ink"
                />
              )}
            </Field>
            <div className="flex flex-wrap items-end justify-between gap-3">
              <Field label="As of date" hint="Leave blank to use the current indexed corpus.">
                {({ id, describedBy }) => (
                  <Input
                    id={id}
                    aria-describedby={describedBy}
                    type="date"
                    value={date}
                    disabled={pending}
                    onChange={(event) => setDate(event.target.value)}
                  />
                )}
              </Field>
              <div className="flex flex-wrap gap-2">
                {pending && <Button onClick={cancel}>Cancel</Button>}
                <Button type="submit" variant="primary" disabled={!draft.trim()} busy={pending}>
                  {mode === "auto" ? "Ask RegDelta" : "Find passages"}
                </Button>
              </div>
            </div>
            {pending && (
              <p role="status">
                Searching the indexed circulars{mode === "auto" ? " and checking hosted availability" : ""}.
              </p>
            )}
            {error && (
              <Notice tone="error" title="Could not complete the request">
                {error}
              </Notice>
            )}
            <p role="status" className="sr-only">
              {announcement}
            </p>
          </form>
        </section>
        <aside aria-labelledby="research-scope" className="space-y-3 border border-rule bg-paper p-5">
          <h2 id="research-scope" className="border-b border-ink pb-2 font-serif text-xl font-bold">
            Research scope
          </h2>
          <p className="font-semibold">{mode === "auto" ? "AI Auto" : "Retrieval only"}</p>
          <p className="text-sm text-ink-soft">
            {mode === "auto"
              ? (workspace.data?.reason ??
                "AI Auto sends your question and approved source excerpts to the configured provider. Keep credentials and private details out of the question.")
              : "RegDelta returns existing passages without generating an answer."}
          </p>
          <Link to="/settings" className="text-sm font-semibold">
            Workspace settings
          </Link>
        </aside>
      </div>
    </div>
  );
}
