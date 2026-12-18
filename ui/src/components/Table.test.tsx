// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Table, Td, Th } from "./Table";

/** jsdom has no layout, so give the scroll box the sizes a phone would. */
function size(el: HTMLElement, { client, scroll, left }: { client: number; scroll: number; left: number }) {
  Object.defineProperty(el, "clientWidth", { configurable: true, value: client });
  Object.defineProperty(el, "scrollWidth", { configurable: true, value: scroll });
  el.scrollLeft = left;
  fireEvent.scroll(el);
}

function table() {
  render(
    <Table label="Keys">
      <tbody>
        <tr>
          <td>key</td>
        </tr>
      </tbody>
    </Table>,
  );
  return screen.getByRole("table", { name: "Keys" }).parentElement as HTMLElement;
}

it("fades the edge that has more columns behind it, and lets the keyboard scroll it", () => {
  const box = table();
  size(box, { client: 340, scroll: 600, left: 0 });
  expect(box.dataset.moreRight).toBe("true");
  expect(box.dataset.moreLeft).toBeUndefined();
  expect(box.tabIndex).toBe(0);
  expect(screen.getByRole("region", { name: "Keys, scrolls sideways" })).toBe(box);

  size(box, { client: 340, scroll: 600, left: 120 });
  expect(box.dataset.moreLeft).toBe("true");
  expect(box.dataset.moreRight).toBe("true");

  size(box, { client: 340, scroll: 600, left: 260 });
  expect(box.dataset.moreLeft).toBe("true");
  expect(box.dataset.moreRight).toBeUndefined();
});

it("draws no fade and no extra tab stop when the table fits", () => {
  const box = table();
  size(box, { client: 900, scroll: 900, left: 0 });
  expect(box.dataset.moreLeft).toBeUndefined();
  expect(box.dataset.moreRight).toBeUndefined();
  expect(box.hasAttribute("tabindex")).toBe(false);
  expect(screen.queryByRole("region")).toBeNull();
});

function Keys({ rows, cards }: { rows: string[]; cards?: boolean }) {
  return (
    <Table label="Keys" cards={cards}>
      <thead>
        <tr>
          <Th>Key</Th>
          <Th>Last used</Th>
          <Th cardLabel="">Note</Th>
          <Th>
            <span className="visually-hidden">Actions</span>
          </Th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r}>
            <Td primary>{r}</Td>
            <Td>today</Td>
            <Td>long text</Td>
            <Td actions>
              <button type="button">Delete</button>
            </Td>
          </tr>
        ))}
      </tbody>
    </Table>
  );
}

describe("phone cards", () => {
  it("names every cell after its column, so a card can show the name beside the value", () => {
    render(<Keys rows={["key-1"]} />);
    const box = screen.getByRole("table", { name: "Keys" }).parentElement as HTMLElement;
    expect(box.className).toContain("table-cards");
    const cells = screen.getAllByRole("cell");
    expect(cells.map((c) => c.dataset.label)).toEqual(["Key", "Last used", undefined, "Actions"]);
    expect(cells[0].dataset.primary).toBe("true");
    expect(cells[3].dataset.actions).toBe("true");
  });

  it("names the cells of rows that arrive later", async () => {
    const { rerender } = render(<Keys rows={["key-1"]} />);
    rerender(<Keys rows={["key-1", "key-2"]} />);
    await waitFor(() => expect(screen.getAllByRole("cell").filter((c) => c.dataset.label === "Last used")).toHaveLength(2));
  });

  it("stays a table everywhere with cards off", () => {
    render(<Keys rows={["key-1"]} cards={false} />);
    const box = screen.getByRole("table", { name: "Keys" }).parentElement as HTMLElement;
    expect(box.className).not.toContain("table-cards");
    expect(screen.getAllByRole("cell")[1].dataset.label).toBeUndefined();
  });
});
