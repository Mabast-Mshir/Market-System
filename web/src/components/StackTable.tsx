import type { ReactNode } from "react";

/** `hidden`: only a screen reader hears the label (a column of buttons). */
export type StackColumn = { label: string; num?: boolean; hidden?: boolean };
/** A cell that is null is empty: "—", and on a phone its line is left out. */
export type StackRow = { key: string; className?: string; cells: ReactNode[] };

/**
 * A table that never scrolls sideways: on a phone every row becomes a block with one line per
 * cell, each beside its column's label. The roles are
 * spelled out because a browser may drop them from a table that is not laid out as one.
 */
export function StackTable({ columns, rows }: { columns: StackColumn[]; rows: StackRow[] }) {
  const align = (i: number) => (columns[i].num ? "num" : undefined);
  return (
    <table className="table table--stack" role="table">
      <thead role="rowgroup">
        <tr role="row">
          {columns.map((c, i) => <th key={i} role="columnheader" className={align(i)}>{c.hidden ? <span className="sr-only">{c.label}</span> : c.label}</th>)}
        </tr>
      </thead>
      <tbody role="rowgroup">
        {rows.map((row) => (
          <tr key={row.key} role="row" className={row.className}>
            {row.cells.map((cell, i) => (
              <td key={i} role="cell" className={[align(i), cell === null && "cell--empty"].filter(Boolean).join(" ") || undefined} data-label={columns[i].hidden ? undefined : columns[i].label}><div>{cell ?? "—"}</div></td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
