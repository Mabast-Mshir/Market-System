import { useEffect } from "react";

/**
 * What was typed on a page when the session expired, so that the same user can have it back after
 * signing in again. In memory only: another user, signing out or loading the page again ends it.
 */
export type Work = { userId: string; storeId: string; page: string; value: unknown };

let live: Work | null = null;
let kept: Work | null = null;

/** Tells what is unsaved on the page now (null: nothing). Leaving the page ends it. */
export function useUnsavedWork(work: Work | null): void {
  useEffect(() => {
    live = work;
  });
  useEffect(
    () => () => {
      live = null;
    },
    [],
  );
}

/** The session expired: what is unsaved is kept, before its page goes. */
export function keepUnsavedWork(): void {
  if (live) kept = live;
}

/** Forget what is kept; with `exceptOf`, only what is not that user's. */
export function forgetUnsavedWork(exceptOf?: string): void {
  if (kept && kept.userId !== exceptOf) kept = null;
}

/** Whether something typed on this page is kept because the session ended, not left behind. */
export const isKept = (page: string): boolean => kept?.page === page;

export function unsavedWork(userId: string, storeId: string, page: string): unknown {
  return kept && kept.userId === userId && kept.storeId === storeId && kept.page === page ? kept.value : null;
}
