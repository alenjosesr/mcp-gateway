/**
 * The console describes what the gateway does now. Release numbers and plans
 * ("in this release", "coming in release 3") belong in the changelog and the
 * ADR, not on a screen someone uses to run the gateway.
 */
import { expect, it } from "vitest";

const sources = import.meta.glob(["../**/*.tsx", "../**/*.ts", "!../**/*.test.*", "!../**/*.d.ts", "!../test/**"], {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

const PLANS = /\b(?:this|next|a later|a future|later|future|upcoming) (?:release|version)\b|\brelease \d|\bcoming soon\b|\bnot (?:supported|available) yet\b/i;

it("reads the whole UI source", () => {
  expect(Object.keys(sources).length).toBeGreaterThan(40);
});

it("names no release numbers or plans in what the console shows", () => {
  const found = Object.entries(sources).flatMap(([file, text]) =>
    text
      .split("\n")
      .map((line, i) => ({ file, line: i + 1, text: line.trim() }))
      .filter(({ text }) => PLANS.test(text)),
  );
  expect(found).toEqual([]);
});
