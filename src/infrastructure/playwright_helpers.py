"""Shared Playwright DOM scripts, navigation-retry wrappers, and option-matching helpers."""

from __future__ import annotations

import json
import re
from typing import Any

from playwright.async_api import Page

from domain.application import FormField
from domain.text import MAX_JOB_CHARS, country_aliases, normalize_text, strip_accents, subdivision_aliases

_UNSET: Any = object()

_FORM_SIGNAL_RE = re.compile(
    r"\b(?:first\s*name|last\s*name|full\s*name|email|phone|resume|cv|cover\s*letter|linkedin)\b",
    re.IGNORECASE,
)
_TRANSIENT_NAV_ERROR_RE = re.compile(
    r"execution context was destroyed|cannot find context with specified id|frame was detached",
    re.IGNORECASE,
)

# --- Shared JS Snippets ------------------------------------------------------

_JS_CLEAN = r'const clean = (s) => (s || "").replace(/\s+/g, " ").trim();'

_JS_IS_VISIBLE = """\
    const isVisible = (el) => {
        if (!el) return false;
        const style = window.getComputedStyle(el);
        if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
        const rect = el.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0;
    };"""

_JS_IS_ACTIVE_FILE_PARENT = """\
    const hasVisibleParents = (el) => {
        for (let node = el.parentElement; node && node !== document.documentElement; node = node.parentElement) {
            if (node.hidden) return false;
            const style = window.getComputedStyle(node);
            if (style.display === "none" || style.visibility === "hidden") return false;
        }
        return true;
    };"""

_JS_QUERY_DEEP = """\
    const queryAllDeep = (selector, root = document) => {
        const out = [];
        const visit = (node) => {
            if (!node || !node.querySelectorAll) return;
            for (const el of node.querySelectorAll(selector)) out.push(el);
            for (const host of node.querySelectorAll("*")) {
                if (host.shadowRoot) visit(host.shadowRoot);
            }
        };
        visit(root);
        return out;
    };"""

_JS_CONTROL_SELECTOR = "button, a, input[type='button'], input[type='submit'], [role='button']"
_JS_CHROME_IGNORE_SELECTOR = "header, nav, #onetrust-banner-sdk, [id*='cookie' i]"

_JS_SUBMIT_STOP_HELPER = f"""\
    const submitStopRe = new RegExp(
        "\\\\b(?:submit|(?:send|complete|finish)(?:\\\\s+(?:my|your))?\\\\s+application"
        + "|(?:complete|finish)\\\\s*(?:&|and)\\\\s*send)\\\\b",
        "i"
    );
    const hasVisibleSubmitStop = (controls) => {{
        for (const el of controls) {{
            if (el.closest("{_JS_CHROME_IGNORE_SELECTOR}")) continue;
            if (!isVisible(el)) continue;
            const txt = (
                (el.innerText || "").trim()
                || (el.value || "").trim()
                || (el.getAttribute("aria-label") || "").trim()
            ).replace(/\\s+/g, " ").trim();
            if (txt && submitStopRe.test(txt)) return true;
        }}
        return false;
    }};"""


def _js_norm_text(keep_chars: str) -> str:
    return (
        "    const normText = (el) => (\n"
        '        (el.innerText || "").trim()\n'
        '        || (el.textContent || "").trim()\n'
        '        || (el.value || "").trim()\n'
        '        || (el.getAttribute("aria-label") || "").trim()\n'
        "    )\n"
        '        .normalize("NFKD")\n'
        r'        .replace(/[\u0300-\u036f]/g, "")'
        "\n"
        f'        .replace(/[^{keep_chars}]/g, " ")\n'
        r'        .replace(/\s+/g, " ")'
        "\n"
        "        .trim();"
    )


_JS_NORM_TEXT_APPLY = _js_norm_text(r"\w\s-")
_JS_NORM_TEXT_NEXT = _js_norm_text(r"\w\s&-")


# --- Composed DOM Scripts ----------------------------------------------------

FIND_APPLY_CTA_JS = f"""(preferAutofill) => {{
{_JS_IS_VISIBLE}
{_JS_NORM_TEXT_APPLY}

    const autofillPatterns = [/^(?:autofill|auto\\s*-?\\s*fill)\\s+with\\s+(?:resume|cv)$/i];
    const manualPatterns = [/^apply\\s+manually$/i];
    const generalPatterns = [
        /^apply(?:\\s+(?:now|here|today|online))?$/i,
        /^apply\\s+(?:for|to)\\s+this\\s+(?:job|role|position|opening|opportunity)$/i,
        /^apply\\s+on\\s+company\\s+site$/i,
        /^(?:easy\\s+apply|quick\\s+apply)$/i,
        /^(?:start\\s+(?:your\\s+)?application|continue\\s+to\\s+application|begin\\s+application)$/i,
    ];
    const blockPatterns = [
        /\\b(?:submit|send\\s+application|sign\\s+in|log\\s+in|register|create\\s+account|forgot\\s+password)\\b/i,
        /\\b(?:filter|search|coupon|promo|linkedin|indeed|google|facebook|apple|last\\s+application)\\b/i,
    ];

    const scoreCandidate = (el, raw) => {{
        const autoId = (el.getAttribute("data-automation-id") || "").toLowerCase();
        const isAutofill = autoId === "autofillwithresume" || autofillPatterns.some((re) => re.test(raw));
        const isManual = autoId === "applymanually" || manualPatterns.some((re) => re.test(raw));
        const isGeneral = generalPatterns.some((re) => re.test(raw));
        if (!isAutofill && !isManual && !isGeneral) return -1;
        if (preferAutofill) {{
            return isAutofill ? 0 : isGeneral ? 1 : 2;
        }}
        return isManual ? 0 : isGeneral ? 1 : 2;
    }};

    const modals = Array.from(
        document.querySelectorAll(
            '[role="dialog"], [aria-modal="true"], dialog[open], '
            + '[data-automation-id="wd-popup-frame"], [data-automation-id="wd-popup-content"]'
        )
    ).filter(isVisible);

    const scopes = [...modals.reverse(), document];
    const selector = "{_JS_CONTROL_SELECTOR}";

    for (const scope of scopes) {{
        const matches = [];
        for (const el of scope.querySelectorAll(selector)) {{
            if (el.getAttribute("data-job-agent-clicked") === "1") continue;
            if (el.closest("#onetrust-banner-sdk, [id*='cookie' i], [role='search']")) continue;
            if (!isVisible(el)) continue;
            const raw = normText(el);
            if (!raw || blockPatterns.some((re) => re.test(raw))) continue;
            const score = scoreCandidate(el, raw);
            if (score >= 0) matches.push({{ el, score }});
        }}
        if (matches.length > 0) {{
            matches.sort((a, b) => a.score - b.score);
            return matches[0].el;
        }}
    }}
    return null;
}}"""

