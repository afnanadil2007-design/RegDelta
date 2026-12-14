import { describe, expect, it } from "vitest";

import { toBlocks } from "@/lib/prose";

const text = (value: string) => [{ text: value, spanId: null }];
const shape = (value: string) =>
  toBlocks(text(value), { stripPrefix: /^1\.\s+/, leadHeading: true }).map((block) => [
    block.kind,
    block.parts.map((part) => part.text).join(""),
  ]);

describe("lead heading", () => {
  it("sets a clause title apart and still joins wrapped lines", () => {
    expect(shape("1. Incident notification\nOperators must report within 12\nhours of detection.")).toEqual([
      ["heading", "Incident notification"],
      ["paragraph", "Operators must report within 12 hours of detection."],
    ]);
  });

  it("leaves an ordinary wrapped sentence alone", () => {
    expect(shape("1. Intermediaries shall keep a\nRecord of every client.")).toEqual([
      ["paragraph", "Intermediaries shall keep a Record of every client."],
    ]);
  });
});
