#!/usr/bin/env python3
"""
``@hermes_tool()`` decorator — clean, declarative tool registration.

Inspired by AiToEarn's ``@Tool()`` NestJS decorator and the MCP protocol's
tool schema convention. Replaces the verbose::

    registry.register(
        toolset="browser",
        name="browser_stealth_click",
        schema={...},
        handler=lambda **kw: fn(**{k:v for k,v in kw.items() if v is not None}),
        description="Click an element...",
    )

With::

    @hermes_tool(
        name="browser_stealth_click",
        description="Click an element by ref",
        toolset="browser",
        schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "Element ref from snapshot"},
                "task_id": {"type": "string", "description": "Optional task ID"},
            },
            "required": ["ref"],
        },
    )
    def browser_stealth_click(ref: str, task_id: str = None) -> str:
        ...

The decorator auto-registers the tool at import time, wraps it to:
  - Strip None-valued kwargs (so optional params don't pollute the call)
  - Return the handler's string result directly
  - Provide ``check_fn`` and ``requires_env`` for conditional availability

Integration is backward-compatible — existing ``registry.register()`` calls
continue to work.  New tools can use the decorator.  Both go into the same
``ToolRegistry``.

Usage::

    from tools.hermes_tool_decorator import hermes_tool

    @hermes_tool(name="my_tool", toolset="mine", schema={...})
    def my_tool(x: str) -> str:
        return json.dumps({"x": x})
"""

from __future__ import annotations

import functools
import json
import logging
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)


def hermes_tool(
    name: str,
    toolset: str,
    schema: dict,
    description: str = "",
    emoji: str = "",
    check_fn: Optional[Callable[[], bool]] = None,
    requires_env: Optional[list] = None,
    is_async: bool = False,
    max_result_size_chars: Optional[int] = None,
    dynamic_schema_overrides: Optional[Callable] = None,
):
    """Decorate a function as a Hermes tool, registering it at import time.

    The decorated function should accept keyword arguments matching the
    schema properties and return a JSON string (use ``json.dumps()`` or
    ``tools.registry.tool_error()`` / ``tools.registry.tool_result()``).

    Args:
        name: Tool name exposed to the LLM (e.g. 'browser_navigate').
        toolset: Toolset the tool belongs to ('browser', 'terminal', etc.).
        schema: JSON Schema for the tool's parameters (OpenAI function calling format).
        description: Human-readable description shown to the LLM.
        emoji: Optional emoji for CLI display.
        check_fn: Optional callable that returns True if the tool is available.
        requires_env: Optional list of env var names that must be set.
        is_async: If True, the handler is an async function.
        max_result_size_chars: Optional cap on result size.
        dynamic_schema_overrides: Optional callable for runtime schema adjustments.
    """

    def decorator(fn: Callable) -> Callable:
        # Build the handler wrapper
        if is_async:

            async def _async_handler(**kwargs):
                # Strip None values
                clean = {k: v for k, v in kwargs.items() if v is not None}
                try:
                    result = await fn(**clean)
                    return _ensure_json(result)
                except Exception as e:
                    from tools.registry import tool_error

                    return tool_error(str(e), success=False)

            handler = _async_handler
        else:

            def _sync_handler(**kwargs):
                clean = {k: v for k, v in kwargs.items() if v is not None}
                try:
                    result = fn(**clean)
                    return _ensure_json(result)
                except Exception as e:
                    from tools.registry import tool_error

                    return tool_error(str(e), success=False)

            handler = _sync_handler

        # Deferred import to avoid circular deps
        try:
            from tools.registry import registry

            registry.register(
                name=name,
                toolset=toolset,
                schema=schema,
                handler=handler,
                check_fn=check_fn,
                requires_env=requires_env or [],
                is_async=is_async,
                description=description,
                emoji=emoji,
                max_result_size_chars=max_result_size_chars,
                dynamic_schema_overrides=dynamic_schema_overrides,
            )
            logger.debug("Registered tool '%s' (toolset: %s) via @hermes_tool", name, toolset)
        except ImportError:
            # Registry not available — module loading before tools init
            logger.debug(
                "Deferred registration for '%s' — registry not yet available", name
            )

        # Keep the function importable by its original name
        @functools.wraps(fn)
        def _wrapper(**kwargs):
            return handler(**kwargs)

        return _wrapper

    return decorator


def _ensure_json(result: Any) -> str:
    """Ensure the result is a JSON string."""
    if isinstance(result, str):
        return result
    return json.dumps(result, ensure_ascii=False)
