import { describe, expect, it } from "vitest";

import {
  applicabilityLabel,
  assessmentDateProblem,
  defaultAssessmentDate,
  isIsoDate,
  policyChoices,
} from "@/lib/temporal";

describe("applicabilityLabel", () => {
  it("labels only a confirmed server result eligible", () => {
    const day = "11 Dec 2024";
    expect(applicabilityLabel(null, day)).toBe(`Eligible as evidence on ${day}`);
    expect(applicabilityLabel(undefined, day)).toContain("unavailable");
    expect(applicabilityLabel("publication_date_unknown", day)).toContain("unknown");
    expect(applicabilityLabel("source_temporal_ambiguity", day)).toContain("needs review");
  });

  it("distinguishes a regulatory removal from a new copy of the source", () => {
    const day = "11 Dec 2024";
    expect(applicabilityLabel("source_superseded", day)).toBe(`Out of force on ${day}`);
    expect(applicabilityLabel("source_version_replaced", day)).toContain("source revision");
  });
});

it("rejects impossible calendar dates copied into a URL", () => {
  expect(isIsoDate("2024-02-29")).toBe(true);
  expect(isIsoDate("2024-02-31")).toBe(false);
  expect(isIsoDate("0000-01-01")).toBe(false);
});

const circular = { issue_date: "2026-11-20", effective_from: "2026-12-01", effective_to: null };

describe("assessment date", () => {
  it("defaults to today, or to the day an upcoming circular takes effect", () => {
    expect(defaultAssessmentDate(circular, "2026-12-13")).toBe("2026-12-13");
    expect(defaultAssessmentDate(circular, "2026-11-25")).toBe("2026-12-01");
  });

  it("explains a date the circular cannot be assessed on and offers one it can", () => {
    expect(assessmentDateProblem(circular, "2026-12-01")).toBeNull();
    expect(assessmentDateProblem(circular, "2026-11-25")).toMatchObject({ use: "2026-12-01" });
    expect(assessmentDateProblem(circular, "2026-11-01")?.title).toContain("issued");
    expect(assessmentDateProblem({ ...circular, issue_date: null }, "2026-12-01")).toMatchObject({
      edit: true,
    });
    expect(assessmentDateProblem({ ...circular, effective_to: "2027-01-01" }, "2027-01-01")).not.toBeNull();
    expect(assessmentDateProblem(circular, "")).not.toBeNull();
  });
});

describe("policy choices", () => {
  const pack = (id: number, name: string, version: string, from: string | null) => ({
    id,
    name,
    version,
    effective_from: from,
    effective_to: null,
    description: null,
    is_synthetic: false,
    clause_count: 3,
    created_at: "2026-01-01T00:00:00Z",
  });

  it("offers one version of each manual and says why another cannot be used", () => {
    const old = pack(1, "Safety manual", "1", "2026-01-01");
    const current = pack(2, "Safety manual", "2", "2026-09-01");
    const later = pack(3, "Travel manual", "1", "2027-03-01");
    const choices = policyChoices([old, current, later], [current], "2026-12-01");
    expect(choices.map((choice) => [choice.name, choice.pack.id, choice.blocked === null])).toEqual([
      ["Safety manual", 2, true],
      ["Travel manual", 3, false],
    ]);
    expect(choices[1].blocked).toContain("01 Mar 2027");
  });
});
