"""Playwright browser adapter implementing application.ports.BrowserFormDriver."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from playwright.async_api import BrowserContext, Page, Playwright, async_playwright

from domain.application import AuthScreen, FormField, SiteCredential
from domain.text import (
    canonical_site_key,
    is_http_url,
    is_placeholder_option,
    match_option_index,
    normalize_text,
    strip_accents,
)
from infrastructure.playwright_helpers import (
    ARIA_RADIO_LABEL_JS,
    CLICK_AUTH_SUBMIT_JS,
    DETECT_AUTH_SCREEN_JS,
    DETECT_BLOCKER_JS,
    DISMISS_COOKIE_BANNER_JS,
    EXPAND_REPEATER_JS,
    EXTRACT_FIELDS_JS,
    FIND_APPLY_CTA_JS,
    FIND_AUTH_MODE_LINK_JS,
    FIND_NEXT_STEP_CTA_JS,
    FIND_VERIFY_CONFIRM_CTA_JS,
    GET_VALIDATION_ERRORS_JS,
    HAS_SUBMIT_STOP_JS,
    IS_BUSY_JS,
    RADIO_META_JS,
    READ_AUTH_ERROR_JS,
    READ_LISTBOX_OPTIONS_JS,
    READ_POSTING_JS,
    check_or_click_label,
    has_application_form,
    is_transient_nav_error,
    safe_evaluate,
    target_aliases,
    wait_for_network_idle,
)

_ALREADY_EXISTS_RE = re.compile(
    r"already\s+(?:exists?|registered|in\s+use|have\s+an\s+account)",
    re.IGNORECASE,
)
READ_AUTH_CREDENTIALS_JS = """
() => {
  const emailEl = document.querySelector(
    "input[type='email']:not([type='hidden']), input[name*='email' i], input[id*='email' i]"
  );
  const passwordEls = Array.from(document.querySelectorAll("input[type='password']"))
    .filter((el) => !el.disabled);
  const passwordEl = passwordEls.length ? passwordEls[passwordEls.length - 1] : null;
  const value = (el) => (el && typeof el.value === 'string' ? el.value : '');
  return { email: value(emailEl).trim(), password: value(passwordEl) };
}
"""

_IGNORED_FRAME_URL_RE = re.compile(
    r"doubleclick\.net|googlesyndication\.com|google-analytics\.com|googletagmanager\.com",
    re.IGNORECASE,
)


def validate_upload_pdf_path(file_path: Path | str, *, allowed_roots: tuple[Path, ...] = ()) -> Path:
    """Allow existing PDFs only within explicitly authorized output roots."""
    target = Path(file_path).expanduser().resolve()
    if target.suffix.lower() != ".pdf":
        raise ValueError(f"Only .pdf files may be uploaded (got '{target.name}')")
    for part in target.parts:
        if part.startswith(".") or part.casefold() == "credentials":
            raise ValueError(f"Refused upload from restricted path component '{part}'")
    if not any(target.is_relative_to(Path(root).expanduser().resolve()) for root in allowed_roots):
        raise ValueError("Upload is outside authorized directories")
    if not target.is_file():
        raise FileNotFoundError(f"File '{target}' not found")
    return target


class PlaywrightFormDriver:
    """Headed persistent-context Playwright driver for ATS application forms."""

    def __init__(
        self, user_data_dir: Path | str = ".browser_profile", *, headless: bool = False,
        upload_roots: tuple[Path, ...] = (),
    ) -> None:
        from application.orchestrator import test_lane_enabled

        if test_lane_enabled():
            raise ValueError("Playwright cannot run in the synthetic test lane")
        self.user_data_dir = Path(user_data_dir)
        self.upload_roots = tuple(Path(root).expanduser().resolve() for root in upload_roots)
        self.pw: Playwright | None = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self._field_frames: dict[str, str] = {}

    def _iter_frames(self, page: Page) -> list[Any]:
        """Return main page/frame followed by attached non-ad child frames."""
        raw_frames = getattr(page, "frames", None)
        if not raw_frames or not isinstance(raw_frames, (list, tuple)):
            return [page]
        main_frame = getattr(page, "main_frame", None)
        targets: list[Any] = [page]
        for frame in raw_frames:
            if frame is page or (main_frame is not None and frame is main_frame):
                continue
            is_detached = getattr(frame, "is_detached", None)
            if callable(is_detached) and is_detached():
                continue
            frame_url = str(getattr(frame, "url", "") or "")
            if frame_url and _IGNORED_FRAME_URL_RE.search(frame_url):
                continue
            targets.append(frame)
        return targets

    async def _frame_selector(self, frame: Any, child_index: int) -> str:
        """Build a stable CSS selector for a child iframe (`''` for the main document)."""
        explicit = getattr(frame, "frame_selector", None)
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        frame_el_fn = getattr(frame, "frame_element", None)
        if callable(frame_el_fn):
            try:
                el = await frame_el_fn()
                if el is not None:
                    el_id = (await el.get_attribute("id") or "").strip()
                    if el_id:
                        return f"#{el_id}"
                    el_name = (await el.get_attribute("name") or "").strip()
                    if el_name:
                        return f"iframe[name={json.dumps(el_name)}]"
            except Exception:
                pass
        return f"iframe >> nth={child_index}"

    def _scope_for(self, page: Page, selector: str) -> Any:
        frame_sel = self._field_frames.get(selector, "")
        if frame_sel and hasattr(page, "frame_locator"):
            return page.frame_locator(frame_sel)
        return page

    async def dismiss_cookie_banner(self) -> bool:
        """Best-effort dismissal of non-destructive cookie/consent overlays across frames."""
        page = self._require_page()
        dismissed = False
        for target in self._iter_frames(page):
            try:
                if await safe_evaluate(target, DISMISS_COOKIE_BANNER_JS):
                    dismissed = True
            except Exception:
                continue
        return dismissed

    def _require_page(self) -> Page:
        if self.page is None or self.page.is_closed():
            raise RuntimeError("Call open(url) before interacting with the page")
        return self.page

    def _on_context_closed(self) -> None:
        self.context = None
        self.page = None

    async def _ensure_context(self) -> BrowserContext:
        if self.pw is None:
            self.pw = await async_playwright().start()
        if self.context is None:
            self.user_data_dir.mkdir(parents=True, exist_ok=True)
            ctx = await self.pw.chromium.launch_persistent_context(
                str(self.user_data_dir),
                headless=False,
            )
            ctx.on("close", lambda *_: self._on_context_closed())
            self.context = ctx
        return self.context

    async def _swap_active_page(self, new_page: Page, old_page: Page) -> None:
        self.page = new_page
        if not old_page.is_closed():
            await old_page.close()

    async def open(self, url: str) -> None:
        """Launch persistent browser context (if not open), focus window, and navigate to `url`."""
        ctx = await self._ensure_context()
        if self.page is None or self.page.is_closed():
            try:
                self.page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            except Exception:
                self._on_context_closed()
                ctx = await self._ensure_context()
                self.page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await self.page.bring_to_front()

        current = (self.page.url or "").strip()
        base_target = url.strip().rstrip("/")
        if base_target and current.startswith(f"{base_target}/") and "/apply" in current:
            return

        response = await self.page.goto(url, wait_until="domcontentloaded")
        if response is not None and response.status == 405:
            raise RuntimeError("Job page returned HTTP 405 Method Not Allowed.")
        await wait_for_network_idle(self.page, timeout=5000)
        await self.dismiss_cookie_banner()

    async def read_job_posting(self, url: str) -> dict[str, Any]:
        """Open a direct job URL and extract JSON-LD/visible posting metadata with login-wall guard."""
        await self.open(url)
        page = self._require_page()
        data: dict[str, Any] = {}
        for _ in range(10):
            data = await safe_evaluate(page, READ_POSTING_JS)
            if data.get("login_wall") and len(str(data.get("description") or "")) < 120:
                return {
                    "job_url": url,
                    "title": data.get("title") or "",
                    "company": data.get("company") or "",
                    "location": data.get("location") or "",
                    "description": "",
                    "login_wall": True,
                }
            if len(str(data.get("description") or "")) >= 120:
                break
            await page.wait_for_timeout(500)
        data = await safe_evaluate(page, READ_POSTING_JS)
        result: dict[str, Any] = {
            "job_url": url,
            "title": data.get("title") or "",
            "company": data.get("company") or "",
            "location": data.get("location") or "",
            "description": "" if data.get("login_wall") else (data.get("description") or ""),
        }
        if data.get("login_wall"):
            result["login_wall"] = True
        return result

    async def has_active_page(self) -> bool:
        """Return True if a live non-blank browser tab is open, preserving the active job tab."""
        current_valid = (
            self.page is not None
            and not self.page.is_closed()
            and is_http_url(self.page.url)
        )
        if not current_valid and self.context is not None:
            try:
                open_pages = [p for p in self.context.pages if not p.is_closed()]
            except Exception:
                self._on_context_closed()
                return False
            for candidate_page in reversed(open_pages):
                if is_http_url(candidate_page.url):
                    self.page = candidate_page
                    current_valid = True
                    break
        if not current_valid or self.page is None or self.page.is_closed():
            return False
        try:
            await self.page.bring_to_front()
        except Exception:
            return False
        return True

    async def has_final_submit(self) -> bool:
        """Return True if a final Submit / Complete Application button is visible in any frame or shadow root."""
        page = self._require_page()
        for idx, target in enumerate(self._iter_frames(page)):
            try:
                if await safe_evaluate(target, HAS_SUBMIT_STOP_JS):
                    return True
            except Exception:
                if idx == 0:
                    raise
                continue
        return False

    async def detect_blocker(self) -> str | None:
        """Return a human-readable blocker message if any frame is gated by a 2FA step.

        CAPTCHA/Turnstile detection is deprecated: a challenge is no longer a blocker, so the
        flow waits for the human to solve it in the headed browser and continues.
        """
        return await self._detect_page_blocker(self._require_page())

    async def _detect_page_blocker(self, page: Page) -> str | None:
        """Inspect the supplied page and its frames without changing the active page."""
        for idx, target in enumerate(self._iter_frames(page)):
            try:
                result = await safe_evaluate(target, DETECT_BLOCKER_JS)
            except Exception:
                if idx == 0:
                    raise
                continue
            if result:
                return str(result)
        return None

    async def detect_auth_screen(self) -> AuthScreen | None:
        """Detect whether the current page shows 'create_account', 'sign_in', or 'email_verification'."""
        page = self._require_page()
        result = await safe_evaluate(page, DETECT_AUTH_SCREEN_JS)
        if result in {"create_account", "sign_in", "email_verification"}:
            return result
        return None

    async def capture_browser_login(
        self,
        site_key: str,
        *,
        timeout_ms: int = 60_000,
        poll_ms: int = 1_000,
    ) -> SiteCredential | None:
        """Capture a human's successful same-site sign-in as a `source="user_browser"` credential.

        Reads only values the human already typed; never clicks, types, retries, or bypasses a
        CAPTCHA/MFA challenge. Returns None on any challenge, off-site navigation, or timeout.
        """
        page = self._require_page()
        start_url = str(page.url or "")
        if not is_http_url(start_url):
            return None
        site = canonical_site_key(site_key) if "://" in site_key else normalize_text(site_key)
        if not site or canonical_site_key(start_url) != site:
            return None
        if await self.detect_auth_screen() not in {"sign_in", "create_account"}:
            return None

        typed: dict[str, str] = {}
        waited = 0
        while waited < timeout_ms:
            if await self.detect_blocker() is not None:
                return None
            snapshot = await safe_evaluate(page, READ_AUTH_CREDENTIALS_JS)
            if isinstance(snapshot, dict):
                email = str(snapshot.get("email") or "").strip()
                password = str(snapshot.get("password") or "")
                if email:
                    typed["email"] = email
                if password:
                    typed["password"] = password
            if await self.detect_auth_screen() is None:
                email = typed.get("email", "")
                password = typed.get("password", "")
                if not email or not password:
                    return None
                return SiteCredential(
                    site_key=site,
                    login_url=start_url,
                    email=email,
                    password=password,
                    source="user_browser",
                )
            await page.wait_for_timeout(poll_ms)
            waited += poll_ms
        return None

    async def switch_to_auth_mode(self, mode: Literal["sign_in", "create_account"]) -> bool:
        """Switch between 'Sign In' and 'Create Account' screens via their safe auth toggle link."""
        page = self._require_page()
        handle = (await safe_evaluate(page, FIND_AUTH_MODE_LINK_JS, mode, handle=True)).as_element()
        if handle is None:
            return False
        await handle.scroll_into_view_if_needed()
        await handle.click()
        for _ in range(12):
            await page.wait_for_timeout(400)
            if await self.detect_auth_screen() == mode:
                return True
        return False

    async def _visible_auth_email_locator(self, page: Page) -> Any:
        for selector in (
            "[data-automation-id='email']:visible",
            "input[type='email']:visible",
            "input[name*='email' i]:visible",
            "input[id*='email' i]:visible",
            "input[aria-label*='email' i]:visible",
            "input[placeholder*='email' i]:visible",
        ):
            loc = page.locator(selector).first
            if await loc.count() > 0:
                return loc
        return page.locator("main input[type='text']:visible, [role='dialog'] input[type='text']:visible").first

    async def _wait_auth_outcome(self, page: Page, from_mode: AuthScreen) -> tuple[str, str]:
        """Wait for auth/verification submission to transition, report error, or hit a blocker."""
        url_before = page.url
        for _ in range(20):
            blocker = await self.detect_blocker()
            if blocker:
                return "blocker", blocker
            if await self.detect_auth_screen() == "email_verification":
                return "blocker", "Email verification required — complete it manually in the browser window"
            await page.wait_for_timeout(500)
            blocker = await self.detect_blocker()
            if blocker:
                return "blocker", blocker
            if await self.detect_auth_screen() == "email_verification":
                return "blocker", "Email verification required — complete it manually in the browser window"
            if await safe_evaluate(page, IS_BUSY_JS):
                continue
            err = str(await safe_evaluate(page, READ_AUTH_ERROR_JS) or "").strip()
            if err:
                if from_mode == "create_account" and _ALREADY_EXISTS_RE.search(err):
                    return "already_exists", err
                return "error", err
            now_mode = await self.detect_auth_screen()
            if now_mode != from_mode or page.url != url_before:
                return "ok", ""
        return "error", f"Timed out waiting for {from_mode} to transition"

    async def submit_create_account(self, email: str, password: str) -> tuple[str, str]:
        """Fill Email, Password, Verify Password, consent checkbox, and click 'Create Account'."""
        page = self._require_page()
        if await self.detect_auth_screen() != "create_account":
            return "error", "Not currently on Create Account screen"

        email_loc = await self._visible_auth_email_locator(page)
        if await email_loc.count() == 0:
            return "error", "Email input not found on Create Account screen"
        await email_loc.fill(email)

        pw_inputs = page.locator("input[type='password']:visible")
        if await pw_inputs.count() < 2:
            return "error", "Password and Verify Password inputs not found on Create Account screen"
        await pw_inputs.nth(0).fill(password)
        await pw_inputs.nth(1).fill(password)

        consent_box = page.locator("[data-automation-id='createAccountCheckbox']").first
        if await consent_box.count() == 0:
            consent_box = page.locator("input[type='checkbox']").first
        if await consent_box.count() > 0:
            try:
                if not await consent_box.is_checked():
                    cb_id = await consent_box.get_attribute("id") or ""
                    await check_or_click_label(page, consent_box, cb_id, checked=True)
            except Exception:
                pass

        clicked = await safe_evaluate(page, CLICK_AUTH_SUBMIT_JS, "create_account")
        if not clicked:
            return "error", "Create Account submit button not found"
        return await self._wait_auth_outcome(page, "create_account")

    async def submit_sign_in(self, email: str, password: str) -> tuple[str, str]:
        """Fill Email and Password on the Sign In screen and click 'Sign In'."""
        page = self._require_page()
        if await self.detect_auth_screen() != "sign_in":
            return "error", "Not currently on Sign In screen"

        email_loc = await self._visible_auth_email_locator(page)
        if await email_loc.count() == 0:
            return "error", "Email input not found on Sign In screen"
        await email_loc.fill(email)

        pw_loc = page.locator("[data-automation-id='password']:visible, input[type='password']:visible").first
        if await pw_loc.count() == 0:
            return "error", "Password input not found on Sign In screen"
        await pw_loc.fill(password)

        clicked = await safe_evaluate(page, CLICK_AUTH_SUBMIT_JS, "sign_in")
        if not clicked:
            return "error", "Sign In submit button not found"
        return await self._wait_auth_outcome(page, "sign_in")

    async def submit_verification_code(self, code: str) -> tuple[str, str]:
        """Leave all verification-code challenges for the user."""
        return "blocker", "Verification code required — complete it manually in the browser window"

    async def open_verification_link(self, url: str) -> bool:
        """Open an HTTPS email confirmation URL in the browser context and verify screen transition."""
        if not str(url or "").strip().lower().startswith("https://"):
            return False

        page = self._require_page()
        original_url = page.url
        if self.context is None:
            await page.goto(url, wait_until="domcontentloaded")
            if await self.detect_blocker() is not None:
                return False
            return await self.detect_auth_screen() != "email_verification"

        verify_page = await self.context.new_page()
        try:
            await verify_page.bring_to_front()
            await verify_page.goto(url, wait_until="domcontentloaded")
            if await self._detect_page_blocker(verify_page):
                self.page = verify_page
                return False
            await wait_for_network_idle(verify_page, timeout=5000)
            if await self._detect_page_blocker(verify_page):
                self.page = verify_page
                return False
            await verify_page.wait_for_timeout(800)
            if await self._detect_page_blocker(verify_page):
                self.page = verify_page
                return False

            fields_here = [
                FormField.model_validate(item) for item in await safe_evaluate(verify_page, EXTRACT_FIELDS_JS)
            ]
            if has_application_form(fields_here):
                await self._swap_active_page(verify_page, page)
                return True

            if not await safe_evaluate(verify_page, HAS_SUBMIT_STOP_JS):
                cta = (await safe_evaluate(verify_page, FIND_VERIFY_CONFIRM_CTA_JS, handle=True)).as_element()
                if cta is not None:
                    await cta.scroll_into_view_if_needed()
                    if await self._detect_page_blocker(verify_page):
                        self.page = verify_page
                        return False
                    await cta.click()
                    if await self._detect_page_blocker(verify_page):
                        self.page = verify_page
                        return False
                    await verify_page.wait_for_timeout(1500)
                    if await self._detect_page_blocker(verify_page):
                        self.page = verify_page
                        return False
                    fields_after = [
                        FormField.model_validate(item) for item in await safe_evaluate(verify_page, EXTRACT_FIELDS_JS)
                    ]
                    if has_application_form(fields_after) or (
                        await safe_evaluate(verify_page, DETECT_AUTH_SCREEN_JS) == "sign_in"
                    ):
                        await self._swap_active_page(verify_page, page)
                        return True
            if await safe_evaluate(verify_page, DETECT_AUTH_SCREEN_JS) == "sign_in":
                await self._swap_active_page(verify_page, page)
                return True

            verify_err = str(await safe_evaluate(verify_page, READ_AUTH_ERROR_JS) or "").strip()
            if verify_err:
                return False
        finally:
            if self.page is not verify_page and not verify_page.is_closed():
                await verify_page.close()

        self.page = page
        await page.bring_to_front()
        try:
            await page.reload(wait_until="domcontentloaded")
        except Exception:
            await page.goto(original_url, wait_until="domcontentloaded")
        if await self.detect_blocker() is not None:
            return False
        await wait_for_network_idle(page, timeout=4000)
        if await self.detect_blocker() is not None:
            return False
        if str(await safe_evaluate(page, READ_AUTH_ERROR_JS) or "").strip():
            return False
        return await self.detect_auth_screen() != "email_verification"

    async def enter_application_form(self, *, prefer_autofill: bool = True) -> bool:
        """Navigate safe entry CTAs (including Workday 'Start Your Application' modals) into the form."""
        page = self._require_page()
        await self.dismiss_cookie_banner()
        clicks = 0
        max_clicks = 3

        for _ in range(16):
            if await self.detect_blocker() is not None:
                return False
            if (
                await self.detect_auth_screen() is not None
                or await self.has_final_submit()
                or has_application_form(await self.extract_fields())
            ):
                return True

            if clicks < max_clicks:
                handle = (await safe_evaluate(page, FIND_APPLY_CTA_JS, prefer_autofill, handle=True)).as_element()
                if handle is not None:
                    pages_before = len(self.context.pages) if self.context is not None else 1
                    try:
                        await handle.evaluate("el => el.setAttribute('data-job-agent-clicked', '1')")
                        await handle.scroll_into_view_if_needed()
                        await handle.click()
                    except Exception as exc:
                        if is_transient_nav_error(exc):
                            if not page.is_closed() and await self.detect_blocker() is not None:
                                return False
                            continue
                        raise
                    clicks += 1

                    for wait_idx in range(12):
                        if self.context is not None and (len(self.context.pages) > pages_before or page.is_closed()):
                            open_pages = [p for p in self.context.pages if not p.is_closed()]
                            if open_pages:
                                self.page = open_pages[-1]
                                pages_before = len(self.context.pages)
                                await self.page.bring_to_front()
                                page = self.page
                                if await self.detect_blocker() is not None:
                                    return False
                                try:
                                    await self.page.wait_for_load_state("domcontentloaded", timeout=10000)
                                except Exception:
                                    pass
                        if await self.detect_blocker() is not None:
                            return False
                        if not page.is_closed():
                            try:
                                await page.wait_for_timeout(500)
                            except Exception:
                                pass
                        if await self.detect_blocker() is not None:
                            return False
                        if (
                            await self.detect_auth_screen() is not None
                            or await self.has_final_submit()
                            or has_application_form(await self.extract_fields())
                        ):
                            return True
                        if wait_idx >= 1 and clicks < max_clicks:
                            next_cta = (
                                await safe_evaluate(page, FIND_APPLY_CTA_JS, prefer_autofill, handle=True)
                            ).as_element()
                            if next_cta is not None:
                                break
                    continue

            if await self.detect_blocker() is not None:
                return False
            await page.wait_for_timeout(500)
        return has_application_form(await self.extract_fields())

    async def advance_step(self) -> bool:
        """Click a safe 'Continue' / 'Save and Continue' wizard button, stopping immediately if Submit appears."""
        page = self._require_page()
        if await self.detect_blocker() is not None:
            return True
        handle = (await safe_evaluate(page, FIND_NEXT_STEP_CTA_JS, handle=True)).as_element()
        if handle is None:
            return False

        url_before = page.url
        sig_before = [(f.selector, f.label, f.field_type) for f in await self.extract_fields()]

        try:
            await handle.scroll_into_view_if_needed()
            if await self.detect_blocker() is not None:
                return True
            await handle.click()
        except Exception as exc:
            if not is_transient_nav_error(exc):
                raise
            return True

        for _ in range(20):
            if await self.detect_blocker() is not None:
                return True
            await page.wait_for_timeout(500)
            if await self.detect_blocker() is not None:
                return True
            if await safe_evaluate(page, IS_BUSY_JS):
                continue
            if (
                await self.detect_blocker() is not None
                or await self.detect_auth_screen() is not None
                or await self.has_final_submit()
            ):
                return True
            fields_now = await self.extract_fields()
            sig_now = [(f.selector, f.label, f.field_type) for f in fields_now]
            if (fields_now and (page.url != url_before or sig_now != sig_before)) or (
                page.url != url_before and sig_now != sig_before
            ):
                if await self.detect_blocker() is not None:
                    return True
                await page.wait_for_timeout(300)
                return True
        return False

    async def _hydrate_listbox_options(self, page: Page, field: FormField) -> FormField:
        """Briefly open an empty ARIA `button[aria-haspopup='listbox']`, read `[role='option']`, and press Escape."""
        if not (hasattr(page, "locator") and hasattr(page, "keyboard")):
            return field
        trigger = page.locator(field.selector).first
        try:
            if await trigger.count() == 0:
                return field
            haspopup = (await trigger.get_attribute("aria-haspopup") or "").strip().lower()
            if haspopup != "listbox":
                return field
            await trigger.scroll_into_view_if_needed()
            await trigger.click()
            options_locator = page.locator('[role="listbox"] [role="option"], [data-automation-id="promptOption"]')
            try:
                await options_locator.first.wait_for(state="visible", timeout=1500)
                opts = await safe_evaluate(page, READ_LISTBOX_OPTIONS_JS, 50)
            finally:
                try:
                    await page.keyboard.press("Escape")
                except Exception:
                    pass
            if isinstance(opts, list) and opts:
                cleaned = [str(item).strip() for item in opts if str(item).strip()]
                if cleaned:
                    return field.model_copy(update={"options": cleaned})
        except Exception:
            return field
        return field

    async def get_validation_errors(self) -> list[str]:
        """Harvest visible inline validation alerts (`[role='alert']`, `[aria-invalid='true']`) across frames."""
        page = self._require_page()
        seen: set[str] = set()
        errors: list[str] = []
        for idx, target in enumerate(self._iter_frames(page)):
            try:
                raw = await safe_evaluate(target, GET_VALIDATION_ERRORS_JS)
            except Exception:
                if idx == 0:
                    raise
                continue
            if not isinstance(raw, list):
                continue
            for item in raw:
                txt = str(item or "").strip()
                if txt and txt.casefold() not in seen:
                    seen.add(txt.casefold())
                    errors.append(txt)
        return errors

    async def expand_repeater_section(self, section_kind: str, target_count: int) -> int:
        """Click safe 'Add Experience'/'Add Education' buttons until `target_count` sections exist (bounded)."""
        page = self._require_page()
        prefix = f"{section_kind}_"

        def _count_sections(fields: list[FormField]) -> int:
            return len({f.section for f in fields if f.section.startswith(prefix)})

        current = _count_sections(await self.extract_fields())
        max_clicks = min(max(0, target_count - current), 8)
        for _ in range(max_clicks):
            if await self.has_final_submit():
                break
            clicked = False
            for target in self._iter_frames(page):
                try:
                    if await safe_evaluate(target, EXPAND_REPEATER_JS, section_kind):
                        clicked = True
                        break
                except Exception:
                    continue
            if not clicked:
                break
            if hasattr(page, "wait_for_timeout"):
                await page.wait_for_timeout(300)
            updated = _count_sections(await self.extract_fields())
            if updated <= current:
                current += 1
            else:
                current = updated
            if current >= target_count:
                break
        return current

    async def extract_fields(self) -> list[FormField]:
        """Inspect visible controls across main document, child iframes, and open Shadow DOM roots."""
        page = self._require_page()
        self._field_frames.clear()
        hydrated: list[FormField] = []

        for idx, target in enumerate(self._iter_frames(page)):
            try:
                raw_fields = await safe_evaluate(target, EXTRACT_FIELDS_JS)
            except Exception:
                if idx == 0:
                    raise
                continue
            if not isinstance(raw_fields, list):
                continue
            frame_sel = "" if idx == 0 else await self._frame_selector(target, idx - 1)
            for item in raw_fields:
                if not isinstance(item, dict):
                    continue
                payload = dict(item)
                if frame_sel and not payload.get("frame_selector"):
                    payload["frame_selector"] = frame_sel
                field = FormField.model_validate(payload)
                if field.frame_selector:
                    self._field_frames[field.selector] = field.frame_selector
                if field.field_type == "select" and not field.options and idx == 0:
                    hydrated.append(await self._hydrate_listbox_options(page, field))
                else:
                    hydrated.append(field)
        return hydrated

    async def _fill_multi_select_chips(self, page: Page, locator: Any, values: list[str]) -> None:
        """Enter each chip/tag value into a multi-select input, selecting suggestions or pressing Enter."""
        for raw_item in values:
            text = str(raw_item).strip()
            if not text:
                continue
            await locator.scroll_into_view_if_needed()
            await locator.click()
            await locator.fill(text)
            options_locator = page.locator(
                '[role="listbox"] [role="option"]:visible, [role="option"]:visible, '
                '[data-automation-id="promptOption"]:visible'
            )
            selected = False
            try:
                await options_locator.first.wait_for(state="visible", timeout=800)
                count = min(await options_locator.count(), 15)
                option_texts = [await options_locator.nth(idx).inner_text() for idx in range(count)]
                matched_idx = match_option_index(option_texts, target_aliases(text))
                if matched_idx is not None:
                    chosen = options_locator.nth(matched_idx)
                    await chosen.scroll_into_view_if_needed()
                    await chosen.click()
                    selected = True
            except Exception:
                pass
            if not selected:
                await locator.press("Enter")
            if hasattr(page, "wait_for_timeout"):
                await page.wait_for_timeout(150)

    async def fill(self, selector: str, value: str | bool | list[str]) -> None:
        """Fill text/date/textarea/chips/search-combobox, select native/ARIA listbox, or toggle checkbox/radio."""
        page = self._require_page()
        scope = self._scope_for(page, selector)
        locator = scope.locator(selector).first
        if isinstance(value, list):
            await self._fill_multi_select_chips(page, locator, value)
            return
        meta = await locator.evaluate(
            "el => [el.tagName.toLowerCase(), (el.getAttribute('type') || '').toLowerCase(), "
            "el.name || '', (el.getAttribute('role') || '').toLowerCase(), "
            "(el.getAttribute('aria-haspopup') || '').toLowerCase(), el.id || '', "
            "(el.innerText || el.textContent || '').trim(), "
            "(el.getAttribute('aria-autocomplete') || '').toLowerCase(), "
            "Boolean(el.getAttribute('aria-controls') || el.getAttribute('aria-owns') || el.getAttribute('list') "
            "|| /search|location|city|autocomplete|typeahead|combobox/i.test("
            "`${el.className || ''} ${el.id || ''} ${el.name || ''} "
            "${el.getAttribute('placeholder') || ''} ${el.getAttribute('aria-label') || ''} "
            "${el.getAttribute('data-automation-id') || ''}`))]"
        )
        tag, input_type, name, role, haspopup, el_id, current_text = meta[:7]
        aria_autocomplete = meta[7] if len(meta) > 7 else ""
        is_search_like = bool(meta[8]) if len(meta) > 8 else False

        if input_type == "file":
            await self.upload(selector, str(value))
            return

        if tag != "input" and haspopup == "listbox":
            await self._select_aria_listbox(page, locator, str(value), current_text)
            return

        if tag == "select":
            text = str(value)
            try:
                await locator.select_option(label=text)
            except Exception:
                await locator.select_option(value=text)
            return

        if input_type == "checkbox":
            checked = value if isinstance(value, bool) else str(value).strip().casefold() in {"true", "yes", "1"}
            await check_or_click_label(page, locator, el_id, checked=checked)
            return

        if role == "radiogroup":
            target = ("Yes" if value else "No") if isinstance(value, bool) else str(value)
            aria_radios = locator.locator('[role="radio"]')
            count = await aria_radios.count()
            option_labels: list[str] = []
            for idx in range(count):
                opt = aria_radios.nth(idx)
                lbl = (await opt.inner_text() or await opt.get_attribute("aria-label") or "").strip()
                if not lbl and hasattr(opt, "evaluate"):
                    lbl = str(await opt.evaluate(ARIA_RADIO_LABEL_JS) or "").strip()
                option_labels.append(lbl)
            matched_idx = match_option_index(option_labels, (target,))
            if matched_idx is not None:
                chosen = aria_radios.nth(matched_idx)
                await chosen.scroll_into_view_if_needed()
                await chosen.click(force=True)
                return
            raise ValueError(f"ARIA radio option '{target}' not found in '{selector}'")

        if input_type == "radio":
            if name:
                target = ("Yes" if value else "No") if isinstance(value, bool) else str(value)
                radios = page.locator(f"input[type='radio'][name={json.dumps(name)}]")
                count = await radios.count()
                radio_meta = [await radios.nth(idx).evaluate(RADIO_META_JS) for idx in range(count)]
                flat_candidates = [item for row in radio_meta for item in (row[1], row[2])]
                flat_idx = match_option_index(flat_candidates, (target,))
                if flat_idx is not None:
                    matched_idx = flat_idx // 2
                    await check_or_click_label(
                        page, radios.nth(matched_idx), radio_meta[matched_idx][0], checked=True
                    )
                    return
                raise ValueError(f"Radio option '{target}' not found for group '{name}'")
            if isinstance(value, bool):
                await check_or_click_label(page, locator, el_id, checked=value)
                return
            await check_or_click_label(page, locator, el_id, checked=True)
            return

        if tag == "input" and (
            input_type == "search"
            or role == "combobox"
            or haspopup == "listbox"
            or aria_autocomplete in ("list", "both")
            or is_search_like
        ):
            await self._fill_search_combobox(page, locator, str(value))
            return

        await locator.fill(str(value))

    async def _fill_search_combobox(self, page: Page, locator: Any, value: str) -> None:
        """Type into a search/autocomplete input and select the matching suggestion if a dropdown opens."""
        text = value.strip()
        if not text:
            return

        await locator.scroll_into_view_if_needed()
        await locator.click()
        await locator.fill(text)

        options_locator = page.locator(
            '[role="listbox"] [role="option"]:visible, [role="option"]:visible, '
            '[data-automation-id="promptOption"]:visible, .pac-item:visible'
        )
        try:
            await options_locator.first.wait_for(state="visible", timeout=1500)
        except Exception:
            return

        count = min(await options_locator.count(), 25)
        option_texts = [await options_locator.nth(idx).inner_text() for idx in range(count)]
        matched_idx = match_option_index(option_texts, target_aliases(text))
        if matched_idx is not None:
            chosen = options_locator.nth(matched_idx)
            await chosen.scroll_into_view_if_needed()
            await chosen.click()
            await page.wait_for_timeout(250)

    async def _select_aria_listbox(self, page: Page, trigger: Any, value: str, current_text: str) -> None:
        """Select an option from a Workday/ARIA `button[aria-haspopup='listbox']` dropdown."""
        aliases = target_aliases(value)
        if not aliases:
            return

        norm_current = normalize_text(strip_accents(current_text))
        if not is_placeholder_option(current_text) and norm_current in aliases:
            return

        await trigger.scroll_into_view_if_needed()
        await trigger.click()

        options_locator = page.locator('[role="listbox"] [role="option"], [data-automation-id="promptOption"]')
        try:
            await options_locator.first.wait_for(state="visible", timeout=2000)
        except Exception as exc:
            await page.keyboard.press("Escape")
            raise ValueError(f"Listbox options did not open for value '{value}'") from exc

        count = await options_locator.count()
        option_texts = [await options_locator.nth(idx).inner_text() for idx in range(count)]
        matched_idx = match_option_index(option_texts, aliases)
        if matched_idx is not None:
            chosen = options_locator.nth(matched_idx)
            await chosen.scroll_into_view_if_needed()
            await chosen.click()
            await page.wait_for_timeout(250)
            return

        await page.keyboard.press("Escape")
        raise ValueError(f"Listbox option '{value}' not found")

    async def upload(self, selector: str, file_path: Path | str) -> None:
        """Upload résumé or cover letter PDF to a file input and wait for async ATS upload stabilization."""
        page = self._require_page()
        target = validate_upload_pdf_path(file_path, allowed_roots=self.upload_roots)
        scope = self._scope_for(page, selector)
        await scope.locator(selector).first.set_input_files(str(target))
        await page.wait_for_timeout(500)
        for _ in range(8):
            if not await safe_evaluate(page, IS_BUSY_JS):
                break
            await page.wait_for_timeout(500)
        await wait_for_network_idle(page, timeout=2500)

    async def close(self) -> None:
        """Close browser context and stop Playwright cleanly."""
        try:
            if self.context is not None:
                await self.context.close()
        finally:
            self.page = None
            self.context = None
            if self.pw is not None:
                await self.pw.stop()
                self.pw = None
