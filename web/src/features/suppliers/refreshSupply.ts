import type { QueryClient } from "@tanstack/react-query";

/** After a change of what suppliers sell: every page that shows it, or a cost or pack, reads again. */
export const refreshSupply = (client: QueryClient) =>
  Promise.all([["suppliers"], ["products"], ["goods-in", "supply"]].map((queryKey) => client.invalidateQueries({ queryKey })));
