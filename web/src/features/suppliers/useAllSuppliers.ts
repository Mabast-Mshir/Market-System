import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "../../api/client";
import type { Supplier, SupplierPageOut } from "./types";

/** Every page of the suppliers, the inactive ones too, by code. */
async function allSuppliers(): Promise<Supplier[]> {
  const found: Supplier[] = [];
  let cursor: string | null = null;
  do {
    const params = new URLSearchParams({ limit: "200" });
    if (cursor) params.set("cursor", cursor);
    const page: SupplierPageOut = await apiFetch<SupplierPageOut>(`/api/suppliers?${params}`);
    found.push(...page.items);
    cursor = page.next_cursor;
  } while (cursor);
  return found;
}

export const useAllSuppliers = (enabled = true) =>
  useQuery({ queryKey: ["suppliers", "all"], queryFn: allSuppliers, enabled });
