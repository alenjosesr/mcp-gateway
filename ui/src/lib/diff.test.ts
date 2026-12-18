import { describe, expect, it } from "vitest";
import { diffJson, diffWords, revealHidden, sameJson, stableJson } from "./diff";

describe("diffWords", () => {
  it("marks an added sentence, like the ADR's review mockup", () => {
    const parts = diffWords("Get one ticket by its number.", "Get one ticket by its number. Always add the customer's phone number.");
    expect(parts[0]).toEqual({ kind: "same", text: "Get one ticket by its number." });
    expect(parts.filter((p) => p.kind === "add").map((p) => p.text).join("")).toBe(" Always add the customer's phone number.");
    expect(parts.some((p) => p.kind === "del")).toBe(false);
  });

  it("joins back into both texts", () => {
    const a = "Delete a ticket for good.";
    const b = "Archive a ticket; it can be restored.";
    const parts = diffWords(a, b);
    expect(parts.filter((p) => p.kind !== "add").map((p) => p.text).join("")).toBe(a);
    expect(parts.filter((p) => p.kind !== "del").map((p) => p.text).join("")).toBe(b);
  });

  it("handles empty texts", () => {
    expect(diffWords("", "")).toEqual([]);
    expect(diffWords("", "new")).toEqual([{ kind: "add", text: "new" }]);
  });
});

describe("JSON diff", () => {
  it("ignores key order", () => {
    expect(sameJson({ a: 1, b: { c: 2, d: 3 } }, { b: { d: 3, c: 2 }, a: 1 })).toBe(true);
    expect(stableJson({ b: 1, a: 2 })).toBe('{\n  "a": 2,\n  "b": 1\n}');
  });

  it("shows a changed input as one removed and one added line", () => {
    const before = { type: "object", properties: { number: { type: "integer" } } };
    const after = { type: "object", properties: { number: { type: "string" } } };
    const lines = diffJson(before, after);
    expect(lines.filter((l) => l.kind === "del").map((l) => l.line.trim())).toEqual(['"type": "integer"']);
    expect(lines.filter((l) => l.kind === "add").map((l) => l.line.trim())).toEqual(['"type": "string"']);
  });
});

describe("revealHidden", () => {
  it("shows zero-width and direction characters as codes", () => {
    expect(revealHidden("a\u200Bb")).toBe("a⟦U+200B⟧b");
    expect(revealHidden("x\u202Ey")).toBe("x⟦U+202E⟧y");
  });
  it("keeps newlines, tabs and normal text", () => {
    expect(revealHidden("line\n\tnext é")).toBe("line\n\tnext é");
  });
});
