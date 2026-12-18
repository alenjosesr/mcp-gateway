// @vitest-environment jsdom
import { expect, it } from "vitest";
import { renderPage } from "../test/render";
import { LoginPage } from "./Auth";

it("shows the repository logo, like the sidebar", () => {
  const { container } = renderPage(<LoginPage />, { path: "/", url: "/" });
  expect(container.querySelector("main img")?.getAttribute("src")).toBe("/favicon.svg");
  expect(container.querySelector("main svg rect")).toBeNull(); // the old lime square
});
