import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import Evaluation from "@/pages/Evaluation";
import type { EvalRun } from "@/types/api";

afterEach(() => vi.unstubAllGlobals());

function retrievalRun(id: number, mode: string, group: string, value: number): EvalRun {
  return {
    id,
    suite: "retrieval",
    mode,
    git_sha: "65246be",
    dataset: `${group}.jsonl`,
    config: { label: group },
    notes: null,
    started_at: "2026-12-08T12:00:10Z",
    finished_at: "2026-12-08T12:00:25Z",
    results: [{ metric_name: "mrr@10", metric_value: value, subset: "all", k: 10, detail: { n_queries: 5 } }],
  };
}

it("compares retrieval modes only within the selected run group", async () => {
  const runs = [
    retrievalRun(3, "hybrid", "qualification", 0.8),
    retrievalRun(2, "lexical", "qualification", 0.6),
    retrievalRun(1, "dense", "development", 0.3),
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json(runs)),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  render(
    <QueryClientProvider client={client}>
      <Evaluation />
    </QueryClientProvider>,
  );

  const options = await screen.findByRole("combobox", { name: "Evaluation run" });
  const results = screen.getByRole("table");
  expect(within(results).getByText("0.800")).toBeInTheDocument();
  expect(within(results).getByText("0.600")).toBeInTheDocument();
  expect(within(results).queryByText("0.300")).not.toBeInTheDocument();
  fireEvent.change(options, { target: { value: "1" } });
  expect(within(screen.getByRole("table")).getByText("0.300")).toBeInTheDocument();
  expect(within(screen.getByRole("table")).queryByText("0.800")).not.toBeInTheDocument();
});
