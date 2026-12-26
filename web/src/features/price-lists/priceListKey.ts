import { requestKeys } from "../../lib/requestKeys";

/**
 * The batch ids of price lists being scheduled, by file content: any retry, also after leaving and
 * picking the same file again, reuses the id, and the server replays a list it already stored.
 */
export const priceListKeys = requestKeys();
