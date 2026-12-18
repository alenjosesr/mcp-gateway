// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { OneLine } from "./feedback";

it("keeps an address on one line: cut with an ellipsis, never broken mid-word", () => {
  render(<OneLine value="http://tickets:9001/mcp" copyLabel="Copy address" />);
  const code = screen.getByText("http://tickets:9001/mcp");
  expect(code.className).toContain("truncate"); // white-space: nowrap + text-overflow: ellipsis
  expect(code.className).not.toContain("overflow-wrap:anywhere");
  expect(code.getAttribute("title")).toBe("http://tickets:9001/mcp");
  expect(screen.getByRole("button", { name: "Copy address" })).toBeTruthy();
});

it("shows a dash when there is no value", () => {
  render(<OneLine value={null} />);
  expect(screen.getByText("–")).toBeTruthy();
  expect(screen.queryByRole("button")).toBeNull();
});
