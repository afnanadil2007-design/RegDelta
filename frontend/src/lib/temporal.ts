import { formatDate } from "@/lib/format";
import type { CircularSummary, PolicyPack } from "@/types/api";

/** Present the server's date-specific evidence decision. */
export function applicabilityLabel(reason: string | null | undefined, day: string): string {
  switch (reason) {
    case null:
      return `Eligible as evidence on ${day}`;
    case "future_circular":
      return `Not yet issued on ${day}`;
    case "source_superseded":
      return `Out of force on ${day}`;
    case "source_version_replaced":
      return `An eligible source revision replaced this version by ${day}`;
    case "source_unavailable":
      return "Archived. Existing assessment evidence remains available.";
    case "source_outside_period":
      return `Outside its recorded effective interval on ${day}`;
    case "publication_date_unknown":
      return "Publication date unrecorded. Applicability is unknown.";
    case "source_temporal_ambiguity":
      return "Conflicting or circular removal claims. Applicability needs review.";
    default:
      return `Applicability unavailable for ${day}`;
  }
}

/** Use the same regulatory calendar as the API. */
export function today(): string {
  return new Intl.DateTimeFormat("sv-SE", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

export function isIsoDate(value: string | null): value is string {
  if (!value || value.startsWith("0000") || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}

type Dated = Pick<CircularSummary, "issue_date" | "effective_from" | "effective_to">;

/** Today, unless the circular is not yet in force: then the day it takes effect. */
export function defaultAssessmentDate(circular: Dated, now = today()): string {
  return circular.effective_from && circular.effective_from > now ? circular.effective_from : now;
}

export interface DateProblem {
  title: string;
  detail: string;
  /** A date that would be accepted. */
  use?: string;
  /** The circular's details need filling in. */
  edit?: boolean;
}

/** Why the server would refuse this date, said before the request is sent. */
export function assessmentDateProblem(circular: Dated, day: string): DateProblem | null {
  const { issue_date: issued, effective_from: from, effective_to: until } = circular;
  if (!issued) {
    return {
      title: "This circular has no issue date",
      detail: "RegDelta needs the issue date to know whether the circular existed on your assessment date.",
      edit: true,
    };
  }
  if (!isIsoDate(day)) {
    return {
      title: "Choose an assessment date",
      detail: "The circular and your policy are read as they stood on that day.",
      use: defaultAssessmentDate(circular),
    };
  }
  const starts = from && from > issued ? from : issued;
  if (day < issued) {
    return {
      title: `The circular was not issued until ${formatDate(issued)}`,
      detail: "Choose a date on or after it was issued and in force.",
      use: starts,
    };
  }
  if (from && day < from) {
    return {
      title: `The circular takes effect on ${formatDate(from)}`,
      detail: "Its obligations do not apply before then.",
      use: from,
    };
  }
  if (until && day >= until) {
    return {
      title: `The circular stopped applying on ${formatDate(until)}`,
      detail: "Choose an earlier date, or assess the version that replaced it.",
    };
  }
  return null;
}

export interface PolicyChoice {
  name: string;
  pack: PolicyPack;
  /** Why this manual cannot be used on the date, or null when it can. */
  blocked: string | null;
}

/** One row per manual: the version in force on the date, or the reason there is none. */
export function policyChoices(all: PolicyPack[], applicable: PolicyPack[], day: string): PolicyChoice[] {
  const names = [...new Set(all.map((pack) => pack.name))].sort((a, b) => a.localeCompare(b));
  return names.map((name) => {
    const inForce = applicable.find((pack) => pack.name === name);
    if (inForce) return { name, pack: inForce, blocked: null };
    const latest = all.filter((pack) => pack.name === name).reduce((a, b) => (b.id > a.id ? b : a));
    const blocked =
      latest.effective_from && latest.effective_from > day
        ? `not in force until ${formatDate(latest.effective_from)}`
        : "not in force on this date";
    return { name, pack: latest, blocked };
  });
}
