import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AppShell } from "@/components/AppShell";

function renderShell(health: unknown, status = 200, workspace?: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async (url: RequestInfo | URL) =>
        new Response(JSON.stringify(workspace && String(url).endsWith("/workspace") ? workspace : health), {
          status,
          headers: { "Content-Type": "application/json" },
        }),
    ),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AppShell />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const ready = {
  status: "ok",
  env: "test",
  database: "up",
  schema_revision: "0004_evidence_provenance",
  provider: {
    name: "deterministic",
    model: "regdelta-rules-v1",
    deterministic: true,
    ready: true,
    reason: null,
  },
};

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
  delete document.documentElement.dataset.theme;
});

describe("AppShell", () => {
  it("lists every route and a skip link", () => {
    renderShell(ready);
    const nav = screen.getAllByRole("navigation", { name: "Main" })[0];
    for (const label of [
      "Overview",
      "Documents",
      "Research",
      "Assessments",
      "Regulatory history",
      "Reports",
      "Evaluation",
    ]) {
      expect(within(nav).getByRole("link", { name: label })).toBeInTheDocument();
    }
    expect(screen.getByRole("link", { name: "Skip to content" })).toHaveAttribute("href", "#main");
  });

  it("persists the editorial theme when the operator toggles it", () => {
    renderShell(ready);
    fireEvent.click(screen.getByRole("button", { name: "Use dark theme" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(window.localStorage.getItem("regdelta-theme")).toBe("dark");
    expect(screen.getByRole("button", { name: "Use light theme" })).toBeInTheDocument();
  });

  it("states the judge in words", async () => {
    renderShell(ready);
    expect((await screen.findAllByText(/rule-based judge \(demo\)/)).length).toBeGreaterThan(0);
  });

  it("names the hosted path when AI Auto is on", async () => {
    renderShell(ready, 200, { mode: "auto", ai_available: true });
    expect((await screen.findAllByText(/AI Auto \(Groq\)/)).length).toBeGreaterThan(0);
    expect(screen.queryByText(/rule-based judge/)).not.toBeInTheDocument();
  });

  it("says when assessments cannot run", async () => {
    renderShell({ ...ready, provider: { ...ready.provider, ready: false, reason: "Set GROQ_API_KEY." } });
    expect((await screen.findAllByText(/provider not configured/)).length).toBeGreaterThan(0);
  });

  it("opens and closes the phone menu with its button and Escape", () => {
    renderShell(ready);
    const button = screen.getByRole("button", { name: "Open menu" });
    fireEvent.click(button);
    expect(button).toHaveAttribute("aria-expanded", "true");
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.getByRole("button", { name: "Open menu" })).toHaveAttribute("aria-expanded", "false");
  });
});