DETECT_BLOCKER_JS = f"""() => {{
{_JS_IS_VISIBLE}
{_JS_QUERY_DEEP}

    const bodyText = (document.body?.innerText || "").toLowerCase();
    if (/authenticator\\s+app|duo\\s+push|sms\\s+(?:code|verification)|text\\s+message\\s+code/.test(bodyText)
        || /email(?:ed)?\\s+(?:verification\\s+)?code/.test(bodyText)
        || /code\\s+(?:sent|emailed)\\s+to\\s+(?:your\\s+)?email/.test(bodyText)
        || queryAllDeep("input[autocomplete='one-time-code']").some(isVisible)) {{
        return "2FA verification required — complete in browser window, then enter 'retry'";
    }}
    return null;
}}"""

DETECT_AUTH_SCREEN_JS = f"""() => {{
{_JS_IS_VISIBLE}
{_JS_IS_ACTIVE_FILE_PARENT}
{_JS_SUBMIT_STOP_HELPER}

    const passwordInputs = Array.from(document.querySelectorAll("input[type='password']")).filter(isVisible);
    const createForm = document.querySelector(
        "[data-automation-id='createAccountForm'], [data-automation-id='createAccountSubmitButton']"
    );
    const signInForm = document.querySelector(
        "[data-automation-id='signInContent'], [data-automation-id='signInSubmitButton']"
    );
    const headings = Array.from(document.querySelectorAll("h1, h2, h3, [role='heading']"))
        .filter(isVisible)
        .map((el) => (el.innerText || "").trim().toLowerCase())
        .join(" ");

    if ((createForm && isVisible(createForm)) || passwordInputs.length >= 2) {{
        return "create_account";
    }}
    if (passwordInputs.length === 1 && /create\\s+(?:an\\s+)?account|register/.test(headings)) {{
        return "create_account";
    }}
    if ((signInForm && isVisible(signInForm)) || passwordInputs.length === 1) {{
        return "sign_in";
    }}

    if (Array.from(document.querySelectorAll("input[type='file']")).some(hasVisibleParents)) {{
        return null;
    }}

    const controls = Array.from(document.querySelectorAll("{_JS_CONTROL_SELECTOR}"));
    if (hasVisibleSubmitStop(controls)) return null;

    const hasAppInputs = Array.from(
        document.querySelectorAll(
            "input, select, textarea, button[aria-haspopup='listbox'], [role='radiogroup']"
        )
    ).some((el) => {{
        if (el.closest("{_JS_CHROME_IGNORE_SELECTOR}, [role='search']")) return false;
        if (!isVisible(el)) return false;
        const tag = el.tagName.toLowerCase();
        const type = (el.getAttribute("type") || "").toLowerCase();
        if (tag === "select" || tag === "textarea" || el.getAttribute("aria-haspopup") === "listbox") return true;
        if (el.getAttribute("role") === "radiogroup" || type === "radio" || type === "checkbox") return true;
        const lbl = (el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.name || "").toLowerCase();
        return new RegExp(
            "first\\\\s*name|last\\\\s*name|phone|address|city|location|postal|country|company|school|salary|linkedin"
        ).test(lbl);
    }});
    if (hasAppInputs) return null;

    const verifyHeadingRe = new RegExp(
        "verify\\\\s+(?:your\\\\s+)?(?:email|account)|check\\\\s+your\\\\s+email|"
        + "email\\\\s+(?:verification|confirmation)|confirm\\\\s+your\\\\s+email|verification\\\\s+code",
        "i"
    );
    const hasOtpInput = Array.from(
        document.querySelectorAll("input[autocomplete='one-time-code'], [data-automation-id*='verification' i] input")
    ).some(isVisible);
    const hasResendBtn = Array.from(document.querySelectorAll("button, a, [role='button']")).some(
        (el) => isVisible(el) && /resend/i.test((el.innerText || "").trim())
    );
    if (verifyHeadingRe.test(headings) || hasOtpInput) {{
        return "email_verification";
    }}
    const bodyText = (document.body?.innerText || "").toLowerCase();
    const verifyPatterns = [
        /verify\\s+your\\s+email|check\\s+your\\s+email|confirm\\s+your\\s+email/i,
        /verification\\s+(?:email|link|code)|email\\s+confirmation/i,
        /one-time\\s+passcode|enter\\s+(?:the\\s+)?(?:verification\\s+)?code/i,
    ];
    if (hasResendBtn && verifyPatterns.some((re) => re.test(bodyText))) {{
        return "email_verification";
    }}
    return null;
}}"""

READ_AUTH_ERROR_JS = f"""() => {{
{_JS_IS_VISIBLE}
    const nodes = document.querySelectorAll(
        "[data-automation-id='errorMessage'], [role='alert'], [aria-live='assertive'], [class*='error' i]"
    );
    for (const node of nodes) {{
        if (!isVisible(node)) continue;
        const txt = (node.innerText || "").replace(/\\s+/g, " ").trim();
        if (txt.length >= 4 && txt.length <= 400) return txt;
    }}
    return "";
}}"""

FIND_AUTH_MODE_LINK_JS = f"""(targetMode) => {{
{_JS_IS_VISIBLE}
    const autoId = targetMode === "sign_in" ? "signInLink" : "createAccountLink";
    const direct = document.querySelector(`[data-automation-id="${{autoId}}"]`);
    if (direct && isVisible(direct)) return direct;

    const pattern = targetMode === "sign_in"
        ? /^(?:sign\\s+in|log\\s+in)$/i
        : /^create\\s+(?:an\\s+)?account$/i;
    for (const el of document.querySelectorAll("a, button, [role='button']")) {{
        if (el.closest("{_JS_CHROME_IGNORE_SELECTOR}")) continue;
        if (!isVisible(el)) continue;
        const txt = (el.innerText || el.textContent || "").replace(/\\s+/g, " ").trim();
        if (pattern.test(txt)) return el;
    }}
    return null;
}}"""

