import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import type { DocumentDetail, DocumentKind, DocumentMetadata } from "@/api/documents";
import { endpoints } from "@/api/endpoints";
import { Field, Input, Select } from "@/components/ui/controls";
import { formatDate } from "@/lib/format";

type Name = keyof DocumentMetadata;

interface Spec {
  name: Name;
  label: string;
  type?: "date" | "url";
  required?: boolean;
  maxLength?: number;
  /** Shown when the field is empty. */
  whenEmpty?: string;
}

const COMMON: Spec[] = [
  { name: "effective_to", label: "Stops applying on", type: "date" },
  { name: "scope", label: "Who it applies to", maxLength: 500 },
  { name: "department", label: "Department", maxLength: 64 },
];
const MAIN: Record<DocumentKind, Spec[]> = {
  circular: [
    { name: "title", label: "Title", required: true, maxLength: 255 },
    { name: "circular_number", label: "Circular number", required: true, maxLength: 255 },
    { name: "regulator", label: "Issued by", maxLength: 120 },
    {
      name: "issue_date",
      label: "Issue date",
      type: "date",
      whenEmpty: "Not found in the PDF. A circular cannot be assessed without it.",
    },
    {
      name: "effective_from",
      label: "Effective date",
      type: "date",
      whenEmpty: "Enter the date the obligations start to apply, if the circular states one.",
    },
  ],
  policy: [
    { name: "title", label: "Title", required: true, maxLength: 255 },
    { name: "version", label: "Version", required: true, maxLength: 32 },
    { name: "organization", label: "Organisation", maxLength: 160 },
    {
      name: "effective_from",
      label: "Effective date",
      type: "date",
      whenEmpty: "Enter the date this version took effect, if it states one.",
    },
  ],
};
const EXTRA: Record<DocumentKind, Spec[]> = {
  circular: [...COMMON, { name: "source_url", label: "Official source URL", type: "url", maxLength: 500 }],
  policy: [{ name: "review_date", label: "Next review date", type: "date" }, ...COMMON],
};

function titleFromFile(filename: string): string {
  return filename
    .replace(/\.pdf$/i, "")
    .replace(/[_-]+/g, " ")
    .trim();
}

const shown = (spec: Spec, value: string) => (spec.type === "date" ? formatDate(value) : value);

