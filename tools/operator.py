#!/usr/bin/env python3
"""
Operator abstraction — swappable I/O backends for Hermes tools.

Inspired by UI-TARS-desktop's ``Operator`` pattern: cleanly separates the
agent reasoning loop from platform I/O. Any backend (browser, desktop,
terminal, mobile) implements ``screenshot()`` + ``execute()`` and the
agent core stays identical.

Operators:
    BrowserOperator  → wraps Playwright / CloakBrowser
    TerminalOperator → wraps local shell
    DesktopOperator  → wraps nut-js / pyautogui (future)

Usage::

    from tools.operator import Operator, ScreenshotOutput, ExecuteParams

    class MyOperator(Operator):
        ACTION_SPACES = ["click", "type", "screenshot"]

        async def screenshot(self) -> ScreenshotOutput:
            ...

        async def execute(self, params: ExecuteParams) -> ExecuteOutput:
            ...
"""

from __future__ import annotations

import base64
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Dict, List, Optional, Tuple


# ── Status ────────────────────────────────────────────────────────────

class OperatorStatus(Enum):
    """Outcome of an operator action."""
    SUCCESS = auto()
    END = auto()          # Task complete
    ERROR = auto()        # Recoverable error
    FATAL = auto()        # Unrecoverable — abort loop
    CALL_USER = auto()    # Needs human input
    RETRY = auto()        # Action failed, retry with same state


# ── Data Classes ──────────────────────────────────────────────────────

@dataclass
class ScreenshotOutput:
    """Result of an operator screenshot."""
    base64: str                          # base64-encoded PNG/JPEG
    width: int                           # physical pixel width
    height: int                          # physical pixel height
    scale_factor: float = 1.0            # device pixel ratio (DPR)
    mime_type: str = "image/png"


@dataclass
class PredictionParsed:
    """Parsed prediction from the model — what action to take."""
    action_type: str                     # e.g. "click", "type", "scroll"
    action_inputs: Dict[str, Any] = field(default_factory=dict)
    thought: str = ""                    # Model's reasoning
    reflection: Optional[str] = None     # Post-action reflection


@dataclass
class ExecuteParams:
    """Parameters passed to ``operator.execute()``."""
    prediction: PredictionParsed         # Parsed model prediction
    screen_width: int                    # Physical screen width
    screen_height: int                   # Physical screen height
    scale_factor: float = 1.0            # DPR
    # Coordinate normalization factors (model space → physical)
    factors: Tuple[float, float] = (1000.0, 1000.0)


@dataclass
class ExecuteOutput:
    """Result of ``operator.execute()``."""
    status: OperatorStatus = OperatorStatus.SUCCESS
    message: str = ""
    # Optional: new screenshot after action (for chaining)
    screenshot_after: Optional[ScreenshotOutput] = None
    # Optional: structured result data
    data: Dict[str, Any] = field(default_factory=dict)


# ── Operator Base ─────────────────────────────────────────────────────

class Operator(ABC):
    """
    Abstract operator — swappable I/O backend.

    Each operator declares its capabilities via ``ACTION_SPACES`` so
    the model knows exactly what actions are available. The agent loop
    calls ``screenshot()`` → model predicts → ``execute()`` → repeat.

    Subclass and implement both methods. The base class handles
    coordinate normalization and common pre/post processing.
    """

    # ── Class-level capability declaration ────────────────────────────
    ACTION_SPACES: List[str] = []
    """Actions this operator supports. Injected into system prompt."""

    # ── Abstract interface ────────────────────────────────────────────

    @abstractmethod
    async def screenshot(self) -> ScreenshotOutput:
        """Capture current state of the target environment."""
        ...

    @abstractmethod
    async def execute(self, params: ExecuteParams) -> ExecuteOutput:
        """Execute a parsed action prediction in the target environment."""
        ...

    # ── Lifecycle (optional overrides) ────────────────────────────────

    async def setup(self) -> None:
        """Called once before the agent loop starts."""
        pass

    async def teardown(self) -> None:
        """Called once after the agent loop ends."""
        pass

    # ── Coordinate Utilities ──────────────────────────────────────────

    @staticmethod
    def normalize_coords(
        box: Tuple[float, float, float, float],
        screen_width: int,
        screen_height: int,
        factors: Tuple[float, float] = (1000.0, 1000.0),
    ) -> Tuple[int, int]:
        """
        Convert model-normalized bounding box to physical center pixel.

        Model predicts in [0-factor, 0-factor] space → 0-1 range →
        physical pixels. Returns (center_x, center_y).
        """
        x1, y1, x2, y2 = box
        fx, fy = factors
        # Normalize to 0-1
        nx = ((x1 + x2) / 2) / fx
        ny = ((y1 + y2) / 2) / fy
        # Scale to physical
        px = int(nx * screen_width)
        py = int(ny * screen_height)
        return (max(0, min(px, screen_width)), max(0, min(py, screen_height)))

    # ── Prompt Helpers ────────────────────────────────────────────────

    def action_space_prompt(self) -> str:
        """Generate the action-space section for a system prompt."""
        if not self.ACTION_SPACES:
            return ""
        actions = "\n".join(f"  - {a}" for a in self.ACTION_SPACES)
        return f"Available actions:\n{actions}"


# ── Operator Registry ─────────────────────────────────────────────────

_operator_registry: Dict[str, type] = {}


def register_operator(name: str):
    """Decorator to register an operator class by name."""
    def decorator(cls: type) -> type:
        _operator_registry[name] = cls
        return cls
    return decorator


def get_operator(name: str) -> Optional[type]:
    """Get a registered operator class by name."""
    return _operator_registry.get(name)


def list_operators() -> Dict[str, type]:
    """Return all registered operators."""
    return dict(_operator_registry)
