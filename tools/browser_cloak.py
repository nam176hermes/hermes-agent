#!/usr/bin/env python3
"""
CloakBrowser stealth browser tool — drop-in Playwright replacement with
Chromium source-level anti-detection patches.

When ``CLOAKBROWSER_ENABLED=true``, the browser_stealth_* tools route
through CloakBrowser's stealth Chromium binary (57 C++ patches) instead
of standard Playwright Chromium. No JavaScript injection, no config hacks.

Setup::
    pip install cloakbrowser[geoip]
    python -m cloakbrowser install  # one-time binary download (~200MB)

Then set ``CLOAKBROWSER_ENABLED=true`` in ``~/.hermes/.env``.

Features:
  - 49 source-level C++ patches (canvas, WebGL, audio, fonts, GPU, WebRTC)
  - reCAPTCHA v3 score 0.9 (human-level)
  - Cloudflare Turnstile passes
  - humanize=True for real mouse/keyboard/scroll behavior
  - Persistent browser profiles (cookies, localStorage survive)
  - Auto-updating binary
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Dict, Optional

from tools.registry import tool_error

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

_SNAPSHOT_MAX_CHARS = 80_000

# Block detection patterns — common anti-bot page signatures
_BLOCK_PATTERNS: Dict[str, str] = {
    "cloudflare": "checking your browser|just a moment|cf-browser-verification|cf-challenge",
    "recaptcha": "recaptcha|g-recaptcha|i'm not a robot",
    "datadome": "datadome|ddos-guard|ddos protection",
    "perimeterx": "perimeterx|px-captcha|human challenge",
    "generic": "access denied|blocked|your request has been blocked|403 forbidden|please enable javascript",
    "shield": "shieldsquare|incapsula|imperva|distil",
}


def is_cloakbrowser_available() -> bool:
    """True when CloakBrowser is installed and usable (binary downloaded)."""
    return _check_installed()


def detect_anti_bot_block(page_content: str, page_title: str = "") -> Optional[str]:
    """Check if page content matches known anti-bot block patterns.

    Returns the blocker name (e.g., 'cloudflare', 'datadome') or None.
    """
    import re

    combined = (page_title + " " + page_content).lower()
    for name, pattern in _BLOCK_PATTERNS.items():
        if re.search(pattern, combined, re.IGNORECASE):
            return name
    return None


def is_cloakbrowser_mode() -> bool:
    """True when CloakBrowser is enabled via env var."""
    # BROWSER_CDP_URL takes priority (user connected to real browser)
    if os.getenv("BROWSER_CDP_URL", "").strip():
        return False
    return os.getenv("CLOAKBROWSER_ENABLED", "").lower() in {"1", "true", "yes"}


def _check_installed() -> bool:
    """Check if the CloakBrowser binary is downloaded."""
    try:
        from cloakbrowser import binary_info
        info = binary_info()
        return info.get("installed", False)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Browser lifecycle (singleton per process)
# ---------------------------------------------------------------------------

_browser = None
_browser_lock = threading.Lock()
_profile_dir: Optional[str] = None
_session_tab: Dict[str, Dict[str, Any]] = {}  # task_id → {page, context}


def _get_browser():
    """Get or create the singleton CloakBrowser instance."""
    global _browser
    if _browser is not None:
        return _browser

    with _browser_lock:
        if _browser is not None:
            return _browser

        if not _check_installed():
            raise RuntimeError(
                "CloakBrowser binary not installed. Run: python -m cloakbrowser install"
            )

        from cloakbrowser import launch

        headless = os.getenv("CLOAKBROWSER_HEADLESS", "true").lower() != "false"
        humanize = os.getenv("CLOAKBROWSER_HUMANIZE", "true").lower() != "false"
        proxy = os.getenv("CLOAKBROWSER_PROXY", "").strip() or None

        kwargs: Dict[str, Any] = {
            "headless": headless,
            "humanize": humanize,
        }
        if proxy:
            kwargs["proxy"] = proxy
            if os.getenv("CLOAKBROWSER_GEOIP", "").lower() in {"1", "true", "yes"}:
                kwargs["geoip"] = True

        logger.info("Launching CloakBrowser (headless=%s, humanize=%s)", headless, humanize)
        _browser = launch(**kwargs)
        return _browser


def cloakbrowser_close(task_id: Optional[str] = None) -> str:
    """Close the stealth browser or a specific session."""
    global _browser
    try:
        if task_id:
            with _browser_lock:
                session = _session_tab.pop(task_id, None)
                if session and session.get("context"):
                    try:
                        session["context"].close()
                    except Exception:
                        pass
            return json.dumps({"success": True, "closed": task_id})
        else:
            with _browser_lock:
                for sid in list(_session_tab.keys()):
                    try:
                        _session_tab[sid]["context"].close()
                    except Exception:
                        pass
                _session_tab.clear()
                if _browser:
                    _browser.close()
                    _browser = None
            return json.dumps({"success": True, "closed": "all"})
    except Exception as e:
        return tool_error(str(e), success=False)


# ---------------------------------------------------------------------------
# Session management (per task_id)
# ---------------------------------------------------------------------------


def _get_page(task_id: Optional[str] = None) -> Any:
    """Get or create a page for the given task_id."""
    tid = task_id or "default"

    if tid in _session_tab and _session_tab[tid].get("page"):
        return _session_tab[tid]["page"]

    browser = _get_browser()

    # Use persistent context for cookie/storage persistence
    use_persistent = os.getenv("CLOAKBROWSER_PERSISTENT", "").lower() in {"1", "true", "yes"}
    if use_persistent:
        from cloakbrowser import launch_persistent_context
        global _profile_dir
        if _profile_dir is None:
            _profile_dir = os.path.join(
                os.path.expanduser("~/.hermes/cloak-profiles"),
                f"session_{tid}",
            )
        ctx = launch_persistent_context(
            _profile_dir,
            headless=os.getenv("CLOAKBROWSER_HEADLESS", "true").lower() != "false",
            humanize=os.getenv("CLOAKBROWSER_HUMANIZE", "true").lower() != "false",
        )
    else:
        ctx = browser.new_context()

    page = ctx.new_page()
    _session_tab[tid] = {"context": ctx, "page": page}
    return page


# ---------------------------------------------------------------------------
# Tool implementations — same naming convention as browser_tool.py
# ---------------------------------------------------------------------------


def browser_stealth_navigate(url: str, task_id: Optional[str] = None) -> str:
    """Navigate to a URL using CloakBrowser's stealth Chromium."""
    try:
        if not is_cloakbrowser_mode():
            return tool_error(
                "CloakBrowser not enabled. Set CLOAKBROWSER_ENABLED=true in ~/.hermes/.env",
                success=False,
            )

        page = _get_page(task_id)
        page.goto(url, timeout=30000, wait_until="domcontentloaded")

        title = page.title()
        current_url = page.url

        # Take a compact snapshot
        snapshot = _take_snapshot(page)
        result = {
            "success": True,
            "url": current_url,
            "title": title,
            "snapshot": snapshot["snapshot"],
            "element_count": snapshot["element_count"],
            "stealth": True,
        }
        return json.dumps(result)
    except Exception as e:
        return tool_error(str(e), success=False)


