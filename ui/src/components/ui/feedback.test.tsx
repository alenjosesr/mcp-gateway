// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { CopyButton, OneLine } from "./feedback";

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

it("draws an icon-only copy button as a named, touch-sized button that shows it copied", async () => {
  const writeText = vi.fn(async () => undefined);
  vi.stubGlobal("navigator", { ...navigator, clipboard: { writeText } });
  try {
    render(<CopyButton text="http://localhost:8080" label="Copy gateway address" iconOnly />);
    const button = screen.getByRole("button", { name: "Copy gateway address" });
    expect(button.className).toContain("size-11"); // 44 px on touch screens
    expect(button.className).toContain("[@media(pointer:fine)]:size-8");
    expect(button.getAttribute("title")).toBe("Copy gateway address");
    expect(screen.getByRole("status").textContent).toBe("");

    fireEvent.click(button);
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Copied"));
    expect(writeText).toHaveBeenCalledWith("http://localhost:8080");
    expect(button.dataset.copied).toBe("true");
    expect(button.className).toContain("border-ok");
    expect(button.getAttribute("title")).toBe("Copied");
    expect(screen.getByRole("button", { name: "Copy gateway address" })).toBe(button); // keeps its name
  } finally {
    vi.unstubAllGlobals();
  }
});
