// @vitest-environment jsdom
/** The Switch (role, state, keyboard, busy, locked) and the in-icon motion, with and without reduced motion. */
import { useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { RoleProvider, VIEWER_HINT } from "../../lib/role";
import { Icon, ThemeGlyph } from "./icons";
import { Switch } from "./primitives";

const realMatchMedia = window.matchMedia;

/** Pretend the system asks for reduced motion (or not). */
function prefersReducedMotion(reduce: boolean) {
  window.matchMedia = ((query: string) => ({
    matches: reduce && query === "(prefers-reduced-motion: reduce)",
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent: () => false,
  })) as typeof window.matchMedia;
}

beforeEach(() => prefersReducedMotion(false));
afterEach(() => {
  window.matchMedia = realMatchMedia;
});

/** A switch whose change saves for as long as the test wants. */
function Saving({ onChange }: { onChange: (v: boolean) => void }) {
  const [on, setOn] = useState(false);
  const [busy, setBusy] = useState(false);
  return (
    <>
      <Switch
        checked={on}
        busy={busy}
        label="Server on"
        onChange={(v) => {
          onChange(v);
          setBusy(true);
        }}
      />
      <button onClick={() => (setOn((x) => !x), setBusy(false))}>saved</button>
      <button onClick={() => setBusy(false)}>failed</button>
    </>
  );
}

it("is a real switch: role, aria-checked, a name, and a native button for Space and Enter", () => {
  const onChange = vi.fn();
  const { rerender } = render(<Switch checked={false} onChange={onChange} label="Server on" />);
  const sw = screen.getByRole("switch", { name: "Server on" });
  expect(sw.getAttribute("aria-checked")).toBe("false");
  // A native <button type="button">: the browser turns Space and Enter into a click
  // (the real keys are pressed in e2e/motion.spec.ts).
  expect(sw.tagName).toBe("BUTTON");
  expect(sw.getAttribute("type")).toBe("button");
  sw.focus();
  expect(document.activeElement).toBe(sw);
  fireEvent.click(sw);
  expect(onChange).toHaveBeenCalledWith(true);
  rerender(<Switch checked onChange={onChange} label="Server on" />);
  expect(sw.getAttribute("aria-checked")).toBe("true");
  // The thumb's dot and tick are there to morph; no padlock.
  expect(sw.querySelector(".sw-dot")).toBeTruthy();
  expect(sw.querySelector(".sw-tick")).toBeTruthy();
  expect(sw.querySelector("[data-lock]")).toBeNull();
});

it("while saving, shows where it is going, ignores more clicks, and goes back if saving fails", () => {
  const onChange = vi.fn();
  render(<Saving onChange={onChange} />);
  const sw = screen.getByRole("switch", { name: "Server on" });
  fireEvent.click(sw);
  expect(onChange).toHaveBeenCalledTimes(1);
  expect(sw.getAttribute("aria-busy")).toBe("true");
  expect(sw.hasAttribute("data-busy")).toBe(true);
  expect(sw.getAttribute("aria-checked")).toBe("true"); // already moved
  expect(sw.hasAttribute("disabled")).toBe(false); // keeps focus for keyboard users
  fireEvent.click(sw);
  expect(onChange).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText("failed"));
  expect(sw.getAttribute("aria-checked")).toBe("false");
  expect(sw.hasAttribute("aria-busy")).toBe(false);
  fireEvent.click(sw);
  fireEvent.click(screen.getByText("saved"));
  expect(sw.getAttribute("aria-checked")).toBe("true");
});

it("is locked for a viewer: focusable, dimmed, a padlock, the reason as tooltip, and no change", () => {
  const onChange = vi.fn();
  render(
    <RoleProvider role="viewer">
      <Switch checked onChange={onChange} label="Server on" edits />
    </RoleProvider>,
  );
  const sw = screen.getByRole("switch", { name: "Server on" });
  expect(sw.getAttribute("aria-disabled")).toBe("true");
  expect(sw.hasAttribute("disabled")).toBe(false);
  expect(sw.getAttribute("title")).toBe(VIEWER_HINT);
  expect(sw.querySelector("[data-lock]")).toBeTruthy();
  fireEvent.click(sw);
  expect(onChange).not.toHaveBeenCalled();
  expect(sw.getAttribute("aria-checked")).toBe("true");
});

it("shows a padlock when it is disabled, and an admin's `edits` switch is not locked", () => {
  render(
    <>
      <Switch checked={false} onChange={() => {}} label="Pruned" disabled />
      <Switch checked={false} onChange={() => {}} label="Mine" edits />
    </>,
  );
  const pruned = screen.getByRole("switch", { name: "Pruned" });
  expect(pruned.hasAttribute("disabled")).toBe(true);
  expect(pruned.querySelector("[data-lock]")).toBeTruthy();
  const mine = screen.getByRole("switch", { name: "Mine" });
  expect(mine.hasAttribute("aria-disabled")).toBe(false);
  expect(mine.querySelector("[data-lock]")).toBeNull();
});

it("animates icons and the switch by default, and plays a nav icon once when its page opens", () => {
  const { container, rerender } = render(
    <>
      <Icon name="servers" />
      <ThemeGlyph choice="dark" />
      <Switch checked={false} onChange={() => {}} label="s" />
    </>,
  );
  const icon = container.querySelector('[data-icon="servers"]')!;
  expect(icon.classList.contains("ia")).toBe(true);
  expect(icon.classList.contains("ia-servers")).toBe(true);
  expect(icon.hasAttribute("data-play")).toBe(false); // not on the first render
  expect(container.querySelector(".theme-glyph")!.classList.contains("morph")).toBe(true);
  expect(screen.getByRole("switch").classList.contains("switch-anim")).toBe(true);
  rerender(
    <>
      <Icon name="servers" play />
      <ThemeGlyph choice="dark" />
      <Switch checked={false} onChange={() => {}} label="s" />
    </>,
  );
  expect(container.querySelector('[data-icon="servers"]')!.hasAttribute("data-play")).toBe(true);
});

it("renders icons, the theme glyph and the switch without motion classes under prefers-reduced-motion", () => {
  prefersReducedMotion(true);
  const { container, rerender } = render(
    <>
      <Icon name="servers" />
      <ThemeGlyph choice="dark" />
      <Switch checked={false} onChange={() => {}} label="s" />
    </>,
  );
  rerender(
    <>
      <Icon name="servers" play />
      <ThemeGlyph choice="light" />
      <Switch checked onChange={() => {}} label="s" />
    </>,
  );
  const icon = container.querySelector('[data-icon="servers"]')!;
  expect([...icon.classList].filter((c) => c === "ia" || c.startsWith("ia-"))).toEqual([]);
  expect(icon.hasAttribute("data-play")).toBe(false);
  expect(container.querySelector(".theme-glyph")!.classList.contains("morph")).toBe(false);
  expect(screen.getByRole("switch").classList.contains("switch-anim")).toBe(false);
  // The state itself still changes, at once.
  expect(screen.getByRole("switch").getAttribute("aria-checked")).toBe("true");
  expect(container.querySelector('[data-glyph="light"]')!.getAttribute("data-show")).toBe("true");
});