CLICK_AUTH_SUBMIT_JS = f"""(mode) => {{
{_JS_IS_VISIBLE}
{_JS_SUBMIT_STOP_HELPER}
    const autoMap = {{
        create_account: "createAccountSubmitButton",
        sign_in: "signInSubmitButton",
    }};
    const textMap = {{
        create_account: /^create\\s+account$/i,
        sign_in: /^sign\\s+in$/i,
        email_verification: /^(?:verify(?:\\s+email)?|confirm(?:\\s+email)?|continue)$/i,
    }};

    const buttons = Array.from(document.querySelectorAll("{_JS_CONTROL_SELECTOR}"));
    if (hasVisibleSubmitStop(buttons)) return false;

    const clickTarget = (btn) => {{
        const container = btn.parentElement;
        const overlay = container?.querySelector("[data-automation-id='click_filter']");
        const target = overlay && isVisible(overlay) ? overlay : btn;
        target.scrollIntoView({{ block: "center" }});
        target.click();
        return true;
    }};

    const autoId = autoMap[mode];
    if (autoId) {{
        const direct = document.querySelector(`[data-automation-id="${{autoId}}"]`);
        if (direct && isVisible(direct)) return clickTarget(direct);
    }}

    const pattern = textMap[mode];
    for (const btn of buttons) {{
        if (btn.closest("{_JS_CHROME_IGNORE_SELECTOR}")) continue;
        if (!isVisible(btn)) continue;
        const txt = (btn.innerText || btn.value || btn.getAttribute("aria-label") || "")
            .replace(/\\s+/g, " ")
            .trim();
        if (pattern && pattern.test(txt)) return clickTarget(btn);
    }}
    return false;
}}"""

HAS_SUBMIT_STOP_JS = f"""() => {{
{_JS_IS_VISIBLE}
{_JS_QUERY_DEEP}
{_JS_SUBMIT_STOP_HELPER}
    return hasVisibleSubmitStop(queryAllDeep("{_JS_CONTROL_SELECTOR}"));
}}"""

DISMISS_COOKIE_BANNER_JS = f"""() => {{
{_JS_IS_VISIBLE}
{_JS_QUERY_DEEP}
    const bannerSelector = "#onetrust-banner-sdk, [id*='cookie' i], [class*='cookie' i], "
        + "[aria-label*='cookie' i], [id*='consent' i], [class*='consent-banner' i]";
    const allowRe = /^(?:accept(?:\\s+all(?:\\s+cookies)?)?|accept\\s+cookies|allow\\s+all|"
        + "reject\\s+all|decline(?:\\s+all)?|close|got\\s+it|ok|i\\s+agree|continue\\s+without\\s+accepting)$/i;
    const blockRe = /\\b(?:submit|apply|sign\\s*in|log\\s*in|register|create\\s*account)\\b/i;

    for (const banner of queryAllDeep(bannerSelector)) {{
        if (!isVisible(banner)) continue;
        for (const btn of banner.querySelectorAll("button, a, [role='button']")) {{
            if (!isVisible(btn)) continue;
            const txt = (btn.innerText || btn.textContent || btn.getAttribute("aria-label") || "")
                .replace(/\\s+/g, " ")
                .trim();
            if (!txt || blockRe.test(txt)) continue;
            if (allowRe.test(txt)) {{
                btn.click();
                return true;
            }}
        }}
    }}
    return false;
}}"""

GET_VALIDATION_ERRORS_JS = f"""() => {{
{_JS_CLEAN}
{_JS_IS_VISIBLE}
{_JS_QUERY_DEEP}
    const seen = new Set();
    const out = [];
    const pushErr = (txt) => {{
        const c = clean(txt);
        if (!c || c.length < 3 || c.length > 300) return;
        const key = c.toLowerCase();
        if (seen.has(key)) return;
        seen.add(key);
        out.push(c);
    }};

    const alertNodes = queryAllDeep(
        "[role='alert'], [aria-live='assertive'], [data-automation-id='errorMessage'], "
        + "[class*='error-message' i], [class*='field-error' i], [class*='validation-error' i]"
    );
    for (const node of alertNodes) {{
        if (!isVisible(node)) continue;
        pushErr(node.innerText || node.textContent || "");
    }}

    const invalidNodes = queryAllDeep("[aria-invalid='true']");
    for (const el of invalidNodes) {{
        if (!isVisible(el)) continue;
        const root = el.getRootNode && el.getRootNode().getElementById ? el.getRootNode() : document;
        const errIds = (el.getAttribute("aria-errormessage") || el.getAttribute("aria-describedby") || "")
            .split(/\\s+/)
            .filter(Boolean);
        let foundMsg = false;
        for (const id of errIds) {{
            const msgNode = root.getElementById(id) || document.getElementById(id);
            if (msgNode && clean(msgNode.innerText || msgNode.textContent)) {{
                pushErr(msgNode.innerText || msgNode.textContent);
                foundMsg = true;
            }}
        }}
        if (!foundMsg) {{
            const lbl = clean(el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.name || el.id);
            if (lbl) pushErr(`Invalid field: ${{lbl}}`);
        }}
    }}
    return out;
}}"""

EXPAND_REPEATER_JS = f"""(sectionKind) => {{
{_JS_IS_VISIBLE}
{_JS_QUERY_DEEP}
{_JS_SUBMIT_STOP_HELPER}
    const controls = queryAllDeep("{_JS_CONTROL_SELECTOR}");
    if (hasVisibleSubmitStop(controls)) return false;

    const kind = String(sectionKind || "").toLowerCase();
    const specificRe = kind.includes("edu")
        ? /^add(?:\\s+another)?\\s+(?:education|school|degree)$/i
        : /^add(?:\\s+another)?\\s+(?:work\\s+experience|experience|position|employment|job)$/i;
    const genericAddRe = /^(?:add|add\\s+another|\\+\\s*add)$/i;
    const sectionRe = kind.includes("edu")
        ? /\\beducation\\b/i
        : /\\b(?:work\\s+)?experience|employment\\b/i;

    for (const el of controls) {{
        if (el.closest("{_JS_CHROME_IGNORE_SELECTOR}")) continue;
        if (!isVisible(el) || el.disabled || el.getAttribute("aria-disabled") === "true") continue;
        const txt = (el.innerText || el.textContent || el.getAttribute("aria-label") || "")
            .replace(/\\s+/g, " ")
            .trim();
        if (!txt) continue;
        if (specificRe.test(txt)) {{
            el.scrollIntoView({{ block: "center" }});
            el.click();
            return true;
        }}
        if (genericAddRe.test(txt)) {{
            const sec = el.closest("section, fieldset, [data-automation-id], [class*='section' i]");
            const secTxt = sec ? (sec.getAttribute("data-automation-id") || sec.innerText || "").slice(0, 200) : "";
            if (sectionRe.test(secTxt)) {{
                el.scrollIntoView({{ block: "center" }});
                el.click();
                return true;
            }}
        }}
    }}
    return false;
}}"""