def browser_stealth_snapshot(
    full: bool = False,
    task_id: Optional[str] = None,
) -> str:
    """Get accessibility tree snapshot from CloakBrowser."""
    try:
        if not is_cloakbrowser_mode():
            return tool_error("CloakBrowser not enabled.", success=False)

        tid = task_id or "default"
        if tid not in _session_tab or not _session_tab[tid].get("page"):
            return tool_error("No browser session. Call browser_stealth_navigate first.", success=False)

        page = _session_tab[tid]["page"]
        snapshot = _take_snapshot(page, full=full)
        return json.dumps({"success": True, **snapshot, "stealth": True})
    except Exception as e:
        return tool_error(str(e), success=False)


def browser_stealth_click(ref: str, task_id: Optional[str] = None) -> str:
    """Click an element by accessibility ref using CloakBrowser."""
    try:
        if not is_cloakbrowser_mode():
            return tool_error("CloakBrowser not enabled.", success=False)

        tid = task_id or "default"
        if tid not in _session_tab or not _session_tab[tid].get("page"):
            return tool_error("No browser session.", success=False)

        page = _session_tab[tid]["page"]
        ref_clean = ref.lstrip("@")

        # Use aria snapshot ref to locate element
        element = page.locator(f"[data-hermes-ref='{ref_clean}']")
        if not element.count():
            # Fallback: try clicking by aria snapshot text
            element = page.locator(f"aria-ref={ref_clean}")
        if not element.count():
            # Last fallback: try generic selector from snapshot
            element = page.locator(f"[ref='{ref_clean}']")

        element.click(timeout=10000)
        page.wait_for_load_state("domcontentloaded", timeout=5000)

        return json.dumps({
            "success": True,
            "clicked": ref_clean,
            "url": page.url,
            "stealth": True,
        })
    except Exception as e:
        return tool_error(str(e), success=False)


