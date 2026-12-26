import { useEffect, useRef, type RefObject } from "react";

/**
 * Whether the component is still on the page. An answer may come after the user went elsewhere, or
 * signed out: it must then neither move the user nor put data into the cache of whoever is next.
 */
export function useMounted(): RefObject<boolean> {
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  return mounted;
}