FIND_VERIFY_CONFIRM_CTA_JS = f"""() => {{
{_JS_IS_VISIBLE}
    const re = /^(?:verify(?:\\s+email)?|confirm(?:\\s+email)?|activate|continue|sign\\s+in)$/i;
    for (const el of document.querySelectorAll("button, a, [role='button']")) {{
        if (el.closest("{_JS_CHROME_IGNORE_SELECTOR}")) continue;
        if (!isVisible(el)) continue;
        const txt = (el.innerText || el.textContent || "").replace(/\\s+/g, " ").trim();
        if (re.test(txt)) return el;
    }}
    return null;
}}"""

FIND_NEXT_STEP_CTA_JS = f"""() => {{
{_JS_IS_VISIBLE}
{_JS_NORM_TEXT_NEXT}
{_JS_SUBMIT_STOP_HELPER}

    const nextAllowPatterns = [
        /^(?:continue|save\\s*(?:&|and)\\s*continue)$/i,
        /^(?:next|next\\s+step|continue\\s+to\\s+next\\s+step)$/i,
    ];
    const nextBlockPatterns = [
        /\\b(?:submit|send|review|finish|apply|sign\\s*in|log\\s*in|register|create\\s*account)\\b/i,
        /\\b(?:linkedin|indeed|google|facebook|apple|back|previous|cancel|cookie)\\b/i,
    ];

    const controls = Array.from(document.querySelectorAll("{_JS_CONTROL_SELECTOR}")).filter((el) => {{
        if (el.closest("{_JS_CHROME_IGNORE_SELECTOR}, [role='search']")) return false;
        return isVisible(el);
    }});

    if (hasVisibleSubmitStop(controls)) return null;

    const candidates = [];
    for (const el of controls) {{
        if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;
        const raw = normText(el);
        if (!raw || nextBlockPatterns.some((re) => re.test(raw))) continue;
        if (!nextAllowPatterns.some((re) => re.test(raw))) continue;
        const autoId = el.getAttribute("data-automation-id") || "";
        const priority = autoId === "pageFooterNextButton" || autoId === "bottom-navigation-next-button" ? 0 : 1;
        candidates.push({{ el, priority }});
    }}
    if (!candidates.length) return null;
    candidates.sort((a, b) => a.priority - b.priority);
    return candidates[0].el;
}}"""

IS_BUSY_JS = f"""() => {{
{_JS_IS_VISIBLE}
    const spinners = document.querySelectorAll(
        "[data-automation-id='loadingSpinner'], [role='progressbar'], [aria-busy='true']"
    );
    return Array.from(spinners).some(isVisible);
}}"""