def browser_stealth_type(
    ref: str,
    text: str,
    task_id: Optional[str] = None,
) -> str:
    """Type text into an element using CloakBrowser."""
    try:
        if not is_cloakbrowser_mode():
            return tool_error("CloakBrowser not enabled.", success=False)

        tid = task_id or "default"
        if tid not in _session_tab or not _session_tab[tid].get("page"):
            return tool_error("No browser session.", success=False)

        page = _session_tab[tid]["page"]
        ref_clean = ref.lstrip("@")

        element = page.locator(f"[data-hermes-ref='{ref_clean}']")
        if not element.count():
            element = page.locator(f"[ref='{ref_clean}']")

        element.fill(text, timeout=10000)

        return json.dumps({
            "success": True,
            "typed": text,
            "element": ref_clean,
            "stealth": True,
        })
    except Exception as e:
        return tool_error(str(e), success=False)


def browser_stealth_scroll(
    direction: str,
    task_id: Optional[str] = None,
) -> str:
    """Scroll the page using CloakBrowser."""
    try:
        if not is_cloakbrowser_mode():
            return tool_error("CloakBrowser not enabled.", success=False)

        tid = task_id or "default"
        if tid not in _session_tab or not _session_tab[tid].get("page"):
            return tool_error("No browser session.", success=False)

        page = _session_tab[tid]["page"]
        if direction == "down":
            page.evaluate("window.scrollBy(0, window.innerHeight)")
        elif direction == "up":
            page.evaluate("window.scrollBy(0, -window.innerHeight)")

        return json.dumps({"success": True, "scrolled": direction, "stealth": True})
    except Exception as e:
        return tool_error(str(e), success=False)


def browser_stealth_back(task_id: Optional[str] = None) -> str:
    """Navigate back in CloakBrowser."""
    try:
        if not is_cloakbrowser_mode():
            return tool_error("CloakBrowser not enabled.", success=False)

        tid = task_id or "default"
        if tid not in _session_tab or not _session_tab[tid].get("page"):
            return tool_error("No browser session.", success=False)

        page = _session_tab[tid]["page"]
        page.go_back()
        return json.dumps({"success": True, "url": page.url, "stealth": True})
    except Exception as e:
        return tool_error(str(e), success=False)


def browser_stealth_screenshot(
    task_id: Optional[str] = None,
    full_page: bool = False,
) -> str:
    """Take a screenshot using CloakBrowser."""
    try:
        if not is_cloakbrowser_mode():
            return tool_error("CloakBrowser not enabled.", success=False)

        tid = task_id or "default"
        if tid not in _session_tab or not _session_tab[tid].get("page"):
            return tool_error("No browser session.", success=False)

        page = _session_tab[tid]["page"]
        import base64
        import tempfile

        screenshot_bytes = page.screenshot(full_page=full_page)
        # Save to temp file and return path
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            f.write(screenshot_bytes)
            path = f.name

        return json.dumps({
            "success": True,
            "screenshot_path": path,
            "stealth": True,
        })
    except Exception as e:
        return tool_error(str(e), success=False)


def browser_stealth_console(
    task_id: Optional[str] = None,
    clear: bool = False,
) -> str:
    """Get browser console messages from CloakBrowser."""
    try:
        if not is_cloakbrowser_mode():
            return tool_error("CloakBrowser not enabled.", success=False)

        tid = task_id or "default"
        if tid not in _session_tab or not _session_tab[tid].get("page"):
            return tool_error("No browser session.", success=False)

        page = _session_tab[tid]["page"]

        # Playwright doesn't auto-capture console — we'd need to set up listeners.
        # For now, return a helpful message.
        return json.dumps({
            "success": True,
            "messages": [],
            "note": "Console capture requires page.on('console') setup. Use browser_stealth_evaluate for JS execution.",
            "stealth": True,
        })
    except Exception as e:
        return tool_error(str(e), success=False)


