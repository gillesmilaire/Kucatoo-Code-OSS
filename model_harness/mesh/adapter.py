"""
OpenAI-Compatible Adapter for Provider Mesh (Phase 1).

Wraps the openai SDK to make real API calls to any OpenAI-compatible
provider (Kimi, GLM, DeepSeek, Qwen, MiniMax).

Each adapter is per-provider: it knows the base_url, api_key, and model_id.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, AsyncIterator, Callable, Optional

logger = logging.getLogger(__name__)

DEFAULT_LLM_CONNECT_TIMEOUT_SEC = 5.0
DEFAULT_LLM_READ_TIMEOUT_SEC = 90.0
DEFAULT_LLM_SDK_MAX_RETRIES = 0
SAFETY_REFUSAL_PREFIX = "[Safety review refusal]\n"
_REASONING_EFFORT_ALIASES = {"minimal": "low", "medium": "high", "xhigh": "high"}


def normalize_reasoning_effort(
    value: Optional[str], provider: Optional[str] = None
) -> Optional[str]:
    """Normalize DeepSeek compatibility aliases; other providers stay strict."""
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if not normalized:
        return None
    if provider == "deepseek":
        return _REASONING_EFFORT_ALIASES.get(normalized, normalized)
    return normalized


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


def _env_nonnegative_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, default))
        return value if value >= 0 else default
    except (TypeError, ValueError):
        return default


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
        # Usage dict from the most recent call (prompt/completion/cache
        # counters), or None until a response carrying usage arrives.
        self.last_usage: Optional[dict[str, int]] = None
        self.last_refusal: Optional[str] = None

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

    def _validate_safety_check(self, safety_check: bool) -> None:
        """Never send DeepSeek's safety parameter to another provider."""
        if safety_check and not getattr(self.config, "supports_safety_check", False):
            raise ValueError(
                f"Model '{self.model_id}' does not support safety_check"
            )

    def _default_temperature(self, thinking: Optional[bool] = None) -> float:
        """Default temperature for this model and its thinking state.

        A configured non-thinking variant wins when thinking is disabled;
        otherwise the model profile's ``temperature``
        (model_harness/core/profiles.py) wins over the ProviderConfig value.
        Only consulted when the caller passed no explicit temperature and
        ``lock_temperature`` is off.
        """
        if (
            thinking is False
            and getattr(self.config, "temperature_thinking_disabled", None) is not None
        ):
            return self.config.temperature_thinking_disabled
        from model_harness.core import profiles

        profile_temp = profiles.get_temperature(self.model_id)
        return profile_temp if profile_temp is not None else self.config.temperature

    def _resolve_top_p(self, thinking: Optional[bool]) -> Optional[float]:
        """Top-p default for hybrid models with a non-thinking variant."""
        if thinking is False:
            disabled = getattr(self.config, "top_p_thinking_disabled", None)
            if disabled is not None:
                return disabled
        return self.config.top_p

    def _compose_system_prompt(self, system_prompt: Optional[str]) -> str:
        """System prompt for direct requests: ProviderConfig.system_prompt,
        then the caller's prompt, then the model profile's
        ``system_prompt_suffix`` (empty parts skipped). Agent runs compose
        their own system message (BaseAgent._system_prompt_with_mode) and
        pass it inside ``messages``, so they never go through here.
        """
        from model_harness.core import profiles

        return profiles.compose_system_prompt(
            self.model_id,
            config_system_prompt=getattr(self.config, "system_prompt", "") or "",
            caller_system_prompt=system_prompt or "",
        )

    def _resolve_locked_temperature(
        self,
        thinking: Optional[bool],
    ) -> float:
        """Temperature for lock_temperature models.

        Kimi Code mandates a temperature per thinking state: 1.0 when
        thinking is enabled/omitted, ``temperature_thinking_disabled``
        (0.6) when thinking is explicitly disabled.
        """
        if (
            thinking is False
            and getattr(self.config, "temperature_thinking_disabled", None) is not None
        ):
            return self.config.temperature_thinking_disabled
        return self.config.temperature

    @staticmethod
    def _extract_cache_usage(usage: Any) -> dict[str, int]:
        """Read prompt-cache counters from a usage object.

        OpenAI/Moonshot shape: ``usage.prompt_tokens_details.cached_tokens``
        (an object or a dict). DeepSeek shape: top-level
        ``prompt_cache_hit_tokens`` / ``prompt_cache_miss_tokens``. All
        counters default to 0 when absent, so usage payloads without cache
        fields parse exactly as before.
        """
        cached = 0
        details = getattr(usage, "prompt_tokens_details", None)
        if details:
            if isinstance(details, dict):
                cached = details.get("cached_tokens") or 0
            else:
                cached = getattr(details, "cached_tokens", 0) or 0
        result = {
            "cached_tokens": cached,
            "prompt_cache_hit_tokens": (
                getattr(usage, "prompt_cache_hit_tokens", 0) or 0
            ),
            "prompt_cache_miss_tokens": (
                getattr(usage, "prompt_cache_miss_tokens", 0) or 0
            ),
        }
        completion_details = getattr(usage, "completion_tokens_details", None)
        if isinstance(completion_details, dict):
            safety_tokens = completion_details.get("safety_tokens") or 0
        else:
            safety_tokens = getattr(completion_details, "safety_tokens", 0) or 0
        if safety_tokens:
            result["safety_tokens"] = safety_tokens
        return result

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

    def _resolve_thinking(
        self,
        thinking: Optional[bool],
        reasoning_effort: Optional[str],
    ) -> Optional[bool]:
        """Auto-enable thinking when an effort is requested on a toggleable
        model and the user made no explicit thinking choice.

        On z.ai (GLM), effort without thinking is meaningless — the effort
        only scales the thinking budget. An explicit user choice always
        wins (thinking=False + effort sends both as chosen).
        """
        if (
            thinking is None
            and reasoning_effort is not None
            and getattr(self.config, "supports_thinking_toggle", False)
        ):
            return True
        return thinking

    def _build_extra_body(
        self,
        thinking: Optional[bool] = None,
        reasoning_effort: Optional[str] = None,
        safety_check: bool = False,
    ) -> dict[str, Any]:
        """Assemble provider-specific top-level request fields via extra_body."""
        eb: dict[str, Any] = dict(self.config.extra_body or {})
        if thinking is not None:
            eb["thinking"] = {"type": "enabled" if thinking else "disabled"}
            # Qwen uses enable_thinking; other providers keep thinking.type.
            if "enable_thinking" in eb:
                eb["enable_thinking"] = thinking
        if reasoning_effort is not None:
            eb["reasoning_effort"] = reasoning_effort
        if safety_check:
            eb["safety_check"] = {"level": "high"}
        return eb

    # ── Graceful degradation on capability-param 400s ─────────────────
    # Some provider/ key combinations reject capability params (thinking,
    # reasoning_effort, image input) with a 400 even when the model
    # advertises support. We retry ONCE with the offending capability
    # stripped — but only when the error text clearly points at the
    # parameter (or uses generic unknown/unsupported-param language);
    # anything else is re-raised untouched.

    _UNKNOWN_PARAM_RE = re.compile(
        r"(unknown|unsupported|unexpected|unrecognized|not supported)"
        r".{0,40}(param|argument|field|property)",
        re.IGNORECASE,
    )

    @classmethod
    def _classify_capability_400(cls, exc: Exception) -> Optional[str]:
        """Classify a provider error as a capability-param rejection.

        Returns ``"params"`` (strip extra_body: thinking/reasoning_effort),
        ``"images"`` (strip image input), or ``None`` (not a capability
        rejection — caller should re-raise).
        """
        status = getattr(exc, "status_code", None)
        if status is None:
            status = getattr(getattr(exc, "response", None), "status_code", None)
        if status != 400:
            return None
        msg = str(exc).lower()
        # An opted-in safety review must never disappear via silent retry.
        if "safety_check" in msg:
            return None
        if any(k in msg for k in ("thinking", "reasoning_effort", "extra_body")):
            return "params"
        if "image" in msg:
            return "images"
        # Generic "unknown parameter" language without naming one: our
        # requests are otherwise vanilla, so the capability params are the
        # only non-standard part worth stripping.
        if cls._UNKNOWN_PARAM_RE.search(msg):
            return "params"
        return None

    def _clean_reject_message(self, exc: Exception) -> str:
        """Short, human-readable provider-rejection message (no trace)."""
        msg = (str(exc).splitlines() or [type(exc).__name__])[0].strip()
        if len(msg) > 300:
            msg = msg[:297] + "..."
        label = getattr(self.config, "label", "") or self.model_id
        return f"{label} rejected the request: {msg}"

    async def _create_with_capability_retry(
        self,
        client: Any,
        create_kwargs: dict[str, Any],
        *,
        images: Optional[list[str]],
    ) -> tuple[Any, Optional[str]]:
        """create() with ONE stripped-capability retry on a capability 400.

        Returns ``(response, notice)``; ``notice`` is a short human string
        describing what was stripped, or None when the first attempt
        succeeded. Non-capability errors are re-raised untouched; a failed
        retry raises a clean RuntimeError (no giant SDK trace).
        """
        try:
            return await client.chat.completions.create(**create_kwargs), None
        except Exception as exc:
            strip = self._classify_capability_400(exc)
            if strip == "params" and "extra_body" in create_kwargs:
                body = create_kwargs["extra_body"]
                dropped_keys = [k for k in body if k != "safety_check"]
                if not dropped_keys:
                    raise
                create_kwargs.pop("extra_body")
                if "safety_check" in body:
                    create_kwargs["extra_body"] = {
                        "safety_check": body["safety_check"]
                    }
                dropped = ", ".join(sorted(dropped_keys))
                notice = (
                    f"model rejected capability parameter(s) ({dropped}); "
                    "retried without them"
                )
            elif strip == "images" and images:
                # Rebuild any content-parts messages as plain text (shallow-
                # copy first so the caller's message dicts stay untouched).
                messages = [dict(m) for m in create_kwargs.get("messages", [])]
                for m in messages:
                    if isinstance(m.get("content"), list):
                        text = " ".join(
                            p.get("text", "")
                            for p in m["content"]
                            if isinstance(p, dict) and p.get("type") == "text"
                        )
                        m["content"] = text or "(image omitted)"
                create_kwargs["messages"] = messages
                notice = "model rejected image input; retried without images"
            else:
                raise
            try:
                from model_harness.core import activity

                activity.emit("llm_retry", model=self.model_id,
                              reason="capability")
                return (
                    await client.chat.completions.create(**create_kwargs),
                    notice,
                )
            except Exception as exc2:
                raise RuntimeError(
                    self._clean_reject_message(exc2)
                ) from exc2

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

        # Do not accept the SDK's hidden 600s read + two-retry defaults:
        # one bounded failure must reach the application failover chain.
        import httpx

        read_timeout = _env_float(
            "KUCATOO_LLM_READ_TIMEOUT_SEC", DEFAULT_LLM_READ_TIMEOUT_SEC)
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=self.config.get_api_base(),
            timeout=httpx.Timeout(
                read_timeout,
                connect=_env_float(
                    "KUCATOO_LLM_CONNECT_TIMEOUT_SEC",
                    DEFAULT_LLM_CONNECT_TIMEOUT_SEC,
                ),
            ),
            max_retries=_env_nonnegative_int(
                "KUCATOO_LLM_SDK_MAX_RETRIES", DEFAULT_LLM_SDK_MAX_RETRIES),
        )
        return self._client

    async def stream_completion(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        messages: Optional[list[dict]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        images: Optional[list[str]] = None,
        reasoning_effort: Optional[str] = None,
        thinking: Optional[bool] = None,
        safety_check: bool = False,
        on_reasoning: Optional[Callable[[str], None]] = None,
        on_refusal: Optional[Callable[[str], None]] = None,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        """Stream a chat completion, yielding text chunks.

        Args:
            prompt: The user prompt.
            system_prompt: Optional system message.
            messages: Full conversation messages array (e.g. session
                history for direct chat). If provided, overrides
                system_prompt; ``prompt`` is still used for capability
                detection and, with images, for the appended user message
                (same convention as :meth:`chat_complete`).
            temperature: Override default temperature.
            max_tokens: Override max output tokens.
            images: Optional base64 data-URLs ("data:image/png;base64,...").
                Requires the model's ProviderConfig.supports_vision.
            reasoning_effort: Optional thinking-effort level, sent via
                ``extra_body={"reasoning_effort": ...}``. Requires the
                model's ProviderConfig.supports_reasoning_effort; the value
                must be in its reasoning_efforts list. On a model with
                supports_thinking_toggle, an effort without an explicit
                thinking choice auto-enables thinking (z.ai semantics).
            thinking: Optional thinking toggle, sent via
                ``extra_body={"thinking": {"type": "enabled"|"disabled"}}``.
                Requires the model's ProviderConfig.supports_thinking_toggle.
            safety_check: When true and supported, request DeepSeek's high-level
                input/output review.
            on_refusal: Optional callback with cumulative ``delta.refusal`` text;
                later content is suppressed after the first refusal.
            on_reasoning: Optional callback invoked synchronously with each
                reasoning delta as it arrives (Kimi/DeepSeek
                ``delta.reasoning_content``; MiniMax ``delta.reasoning_details``
                text joined). Reasoning deltas are NOT yielded — the stream
                stays plain content text; the callback is how thinking models'
                reasoning reaches the UI in real time.

        Yields:
            Text chunks as they arrive from the API. If the provider
            400-rejected capability params/images and the request was
            retried stripped, a leading ``[note: ...]`` line is yielded
            first so the user sees the degradation.

        Raises:
            ValueError: If images/reasoning_effort/thinking exceed the
                model's capabilities (checked before any API call).
        """
        reasoning_effort = normalize_reasoning_effort(
            reasoning_effort, self.provider
        )
        thinking = self._resolve_thinking(thinking, reasoning_effort)
        self._validate_images(images)
        self._validate_reasoning_effort(reasoning_effort)
        self._validate_thinking(thinking)
        self._validate_safety_check(safety_check)
        self.last_refusal = None
        client = self._get_client()

        if messages is None:
            messages = []
            composed_prompt = self._compose_system_prompt(system_prompt)
            if composed_prompt:
                messages.append({"role": "system", "content": composed_prompt})
            messages.append({
                "role": "user",
                "content": self._user_content(prompt, images),
            })
        elif images:
            # Explicit history + images: append a user message carrying the
            # image content parts (mirrors chat_complete).
            image_parts: list[dict] = []
            if prompt:
                image_parts.append({"type": "text", "text": prompt})
            for url in images:
                image_parts.append({"type": "image_url", "image_url": {"url": url}})
            messages = list(messages) + [{"role": "user", "content": image_parts}]

        if getattr(self.config, "lock_temperature", False):
            temp = self._resolve_locked_temperature(thinking)
        else:
            temp = temperature if temperature is not None else self._default_temperature(thinking)
        api_kwargs: dict[str, Any] = {"temperature": temp}
        if max_tokens is not None:
            api_kwargs["max_tokens"] = max_tokens
        top_p = self._resolve_top_p(thinking)
        if top_p is not None:
            api_kwargs["top_p"] = top_p
        extra_body = self._build_extra_body(
            thinking, reasoning_effort, safety_check
        )
        if extra_body:
            api_kwargs["extra_body"] = extra_body
        # Provider-specific headers (e.g. MiniMax GroupId). Resolved from
        # env at call time via ProviderConfig.resolve_extra_headers().
        extra_headers = self.config.resolve_extra_headers()
        if extra_headers:
            api_kwargs["extra_headers"] = extra_headers

        from model_harness.core import activity

        activity.emit("llm_started", model=self.model_id, stream=True)
        try:
            response, notice = await self._create_with_capability_retry(
                client,
                dict(
                    model=self.model_id,
                    messages=messages,
                    stream=True,
                    **api_kwargs,
                ),
                images=images,
            )
            if notice:
                # Degradation notice goes to the UI as a leading content line
                # (direct mode) — visible in the response, no special channel.
                yield f"[note: {notice}]\n\n"

            async for chunk in response:
                # Some providers append a final usage-only chunk (no choices).
                usage = getattr(chunk, "usage", None)
                if usage:
                    prompt_t = getattr(usage, "prompt_tokens", 0) or 0
                    completion_t = getattr(usage, "completion_tokens", 0) or 0
                    self.last_usage = {
                        "prompt_tokens": prompt_t,
                        "completion_tokens": completion_t,
                        **self._extract_cache_usage(usage),
                    }
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                refusal = getattr(delta, "refusal", None)
                if refusal:
                    # The provider can refuse after content deltas. Report the
                    # cumulative refusal so the web layer can replace everything
                    # already shown and suppress any later content.
                    self.last_refusal = (self.last_refusal or "") + refusal
                    if on_refusal is not None:
                        on_refusal(self.last_refusal)
                    continue
                if self.last_refusal is not None:
                    continue
                if on_reasoning is not None:
                    reasoning = getattr(delta, "reasoning_content", None)
                    if not reasoning:
                        # MiniMax (with reasoning_split): list of
                        # {"type": ..., "text": ...} parts on the delta.
                        details = getattr(delta, "reasoning_details", None)
                        if details:
                            reasoning = "".join(
                                d.get("text", "") if isinstance(d, dict)
                                else getattr(d, "text", "")
                                for d in details
                            ) or None
                    if reasoning:
                        on_reasoning(reasoning)
                if delta.content:
                    yield delta.content
            activity.emit("llm_completed", model=self.model_id, stream=True)
        except BaseException as exc:
            activity.emit("llm_failed", model=self.model_id,
                          error=type(exc).__name__)
            raise

    async def complete(
        self,
        prompt: str,
        *,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        thinking: Optional[bool] = None,
        safety_check: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Execute a complete (non-streaming) chat completion.

        Returns:
            Dict with keys: content, prompt_tokens, completion_tokens,
            cached_tokens, prompt_cache_hit_tokens,
            prompt_cache_miss_tokens, model. The three cache counters are
            0 when the provider reports none (observability only).
        """
        reasoning_effort = normalize_reasoning_effort(
            reasoning_effort, self.provider
        )
        thinking = self._resolve_thinking(thinking, reasoning_effort)
        self._validate_reasoning_effort(reasoning_effort)
        self._validate_thinking(thinking)
        self._validate_safety_check(safety_check)
        self.last_refusal = None
        client = self._get_client()

        messages: list[dict] = []
        composed_prompt = self._compose_system_prompt(system_prompt)
        if composed_prompt:
            messages.append({"role": "system", "content": composed_prompt})
        messages.append({"role": "user", "content": prompt})

        if getattr(self.config, "lock_temperature", False):
            temp = self._resolve_locked_temperature(thinking)
        else:
            temp = temperature if temperature is not None else self._default_temperature(thinking)
        api_kwargs: dict[str, Any] = {"temperature": temp}
        if max_tokens is not None:
            api_kwargs["max_tokens"] = max_tokens
        top_p = self._resolve_top_p(thinking)
        if top_p is not None:
            api_kwargs["top_p"] = top_p
        extra_body = self._build_extra_body(
            thinking, reasoning_effort, safety_check
        )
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
        refusal = getattr(choice.message, "refusal", None) or None
        self.last_refusal = refusal
        content = choice.message.content or ""
        if refusal:
            content = SAFETY_REFUSAL_PREFIX + refusal

        prompt_tokens = 0
        completion_tokens = 0
        cache_usage: dict[str, int] = {
            "cached_tokens": 0,
            "prompt_cache_hit_tokens": 0,
            "prompt_cache_miss_tokens": 0,
        }
        if hasattr(response, "usage") and response.usage:
            prompt_tokens = getattr(response.usage, "prompt_tokens", 0) or 0
            completion_tokens = getattr(response.usage, "completion_tokens", 0) or 0
            cache_usage = self._extract_cache_usage(response.usage)
        self.last_usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            **cache_usage,
        }

        result = {
            "content": content,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            **cache_usage,
            "model": response.model if hasattr(response, "model") else self.model_id,
        }
        if refusal:
            result["refusal"] = refusal
        return result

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
        timeout: float | None = None,
        tools: list[dict] | None = None,
        tool_choice: str = "auto",
        images: list[str] | None = None,
        reasoning_effort: str | None = None,
        thinking: bool | None = None,
        safety_check: bool = False,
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
            reasoning_effort: Optional thinking-effort level, sent via
                ``extra_body={"reasoning_effort": ...}``. Requires
                supports_reasoning_effort. On a model with
                supports_thinking_toggle, an effort without an explicit
                thinking choice auto-enables thinking (z.ai semantics).
            thinking: Optional thinking toggle, sent via
                ``extra_body={"thinking": {"type": "enabled"|"disabled"}}``.
                Requires supports_thinking_toggle.
            safety_check: When true and supported, request DeepSeek's high-level
                input/output review. A refusal produces visible content and a
                raw ``refusal`` result field; accompanying tool calls are dropped.

        Returns:
            Dict with keys:
                - content: str (text response)
                - tool_calls: list[dict] (parsed tool call requests)
                - reasoning_content: str | None (Kimi/DeepSeek reasoning_content,
                  or MiniMax reasoning_details text joined)
                - encrypted_content: str | None (Qwen 4 opaque reasoning
                  ciphertext for history replay, never assistant text)
                - token_usage: dict (prompt_tokens, completion_tokens,
                  total_tokens, plus prompt-cache counters cached_tokens /
                  prompt_cache_hit_tokens / prompt_cache_miss_tokens — 0 when
                  the provider reports none)
                - degraded: str, present only when the provider 400-rejected
                  capability params/images and the request was retried stripped

        Raises:
            ValueError: If images/reasoning_effort/thinking exceed the
                model's capabilities (checked before any API call).
        """
        reasoning_effort = normalize_reasoning_effort(
            reasoning_effort, self.provider
        )
        thinking = self._resolve_thinking(thinking, reasoning_effort)
        self._validate_images(images)
        self._validate_reasoning_effort(reasoning_effort)
        self._validate_thinking(thinking)
        self._validate_safety_check(safety_check)
        self.last_refusal = None
        client = self._get_client()

        # Build messages
        if messages is None:
            messages = []
            composed_prompt = self._compose_system_prompt(system_prompt)
            if composed_prompt:
                messages.append({"role": "system", "content": composed_prompt})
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

        if getattr(self.config, "lock_temperature", False):
            temp = self._resolve_locked_temperature(thinking)
        else:
            temp = temperature if temperature is not None else self._default_temperature(thinking)
        if not getattr(self.config, "omit_temperature", False):
            api_kwargs["temperature"] = temp

        if max_tokens is not None:
            api_kwargs["max_tokens"] = max_tokens
        if timeout is not None:
            api_kwargs["timeout"] = timeout

        top_p = self._resolve_top_p(thinking)
        if top_p is not None:
            api_kwargs["top_p"] = top_p

        extra_body = self._build_extra_body(
            thinking, reasoning_effort, safety_check
        )
        if extra_body:
            api_kwargs["extra_body"] = extra_body

        if tools:
            api_kwargs["tools"] = tools
            api_kwargs["tool_choice"] = tool_choice

        extra_headers = self.config.resolve_extra_headers()
        if extra_headers:
            api_kwargs["extra_headers"] = extra_headers

        from model_harness.core import activity

        activity.emit("llm_started", model=self.model_id, stream=False)
        try:
            response, notice = await self._create_with_capability_retry(
                client,
                dict(
                    model=self.model_id,
                    messages=messages,
                    stream=False,
                    **api_kwargs,
                ),
                images=images,
            )
        except BaseException as exc:
            activity.emit("llm_failed", model=self.model_id,
                          error=type(exc).__name__)
            raise

        choice = response.choices[0]
        message = choice.message
        refusal = getattr(message, "refusal", None) or None
        self.last_refusal = refusal
        content = message.content or ""
        if refusal:
            # Agents receive a visible terminal answer rather than an empty
            # completion; the raw provider refusal remains available as metadata.
            content = SAFETY_REFUSAL_PREFIX + refusal

        # A refusal is terminal; never execute tool calls returned beside it.
        tool_calls: list[dict] = []
        if not refusal and hasattr(message, "tool_calls") and message.tool_calls:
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

        # Parse token usage (including prompt-cache counters when present)
        prompt_tokens = 0
        completion_tokens = 0
        cache_usage: dict[str, int] = {
            "cached_tokens": 0,
            "prompt_cache_hit_tokens": 0,
            "prompt_cache_miss_tokens": 0,
        }
        if hasattr(response, "usage") and response.usage:
            prompt_tokens = getattr(response.usage, "prompt_tokens", 0) or 0
            completion_tokens = getattr(response.usage, "completion_tokens", 0) or 0
            cache_usage = self._extract_cache_usage(response.usage)
        total_tokens = prompt_tokens + completion_tokens
        self.last_usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            **cache_usage,
        }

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
            # Qwen 4 ciphertext is opaque replay metadata, never answer text.
            "encrypted_content": getattr(message, "encrypted_content", None),
            "token_usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                **cache_usage,
            },
        }
        if refusal:
            result["refusal"] = refusal
        if notice:
            # Capability 400 → retried stripped; let agents surface it.
            result["degraded"] = notice
        activity.emit("llm_completed", model=self.model_id, stream=False)
        return result
        # --- BUGFIX REMOVED: ``self._client = None`` was dead code here
        #     (unreachable after return).  Moved to close() method above.
