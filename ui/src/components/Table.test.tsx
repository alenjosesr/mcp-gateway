// @vitest-environment jsdom
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { Table } from "./Table";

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
