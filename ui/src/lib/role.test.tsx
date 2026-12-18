// @vitest-environment jsdom
/** Viewers meet no control that would answer 403: the shared controls lock themselves. */
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { Button, ButtonLink, Switch } from "../components/ui/primitives";
import { EditOnly, RoleProvider, VIEWER_HINT, type Role } from "./role";

function controls(role: Role | null) {
  const clicked = vi.fn();
  const switched = vi.fn();
  const submitted = vi.fn((e: Event) => e.preventDefault());
  const ui = (
    <MemoryRouter>
      <form onSubmit={(e) => submitted(e.nativeEvent)}>
        <Button edits onClick={clicked}>
          Delete
        </Button>
        <Button type="submit" edits>
          Save
        </Button>
        <Button onClick={clicked}>Show more</Button>
        <Switch edits checked onChange={switched} label="tickets switched on" />
        <ButtonLink to="/servers/new" edits>
          Add a server
        </ButtonLink>
        <ButtonLink to="/try">Try it</ButtonLink>
        <EditOnly fallback={<p>Read only</p>}>
          <p>Edit form</p>
        </EditOnly>
      </form>
    </MemoryRouter>
  );
  render(role ? <RoleProvider role={role}>{ui}</RoleProvider> : ui);
  return { clicked, switched, submitted };
}

describe("a viewer", () => {
  it("sees change buttons dimmed, with the reason, and they do nothing", () => {
    const { clicked, submitted } = controls("viewer");
    const del = screen.getByRole("button", { name: "Delete" });
    expect(del.getAttribute("aria-disabled")).toBe("true");
    expect(del.getAttribute("title")).toBe(VIEWER_HINT);
    expect(del.hasAttribute("disabled")).toBe(false); // a disabled button shows no tooltip
    expect(del.querySelector("svg[data-lock]")).not.toBeNull(); // a padlock: locked, not broken
    expect(screen.getByRole("button", { name: "Show more" }).querySelector("svg[data-lock]")).toBeNull();
    fireEvent.click(del);
    expect(clicked).not.toHaveBeenCalled();

    const save = screen.getByRole("button", { name: "Save" });
    expect(save.getAttribute("title")).toBe(VIEWER_HINT);
    expect(save.getAttribute("type")).toBe("button"); // can't submit its form
    fireEvent.click(save);
    expect(submitted).not.toHaveBeenCalled();
  });

  it("can still use controls that change nothing", () => {
    const { clicked } = controls("viewer");
    const more = screen.getByRole("button", { name: "Show more" });
    expect(more.getAttribute("aria-disabled")).toBeNull();
    fireEvent.click(more);
    expect(clicked).toHaveBeenCalledOnce();
    expect(screen.getByRole("link", { name: "Try it" })).toBeTruthy();
  });

  it("can't flip a switch, and doesn't see links to forms or edit forms", () => {
    const { switched } = controls("viewer");
    const toggle = screen.getByRole("switch", { name: "tickets switched on" });
    expect(toggle.getAttribute("aria-disabled")).toBe("true");
    expect(toggle.getAttribute("title")).toBe(VIEWER_HINT);
    fireEvent.click(toggle);
    expect(switched).not.toHaveBeenCalled();
    expect(screen.queryByRole("link", { name: "Add a server" })).toBeNull();
    expect(screen.queryByText("Edit form")).toBeNull();
    expect(screen.getByText("Read only")).toBeTruthy();
  });
});

describe("an admin", () => {
  it.each([["admin" as Role], [null]])("uses every control (role %s)", (role) => {
    const { clicked, switched, submitted } = controls(role);
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(clicked).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("switch", { name: "tickets switched on" }));
    expect(switched).toHaveBeenCalledWith(false);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(submitted).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { name: "Delete" }).getAttribute("title")).toBeNull();
    expect(screen.getByRole("link", { name: "Add a server" })).toBeTruthy();
    expect(screen.getByText("Edit form")).toBeTruthy();
  });
});
