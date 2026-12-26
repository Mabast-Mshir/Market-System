import { useEffect, type RefObject } from "react";

/** After a refused save (`error` is a new object each time) the first faulty field gets the focus. */
export function useFocusInvalid(form: RefObject<HTMLElement | null>, error: unknown): void {
  useEffect(() => {
    if (error) form.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
  }, [form, error]);
}
