import { useEffect } from "react";
import type { DependencyList } from "react";

const HEADING_SELECTOR = "main h1, #app h1, h1";

export function useHeadingFocus(screenKey: string, deps: DependencyList): void {
  useEffect(() => {
    const heading = document.querySelector<HTMLElement>(HEADING_SELECTOR);
    if (!heading) return;
    heading.tabIndex = -1;
    heading.focus();
  }, deps);
  void screenKey;
}