EXTRACT_FIELDS_JS = f"""() => {{
    {_JS_CLEAN}
{_JS_IS_VISIBLE}
{_JS_IS_ACTIVE_FILE_PARENT}
{_JS_QUERY_DEEP}
    const rootOf = (el) => {{
        const r = el && el.getRootNode ? el.getRootNode() : document;
        return r && typeof r.querySelector === "function" ? r : document;
    }};
    const byIdInRoot = (el, id) => {{
        if (!id) return null;
        const r = rootOf(el);
        return (typeof r.getElementById === "function" ? r.getElementById(id) : null)
            || document.getElementById(id);
    }};
    const detectSectionTag = (el) => {{
        const explicit = el.closest("[data-section-kind]");
        if (explicit) {{
            const k = clean(explicit.getAttribute("data-section-kind"));
            const idx = clean(explicit.getAttribute("data-section-index")) || "0";
            if (k) return `${{k}}_${{idx}}`;
        }}
        const block = el.closest(
            "[data-automation-id*='workExperience' i], [data-automation-id*='education' i], "
            + "[class*='work-experience' i], [class*='education-item' i], fieldset, section"
        );
        if (!block) return "";
        const hint = clean(
            (block.getAttribute("data-automation-id") || "")
            + " "
            + (block.getAttribute("aria-label") || "")
            + " "
            + (block.querySelector("legend, h2, h3, h4")?.innerText || "")
        ).toLowerCase();
        let kind = "";
        if (/work\\s*experience|employment\\s*history|workexperience/.test(hint)) {{
            kind = "work_experience";
        }} else if (/\\beducation\\b/.test(hint)) {{
            kind = "education";
        }}
        if (!kind) return "";
        const numMatch = hint.match(/(\\d+)\\s*$/);
        if (numMatch) return `${{kind}}_${{Math.max(0, parseInt(numMatch[1], 10) - 1)}}`;
        const parent = block.parentElement;
        if (parent) {{
            const siblings = Array.from(parent.children).filter((c) => c.tagName === block.tagName);
            const pos = siblings.indexOf(block);
            if (pos >= 0 && siblings.length > 1) return `${{kind}}_${{pos}}`;
        }}
        return `${{kind}}_0`;
    }};
    const isIgnoredContainer = (el, allowFormSearch = false) => {{
        if (el.closest(
            "{_JS_CHROME_IGNORE_SELECTOR}, [class*='cookie-banner' i], "
            + "[data-automation-id='signInContent'], [data-automation-id='createAccountForm']"
        )) return true;
        const searchRoot = el.closest("[role='search']");
        if (!searchRoot) return false;
        if (!allowFormSearch) return true;
        return !el.closest("form") || searchRoot.matches("form");
    }};
    const isHumanNameAttr = (name) => {{
        if (!name || name.length > 64) return false;
        if (/^[0-9a-f-]{{16,}}$/i.test(name)) return false;
        if (/^[A-Za-z0-9]{{8,}}$/.test(name) && /[0-9]/.test(name) && /[A-Z]/.test(name) && /[a-z]/.test(name)) {{
            return false;
        }}
        return true;
    }};

    const readAriaLabelledBy = (el) => {{
        const labelledBy = el.getAttribute("aria-labelledby");
        if (!labelledBy) return "";
        return clean(
            labelledBy
                .split(/\\s+/)
                .filter((id) => id && id !== el.id)
                .map((id) => byIdInRoot(el, id)?.innerText || "")
                .join(" ")
        );
    }};

    const hasOtherControls = (container, el) => {{
        const elType = (el.getAttribute("type") || "").toLowerCase();
        const elName = elType === "radio" ? (el.name || "") : "";
        const isRg = el.getAttribute("role") === "radiogroup";
        for (const other of container.querySelectorAll('input, textarea, select, [role="radiogroup"]')) {{
            if (other === el || el.contains(other) || other.contains(el)) continue;
            const oType = (other.getAttribute("type") || "").toLowerCase();
            if (oType === "hidden") continue;
            if (elType === "radio" && elName && oType === "radio" && other.name === elName) continue;
            if (isRg && oType === "radio" && el.contains(other)) continue;
            return true;
        }}
        return false;
    }};

    const isRadioOptionHeading = (heading, el, rg) => {{
        if (heading.contains(el) || el.contains(heading)) return true;
        if (heading.closest('[role="radio"]')) return true;
        if (heading.querySelector('input[type="radio"], [role="radio"]')) return true;
        if (rg && rg.contains(heading)) return true;
        if (heading.tagName === "LABEL") {{
            const forId = heading.getAttribute("for");
            if (forId) {{
                const target = document.getElementById(forId);
                if (target && target !== rg) return true;
            }}
        }}
        const closestLbl = heading.closest("label");
        if (closestLbl && closestLbl.querySelector('input[type="radio"], [role="radio"]')) return true;
        return false;
    }};

    const resolveGroupQuestion = (el, optionTexts = null) => {{
        const fieldset = el.closest("fieldset");
        if (fieldset) {{
            const legend = fieldset.querySelector("legend");
            if (legend && clean(legend.innerText)) return clean(legend.innerText);
            const fsAria = clean(fieldset.getAttribute("aria-label")) || readAriaLabelledBy(fieldset);
            if (fsAria) return fsAria;
        }}
        const rg = el.getAttribute("role") === "radiogroup" ? el : el.closest('[role="radiogroup"]');
        if (rg) {{
            const rgAria = clean(rg.getAttribute("aria-label")) || readAriaLabelledBy(rg);
            if (rgAria) return rgAria;
        }}
        const elType = (el.getAttribute("type") || "").toLowerCase();
        const radioName = elType === "radio" ? (el.name || "") : "";
        const groupSize = radioName
            ? document.querySelectorAll(`input[type="radio"][name="${{CSS.escape(radioName)}}"]`).length
            : 0;
        let node = el.parentElement;
        for (let depth = 0; node && depth < 6; depth++, node = node.parentElement) {{
            if (node === document.body || node === document.documentElement) break;
            if (hasOtherControls(node, el)) break;
            if (groupSize > 1) {{
                const inNode = node.querySelectorAll(`input[type="radio"][name="${{CSS.escape(radioName)}}"]`).length;
                if (inNode < groupSize) continue;
            }}
            const headings = node.querySelectorAll(
                "legend, label, h1, h2, h3, h4, p, [class*='label'], [class*='question']"
            );
            for (const heading of headings) {{
                if (isRadioOptionHeading(heading, el, rg)) continue;
                const txt = clean(heading.innerText);
                if (optionTexts && optionTexts.has(txt.toLowerCase())) continue;
                if (txt.length >= 3 && txt.length <= 240) return txt;
            }}
        }}
        return "";
    }};

    const resolveOptionLabel = (radio) => {{
        if (radio.id) {{
            const forLabel = document.querySelector(`label[for="${{CSS.escape(radio.id)}}"]`);
            const forTxt = forLabel ? clean(forLabel.innerText || forLabel.textContent) : "";
            if (forTxt) return forTxt;
        }}
        const wrapped = radio.closest("label");
        const wrappedTxt = wrapped ? clean(wrapped.innerText || wrapped.textContent) : "";
        if (wrappedTxt) return wrappedTxt;
        const aria = clean(radio.getAttribute("aria-label"));
        if (aria) return aria;
        const labelledBy = readAriaLabelledBy(radio);
        if (labelledBy) return labelledBy;
        return clean(radio.value);
    }};

    const resolveLabel = (el) => {{
        if (el.id) {{
            const forLabel = rootOf(el).querySelector(`label[for="${{CSS.escape(el.id)}}"]`)
                || document.querySelector(`label[for="${{CSS.escape(el.id)}}"]`);
            if (forLabel && clean(forLabel.innerText)) return clean(forLabel.innerText);
        }}
        const wrapped = el.closest("label");
        if (wrapped && clean(wrapped.innerText)) return clean(wrapped.innerText);
        const aria = el.getAttribute("aria-label");
        if (clean(aria)) return clean(aria);
        const labelledBy = readAriaLabelledBy(el);
        if (labelledBy) return labelledBy;
        const placeholder = clean(el.getAttribute("placeholder"));
        const isGenericPlaceholder = (p) =>
            /^(?:search(?:\\s*(?:\\.\\.\\.|…))?|type\\s+to\\s+search|start\\s+typing(?:\\s*(?:\\.\\.\\.|…))?|select(?:\\s+one|\\s+an?\\s+option|\\s*(?:\\.\\.\\.|…))?)$/i.test(p);
        if (placeholder && !isGenericPlaceholder(placeholder)) return placeholder;
        const grouped = resolveGroupQuestion(el);
        if (grouped) return grouped;
        const rawName = clean(el.getAttribute("name"));
        return isHumanNameAttr(rawName) ? rawName : placeholder;
    }};

    const genericFilePatterns = [
        /^(?:file|files|select\\s+files?|choose\\s+files?)$/i,
        /^(?:upload(?:\\s+files?)?|browse(?:\\s+files?)?|drop\\s+files?(?:\\s+here)?|attach(?:\\s+files?)?)$/i,
    ];

    const isGenericFileLabel = (txt) => {{
        const norm = clean(txt).normalize("NFKD").replace(/[\\u0300-\\u036f]/g, "");
        if (!norm) return true;
        if (genericFilePatterns.some((re) => re.test(norm))) return true;
        return /\\b(?:drop|drag|select|choose|upload|attach|browse)\\b/i.test(norm)
            && (
                /\\b(?:or\\s+(?:select|drop|drag|browse|choose|upload)|files?|here|click|computer|device)\\b/i.test(norm)
                || /\\.(?:pdf|docx?|rtf|txt)\\b/i.test(norm)
            );
    }};

    const classifyFileContext = (txt) => {{
        const norm = (txt || "")
            .normalize("NFKD")
            .replace(/[\\u0300-\\u036f]/g, "")
            .replace(/[_-]+/g, " ");
        if (/\\bcover\\s*letter\\b/i.test(norm)) return "Cover Letter";
        if (/\\bautofill\\s+with\\s+resume\\b/i.test(norm)) return "Autofill with Resume";
        if (/\\b(?:resume|cv|curriculum\\s+vitae)\\b/i.test(norm)) return "Resume";
        if (/\\btranscript\\b/i.test(norm)) return "Transcript";
        if (/\\b(?:portfolio|work\\s+sample|writing\\s+sample)\\b/i.test(norm)) return "Portfolio";
        return "";
    }};

    const classifyFileAttrs = (el) => {{
        const candidates = [el, el.closest("label")].filter(Boolean);
        for (const node of candidates) {{
            const attrText = [
                node.getAttribute("data-testid"),
                node.getAttribute("data-automation-id"),
                node.getAttribute("aria-label"),
                node.id,
                node.getAttribute("name"),
            ].filter(Boolean).join(" ");
            const kind = classifyFileContext(attrText);
            if (kind) return kind;
        }}
        return "";
    }};

    const resolveFileLabel = (el, totalFileInputs) => {{
        const direct = resolveLabel(el);
        const directKind = classifyFileContext(direct);
        if (directKind) return directKind;
        const attrKind = classifyFileAttrs(el);
        if (attrKind) return attrKind;
        let node = el.parentElement;
        for (let depth = 0; node && depth < 8; depth++, node = node.parentElement) {{
            if (node.querySelectorAll('input[type="file"]').length > 1) break;
            const kind = classifyFileContext(clean(node.innerText));
            if (kind) return kind;
        }}
        if (direct && !isGenericFileLabel(direct)) return direct;
        if (totalFileInputs === 1) {{
            for (const heading of document.querySelectorAll("h1, h2, h3")) {{
                if (!isVisible(heading)) continue;
                const kind = classifyFileContext(clean(heading.innerText));
                if (kind) return kind;
            }}
            return "Resume";
        }}
        return direct || "Upload File";
    }};

    const hasAssociatedVisibleLabel = (el) => {{
        if (!el.id) return false;
        const lbl = document.querySelector(`label[for="${{CSS.escape(el.id)}}"]`);
        return Boolean(lbl && isVisible(lbl));
    }};

    const isActiveFileInput = (el) => {{
        if (!hasVisibleParents(el)) return false;
        if (hasAssociatedVisibleLabel(el)) return true;
        const parentRect = el.parentElement?.getBoundingClientRect();
        return Boolean(parentRect && parentRect.width > 0 && parentRect.height > 0);
    }};

    const siteSearchRe = new RegExp(
        "^(?:search(?:\\\\s+(?:jobs?|roles?|positions?|openings?|careers?|site|keywords?|all|here))?"
        + "|find\\\\s+jobs?|job\\\\s+search|keyword\\\\s+search)$",
        "i"
    );
    const isSiteSearchInput = (el) => {{
        const required = Boolean(el.required || el.getAttribute("aria-required") === "true");
        if (required) return false;
        const lbl = resolveLabel(el);
        if (!lbl) return true;
        return siteSearchRe.test(lbl);
    }};

    const controls = queryAllDeep("input, textarea, select").filter((el) => {{
        const type = (el.getAttribute("type") || "").toLowerCase();
        if (isIgnoredContainer(el, type === "search" || el.getAttribute("role") === "combobox")) return false;
        if (["hidden", "password", "submit", "button", "reset", "image"].includes(type)) return false;
        if (type === "file") return isActiveFileInput(el);
        if (type === "radio" || type === "checkbox") {{
            return (
                isVisible(el)
                || isVisible(el.closest("label"))
                || hasAssociatedVisibleLabel(el)
                || isVisible(el.parentElement)
            );
        }}
        if (!isVisible(el)) return false;
        if (type === "search" && isSiteSearchInput(el)) return false;
        return true;
    }});

    const seenRadioGroups = new Set();
    const extractedNativeRadioNodes = new Set();
    const fields = [];
    const allFileInputs = queryAllDeep('input[type="file"]');
    const docTagCache = new Map();
    const docNthSelector = (tag, el) => {{
        if (!docTagCache.has(tag)) docTagCache.set(tag, queryAllDeep(tag));
        const pos = docTagCache.get(tag).indexOf(el);
        return pos >= 0 ? `${{tag}} >> nth=${{pos}}` : tag;
    }};

    controls.forEach((el) => {{
        const tag = el.tagName.toLowerCase();
        const type = (el.getAttribute("type") || "text").toLowerCase();

        if (type === "radio" && !el.name) {{
            const parentRg = el.closest('[role="radiogroup"]');
            if (parentRg && Array.from(parentRg.querySelectorAll('[role="radio"]')).some(isVisible)) return;
        }}

        if (type === "radio" && el.name) {{
            if (seenRadioGroups.has(el.name)) return;
            seenRadioGroups.add(el.name);
        }}

        let selector;
        if (type === "file") {{
            const fileDocIdx = allFileInputs.indexOf(el);
            const uniqueAttrSelector = (attr) => {{
                const val = el.getAttribute(attr);
                if (!val) return "";
                const sel = `input[type="file"][${{attr}}="${{CSS.escape(val)}}"]`;
                return document.querySelectorAll(sel).length === 1 ? sel : "";
            }};
            selector = el.id
                ? `#${{CSS.escape(el.id)}}`
                : el.name
                    ? `input[type="file"][name="${{CSS.escape(el.name)}}"]`
                    : uniqueAttrSelector("data-testid")
                        || uniqueAttrSelector("data-automation-id")
                        || `input[type="file"] >> nth=${{fileDocIdx >= 0 ? fileDocIdx : 0}}`;
        }} else {{
            selector = el.id
                ? `#${{CSS.escape(el.id)}}`
                : el.name
                    ? `${{tag}}[name="${{CSS.escape(el.name)}}"]`
                    : docNthSelector(tag, el);
        }}

        const field_type = tag === "textarea"
            ? "textarea"
            : tag === "select"
                ? "select"
                : ["radio", "checkbox", "file", "date"].includes(type) ? type : "text";

        let label = type === "file" ? resolveFileLabel(el, allFileInputs.length) : resolveLabel(el);
        let options = [];
        let current_value = "";
        let groupRequired = false;

        if (tag === "select") {{
            options = Array.from(el.options)
                .map((opt) => clean(opt.textContent))
                .filter((txt) => txt.length > 0);
            const selectedOpt = el.selectedOptions && el.selectedOptions[0];
            const selectedVal = clean(el.value);
            const selectedTxt = selectedOpt ? clean(selectedOpt.textContent) : "";
            current_value = selectedVal ? (selectedTxt || selectedVal) : "";
        }} else if (type === "radio" && el.name) {{
            const group = Array.from(
                document.querySelectorAll(`input[type="radio"][name="${{CSS.escape(el.name)}}"]`)
            );
            group.forEach((radio) => extractedNativeRadioNodes.add(radio));
            options = group
                .map((radio) => resolveOptionLabel(radio))
                .filter((txt) => txt.length > 0);
            const optionSet = new Set(options.map((txt) => txt.toLowerCase()));
            const checkedRadio = group.find((radio) => radio.checked);
            if (checkedRadio) {{
                current_value = resolveOptionLabel(checkedRadio) || "checked";
            }}
            const question = resolveGroupQuestion(el, optionSet);
            if (question) label = question;
            const groupBox = el.closest('fieldset, [role="radiogroup"]');
            groupRequired = Boolean(
                group.some((radio) => radio.required || radio.getAttribute("aria-required") === "true")
                || groupBox?.getAttribute("aria-required") === "true"
            );
        }} else if (type === "checkbox" || type === "radio") {{
            if (type === "radio") extractedNativeRadioNodes.add(el);
            current_value = el.checked ? "true" : "";
        }} else if (type === "file") {{
            current_value = el.files && el.files.length > 0 ? clean(el.files[0].name) : "";
        }} else {{
            current_value = clean(el.value);
        }}

        const required = Boolean(
            groupRequired
            || el.required
            || el.getAttribute("aria-required") === "true"
            || /\\*\\s*$|\\(required\\)|\\u2731/i.test(label)
        );
        const placeholder = clean(el.getAttribute("placeholder"));
        const is_multi_select = Boolean(
            el.multiple
            || el.getAttribute("aria-multiselectable") === "true"
            || el.getAttribute("data-multi-select") === "true"
            || /chip|tag-input|multi[-_]?select/i.test(
                `${{el.className || ""}} ${{el.getAttribute("data-automation-id") || ""}}`
            )
        );
        const section = detectSectionTag(el);
        fields.push({{
            selector, label, field_type, options, required, placeholder, current_value, section, is_multi_select
        }});
    }});

    queryAllDeep('button[aria-haspopup="listbox"]').forEach((btn, lbIdx) => {{
        if (isIgnoredContainer(btn) || !isVisible(btn)) return;
        const autoId = btn.getAttribute("data-automation-id") || "";
        if (/utility|locale|language/i.test(autoId)) return;
        const selector = btn.id
            ? `#${{CSS.escape(btn.id)}}`
            : `button[aria-haspopup="listbox"] >> nth=${{lbIdx}}`;
        const label = resolveLabel(btn);
        if (!label) return;
        const required = Boolean(btn.getAttribute("aria-required") === "true" || /\\*\\s*$/.test(label));
        const current_value = clean(btn.innerText || btn.textContent);
        const section = detectSectionTag(btn);
        fields.push({{
            selector, label, field_type: "select", options: [], required, placeholder: "",
            current_value, section, is_multi_select: false
        }});
    }});

    queryAllDeep('[role="radiogroup"]').forEach((rg, rgIdx) => {{
        if (isIgnoredContainer(rg) || !isVisible(rg)) return;
        const nativeRadios = Array.from(rg.querySelectorAll('input[type="radio"]'));
        if (nativeRadios.some((r) => extractedNativeRadioNodes.has(r))) return;
        const radios = Array.from(rg.querySelectorAll('[role="radio"]')).filter(isVisible);
        if (!radios.length) return;
        const selector = rg.id ? `#${{CSS.escape(rg.id)}}` : `[role="radiogroup"] >> nth=${{rgIdx}}`;
        const radioText = (r) => clean(r.innerText || r.getAttribute("aria-label") || readAriaLabelledBy(r));
        const options = radios.map(radioText).filter(Boolean);
        const optionSet = new Set(options.map((txt) => txt.toLowerCase()));
        const label = resolveGroupQuestion(rg, optionSet) || resolveLabel(rg);
        const checkedAria = radios.find((r) => r.getAttribute("aria-checked") === "true");
        const current_value = checkedAria ? radioText(checkedAria) || "checked" : "";
        const required = Boolean(
            rg.getAttribute("aria-required") === "true"
            || /\\*\\s*$|\\(required\\)|\\u2731/i.test(label)
        );
        const section = detectSectionTag(rg);
        fields.push({{
            selector, label, field_type: "radio", options, required, placeholder: "",
            current_value, section, is_multi_select: false
        }});
    }});

    return fields;
}}"""

