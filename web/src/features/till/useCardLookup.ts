import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError } from "../../api/client";
import { apiErrorText } from "../../lib/errors";
import { lookupCard, type Card } from "../stored-value/api";

/**
 * A code scanned or typed at the till and what the server says it holds. The code is kept only
 * here, in memory, to be sent with the load or payment: the input is cleared at once and the
 * lookup is neither cached nor kept in the mutation's state.
 */
export function useCardLookup() {
  const [text, setText] = useState("");
  const [found, setFound] = useState<{ card: Card; code: string } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const lookup = useMutation({ gcTime: 0, mutationFn: lookupCard });

  /** Looks up what is in the box; the card, or null when there is none to use. */
  async function find(): Promise<Card | null> {
    const code = text.trim();
    if (code === "" || lookup.isPending) return null;
    setText("");
    setFound(null);
    setError(null);
    try {
      const card = await lookup.mutateAsync(code);
      setFound({ card, code });
      return card;
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 401)) setError(apiErrorText(e));
      return null;
    } finally {
      lookup.reset();
    }
  }

  function clear() {
    setText("");
    setFound(null);
    setError(null);
  }

  return { text, setText, found, error, setError, pending: lookup.isPending, find, clear };
}
