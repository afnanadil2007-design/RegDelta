import { apiFetch, API_BASE } from "@/api/client";
import type {
  AgentStep,
  AskResult,
  AssessmentDetail,
  AssessmentPage,
  CircularApplicability,
  CircularDetail,
  CircularPage,
  EvalRun,
  Finding,
  Health,
  PolicyClause,
  PolicyPack,
  ReportRevision,
  ReviewHistory,
  ReviewInput,
  SearchRequest,
  SearchResponse,
  Workspace,
  WorkspaceMode,
} from "@/types/api";

export interface CircularQuery {
  q?: string;
  department?: string;
  date_from?: string;
  date_to?: string;
  limit?: number;
  offset?: number;
  include_archived?: boolean;
}

function query(params: object): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

export const endpoints = {
  health: () => apiFetch<Health>("/health"),
  workspace: () => apiFetch<Workspace>("/workspace"),
  workspaceMode: (mode: WorkspaceMode) =>
    apiFetch<Workspace>("/workspace/mode", { method: "POST", body: JSON.stringify({ mode }) }),
  ask: (
    body: {
      query: string;
      as_of?: string;
      mode: WorkspaceMode;
      conversation_id?: string;
      circular_id?: number | null;
    },
    signal: AbortSignal,
  ) => apiFetch<AskResult>("/ask", { method: "POST", body: JSON.stringify(body), signal }),
  askHistory: (id: string, signal: AbortSignal) =>
    apiFetch<{
      turns: { query: string; as_of: string | null; circular_id?: number | null; result: AskResult }[];
    }>(`/ask/${encodeURIComponent(id)}`, { signal }),
  deleteAskHistory: (id: string) => apiFetch<void>(`/ask/${encodeURIComponent(id)}`, { method: "DELETE" }),

  circulars: (params: CircularQuery) => apiFetch<CircularPage>(`/circulars${query(params)}`),
  departments: () => apiFetch<string[]>("/circulars/departments"),
  circular: (id: number) => apiFetch<CircularDetail>(`/circulars/${id}`),
  circularApplicability: (ids: number[], asOf: string) => {
    const params = new URLSearchParams({ as_of: asOf });
    ids.forEach((id) => params.append("ids", String(id)));
    return apiFetch<CircularApplicability>(`/circulars/applicability?${params}`);
  },

  search: (body: SearchRequest, signal?: AbortSignal) =>
    apiFetch<SearchResponse>("/search", { method: "POST", body: JSON.stringify(body), signal }),

  policyPacks: (includeArchived = false, options?: { applicable: boolean; as_of?: string }) =>
    apiFetch<PolicyPack[]>(
      `/policy-packs${query({
        include_archived: includeArchived || undefined,
        ...options,
      })}`,
    ),
  policyClauses: (packId: number, number?: string) =>
    apiFetch<PolicyClause[]>(`/policy-packs/${packId}/clauses${query({ number })}`),

  assessments: (params: { limit?: number; offset?: number } = {}) =>
    apiFetch<AssessmentPage>(`/assessments${query(params)}`),
  assessment: (runId: string) => apiFetch<AssessmentDetail>(`/assessments/${runId}`),
  assessmentSteps: (runId: string) => apiFetch<AgentStep[]>(`/assessments/${runId}/steps`),
  startAssessment: (body: {
    circular_id: number;
    policy_pack_id: number;
    policy_pack_ids?: number[];
    as_of?: string | null;
    mode?: "rules" | "auto";
  }) => apiFetch<{ run_id: string }>("/assessments", { method: "POST", body: JSON.stringify(body) }),
  resumeAssessment: (runId: string) =>
    apiFetch<{ run_id: string }>(`/assessments/${runId}/resume`, { method: "POST" }),
  cancelAssessment: (runId: string) => apiFetch<unknown>(`/assessments/${runId}/cancel`, { method: "POST" }),
  reviewHistory: (findingId: number, offset: number) =>
    apiFetch<ReviewHistory>(`/assessments/findings/${findingId}/review-history${query({ offset })}`),
  setDecision: (findingId: number, review: ReviewInput) =>
    apiFetch<Finding>(`/assessments/findings/${findingId}/decision`, {
      method: "POST",
      body: JSON.stringify(review),
    }),
  reports: (runId: string) => apiFetch<ReportRevision[]>(`/assessments/${runId}/reports`),
  createReport: (runId: string, includeNotes: boolean, includeSourceContent = false) =>
    apiFetch<ReportRevision>(`/assessments/${runId}/reports`, {
      method: "POST",
      body: JSON.stringify({ include_notes: includeNotes, include_source_content: includeSourceContent }),
    }),

  evalRuns: () => apiFetch<EvalRun[]>("/eval/runs"),
};

export function reportUrl(runId: string, revision: string): string {
  return `${API_BASE}/assessments/${encodeURIComponent(runId)}/report.pdf${query({ revision })}`;
}

export function streamUrl(runId: string): string {
  return `${import.meta.env.VITE_API_BASE ?? "/api"}/assessments/${runId}/stream`;
}
