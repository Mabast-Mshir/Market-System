import { requestKeys } from "../../lib/requestKeys";

/**
 * The batch ids of supply imports being applied, by store and file content: any retry, also after
 * leaving and picking the same file again, reuses the id, and the server replays an import it
 * already recorded.
 */
export const supplyImportKeys = requestKeys();
