#!/usr/bin/env python3
"""
BrowserOperator — wraps Hermes browser tools behind the Operator interface.

Supports both standard Playwright browser and CloakBrowser (stealth mode).
Swappable via ``CLOAKBROWSER_ENABLED`` env var.

Usage::

    from tools.operator_browser import BrowserOperator

    op = BrowserOperator(headless=True, stealth=False)
    await op.setup()
    screen = await op.screenshot()
    result = await op.execute(ExecuteParams(
        prediction=PredictionParsed(action_type="navigate",
                                    action_inputs={"url": "https://example.com"}),
        screen_width=screen.width, screen_height=screen.height,
    ))
"""

from __future__ import annotations

import asyncio
import base64
import os
from typing import Any, Dict, Optional

from tools.operator import (
    ExecuteOutput,
    ExecuteParams,
    Operator,
    OperatorStatus,
    ScreenshotOutput,
    register_operator,
)


@register_operator("browser")
class BrowserOperator(Operator):
    """
    Operator that controls a browser via the Hermes browser tool stack.

    Maps Operator actions to existing browser tools:
      navigate    → browser_navigate
      snapshot    → browser_snapshot
      click       → browser_click
      type        → browser_type
      scroll      → browser_scroll
      back        → browser_back
      screenshot  → browser_vision (screenshot mode)
      evaluate    → browser_console
      press       → browser_press
      wait        → async sleep
    """

    ACTION_SPACES = [
        "navigate(url='...')",
        "snapshot()",
        "click(ref='@e5')",
        "type(ref='@e3', text='...')",
        "scroll(direction='down|up')",
        "back()",
        "screenshot()",
        "evaluate(code='...')",
        "press(key='Enter')",
        "wait(milliseconds=1000)",
    ]

    def __init__(
        self,
        headless: bool = True,
        stealth: Optional[bool] = None,
        viewport_width: int = 1280,
        viewport_height: int = 720,
    ):
        self.headless = headless
        self.stealth = (
            stealth if stealth is not None
            else os.environ.get("CLOAKBROWSER_ENABLED", "").lower() == "true"
        )
        self.viewport_width = viewport_width
        self.viewport_height = viewport_height
        self._page: Any = None
        self._browser: Any = None
        self._initialized = False

    # ── Lifecycle ─────────────────────────────────────────────────────

    async def setup(self) -> None:
        """Launch browser (Playwright or CloakBrowser)."""
        if self._initialized:
            return

        if self.stealth:
            await self._setup_stealth()
        else:
            await self._setup_playwright()

        self._initialized = True

    async def _setup_playwright(self) -> None:
        """Launch standard Playwright browser."""
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            raise RuntimeError(
                "Playwright not installed. Run: pip install playwright && playwright install"
            )

        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(headless=self.headless)
        self._page = await self._browser.new_page(
            viewport={"width": self.viewport_width, "height": self.viewport_height}
        )

    async def _setup_stealth(self) -> None:
        """Launch CloakBrowser (stealth Chromium)."""
        try:
            from cloakbrowser import launch
        except ImportError:
            raise RuntimeError(
                "CloakBrowser not installed. Run: pip install cloakbrowser"
            )

        self._browser = launch(headless=self.headless, humanize=True)
        self._page = self._browser.new_page()

    async def teardown(self) -> None:
        """Close browser."""
        if self._browser:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None
        if hasattr(self, "_pw") and self._pw:
            await self._pw.stop()
        self._page = None
        self._initialized = False

    # ── Core Interface ────────────────────────────────────────────────

    async def screenshot(self) -> ScreenshotOutput:
        """Capture current page as a screenshot."""
        if not self._page:
            raise RuntimeError("Operator not set up. Call setup() first.")

        try:
            screenshot_bytes = await self._page.screenshot(
                type="png", full_page=False
            )
            viewport = self._page.viewport_size or {
                "width": self.viewport_width,
                "height": self.viewport_height,
            }
            return ScreenshotOutput(
                base64=base64.b64encode(screenshot_bytes).decode("utf-8"),
                width=viewport["width"],
                height=viewport["height"],
                scale_factor=1.0,
            )
        except Exception as e:
            return ScreenshotOutput(
                base64="",
                width=self.viewport_width,
                height=self.viewport_height,
            )

    async def execute(self, params: ExecuteParams) -> ExecuteOutput:
        """Execute a parsed action."""
        if not self._page:
            return ExecuteOutput(
                status=OperatorStatus.FATAL,
                message="Operator not set up",
            )

        action = params.prediction.action_type
        inputs = params.prediction.action_inputs

        handlers: Dict[str, Any] = {
            "navigate": self._do_navigate,
            "snapshot": self._do_snapshot,
            "click": self._do_click,
            "type": self._do_type,
            "scroll": self._do_scroll,
            "back": self._do_back,
            "screenshot": self._do_screenshot,
            "evaluate": self._do_evaluate,
            "press": self._do_press,
            "wait": self._do_wait,
        }

        handler = handlers.get(action)
        if not handler:
            return ExecuteOutput(
                status=OperatorStatus.ERROR,
                message=f"Unknown action: {action}. Available: {list(handlers)}",
            )

        try:
            return await handler(inputs)
        except Exception as e:
            return ExecuteOutput(
                status=OperatorStatus.ERROR,
                message=f"{action} failed: {e}",
            )

    # ── Action Handlers ───────────────────────────────────────────────

    async def _do_navigate(self, inputs: Dict[str, Any]) -> ExecuteOutput:
        url = inputs.get("url", "https://example.com")
        await self._page.goto(url, timeout=30000, wait_until="domcontentloaded")
        return ExecuteOutput(
            status=OperatorStatus.SUCCESS,
            message=f"Navigated to {url}",
        )

    async def _do_snapshot(self, inputs: Dict[str, Any]) -> ExecuteOutput:
        """Get accessibility snapshot (not visual screenshot)."""
        # Use page accessibility snapshot if available
        try:
            title = await self._page.title()
            url = self._page.url
            body_text = await self._page.evaluate(
                "document.body?.innerText?.substring(0, 2000) || ''"
            )
            return ExecuteOutput(
                status=OperatorStatus.SUCCESS,
                message=f"Page: {title}\nURL: {url}",
                data={"title": title, "url": url, "body_preview": body_text},
            )
        except Exception as e:
            return ExecuteOutput(status=OperatorStatus.ERROR, message=str(e))

    async def _do_click(self, inputs: Dict[str, Any]) -> ExecuteOutput:
        ref = inputs.get("ref", "")
        if ref:
            # Click by accessibility ref (e.g., @e5)
            await self._page.evaluate(
                f"document.querySelector('[data-ref=\"{ref}\"]')?.click() || "
                f"document.querySelector('{ref}')?.click()"
            )
        else:
            # Click by coordinates
            x = inputs.get("x", 0)
            y = inputs.get("y", 0)
            await self._page.mouse.click(x, y)

        await asyncio.sleep(0.5)  # Wait for page to react
        return ExecuteOutput(status=OperatorStatus.SUCCESS, message="Clicked")

    async def _do_type(self, inputs: Dict[str, Any]) -> ExecuteOutput:
        text = inputs.get("text", "")
        ref = inputs.get("ref", "")
        if ref and text:
            await self._page.fill(ref, text)
        elif text:
            await self._page.keyboard.type(text)
        return ExecuteOutput(
            status=OperatorStatus.SUCCESS,
            message=f"Typed: {text[:50]}",
        )

    async def _do_scroll(self, inputs: Dict[str, Any]) -> ExecuteOutput:
        direction = inputs.get("direction", "down")
        amount = inputs.get("amount", 300)
        delta = amount if direction == "down" else -amount
        await self._page.mouse.wheel(0, delta)
        await asyncio.sleep(0.3)
        return ExecuteOutput(
            status=OperatorStatus.SUCCESS,
            message=f"Scrolled {direction}",
        )

    async def _do_back(self, inputs: Dict[str, Any]) -> ExecuteOutput:
        await self._page.go_back(timeout=15000, wait_until="domcontentloaded")
        return ExecuteOutput(status=OperatorStatus.SUCCESS, message="Went back")

    async def _do_screenshot(self, inputs: Dict[str, Any]) -> ExecuteOutput:
        screen = await self.screenshot()
        return ExecuteOutput(
            status=OperatorStatus.SUCCESS,
            message="Screenshot captured",
            screenshot_after=screen,
        )

    async def _do_evaluate(self, inputs: Dict[str, Any]) -> ExecuteOutput:
        code = inputs.get("code", "")
        result = await self._page.evaluate(code)
        return ExecuteOutput(
            status=OperatorStatus.SUCCESS,
            message=str(result)[:500],
            data={"result": result},
        )

    async def _do_press(self, inputs: Dict[str, Any]) -> ExecuteOutput:
        key = inputs.get("key", "Enter")
        await self._page.keyboard.press(key)
        return ExecuteOutput(
            status=OperatorStatus.SUCCESS,
            message=f"Pressed {key}",
        )

    async def _do_wait(self, inputs: Dict[str, Any]) -> ExecuteOutput:
        ms = int(inputs.get("milliseconds", 1000))
        await asyncio.sleep(ms / 1000)
        return ExecuteOutput(
            status=OperatorStatus.SUCCESS,
            message=f"Waited {ms}ms",
        )
