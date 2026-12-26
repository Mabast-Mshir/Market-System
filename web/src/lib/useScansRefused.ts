import { useEffect, useState } from "react";
import { listenForScans } from "./scanBurst";

/** On a page that takes no scans: they neither type nor press anything. Returns whether one was
 *  made, for the page to say so. */
export function useScansRefused(): boolean {
  const [scanned, setScanned] = useState(false);
  useEffect(() => listenForScans(() => setScanned(true)), []);
  return scanned;
}