def browser_stealth_evaluate(
    expression: str,
    task_id: Optional[str] = None,
) -> str:
    """Evaluate JavaScript in the CloakBrowser page."""
    try:
        if not is_cloakbrowser_mode():
            return tool_error("CloakBrowser not enabled.", success=False)

        tid = task_id or "default"
        if tid not in _session_tab or not _session_tab[tid].get("page"):
            return tool_error("No browser session.", success=False)

        page = _session_tab[tid]["page"]
        result = page.evaluate(expression)
        return json.dumps({
            "success": True,
            "result": str(result)[:5000],
            "stealth": True,
        })
    except Exception as e:
        return tool_error(str(e), success=False)


# ---------------------------------------------------------------------------
# Auto block detection & retry
# ---------------------------------------------------------------------------


def browser_stealth_retry_if_blocked(
    previous_navigate_result: str,
    original_url: str = "",
    task_id: Optional[str] = None,
) -> str:
    """Detect anti-bot blocks and auto-retry with stealth browser.

    Call this when browser_navigate returns a page that looks blocked
    (Cloudflare, DataDome, reCAPTCHA, etc.). If a block is detected and
    CloakBrowser is installed, retries the URL with stealth Chromium.
    """
    if not is_cloakbrowser_available():
        return tool_error(
            "CloakBrowser binary not installed. Run: pip install cloakbrowser && python -m cloakbrowser install",
            success=False,
        )

    # Parse the previous result
    try:
        prev = json.loads(previous_navigate_result)
    except json.JSONDecodeError:
        prev = {}

    prev_snapshot = prev.get("snapshot", "")
    prev_title = prev.get("title", "")
    prev_url = prev.get("url", "")

    # Detect block
    blocked_by = detect_anti_bot_block(prev_snapshot, prev_title)
    if not blocked_by:
        # Only flag as block if result is truly empty/minimal AND not a clean success
        was_success = prev.get("success") is True
        has_error = bool(prev.get("error"))
        content_len = len(prev_snapshot) + len(prev_title)
        if content_len < 40 and not (was_success and not has_error):
            blocked_by = "generic"
        else:
            return json.dumps({
                "success": True,
                "block_detected": False,
                "message": "No anti-bot block detected in previous result. Original result was fine.",
                "original_url": prev_url,
            })

    # Block detected — retry target URL
    target_url = original_url or prev_url
    if not target_url:
        return tool_error("No URL to retry. Provide original_url parameter.", success=False)

    # Temporarily enable stealth mode if not already
    was_enabled = is_cloakbrowser_mode()
    if not was_enabled:
        os.environ["CLOAKBROWSER_ENABLED"] = "true"

    try:
        result = json.loads(browser_stealth_navigate(target_url, task_id=task_id))
        result["block_detected"] = True
        result["blocked_by"] = blocked_by
        result["auto_retry"] = True
        result["original_result_was_blocked"] = True
        return json.dumps(result)
    except Exception as e:
        return tool_error(f"Stealth retry failed: {e}", success=False)
    finally:
        if not was_enabled:
            os.environ.pop("CLOAKBROWSER_ENABLED", None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _take_snapshot(page, full: bool = False) -> Dict[str, Any]:
    """Extract a text snapshot from the page using DOM walk + accessibility fallback."""
    try:
        # Try accessibility tree first
        if hasattr(page, 'accessibility') and page.accessibility:
            snapshot = page.accessibility.snapshot()
            if snapshot:
                return _format_accessibility_snapshot(snapshot, full)

        # Fallback: DOM-based snapshot via evaluate
        return _dom_snapshot(page, full)
    except Exception as e:
        logger.debug("Snapshot failed, trying DOM fallback: %s", e)
        try:
            return _dom_snapshot(page, full)
        except Exception as e2:
            return {"snapshot": f"(snapshot error: {e2})", "element_count": 0}


def _dom_snapshot(page, full: bool = False) -> Dict[str, Any]:
    """Walk the live DOM to produce a text snapshot with @eN refs."""
    result = page.evaluate("""(full_mode) => {
            const lines = [];
            let refCount = 0;
            const maxElements = full_mode ? 500 : 100;
            
            function walk(node, depth) {
                if (refCount >= maxElements) return;
                if (node.nodeType === 3) { // Text node
                    const text = node.textContent.trim();
                    if (text && depth < 15) {
                        refCount++;
                        lines.push('  '.repeat(depth) + '[@e' + refCount + '] text "' + text.slice(0, 100) + '"');
                    }
                    return;
                }
                if (node.nodeType !== 1) return; // Not element
                
                const tag = node.tagName?.toLowerCase() || 'element';
                if (tag === 'script' || tag === 'style' || tag === 'noscript' || tag === 'meta' || tag === 'link') return;
                
                // Set data-hermes-ref for click targeting
                node.setAttribute('data-hermes-ref', 'e' + (refCount + 1));
                
                // Build label
                let label = tag;
                const attrs = [];
                if (node.id) attrs.push('#' + node.id);
                const ariaLabel = node.getAttribute('aria-label');
                if (ariaLabel) attrs.push('"' + ariaLabel.slice(0, 50) + '"');
                const placeholder = node.getAttribute('placeholder');
                if (placeholder) attrs.push('placeholder="' + placeholder.slice(0, 50) + '"');
                const role = node.getAttribute('role');
                if (role) attrs.push('[role=' + role + ']');
                const type = node.getAttribute('type');
                if (type) attrs.push('[type=' + type + ']');
                const name = node.getAttribute('name');
                if (name) attrs.push('[name=' + name + ']');
                
                if (attrs.length) label += ' ' + attrs.join(' ');
                
                // Get text content
                const directText = [];
                for (const child of node.childNodes) {
                    if (child.nodeType === 3) {
                        const t = child.textContent.trim();
                        if (t) directText.push(t.slice(0, 80));
                    }
                }
                if (directText.length) label += ' ' + directText.join(' ');
                
                refCount++;
                lines.push('  '.repeat(depth) + '[@e' + refCount + '] ' + label);
                
                for (const child of node.children || []) {
                    walk(child, depth + 1);
                }
            }
            
            walk(document.body || document.documentElement, 0);
            return { snapshot: lines.join('\\n'), count: refCount };
        }
    """, full)

    text = result.get("snapshot", "")
    count = result.get("count", 0)

    if len(text) > _SNAPSHOT_MAX_CHARS:
        text = text[:_SNAPSHOT_MAX_CHARS] + "\n... (truncated)"

    return {"snapshot": text, "element_count": count}


def _format_accessibility_snapshot(snapshot, full: bool = False) -> Dict[str, Any]:
    """Format an accessibility tree into text with @eN refs."""
    lines = []
    ref_count = [0]

    def _walk(node, depth=0):
        ref_count[0] += 1
        ref_id = f"@e{ref_count[0]}"
        role = node.get("role", "unknown")
        name = node.get("name", "")
        value = node.get("value", "")

        indent = "  " * depth
        line = f"{indent}[{ref_id}] {role}"
        if name:
            line += f' "{name}"'
        if value:
            line += f" = {value}"
        lines.append(line)

        for child in node.get("children", []):
            _walk(child, depth + 1)
            if not full and ref_count[0] > 200:
                break

    _walk(snapshot)
    text = "\n".join(lines)

    if len(text) > _SNAPSHOT_MAX_CHARS:
        text = text[:_SNAPSHOT_MAX_CHARS] + "\n... (truncated)"

    return {"snapshot": text, "element_count": ref_count[0]}


# ---------------------------------------------------------------------------
# Tool registration
# ---------------------------------------------------------------------------

# Deferred import to avoid circular deps at module load
def _register():
    from tools.registry import registry

    registry.register(
        toolset="browser",
        name="browser_stealth_navigate",
        schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The URL to navigate to"},
                "task_id": {"type": "string", "description": "Optional task identifier for session isolation"},
            },
            "required": ["url"],
        },
        handler=lambda **kw: browser_stealth_navigate(**{k: v for k, v in kw.items() if v is not None}),
        description="Navigate to a URL using CloakBrowser's stealth Chromium (57 C++ anti-detection patches). Passes Cloudflare Turnstile, reCAPTCHA v3 score 0.9. Drop-in replacement for browser_navigate on anti-bot sites. Requires CLOAKBROWSER_ENABLED=true.",
    )

    registry.register(
        toolset="browser",
        name="browser_stealth_snapshot",
        schema={
            "type": "object",
            "properties": {
                "full": {"type": "boolean", "description": "If true, return complete page content. Default: compact view."},
                "task_id": {"type": "string", "description": "Optional task identifier"},
            },
        },
        handler=lambda **kw: browser_stealth_snapshot(**{k: v for k, v in kw.items() if v is not None}),
        description="Get accessibility tree snapshot from CloakBrowser page. Returns ref IDs (@e1, @e2, etc.) for clicking/typing. Requires prior browser_stealth_navigate.",
    )

    registry.register(
        toolset="browser",
        name="browser_stealth_click",
        schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "Element reference from snapshot (e.g., '@e5')"},
                "task_id": {"type": "string", "description": "Optional task identifier"},
            },
            "required": ["ref"],
        },
        handler=lambda **kw: browser_stealth_click(**{k: v for k, v in kw.items() if v is not None}),
        description="Click an element by its ref ID from the snapshot (e.g., '@e5') in CloakBrowser.",
    )

    registry.register(
        toolset="browser",
        name="browser_stealth_type",
        schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "Element reference from snapshot (e.g., '@e3')"},
                "text": {"type": "string", "description": "Text to type"},
                "task_id": {"type": "string", "description": "Optional task identifier"},
            },
            "required": ["ref", "text"],
        },
        handler=lambda **kw: browser_stealth_type(**{k: v for k, v in kw.items() if v is not None}),
        description="Type text into an element identified by its ref ID in CloakBrowser.",
    )

    registry.register(
        toolset="browser",
        name="browser_stealth_scroll",
        schema={
            "type": "object",
            "properties": {
                "direction": {"type": "string", "enum": ["up", "down"], "description": "Direction to scroll"},
                "task_id": {"type": "string", "description": "Optional task identifier"},
            },
            "required": ["direction"],
        },
        handler=lambda **kw: browser_stealth_scroll(**{k: v for k, v in kw.items() if v is not None}),
        description="Scroll the CloakBrowser page up or down.",
    )

    registry.register(
        toolset="browser",
        name="browser_stealth_back",
        schema={
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Optional task identifier"},
            },
        },
        handler=lambda **kw: browser_stealth_back(**{k: v for k, v in kw.items() if v is not None}),
        description="Navigate back to the previous page in CloakBrowser.",
    )

    registry.register(
        toolset="browser",
        name="browser_stealth_screenshot",
        schema={
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Optional task identifier"},
                "full_page": {"type": "boolean", "description": "Take full page screenshot (default: viewport only)"},
            },
        },
        handler=lambda **kw: browser_stealth_screenshot(**{k: v for k, v in kw.items() if v is not None}),
        description="Take a screenshot of the current CloakBrowser page.",
    )

    registry.register(
        toolset="browser",
        name="browser_stealth_evaluate",
        schema={
            "type": "object",
            "properties": {
                "expression": {"type": "string", "description": "JavaScript expression to evaluate"},
                "task_id": {"type": "string", "description": "Optional task identifier"},
            },
            "required": ["expression"],
        },
        handler=lambda **kw: browser_stealth_evaluate(**{k: v for k, v in kw.items() if v is not None}),
        description="Evaluate JavaScript expression in the CloakBrowser page. Use for DOM inspection, reading page state, or extracting data.",
    )

    registry.register(
        toolset="browser",
        name="browser_stealth_close",
        schema={
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "Optional task identifier"},
            },
        },
        handler=lambda **kw: cloakbrowser_close(**{k: v for k, v in kw.items() if v is not None}),
        description="Close the CloakBrowser stealth session.",
    )

    registry.register(
        toolset="browser",
        name="browser_stealth_retry_if_blocked",
        schema={
            "type": "object",
            "properties": {
                "previous_navigate_result": {
                    "type": "string",
                    "description": "The JSON output from a previous browser_navigate call that appeared blocked",
                },
                "original_url": {
                    "type": "string",
                    "description": "The original URL to retry (defaults to URL from previous result)",
                },
                "task_id": {"type": "string", "description": "Optional task identifier"},
            },
            "required": ["previous_navigate_result"],
        },
        handler=lambda **kw: browser_stealth_retry_if_blocked(**{k: v for k, v in kw.items() if v is not None}),
        description="AUTO-RETRY: detects anti-bot blocks in a previous browser_navigate result (Cloudflare, DataDome, reCAPTCHA) and automatically retries with stealth CloakBrowser. Use this when browser_navigate returns a block page — pass the entire JSON result as previous_navigate_result.",
    )

    logger.info("CloakBrowser stealth tools registered (10 tools)")


# Auto-register on import
try:
    _register()
except Exception as e:
    logger.warning("CloakBrowser tool registration deferred: %s", e)
