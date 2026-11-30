import { JSDOM } from "jsdom";
import { act } from "react";
import type { ReactElement } from "react";
import type { Root } from "react-dom/client";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});

function setGlobal(key: string, value: unknown): void {
  Object.defineProperty(globalThis, key, { value, configurable: true, writable: true });
}

setGlobal("window", dom.window);
setGlobal("document", dom.window.document);
setGlobal("navigator", dom.window.navigator);
setGlobal("HTMLElement", dom.window.HTMLElement);
setGlobal("HTMLButtonElement", dom.window.HTMLButtonElement);
setGlobal("HTMLInputElement", dom.window.HTMLInputElement);
setGlobal("HTMLSelectElement", dom.window.HTMLSelectElement);
setGlobal("Node", dom.window.Node);
setGlobal("Element", dom.window.Element);
setGlobal("Event", dom.window.Event);
setGlobal("KeyboardEvent", dom.window.KeyboardEvent);
setGlobal("File", dom.window.File);
setGlobal("Blob", dom.window.Blob);
setGlobal("FileReader", dom.window.FileReader);
setGlobal("IS_REACT_ACT_ENVIRONMENT", true);

const { createRoot } = await import("react-dom/client");

const inputValue = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")?.set;
const inputChecked = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "checked")?.set;
const selectValue = Object.getOwnPropertyDescriptor(dom.window.HTMLSelectElement.prototype, "value")?.set;
const activeRoots = new Set<Root>();

export interface Rendered {
  container: HTMLElement;
  root: Root;
  unmount(): void;
}

export function render(element: ReactElement): Rendered {
  const container = dom.window.document.createElement("div");
  dom.window.document.body.append(container);
  const root = createRoot(container);
  activeRoots.add(root);
  act(() => {
    root.render(element);
  });
  return {
    container,
    root,
    unmount() {
      if (activeRoots.delete(root)) {
        act(() => root.unmount());
      }
      container.remove();
    },
  };
}

export function click(element: Element | null | undefined): void {
  if (!element) throw new Error("missing clickable element");
  act(() => {
    (element as HTMLElement).click();
  });
}

export async function clickAsync(element: Element | null | undefined): Promise<void> {
  if (!element) throw new Error("missing clickable element");
  await act(async () => {
    (element as HTMLElement).click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

export function typeInto(element: HTMLInputElement | HTMLSelectElement | null | undefined, value: string): void {
  if (!element) throw new Error("missing input element");
  act(() => {
    if (element instanceof dom.window.HTMLSelectElement) {
      selectValue?.call(element, value);
      element.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    } else {
      inputValue?.call(element, value);
      element.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
      element.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    }
  });
}

export function toggle(element: HTMLInputElement | null | undefined, checked: boolean): void {
  if (!element) throw new Error("missing checkbox");
  act(() => {
    inputChecked?.call(element, checked);
    element.dispatchEvent(new dom.window.Event("click", { bubbles: true }));
  });
}

export async function selectFile(element: HTMLInputElement | null | undefined, file: File): Promise<void> {
  if (!element) throw new Error("missing file input");
  await act(async () => {
    Object.defineProperty(element, "files", { value: [file], configurable: true });
    element.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    await new Promise((resolve) => setTimeout(resolve, 10));
  });
}

export function press(element: Element | null | undefined, key: string): void {
  if (!element) throw new Error("missing key target");
  act(() => {
    element.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key, bubbles: true }));
  });
}

export function cleanup(): void {
  for (const root of Array.from(activeRoots)) {
    activeRoots.delete(root);
    act(() => root.unmount());
  }
  dom.window.document.body.replaceChildren();
}