/** What has been confirmed for a document, in the words the form uses. */
export function DocumentFacts({ document }: { document: DocumentDetail }) {
  const metadata = document.metadata;
  if (!metadata) return null;
  const rows = [...MAIN[document.kind], ...EXTRA[document.kind]].flatMap((spec) => {
    const value = metadata[spec.name];
    if (typeof value === "string" && value) return [[spec.label, shown(spec, value)]];
    return spec.name === "issue_date" || spec.name === "effective_from" ? [[spec.label, "Not recorded"]] : [];
  });
  return (
    <dl className="grid grid-cols-[minmax(7rem,auto)_minmax(0,1fr)] gap-x-4 gap-y-1.5 text-sm">
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-ink-soft">{label}</dt>
          <dd className="break-words font-medium">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/**
 * The details form. A blank field is filled with what the PDF's cover block says and
 * is marked as a suggestion. A saved value that differs is never replaced silently.
 */
export function DocumentFields({
  document,
  correcting = false,
}: {
  document: DocumentDetail;
  /** Editing an indexed document: version links can no longer change. */
  correcting?: boolean;
}) {
  const circular = document.kind === "circular";
  const saved = document.metadata;
  const suggestions = document.suggestions ?? {};
  const specs = [...MAIN[document.kind], ...EXTRA[document.kind]].filter(
    (spec) =>
      !(correcting && spec.name === "version") &&
      !(spec.name === "source_url" && document.classification !== "public"),
  );
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      specs.map((spec) => {
        const stored = saved?.[spec.name];
        const fallback =
          suggestions[spec.name] ?? (spec.name === "title" ? titleFromFile(document.filename) : "");
        return [spec.name, typeof stored === "string" && stored ? stored : fallback];
      }),
    ),
  );
  const set = (name: string, value: string) => setValues((current) => ({ ...current, [name]: value }));

  const number = values.circular_number?.trim() ?? "";
  const versions = useQuery({
    queryKey: ["circulars", { q: number.slice(0, 200), limit: 30, include_archived: true }],
    queryFn: () => endpoints.circulars({ q: number.slice(0, 200), limit: 30, include_archived: true }),
    enabled: circular && !correcting && number.length >= 3,
  });
  const packs = useQuery({
    queryKey: ["policy-packs", "version-history"],
    queryFn: () => endpoints.policyPacks(true),
    enabled: !circular && !correcting,
  });

  function input(spec: Spec) {
    const value = values[spec.name] ?? "";
    const stored = saved?.[spec.name];
    const suggestion = suggestions[spec.name];
    const fromPdf = !stored && suggestion !== undefined && value === suggestion;
    const fromFile =
      !stored &&
      suggestion === undefined &&
      spec.name === "title" &&
      value === titleFromFile(document.filename);
    const hint = fromPdf
      ? "Read from the PDF. Check it against the original."
      : fromFile
        ? "Taken from the file name. Replace it with the document's own title."
        : !value
          ? spec.whenEmpty
          : undefined;
    return (
      <div key={spec.name} className={spec.name === "title" || spec.name === "scope" ? "sm:col-span-2" : ""}>
        <Field label={spec.label} hint={hint}>
          {({ id, describedBy }) => (
            <Input
              id={id}
              name={spec.name}
              type={spec.type}
              required={spec.required}
              maxLength={spec.maxLength}
              value={value}
              aria-describedby={describedBy}
              onChange={(event) => set(spec.name, event.target.value)}
            />
          )}
        </Field>
        {suggestion !== undefined && value !== suggestion && spec.name !== "scope" ? (
          <p className="mt-1 text-xs text-ink-soft">
            The PDF says <span className="font-semibold">{shown(spec, suggestion)}</span>.{" "}
            <button
              type="button"
              className="font-semibold underline"
              onClick={() => set(spec.name, suggestion)}
            >
              Use this {spec.label.toLowerCase()}
            </button>
          </p>
        ) : null}
      </div>
    );
  }

  const extra = specs.filter((spec) => EXTRA[document.kind].includes(spec));
  return (
    <div className="flex w-full min-w-0 flex-col gap-3">
      <div className="grid min-w-0 gap-3 sm:grid-cols-2">
        {specs.filter((spec) => !extra.includes(spec)).map(input)}
        {circular && !correcting && Boolean(versions.data?.items.length) && (
          <div className="sm:col-span-2">
            <Field
              label="Does this replace an earlier version?"
              hint="Only for a revision with the same number."
            >
              {({ id, describedBy }) => (
                <Select
                  id={id}
                  name="previous_circular_id"
                  aria-describedby={describedBy}
                  defaultValue={String(saved?.previous_circular_id ?? "")}
                >
                  <option value="">No, it is a new circular</option>
                  {versions.data?.items.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.circular_number} · Version {item.source_version ?? 1} · {item.title}
                      {item.archived ? " · Archived" : ""}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          </div>
        )}
        {!circular && !correcting && Boolean(packs.data?.length) && (
          <div className="sm:col-span-2">
            <Field label="Previous policy version" hint="Choose the manual this version revises.">
              {({ id, describedBy }) => (
                <Select
                  id={id}
                  name="previous_policy_pack_id"
                  aria-describedby={describedBy}
                  defaultValue={String(
                    saved?.previous_policy_pack_id ?? document.previous_policy_pack_id ?? "",
                  )}
                >
                  <option value="">None, this is a new manual</option>
                  {packs.data?.map((pack) => (
                    <option key={pack.id} value={pack.id}>
                      {pack.name} · {pack.version}
                    </option>
                  ))}
                </Select>
              )}
            </Field>
          </div>
        )}
      </div>
      <details className="border-t border-rule pt-2">
        <summary className="text-sm font-semibold">More details (optional)</summary>
        <div className="mt-3 grid min-w-0 gap-3 sm:grid-cols-2">{extra.map(input)}</div>
      </details>
    </div>
  );
}

/** Read the details form into the request body. Blank fields are left out. */
export function readDocumentForm(form: HTMLFormElement): DocumentMetadata {
  const values = new FormData(form);
  const get = (field: string) => String(values.get(field) ?? "").trim() || undefined;
  const previousPolicy = get("previous_policy_pack_id");
  const previousCircular = get("previous_circular_id");
  return {
    title: get("title") ?? "",
    circular_number: get("circular_number"),
    regulator: get("regulator"),
    issue_date: get("issue_date"),
    effective_from: get("effective_from"),
    effective_to: get("effective_to"),
    department: get("department"),
    scope: get("scope"),
    source_url: get("source_url"),
    version: get("version"),
    organization: get("organization"),
    review_date: get("review_date"),
    previous_policy_pack_id: previousPolicy ? Number(previousPolicy) : undefined,
    previous_circular_id: previousCircular ? Number(previousCircular) : undefined,
    accept_partial: values.has("accept_partial"),
  };
}
