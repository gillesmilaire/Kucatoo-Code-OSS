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

        api_key = os.environ.get(self.config.api_key_env, "")
        if not api_key:
            logger.warning(
                "No API key found in env var %s for provider %s",
                self.config.api_key_env, self.provider,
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
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Stream a chat completion, yielding text chunks.

        Args:
            prompt: The user prompt.
            system_prompt: Optional system message.
            temperature: Override default temperature.
            max_tokens: Override max output tokens.

        Yields:
            Text chunks as they arrive from the API.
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
        """Close the adapter and release any resources."""
        self._client = None
