import { ApiError } from "../../api/client";
import { isUnknownOutcome } from "../../lib/outcome";
import { requestKeys, type FormKeys } from "../../lib/requestKeys";

/**
 * The keys of requests that make an order (a new one, a copy, one from suggestions), by store and
 * content: a second try after an answer was lost finds the first order, and makes no other.
 */
export const orderKeys = requestKeys();

/** Sends one such request under its key and settles the key by the answer. */
export async function sendKeyed<T>(keys: FormKeys, sig: string, request: (key: string) => Promise<T>): Promise<T> {
  const key = keys.send(sig);
  try {
    const made = await request(key);
    keys.recorded(sig);
    return made;
  } catch (e) {
    if (isUnknownOutcome(e)) keys.unanswered(sig);
    // The key was used for something else: another try needs a new one.
    else if (e instanceof ApiError && e.code === "idempotency_conflict") keys.recorded(sig);
    else keys.refused(sig);
    throw e;
  }
}
