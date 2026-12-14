import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DecisionBar } from "@/components/assessment/DecisionBar";
import { useAssessment } from "@/hooks/queries";
import type { AssessmentDetail, Finding } from "@/types/api";

const RUN = "00000000-0000-0000-0000-000000000001";

const finding: Finding = {
  id: 7,
  circular_id: 1,
  obligation_id: 3,
  obligation_text: "Brokers shall collect margin upfront.",
  obligation_char_start: 0,
  obligation_char_end: 37,
  policy_clause_id: 2,
  clause_number: "B.1",
  clause_heading: "Margin",
  clause_text: "Margin is collected upfront.",
  clause_char_start: 0,
  impact_type: "ALREADY_COVERED",
  rationale: "Same requirement.",
  model_confidence: 0.9,
  circular_span_start: 0,
  circular_span_end: 37,
  clause_span_start: 0,
  clause_span_end: 28,
  quote_status: "VERIFIED",
  verification_note: null,
  unlocated_quote: null,
  verification_attempts: 1,
  analyst_decision: "PENDING",
  decided_at: null,
};

function detail(f: Finding): AssessmentDetail {
  return { findings: [f], memo: null } as unknown as AssessmentDetail;
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

/** Renders the bar from the query cache, as the workspace does. */
function Harness() {
  const query = useAssessment(RUN);
  const current = query.data?.findings[0];
  return current ? <DecisionBar finding={current} runId={RUN} /> : null;
}

function setup(responses: Array<() => Response>, start: Finding = finding) {
  const calls: string[] = [];
  const bodies: Array<Record<string, unknown>> = [];
  let saved = start;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      if (init?.method === "POST") {
        bodies.push(JSON.parse(String(init.body)) as Record<string, unknown>);
        const response = responses.shift()?.() ?? json({}, 500);
        if (response.ok) saved = (await response.clone().json()) as Finding;
        return response;
      }
      return json(detail(saved));
    }),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  client.setQueryData(["assessment", RUN], detail(start));
  render(
    <QueryClientProvider client={client}>
      <Harness />
    </QueryClientProvider>,
  );
  /** The same finding saved by another page or client, as a refetch delivers it. */
  const changedElsewhere = (change: Partial<Finding>) => {
    saved = { ...saved, ...change };
    act(() => client.setQueryData(["assessment", RUN], detail(saved)));
  };
  return { calls, bodies, changedElsewhere };
}

afterEach(() => vi.unstubAllGlobals());

describe("DecisionBar", () => {
  it("never shows a decision the server did not store, and retries the same one", async () => {
    setup([
      () => json({ error: { code: "internal_error", message: "The database is unavailable." } }, 503),
      () => json({ ...finding, analyst_decision: "ACCEPTED", decided_at: "2026-10-15T08:00:00Z" }),
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    expect(await screen.findByText("The decision was not saved")).toBeInTheDocument();
    expect(screen.getByText(/The database is unavailable/)).toBeInTheDocument();
    expect(screen.getByText("Not yet decided")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Accept" })).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Accept" })).toHaveAttribute("aria-pressed", "true"),
    );
    expect(screen.queryByText("The decision was not saved")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Accepted. Saved.");
  });

  it("shows a saved status only after the server confirms, and drops it on a new edit", async () => {
    const reviewed = { ...finding, revision: 1 };
    setup([() => json({ ...reviewed, revision: 2, analyst_decision: "REJECTED" })], reviewed);
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    const status = screen.getByRole("status");
    expect(status).not.toHaveTextContent("Saved");
    await waitFor(() => expect(status).toHaveTextContent("Rejected. Saved."));
    expect(status).not.toHaveClass("sr-only");
    fireEvent.click(screen.getByText("Proposed policy change and review notes"));
    fireEvent.change(screen.getByLabelText("Review notes"), { target: { value: "My note" } });
    expect(status).toHaveTextContent("Unsaved changes.");
    expect(status).not.toHaveTextContent("Saved.");
  });

  it("explains an unreachable API", async () => {
    setup([
      () => {
        throw new TypeError("Failed to fetch");
      },
    ]);
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(await screen.findByText(/could not be reached/)).toBeInTheDocument();
    expect(screen.getByText("Not yet decided")).toBeInTheDocument();
  });

  it("saves against the revision on screen after the finding changed elsewhere", async () => {
    const reviewed = { ...finding, revision: 1 };
    const { bodies, changedElsewhere } = setup(
      [() => json({ ...reviewed, revision: 3, analyst_decision: "ACCEPTED" })],
      reviewed,
    );
    changedElsewhere({ revision: 2, notes: "Saved from the action tracker." });
    await screen.findByDisplayValue("Saved from the action tracker.");
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({ revision: 2, notes: "Saved from the action tracker." });
  });

  it("keeps the starting revision for text the analyst is editing, so a clash is reported", async () => {
    const reviewed = { ...finding, revision: 1 };
    const { bodies, changedElsewhere } = setup(
      [() => json({ error: { code: "stale_review", message: "This finding was edited." } }, 409)],
      reviewed,
    );
    fireEvent.click(screen.getByText("Proposed policy change and review notes"));
    fireEvent.change(screen.getByLabelText("Review notes"), { target: { value: "My note" } });
    changedElsewhere({ revision: 2, notes: "Someone else's note" });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.getByLabelText("Review notes")).toHaveValue("My note");
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    expect(await screen.findByText("The decision was not saved")).toBeInTheDocument();
    expect(bodies[0]).toMatchObject({ revision: 1, notes: "My note" });
    fireEvent.click(screen.getByRole("button", { name: "Load current review" }));
    expect(screen.getByLabelText("Review notes")).toHaveValue("Someone else's note");
  });

  it("marks a requested clarification as the selected state", async () => {
    setup([() => json({ ...finding, clarification_requested: true })]);
    const clarify = screen.getByRole("button", { name: "Request clarification" });
    expect(clarify).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(clarify);
    await waitFor(() => expect(clarify).toHaveAttribute("aria-pressed", "true"));
    expect(screen.getByRole("status")).toHaveTextContent("Clarification requested.");
  });

  it("sends one request for a double click and keeps the button focusable", async () => {
    const { bodies } = setup([() => json({ ...finding, analyst_decision: "ACCEPTED" })]);
    const accept = screen.getByRole("button", { name: "Accept" });
    accept.focus();
    fireEvent.click(accept);
    fireEvent.click(accept);
    await waitFor(() => expect(accept).toHaveAttribute("aria-pressed", "true"));
    expect(bodies).toHaveLength(1);
    expect(accept).not.toBeDisabled();
    expect(accept).toHaveFocus();
  });
});
