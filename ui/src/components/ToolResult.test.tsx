// @vitest-environment jsdom
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { imageSource, MAX_IMAGE_BYTES, SHOW_FIRST, ToolResult } from "./ToolResult";

const PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";

it("shows an HTML string as text, never as HTML", () => {
  const evil = '<img src=x onerror="alert(1)"><script>alert(2)</script><b>bold</b>';
  const { container } = render(<ToolResult content={[{ type: "text", text: evil }]} structured={{ html: evil }} />);
  expect(container.querySelector("img")).toBeNull();
  expect(container.querySelector("script")).toBeNull();
  expect(container.querySelector("b")).toBeNull();
  expect(screen.getByLabelText("Text 1").textContent).toBe(evil);
  expect(screen.getByLabelText("Structured content").textContent).toContain("<script>alert(2)</script>");
});

it("shows a PNG only as a data URL", () => {
  render(<ToolResult content={[{ type: "image", data: PNG, mimeType: "image/png" }]} structured={null} />);
  const img = screen.getByRole("img", { name: "Image 1 from the tool" });
  expect(img.getAttribute("src")).toBe(`data:image/png;base64,${PNG}`);
});

it("refuses SVG, bad base64 and images over the size limit", () => {
  expect(imageSource("image/svg+xml", PNG)).toHaveProperty("refused");
  expect(imageSource("image/png", 'abc"><script>')).toHaveProperty("refused");
  const big = "A".repeat(Math.ceil((MAX_IMAGE_BYTES * 4) / 3) + 8);
  expect(imageSource("image/png", big)).toHaveProperty("refused");
  const { container } = render(<ToolResult content={[{ type: "image", data: PNG, mimeType: "image/svg+xml" }]} structured={null} />);
  expect(container.querySelector("img")).toBeNull();
  expect(screen.getByText(/only PNG, JPEG, GIF and WebP/)).toBeTruthy();
});

it("shows a link without making it something to click or load", () => {
  const { container } = render(
    <ToolResult content={[{ type: "resource_link", uri: "javascript:alert(1)", name: "Ticket report", mimeType: "text/html" }]} structured={null} />,
  );
  expect(container.querySelector("a")).toBeNull();
  expect(container.querySelector("iframe")).toBeNull();
  expect(screen.getByText("javascript:alert(1)")).toBeTruthy();
  expect(screen.getByText("Not opened: copy it if you trust it.")).toBeTruthy();
});

it("cuts long text and shows all of it on request", () => {
  const long = "x".repeat(SHOW_FIRST) + "THE END";
  render(<ToolResult content={[{ type: "text", text: long }]} structured={null} />);
  expect(screen.getByLabelText("Text 1").textContent).not.toContain("THE END");
  fireEvent.click(screen.getByRole("button", { name: "Show all" }));
  expect(screen.getByLabelText("Text 1").textContent).toContain("THE END");
});
