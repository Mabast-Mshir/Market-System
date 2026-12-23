import { useQuery } from "@tanstack/react-query";
import { apiFetch } from "../../api/client";
import type { ProductPage } from "./types";

/**
 * Active products by name, SKU or barcode, for the boxes a scanner may type into. A gift card,
 * credit note or member card can be scanned there by mistake, so the text travels in the POST
 * body (a URL is logged) and a finished search is dropped from the cache at once.
 */
export const useProductSearch = (term: string, { limit = 20, enabled = true } = {}) =>
  useQuery({
    queryKey: ["product-search", term, limit],
    enabled: enabled && term !== "",
    gcTime: 0,
    queryFn: () =>
      apiFetch<ProductPage>("/api/products/search", { method: "POST", json: { search: term, limit, status: "active" } }),
  });
