import { apiFetch, API_BASE } from "@/api/client";

export type DocumentKind = "circular" | "policy";
export type DocumentStatus = "review" | "indexing" | "ready" | "partial" | "failed" | "archived" | "canceled";

export interface DocumentMetadata {
  title: string;
  circular_number?: string;
  regulator?: string;
  issue_date?: string;
  effective_from?: string;
  effective_to?: string;
  department?: string;
  scope?: string;
  source_url?: string;
  version?: string;
  organization?: string;
  review_date?: string;
  previous_id?: string;
  previous_policy_pack_id?: number;
  previous_circular_id?: number;
  accept_partial?: boolean;
}

export interface DocumentSummary {
  id: string;
  filename: string;
  kind: DocumentKind;
  status: DocumentStatus;
  metadata: DocumentMetadata | null;
  circular_id: number | null;
  policy_pack_id: number | null;
  circular_version_number: number | null;
  page_count: number;
  created_at: string;
  indexed_at: string | null;
}

export interface DocumentDetail extends DocumentSummary {
  pages: { page_number: number; text: string }[];
  /** Read from the PDF's cover block. Never saved until a person confirms it. */
  suggestions?: Partial<Record<keyof DocumentMetadata, string>>;
  corrections?: { at: string; changed: Record<string, (string | number | null)[]> }[];
  warnings: string[];
  sha256: string;
  content_sha256: string;
  parser_version: string;
  classification: "private" | "synthetic" | "public";
  item_count: number;
  error: string | null;
  previous_id: string | null;
  previous_policy_pack_id: number | null;
  previous_circular_id: number | null;
}

interface DocumentRetention {
  archive_allowed: boolean;
  delete_allowed: boolean;
  assessments: number;
  reports: number;
  reason: string;
}

export const PDF_LIMIT = 10 * 1024 * 1024;

export const documentsApi = {
  list: (offset: number, kind?: DocumentKind) =>
    apiFetch<{ items: DocumentSummary[]; total: number }>(
      `/documents?limit=25&offset=${offset}${kind ? `&kind=${kind}` : ""}`,
    ),
  read: (id: string) => apiFetch<DocumentDetail>(`/documents/${id}`),
  preview: (kind: DocumentKind, file: File, syntheticConsent: boolean, publicConsent = false) =>
    apiFetch<DocumentDetail>(
      `/documents/preview?kind=${kind}&synthetic_consent=${syntheticConsent}&public_consent=${publicConsent}`,
      {
        method: "POST",
        headers: { "Content-Type": "application/pdf", "X-Filename": encodeURIComponent(file.name) },
        body: file,
      },
    ),
  publish: (id: string, body: DocumentMetadata) =>
    apiFetch<DocumentDetail>(`/documents/${id}/publish`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  saveReview: (id: string, body: DocumentMetadata) =>
    apiFetch<DocumentDetail>(`/documents/${id}/review`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  correct: (id: string, body: DocumentMetadata) =>
    apiFetch<DocumentDetail>(`/documents/${id}/correct`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  update: (id: string, operation: "archive" | "cancel") =>
    apiFetch<DocumentDetail>(`/documents/${id}/${operation}`, { method: "POST" }),
  retention: (id: string) => apiFetch<DocumentRetention>(`/documents/${id}/retention`),
  deleteDraft: (id: string, digest: string) =>
    apiFetch<void>(`/documents/${id}`, {
      method: "DELETE",
      body: JSON.stringify({ confirm_sha256: digest }),
    }),
  source: (id: string) => `${API_BASE}/documents/${id}/source`,
};
