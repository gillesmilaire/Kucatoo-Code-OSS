"""
OpenAI-Compatible Adapter for Provider Mesh (Phase 1).

Wraps the openai SDK to make real API calls to any OpenAI-compatible
provider (Kimi, GLM, DeepSeek, Qwen, MiniMax).

Each adapter is per-provider: it knows the base_url, api_key, and model_id.
"""

from __future__ import annotations

import logging
import os
from typing import Any, AsyncIterator, Optional

logger = logging.getLogger(__name__)


class OpenAIAdapter:
    """Per-provider adapter using the openai SDK.

    Creates a separate client per provider with its own base_url and api_key.
    Handles both streaming and non-streaming completions.
    """

    def __init__(self, model_config: Any):
        """Initialize the adapter with a provider config.

        Args:
            model_config: A ProviderConfig instance from Phase 0.
        """
        self.config = model_config
        self.model_id = model_config.model_id
        self.provider = model_config.provider
        self._client = None

    # ───────────────────────────────────────────────────────────
    # Multimodal / reasoning helpers
    # ───────────────────────────────────────────────────────────

    def _validate_images(self, images: Optional[list[str]]) -> None:
        """Reject image input on models without vision support."""
        if images and not getattr(self.config, "supports_vision", False):
            raise ValueError(
                f"Model '{self.model_id}' does not support image input"
            )

    def _validate_reasoning_effort(self, reasoning_effort: Optional[str]) -> None:
        """Reject reasoning_effort on models that don't support it."""
        if not reasoning_effort:
            return
        if not getattr(self.config, "supports_reasoning_effort", False):
            raise ValueError(
                f"Model '{self.model_id}' does not support reasoning_effort"
            )
        allowed = getattr(self.config, "reasoning_efforts", None) or []
        if allowed and reasoning_effort not in allowed:
            raise ValueError(
                f"Invalid reasoning_effort '{reasoning_effort}' for model "
                f"'{self.model_id}'. Allowed values: {allowed}"
            )

    def _validate_thinking(self, thinking: Optional[bool]) -> None:
        """Reject the thinking toggle on models that don't support it."""
        if thinking is None:
            return
        if not getattr(self.config, "supports_thinking_toggle", False):
            raise ValueError(
                f"Model '{self.model_id}' does not support the thinking toggle"
            )

    @staticmethod
    def _user_content(prompt: str, images: Optional[list[str]]) -> Any:
        """Build user-message content: plain string, or OpenAI content parts.

        With images, returns
        ``[{"type": "text", "text": prompt},
           {"type": "image_url", "image_url": {"url": ...}}, ...]``
        where each image is a base64 data-URL.
        """
        if not images:
            return prompt
        parts: list[dict] = [{"type": "text", "text": prompt}]
        for url in images:
            parts.append({"type": "image_url", "image_url": {"url": url}})
        return parts

    def _build_extra_body(self, thinking: Optional[bool] = None) -> dict[str, Any]:
        """Assemble the extra_body dict for a request.

        Starts from the provider's static ``extra_body`` config (e.g. MiniMax
        M3's ``{"reasoning_split": True}``) and merges the thinking toggle
        when given. Kimi/GLM accept ``thinking`` only via ``extra_body``;
        the real OpenAI SDK rejects it as a top-level kwarg.
        """
        eb: dict[str, Any] = dict(self.config.extra_body or {})
        if thinking is not None:
            eb["thinking"] = {"type": "enabled" if thinking else "disabled"}
        return eb

    def _get_client(self) -> Any:
        """Get or create the openai client for this provider.

        Lazy initialization — only creates the client on first use.
        """
        if self._client is not None:
            return self._client

        try:
            from openai import AsyncOpenAI
        except ImportError as e:
            raise ImportError(
                "openai package is required for live API calls. "
                "Install with: pip install openai"
            ) from e

        api_key = self.config.get_api_key() or ""
        if not api_key:
            logger.warning(
                "No API key found in env var %s (or fallback %s) for provider %s",
                self.config.api_key_env, self.config.api_key_env_fallback,
                self.provider,
            )

        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=self.config.api_base,
        )
        return self._client

    async def stream_completion(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        images: Optional[list[str]] = None,
        reasoning_effort: Optional[str] = None,
        thinking: Optional[bool] = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Stream a chat completion, yielding text chunks.

        Args:
            prompt: The user prompt.
            system_prompt: Optional system message.
            temperature: Override default temperature.
            max_tokens: Override max output tokens.
            images: Optional base64 data-URLs ("data:image/png;base64,...").
                Requires the model's ProviderConfig.supports_vision.
            reasoning_effort: Optional thinking-effort level. Requires the
                model's ProviderConfig.supports_reasoning_effort; the value
                must be in its reasoning_efforts list.
            thinking: Optional thinking toggle (Kimi K2.x-style), sent via
                ``extra_body={"thinking": {"type": "enabled"|"disabled"}}``.
                Requires the model's ProviderConfig.supports_thinking_toggle.

        Yields:
            Text chunks as they arrive from the API.

        Raises:
            ValueError: If images/reasoning_effort/thinking exceed the
                model's capabilities (checked before any API call).
        """
        self._validate_images(images)
        self._validate_reasoning_effort(reasoning_effort)
        self._validate_thinking(thinking)
        client = self._get_client()

        messages: list[dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({
            "role": "user",
            "content": self._user_content(prompt, images),
        })

        temp = temperature if temperature is not None else self.config.temperature
        api_kwargs: dict[str, Any] = {"temperature": temp}
        if max_tokens is not None:
            api_kwargs["max_tokens"] = max_tokens
        if reasoning_effort is not None:
            api_kwargs["reasoning_effort"] = reasoning_effort
        if self.config.top_p is not None:
            api_kwargs["top_p"] = self.config.top_p
        extra_body = self._build_extra_body(thinking)
        if extra_body:
            api_kwargs["extra_body"] = extra_body
        # Provider-specific headers (e.g. MiniMax GroupId). Resolved from
        # env at call time via ProviderConfig.resolve_extra_headers().
        extra_headers = self.config.resolve_extra_headers()
        if extra_headers:
            api_kwargs["extra_headers"] = extra_headers

        response = await client.chat.completions.create(
            model=self.model_id,
            messages=messages,
            stream=True,
            **api_kwargs,
        )

        async for chunk in response:
            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content

    async def complete(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Execute a complete (non-streaming) chat completion.

        Returns:
            Dict with keys: content, prompt_tokens, completion_tokens, model.
        """
        client = self._get_client()

        messages: list[dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        temp = temperature if temperature is not None else self.config.temperature
        api_kwargs: dict[str, Any] = {"temperature": temp}
        if max_tokens is not None:
            api_kwargs["max_tokens"] = max_tokens
        if self.config.top_p is not None:
            api_kwargs["top_p"] = self.config.top_p
        extra_body = self._build_extra_body()
        if extra_body:
            api_kwargs["extra_body"] = extra_body
        extra_headers = self.config.resolve_extra_headers()
        if extra_headers:
            api_kwargs["extra_headers"] = extra_headers

        response = await client.chat.completions.create(
            model=self.model_id,
            messages=messages,
            stream=False,
            **api_kwargs,
        )

        choice = response.choices[0]
        content = choice.message.content or ""

        prompt_tokens = 0
        completion_tokens = 0
        if hasattr(response, "usage") and response.usage:
            prompt_tokens = getattr(response.usage, "prompt_tokens", 0) or 0
            completion_tokens = getattr(response.usage, "completion_tokens", 0) or 0

        return {
            "content": content,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "model": response.model if hasattr(response, "model") else self.model_id,
        }

    async def close(self) -> None:
        """Close the adapter and release any resources.

        --- BUGFIX: Previously this method body was empty (just the docstring).
        The ``self._client = None`` assignment that belongs here was
        incorrectly placed after the ``return`` statement in
        ``chat_complete()``, making it unreachable dead code.
        """
        if self._client is not None:
            # Close the underlying httpx client if it exists
            close_method = getattr(self._client, "close", None)
            if close_method:
                try:
                    result = close_method()
                    # Handle both sync and async close methods
                    if hasattr(result, "__await__"):
                        await result
                except Exception as e:
                    logger.debug("Error closing client: %s", e)
            self._client = None

    # ================================================================
    # Phase 3: Tool-calling support for Agent Framework
    # ================================================================

    async def chat_complete(
        self,
        messages: list[dict] | None = None,
        *,
        prompt: str | None = None,
        system_prompt: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        tools: list[dict] | None = None,
        tool_choice: str = "auto",
        images: list[str] | None = None,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Execute a chat completion with tool-calling support.

        This is the Phase 3 entry point used by BaseAgent._think() to
        send the full conversation history (including tool messages)
        and receive structured tool call responses.

        Args:
            messages: Full conversation messages array. If provided,
                overrides prompt/system_prompt.
            prompt: User prompt (used if messages is None).
            system_prompt: System prompt (used if messages is None).
            temperature: Override default temperature.
            max_tokens: Override max output tokens.
            tools: List of tools in OpenAI function-calling format.
            tool_choice: "auto" or specific tool selection.
            images: Optional base64 data-URLs. With messages=None they are
                folded into the built user message; with an explicit
                messages array a user message carrying the image content
                parts is appended. Requires supports_vision.
            reasoning_effort: Optional thinking-effort level, passed through
                as a top-level API parameter. Requires
                supports_reasoning_effort.
            thinking: Optional thinking toggle (Kimi K2.x-style), sent via
                ``extra_body={"thinking": {"type": "enabled"|"disabled"}}``.
                Requires supports_thinking_toggle.

        Returns:
            Dict with keys:
                - content: str (text response)
                - tool_calls: list[dict] (parsed tool call requests)
                - reasoning_content: str | None (Kimi/DeepSeek reasoning_content,
                  or MiniMax reasoning_details text joined)
                - token_usage: dict (prompt_tokens, completion_tokens, total_tokens)

        Raises:
            ValueError: If images/reasoning_effort/thinking exceed the
                model's capabilities (checked before any API call).
        """
        self._validate_images(images)
        self._validate_reasoning_effort(reasoning_effort)
        self._validate_thinking(thinking)
        client = self._get_client()

        # Build messages
        if messages is None:
            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            if prompt:
                messages.append({
                    "role": "user",
                    "content": self._user_content(prompt, images),
                })
        elif images:
            # Explicit history + images: append a user message carrying the
            # image content parts (agents normally fold images into their
            # first user message themselves instead).
            image_parts: list[dict] = []
            if prompt:
                image_parts.append({"type": "text", "text": prompt})
            for url in images:
                image_parts.append({"type": "image_url", "image_url": {"url": url}})
            messages = list(messages) + [{"role": "user", "content": image_parts}]

        # Build API kwargs
        api_kwargs: dict[str, Any] = {}

        temp = temperature if temperature is not None else self.config.temperature
        if not getattr(self.config, "omit_temperature", False):
            api_kwargs["temperature"] = temp

        if max_tokens is not None:
            api_kwargs["max_tokens"] = max_tokens

        if reasoning_effort is not None:
            api_kwargs["reasoning_effort"] = reasoning_effort

        if self.config.top_p is not None:
            api_kwargs["top_p"] = self.config.top_p

        extra_body = self._build_extra_body(thinking)
        if extra_body:
            api_kwargs["extra_body"] = extra_body

        if tools:
            api_kwargs["tools"] = tools
            api_kwargs["tool_choice"] = tool_choice

        extra_headers = self.config.resolve_extra_headers()
        if extra_headers:
            api_kwargs["extra_headers"] = extra_headers

        response = await client.chat.completions.create(
            model=self.model_id,
            messages=messages,
            stream=False,
            **api_kwargs,
        )

        choice = response.choices[0]
        message = choice.message
        content = message.content or ""

        # Parse tool calls
        tool_calls: list[dict] = []
        if hasattr(message, "tool_calls") and message.tool_calls:
            for tc in message.tool_calls:
                tc_dict: dict[str, Any] = {
                    "id": tc.id,
                    "type": "function",
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                tool_calls.append(tc_dict)

        # Parse token usage
        prompt_tokens = 0
        completion_tokens = 0
        if hasattr(response, "usage") and response.usage:
            prompt_tokens = getattr(response.usage, "prompt_tokens", 0) or 0
            completion_tokens = getattr(response.usage, "completion_tokens", 0) or 0
        total_tokens = prompt_tokens + completion_tokens

        # Reasoning content: Kimi/DeepSeek return ``reasoning_content`` on
        # the message; MiniMax (with reasoning_split) returns
        # ``reasoning_details`` (a list of {"type": ..., "text": ...}).
        # Replaying it in assistant history keeps thinking models coherent
        # across tool-loop turns (and some APIs 400 without it).
        reasoning_content = getattr(message, "reasoning_content", None)
        if not reasoning_content:
            details = getattr(message, "reasoning_details", None)
            if details:
                texts = [
                    d.get("text", "") if isinstance(d, dict)
                    else getattr(d, "text", "")
                    for d in details
                ]
                reasoning_content = "".join(t for t in texts if t) or None

        result = {
            "content": content,
            "tool_calls": tool_calls,
            "reasoning_content": reasoning_content,
            "token_usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            },
        }
        return result
        # --- BUGFIX REMOVED: ``self._client = None`` was dead code here
        #     (unreachable after return).  Moved to close() method above.
