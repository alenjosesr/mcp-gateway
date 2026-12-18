// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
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