READ_POSTING_JS = f"""() => {{
    {_JS_CLEAN}
{_JS_IS_VISIBLE}
    const stripHtml = (raw) => {{
        if (!raw) return "";
        const doc = new DOMParser().parseFromString(String(raw), "text/html");
        return (doc.body?.textContent || "").replace(/\\s+/g, " ").trim();
    }};
    const findJobPosting = (node) => {{
        if (!node || typeof node !== "object") return null;
        if (Array.isArray(node)) {{
            for (const item of node) {{
                const hit = findJobPosting(item);
                if (hit) return hit;
            }}
            return null;
        }}
        const t = node["@type"];
        if (t === "JobPosting" || (Array.isArray(t) && t.includes("JobPosting"))) return node;
        if (Array.isArray(node["@graph"])) return findJobPosting(node["@graph"]);
        return null;
    }};

    let ldTitle = "";
    let ldCompany = "";
    let ldLocation = "";
    let ldDesc = "";
    for (const script of document.querySelectorAll("script[type='application/ld+json']")) {{
        try {{
            const parsed = JSON.parse(script.textContent || "");
            const jp = findJobPosting(parsed);
            if (!jp) continue;
            ldTitle = clean(jp.title || "");
            const org = jp.hiringOrganization;
            if (typeof org === "string") ldCompany = clean(org);
            else if (org && typeof org === "object") ldCompany = clean(org.name || "");
            const loc = Array.isArray(jp.jobLocation) ? jp.jobLocation[0] : jp.jobLocation;
            const addr = loc && typeof loc === "object" ? loc.address : null;
            if (typeof addr === "string") {{
                ldLocation = clean(addr);
            }} else if (addr && typeof addr === "object") {{
                ldLocation = clean(
                    [addr.addressLocality, addr.addressRegion, addr.addressCountry].filter(Boolean).join(", ")
                );
            }}
            ldDesc = stripHtml(jp.description || "").slice(0, {MAX_JOB_CHARS});
            if (ldDesc) break;
        }} catch (_err) {{
            // Ignore malformed JSON-LD script blocks.
        }}
    }}

    const titleEl = document.querySelector("[data-automation-id='jobPostingHeader'], h1");
    const locEl = document.querySelector("[data-automation-id='locations']");
    const descEl = document.querySelector("[data-automation-id='jobPostingDescription'], main, article");
    const ogSite = document.querySelector("meta[property='og:site_name']")?.getAttribute("content") || "";
    const domDesc = (descEl?.innerText || document.body?.innerText || "").trim().slice(0, {MAX_JOB_CHARS});
    const description = ldDesc || domDesc;

    const hasPassword = Array.from(document.querySelectorAll("input[type='password']")).some(isVisible);
    const bodyLow = (document.body?.innerText || "").toLowerCase();
    const loginWallPhrase = new RegExp(
        "sign\\\\s+in\\\\s+to\\\\s+(?:view|continue|apply)"
        + "|log\\\\s+in\\\\s+to\\\\s+(?:view|continue)|join\\\\s+now\\\\s+to\\\\s+view"
    ).test(bodyLow);
    const login_wall = Boolean(!ldDesc && (hasPassword || loginWallPhrase) && domDesc.length < 600);

    return {{
        title: ldTitle || clean(titleEl?.innerText || document.title),
        company: ldCompany || clean(ogSite),
        location: ldLocation || clean(locEl?.innerText || ""),
        description: login_wall ? "" : description,
        login_wall,
    }};
}}"""

