---
name: frontend-design
description: Design, implement, or review this project's frontend screens and components with a clear, high-end pixel-inspired identity, accessible interactions, and browser verification.
---

# Frontend design

Read root `AGENTS.md`, `docs/project/api-events.md`, `standards/frontend-contracts.md` and `prompts/frontend-design.md` relative to the repository root. Use for frontend design work. Read `frontend/DESIGN.md` and the assigned files first; inspect the existing screen and approved feature phase before changing it. The user's current brief and approved scope win. Refinement preserves the existing visual identity and behavior; a redesign requires explicitly authorized scope. Preserve backend authority, API/SSE contracts and the manual submission review boundary.

## Design constraints

- This is an operating tool: prioritize legible information, fast scanning, clear hierarchy, consistent controls, and the human-review workflow. Never imply an application was submitted or add a submission action.
- Apply the existing dark burgundy palette, restrained square geometry, crisp borders, and monospaced display headings. Pixel art is a disciplined visual accent: use an intentional grid, hard edges and coherent scale; keep body text readable and controls modern and accessible. Avoid blurry upscaling, arbitrary pixel noise, novelty fonts for body copy, or decorative effects that compete with work.
- High-end means precise alignment, spacing, typography, purposeful color, and considered empty space. Use the existing tokens and components; avoid decorative cards, gradients, glass, fake 3D, and ornament without a job. Follow `frontend/DESIGN.md` for dependencies, breakpoints, and interaction constraints.
- Design loading, empty, error, disabled, keyboard focus, and narrow-screen states where relevant. Keep semantic HTML, text labels, visible focus, sufficient contrast, 44px targets and reduced-motion behavior. Never rely on color alone for status.
- Keep product copy factual; do not invent data, results, or promises. Preserve existing behavior and content outside the assigned change.

## Workflow and evidence

1. Identify the surface, user task, existing visual truth, and scope. Choose one clear hierarchy and a small set of reusable tokens; adapt density to real content.
2. For implementation, work only within an authorized phase or bug-fix scope and respect repository safety rules. Coordinate ownership with the phase coder; do not expand architecture, dependencies, or submission behavior. No contract/schema change without the full design pipeline.
3. Inspect the rendered result at desktop and mobile sizes, including relevant interaction and state variations. Check keyboard focus, overflow, contrast, and reduced motion; fix observed issues and look again. Run `npm run typecheck`, `npm run lint`, `npm test` and `npm run build` from `frontend/`, plus the applicable five backend/security/architecture gates. If rendering or a check is unavailable, state that limitation instead of claiming visual verification.
4. Report files changed, decisions, checks, and unresolved issues. For review-only work, give actionable findings with file references and do not edit.

## Few-shot examples

**Job list:** Dense rows with a clear title, company, status text, and one obvious action; align columns on desktop and stack information on mobile. A small pixel-stepped selected marker can add character without obscuring status or reducing target size.

**Review form:** Group related fields under plain labels, show actionable inline errors and a visible keyboard focus ring, and keep the manual review boundary explicit. A burgundy primary action and crisp borders express the theme; no fake success or submit control.

**Empty state:** Explain why the list is empty and offer the real next action. A small, crisp pixel illustration may support the message; it must not replace the explanation or claim that a search ran.
