import type { components } from "../../api/schema";

type Schemas = components["schemas"];

export type Count = Schemas["StockCountDetailOut"];
export type CountSummary = Schemas["StockCountOut"];
export type CountPageOut = Schemas["StockCountPage"];
export type CountStatus = Count["status"];
export type Scope = Count["scope"];
export type Entry = Schemas["CountEntryOut"];
export type EntryPage = Schemas["CountEntryPage"];
export type ToCount = Schemas["CountProductOut"];
export type ReviewLine = Schemas["ReviewLineOut"];
export type ReviewPage = Schemas["ReviewPage"];
export type ReviewTotals = Schemas["ReviewTotalsOut"];
export type UncountedPage = Schemas["UncountedPage"];
export type SetAsidePage = Schemas["SetAsidePage"];
export type SetToZero = Schemas["SetToZeroOut"];

export const COUNT_STATUSES: readonly CountStatus[] = ["open", "review", "posting", "posted", "cancelled"];
/** Who may open the pages of counts. */
export const COUNT = "stock_counts.count";
export const POST = "stock_counts.post";
export const COUNT_READ = [COUNT, POST] as const;