RADIO_META_JS = """el => {
    const forLbl = el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null;
    const labelledBy = (el.getAttribute("aria-labelledby") || "")
        .split(/\\s+/)
        .filter((id) => id && id !== el.id)
        .map((id) => {
            const node = document.getElementById(id);
            return node ? (node.innerText || node.textContent || "") : "";
        })
        .join(" ");
    const wrapped = el.closest("label");
    const lbl = (forLbl && (forLbl.innerText || forLbl.textContent))
        || (wrapped && (wrapped.innerText || wrapped.textContent))
        || el.getAttribute("aria-label")
        || labelledBy
        || "";
    return [el.id || "", (el.value || "").trim(), lbl.replace(/\\s+/g, " ").trim()];
}"""

ARIA_RADIO_LABEL_JS = """el => {
    const labelledBy = (el.getAttribute("aria-labelledby") || "")
        .split(/\\s+/)
        .filter((id) => id && id !== el.id)
        .map((id) => {
            const node = document.getElementById(id);
            return node ? (node.innerText || node.textContent || "") : "";
        })
        .join(" ");
    const text = (el.innerText || el.textContent || "").replace(/\\s+/g, " ").trim();
    const ariaLabel = (el.getAttribute("aria-label") || "").replace(/\\s+/g, " ").trim();
    const cleanLabelledBy = labelledBy.replace(/\\s+/g, " ").trim();
    return text || ariaLabel || cleanLabelledBy || "";
}"""

