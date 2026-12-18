import type { ReactNode, ThHTMLAttributes, TdHTMLAttributes } from "react";
import { cx } from "./ui/primitives";

/**
 * Dense, readable tables. Rows never blur; only the panel around them does.
 * A wide table scrolls sideways inside its box, never the page. The box is
 * `relative` so absolutely positioned text inside (the visually hidden column
 * names) is clipped with it instead of stretching the page.
 */
export function Table({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  return (
    <div className="relative overflow-x-auto">
      {/* A minimum width: on a phone the table scrolls instead of squeezing words to a letter per line. */}
      <table aria-label={label} className={cx("w-full min-w-[600px] border-collapse text-left text-[13.5px]", className)}>
        {children}
      </table>
    </div>
  );
}

export function Th({ children, className, ...rest }: ThHTMLAttributes<HTMLTableCellElement>) {
  return (
    <th scope="col" className={cx("border-b border-rule px-4 py-2.5 text-[12.5px] font-medium text-muted whitespace-nowrap", className)} {...rest}>
      {children}
    </th>
  );
}

export function Td({ children, className, ...rest }: TdHTMLAttributes<HTMLTableCellElement>) {
  return (
    <td className={cx("border-b border-rule px-4 py-3 align-top", className)} {...rest}>
      {children}
    </td>
  );
}
