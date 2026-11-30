import { test } from "node:test";
import assert from "node:assert/strict";
import { safeHref } from "../src/ui/safeHref";

test("accepts only absolute http(s) URLs", () => {
  assert.equal(safeHref("https://example.com/x"), "https://example.com/x");
  assert.equal(safeHref("http://127.0.0.1:8765/j"), "http://127.0.0.1:8765/j");
  assert.equal(safeHref("  https://example.com  "), "https://example.com/");
});

test("rejects javascript, data, file, vbscript, relative and empty links", () => {
  for (const raw of [
    "javascript:alert(1)",
    "data:text/html,<b>x</b>",
    "file:///etc/passwd",
    "vbscript:msgbox(1)",
    "/relative",
    "example.com",
    "",
  ]) {
    assert.equal(safeHref(raw), null);
  }
});