READ_LISTBOX_OPTIONS_JS = f"""(maxItems) => {{
{_JS_IS_VISIBLE}
    const limit = typeof maxItems === "number" && maxItems > 0 ? maxItems : 50;
    const nodes = document.querySelectorAll('[role="listbox"] [role="option"], [data-automation-id="promptOption"]');
    const seen = new Set();
    const out = [];
    for (const node of nodes) {{
        if (!isVisible(node)) continue;
        const txt = (node.innerText || node.textContent || "").replace(/\\s+/g, " ").trim();
        if (!txt || seen.has(txt)) continue;
        seen.add(txt);
        out.push(txt);
        if (out.length >= limit) break;
    }}
    return out;
}}"""


# --- Python Playwright Navigation & Control Helpers --------------------------


def is_transient_nav_error(exc: BaseException) -> bool:
    return bool(_TRANSIENT_NAV_ERROR_RE.search(str(exc)))


async def wait_for_navigation_settle(page: Page) -> None:
    if hasattr(page, "wait_for_load_state"):
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass
    try:
        await page.wait_for_timeout(300)
    except Exception:
        pass


async def wait_for_network_idle(page: Page, timeout: int = 5000) -> None:
    try:
        await page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        pass


async def safe_evaluate(
    page: Page,
    expression: str,
    arg: Any = _UNSET,
    *,
    handle: bool = False,
    retries: int = 6,
) -> Any:
    """Run `page.evaluate` (or `evaluate_handle`) with retries if mid-flight navigation destroys the JS context."""
    fn = page.evaluate_handle if handle else page.evaluate
    for attempt in range(retries):
        try:
            if arg is _UNSET:
                return await fn(expression)
            return await fn(expression, arg)
        except Exception as exc:
            if attempt + 1 >= retries or not is_transient_nav_error(exc):
                raise
            await wait_for_navigation_settle(page)
    raise RuntimeError("Unreachable")


def has_application_form(fields: list[FormField]) -> bool:
    """Return True when extracted controls look like a real job application form or autofill step."""
    if any(f.field_type == "file" for f in fields):
        return True
    return sum(1 for f in fields if _FORM_SIGNAL_RE.search(f.label)) >= 2


def target_aliases(value: str) -> tuple[str, ...]:
    """Expand region codes/names (e.g. 'ON' <-> 'Ontario', 'CA' <-> 'Canada') into normalized match targets."""
    raw = value.strip()
    candidates: list[str] = [raw]
    for alias in (*subdivision_aliases(raw), *country_aliases(raw)):
        if alias not in candidates:
            candidates.append(alias)
    out: list[str] = []
    for item in candidates:
        norm = normalize_text(strip_accents(item))
        if norm and norm not in out:
            out.append(norm)
    return tuple(out)


async def check_or_click_label(page: Page, locator: Any, el_id: str, *, checked: bool = True) -> None:
    """Toggle a native radio/checkbox, falling back to its `<label for='...'>` when hidden at 0x0."""
    try:
        await (locator.check(force=True) if checked else locator.uncheck(force=True))
    except Exception:
        if el_id:
            await page.locator(f"label[for={json.dumps(el_id)}]").first.click()
        else:
            raise
