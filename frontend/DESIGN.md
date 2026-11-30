# Design: Pure Terminal

A quiet, near-black workspace with one rose accent, hairline rules and monospaced technical notation. Hierarchy comes from typography and spacing, never from decoration: no gradients, glass, shadows, scanlines or simulated terminal output. The job workflow, live run data and the mandatory human review boundary are unchanged.

## Stack

React 19 + TypeScript (`.tsx`, `jsx: "react-jsx"`, `strict: true`) + plain CSS, bundled by `esbuild` (`scripts/build.mjs` → `dist/assets/app.js`, `dist/assets/app.css`) and tested offline with Node's built-in `node --test` + `jsdom` (`scripts/test.mjs`). Zero Vite, zero Vitest, zero CSS frameworks, zero router or state libraries.

## Palette

`src/styles/tokens.css` is the only hex source; components reference tokens only. Neutrals carry the surfaces, one rose accent marks actions and selection, and status colours always arrive with a label and a block glyph.

| Token | Value | Role |
| :--- | :--- | :--- |
| `--canvas` | `#101012` | App background |
| `--panel` | `#17171A` | Sheet, rail, inspector |
| `--panel-raised` | `#202022` | Active nav, table head, tab strip |
| `--field-bg` / `--field-hover` | `#1A191B` / `#232124` | Inputs and selects |
| `--ink` | `#ECE8E1` | Primary text |
| `--ink-muted` | `#AAA5A2` | Secondary text and labels (7.3:1 on panel) |
| `--ink-faint` | `#8B8683` | Captions and disabled text (4.96:1 on panel) |
| `--rule` | `#2C2B2E` | Decorative hairlines |
| `--rule-strong` | `#6E6669` | Control boundaries (3.19:1 on panel) |
| `--accent` | `#D76871` | Fills, active marker, mono labels (5.2:1 as text) |
| `--accent-ink` | `#14090B` | Text on accent fills (5.4:1) |
| `--accent-dim` | `#7D3A41` | Selection wash and rail marker |
| `--verified` | `#8FDCB4` | Applied / passed (11.1:1 on panel) |
| `--review` | `#FFD27C` | Waiting for you / needs review (12.5:1) |
| `--danger` | `#F2939B` | Errors and below-floor rows (8.0:1) |
| `--focus` | `#FFC2D1` | 2 px focus ring, 2 px offset (12.5:1 on canvas) |

## Type

Six steps only: 11 / 13 / 15 / 18 / 24 / 32 px. Headings use `--font-mono` at weight 600 with `-0.02em` tracking: `h1` 32 px (24 px below 600 px), `h2` 24 px, `h3` 18 px. Labels are 11 px mono with `0.12em` tracking, uppercased in CSS only. Reading copy, input values and table cells use `--font-body` at `--text-md`. Numerals are `tabular-nums` in tables, the inspector and scores. Long company, title and error strings wrap (`overflow-wrap: anywhere`) instead of widening the layout.

## Space, radius, motion

Space is 4 / 8 / 12 / 16 / 24 / 32 / 48 / 64 px (`--space-1…8`). Radius is `0` for fields, panels and sheets and `2 px` for buttons and chips. Motion is a single 120 ms background/border/colour transition; there are no keyframes, blinks or typewriter effects, and `prefers-reduced-motion: reduce` removes the transitions.

## Zones

| Zone | Content | Hidden when |
| :--- | :--- | :--- |
| Header | "Job Agent", "Local workspace", run status pill | never |
| Rail | `Working` / `Queue` / `Workspace` / `Stop current run` | Setup, done, lost and failed screens |
| Sheet | The current screen inside a `ScreenFrame` | never |
| Inspector | Run facts: run id, progress, current job, quality, usage, lost events | no active run |

Layout: three zones ≥1200 px (rail 196 px, sheet 1fr, inspector 264 px, shell max 1480 px), rail as a horizontal strip with the inspector below the sheet at 900–1199 px, and a single column below 900 px. Tables scroll inside `.table-wrap`; the page itself never scrolls horizontally.

## Rules

- System fonts only; no webfonts, CDN, CSS framework or UI kit. Runtime dependencies are exactly `react` and `react-dom`.
- React-rendered text only. `dangerouslySetInnerHTML`, `innerHTML`, `eval` and `new Function` are lint errors.
- Status always carries text plus shape; colour alone never means anything. Glyphs are `aria-hidden`.
- One `h1` per screen, focused only when the screen changes; panels use `h2`.
- Focus targets ≥44 px with a single visible 2 px ring; tab order is header → rail → sheet → inspector.
- Every number or label shown must come from `RunSnapshot`, a quality/queue view or existing screen copy. Nothing is invented.
- Review boundary: `[data-action=applied]` stays disabled until `#ack-submit` is ticked, and no control or copy may imply an application was submitted.
- Bans: gradients, glass, shadows, emoji icons, sparkle, floating cards, fake 3D, decorative motion, `@keyframes`.
