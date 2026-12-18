// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { edgeTicks } from "./CallsChart";
import { Bars, CallsLegend } from "./Charts";

it("names the group of calls to unknown tools instead of showing '-'", () => {
  render(<Bars items={[{ name: "tickets", calls: 5 }, { name: "-", calls: 2 }]} label="Calls by server" blank="unknown tool" />);
  expect(screen.getByText("tickets")).toBeTruthy();
  expect(screen.getByText("unknown tool")).toBeTruthy();
  expect(screen.queryByText("-")).toBeNull();
});

it("has a key for the calls chart", () => {
  render(<CallsLegend />);
  const key = screen.getByRole("list", { name: "Chart key" });
  expect(key.textContent).toContain("Calls");
  expect(key.textContent).toContain("Errors");
});

it("keeps the first and the last time label on a narrow chart", () => {
  const times = Array.from({ length: 60 }, (_, i) => i * 60_000);
  for (const count of [3, 4, 6]) {
    const ticks = edgeTicks(times, count);
    expect(ticks).toHaveLength(count);
    expect(ticks[0]).toBe(times[0]);
    expect(ticks.at(-1)).toBe(times.at(-1));
  }
  expect(edgeTicks([1, 2], 4)).toEqual([1, 2]);
});
