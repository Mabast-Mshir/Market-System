/** A4 sticker sheets for shelf labels. All sizes are in millimetres. */
export type Sheet = {
  columns: number;
  rows: number;
  width: number;
  height: number;
  marginTop: number;
  marginLeft: number;
  columnGap: number;
};

export const SHEETS = {
  a4_3x8: { columns: 3, rows: 8, width: 70, height: 37, marginTop: 0, marginLeft: 0, columnGap: 0 },
  a4_3x7: { columns: 3, rows: 7, width: 70, height: 42.4, marginTop: 0, marginLeft: 0, columnGap: 0 },
  a4_2x7: { columns: 2, rows: 7, width: 99.1, height: 38.1, marginTop: 15.15, marginLeft: 4.65, columnGap: 2.5 },
  a4_4x10: { columns: 4, rows: 10, width: 48.5, height: 25.4, marginTop: 21.5, marginLeft: 8, columnGap: 0 },
} satisfies Record<string, Sheet>;

export type SheetName = keyof typeof SHEETS;

/** The preset for the server's setting; the default sheet for a name this build does not know. */
export const sheetOf = (name: string): Sheet => SHEETS[name as SheetName] ?? SHEETS.a4_3x8;

/**
 * Splits labels into sheets. `start` (1-based) is the first free position on a part-used first
 * sheet: the positions before it are null.
 */
export function paginate<T>(items: T[], sheet: Sheet, start: number): (T | null)[][] {
  const size = sheet.columns * sheet.rows;
  const cells: (T | null)[] = [...Array<null>(start - 1).fill(null), ...items];
  const pages: (T | null)[][] = [];
  for (let i = 0; i < cells.length; i += size) pages.push(cells.slice(i, i + size));
  return pages;
}
