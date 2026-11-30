import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import assert from "node:assert/strict";
import literals from "../../tests/support/contract_literals.json" with { type: "json" };
import { ARTIFACT_KINDS, EVENT_KINDS, METRIC_KEYS, STAGES } from "../src/contracts";

const frontendRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

test("keeps the eight metric keys", () => {
  assert.deepEqual([...METRIC_KEYS], literals.metrics);
});

test("keeps the four interrupt stages", () => {
  assert.deepEqual([...STAGES], literals.stages);
});

test("keeps the two artifact kinds", () => {
  assert.deepEqual([...ARTIFACT_KINDS], literals.artifact_kinds);
});

test("keeps the six SSE event names", () => {
  assert.deepEqual([...EVENT_KINDS], literals.event_kinds);
});

test("keeps WCAG skip-link and main landmark in index.html", () => {
  const html = readFileSync(path.join(frontendRoot, "index.html"), "utf8");
  assert.match(html, /<a class="skip-link" href="#app">Skip to main content<\/a>/);
  assert.match(html, /<main id="app" tabindex="-1"><\/main>/);
});

test("keeps the Pure Terminal palette tokens", () => {
  const tokensCss = readFileSync(path.join(frontendRoot, "src/styles/tokens.css"), "utf8");
  assert.match(tokensCss, /--canvas:\s*#[0-9a-fA-F]{6}/);
  assert.match(tokensCss, /--panel:\s*#[0-9a-fA-F]{6}/);
  assert.match(tokensCss, /--accent:\s*#[0-9a-fA-F]{6}/);
});

test("keeps base.css free of animation blocks", () => {
  const baseCss = readFileSync(path.join(frontendRoot, "src/styles/base.css"), "utf8");
  assert.doesNotMatch(baseCss, /@keyframes\b/);
});

test("keeps runtime dependencies to React only", () => {
  const pkg = JSON.parse(readFileSync(path.join(frontendRoot, "package.json"), "utf8")) as {
    dependencies?: Record<string, string>;
  };
  assert.deepEqual(Object.keys(pkg.dependencies ?? {}).sort(), ["react", "react-dom"]);
});

test("keeps hex colors confined to tokens.css and enforces WCAG CSS rules in base.css", () => {
  const baseCss = readFileSync(path.join(frontendRoot, "src/styles/base.css"), "utf8");
  assert.doesNotMatch(baseCss, /#[0-9a-fA-F]{3,8}\b/);
  assert.match(baseCss, /@media\s*\(prefers-reduced-motion:\s*reduce\)/);
  assert.match(baseCss, /@media\s*\(min-width:\s*1200px\)/);
  assert.match(baseCss, /\.chip\.decision-queued\b/);
  assert.match(baseCss, /\.chip\.decision-applied\b/);
  assert.match(baseCss, /\.chip\.decision-skipped\b/);
  assert.match(baseCss, /min-height:\s*44px/);
});
