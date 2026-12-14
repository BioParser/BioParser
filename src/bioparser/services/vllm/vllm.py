import asyncio
import json
import logging
import math
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass

from httpx2 import USE_CLIENT_DEFAULT, AsyncClient, HTTPError
from openai import (
    NOT_GIVEN,
    APIError,
    AsyncOpenAI,
    BadRequestError,
    NotFoundError,
    NotGiven,
    UnprocessableEntityError,
    omit,
)
from openai.types import Completion
from openai.types.chat import ChatCompletionMessageParam
from openai.types.model import Model

from bioparser.logging_config import stopwatch

from .config import get_settings

LOGGER = logging.getLogger(__name__)

# Cap /tokenize responses so a misbehaving or compromised upstream cannot OOM the worker.
MAX_TOKENIZE_RESPONSE_BYTES = 16 * 1024 * 1024


class VLLMError(RuntimeError):
    """vLLM was unreachable, timed out, or returned an error status"""


class VLLMRequestRejectedError(VLLMError):
    """vLLM rejected the request. Retrying the same input will fail again."""


class VLLMContextLengthError(VLLMRequestRejectedError):
    """The prompt and the reserved completion do not fit in the context window."""


@dataclass(frozen=True, slots=True)
class CompletionSample:
    """One sampled completion returned by vLLM's ``/v1/completions`` endpoint."""

    text: str
    truncated: bool


class VLLMService:
    def __init__(self) -> None:
        settings = get_settings()

        api_key = settings.vllm_api_key.get_secret_value()
        # vLLM is an internal service: never route prompts or API keys through
        # environment proxies (HTTP_PROXY/HTTPS_PROXY) or follow 3xx redirects.
        openai_http = AsyncClient(
            timeout=settings.vllm_request_timeout_seconds,
            trust_env=False,
            follow_redirects=False,
        )
        self.client = AsyncOpenAI(
            base_url=settings.vllm_base_url,
            api_key=api_key,
            timeout=settings.vllm_request_timeout_seconds,
            max_retries=0,
            http_client=openai_http,
        )
        # /tokenize is on the server root, next to /v1.
        self._http = AsyncClient(
            base_url=_server_root(settings.vllm_base_url),
            timeout=settings.vllm_request_timeout_seconds,
            headers={"Authorization": f"Bearer {api_key}"},
            trust_env=False,
            follow_redirects=False,
        )

        self.model: str | None = None
        self._lock = asyncio.Lock()
        self._discovery_timeout = settings.vllm_model_discovery_timeout_seconds

    async def ping(self) -> bool:
        """True when the server answers a models request. An API error means it is down."""
        try:
            await self.client.models.list(timeout=self._discovery_timeout)
        except APIError:
            return False
        return True

    async def _first_model_card(self) -> Model:
        """The first model the server lists."""
        try:
            response = await self.client.models.list(timeout=self._discovery_timeout)
        except APIError as exc:
            raise VLLMError(f"vLLM unreachable: {type(exc).__name__}") from exc
        if not response.data:
            raise VLLMError("vLLM exposes no models")
        return response.data[0]

    async def get_model(self) -> str:
        """Discover the served model id. The first id the server lists, cached for this process."""
        if self.model is not None:
            return self.model

        async with self._lock:
            if self.model is None:
                card = await self._first_model_card()
                self.model = card.id
            return self.model

    async def get_max_model_len(self) -> int:
        """The served context window, read from the server on every call.

        A restarted vLLM can keep the same model id and change ``--max-model-len``.
        That does not 404, so the window is not cached. A listed id that differs
        from the cached one is adopted, so the next request does not use a stale id.
        """
        async with self._lock:
            card = await self._first_model_card()
            if self.model != card.id:
                self.model = card.id
            reported = _reported_max_model_len(card)
            if reported is None:
                raise VLLMError("vLLM did not report max_model_len")
            return reported

    async def _tokenize(
        self, payload: dict[str, object], *, timeout: float | None = None
    ) -> dict[str, object]:
        """POST ``/tokenize`` on the server root, forgetting cached model on 404."""
        model = await self.get_model()
        try:
            async with self._http.stream(
                "POST",
                "/tokenize",
                json={"model": model, **payload},
                timeout=USE_CLIENT_DEFAULT if timeout is None else timeout,
            ) as response:
                status_code = response.status_code
                if status_code == 404:
                    async with self._lock:
                        if self.model == model:
                            self._forget_model()
                    raise VLLMError("vLLM tokenize failed: 404")
                if status_code in (400, 422):
                    raise VLLMRequestRejectedError(f"vLLM tokenize rejected: {status_code}")
                if not response.is_success:
                    raise VLLMError(f"vLLM tokenize failed: {status_code}")
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > MAX_TOKENIZE_RESPONSE_BYTES:
                        raise VLLMError(
                            f"vLLM tokenize response exceeded {MAX_TOKENIZE_RESPONSE_BYTES} bytes"
                        )
                    chunks.append(chunk)
                raw = b"".join(chunks)
        except HTTPError as exc:
            raise VLLMError(f"vLLM tokenize failed: {type(exc).__name__}") from exc
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise VLLMError("vLLM tokenize response was not valid JSON") from exc
        if not isinstance(body, dict):
            raise VLLMError("vLLM tokenize response was not an object")
        return body

    async def tokenize_chat(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        enable_thinking: bool = False,
        timeout: float | None = None,
    ) -> list[int]:
        """Token IDs of a chat prompt with generation prompt appended."""
        body = await self._tokenize(
            {
                "messages": _messages(prompt, system_prompt),
                "add_generation_prompt": True,
                "chat_template_kwargs": {"enable_thinking": enable_thinking},
            },
            timeout=timeout,
        )
        return _token_ids(body)

    async def tokenize_text(
        self,
        text: str,
        *,
        add_special_tokens: bool = False,
        timeout: float | None = None,
    ) -> list[int]:
        """Token IDs for a plain text fragment via vLLM's ``/tokenize`` endpoint."""
        body = await self._tokenize(
            {"prompt": text, "add_special_tokens": add_special_tokens},
            timeout=timeout,
        )
        return _token_ids(body)

    def _forget_model(self) -> None:
        """Drop the cached model id so the next call discovers it."""
        self.model = None

    async def aclose(self) -> None:
        await self.client.close()
        await self._http.aclose()

    async def _logged(
        self, request: Awaitable[Completion], *, length_expected: bool = False
    ) -> Completion:
        """Await one completion and log one record for it, whatever the outcome.

        Numbers only: latency, finish_reason and token usage. Never the prompt or
        the generated text. A finish_reason other than "stop" is a warning. With
        [length_expected], "length" is not: the caller asked for that short answer.
        """
        elapsed_ms = stopwatch()
        try:
            response = await request
        except BaseException as exc:  # observed, never handled: CancelledError included
            LOGGER.warning(
                "vllm request failed",
                extra={"latency_ms": elapsed_ms(), "error": type(exc).__name__},
            )
            raise
        finish_reason = (
            next(
                (c.finish_reason for c in response.choices if c.finish_reason != "stop"),
                "stop",
            )
            if response.choices
            else None
        )
        usage = response.usage
        expected = finish_reason == "stop" or (length_expected and finish_reason == "length")
        LOGGER.log(
            logging.INFO if expected else logging.WARNING,
            "vllm completion finished",
            extra={
                "model": response.model,
                "latency_ms": elapsed_ms(),
                "finish_reason": finish_reason,
                "prompt_tokens": usage.prompt_tokens if usage else None,
                "completion_tokens": usage.completion_tokens if usage else None,
            },
        )
        if not response.choices:  # indexing it later would be an IndexError: HTTP 500, not 502
            raise VLLMError("vLLM returned no choices")
        return response

    async def _execute(
        self,
        requested_model: str,
        request: Awaitable[Completion],
        *,
        length_expected: bool = False,
    ) -> Completion:
        """Run a completion request with shared 404/400/422/APIError handling."""
        try:
            return await self._logged(request, length_expected=length_expected)
        except NotFoundError as exc:
            async with self._lock:
                if self.model == requested_model:
                    self._forget_model()
            raise VLLMError(f"vLLM request failed: {type(exc).__name__}") from exc
        except BadRequestError as exc:
            if "maximum context length" in str(exc):
                raise VLLMContextLengthError(
                    "the prompt does not fit in the context window"
                ) from exc
            raise VLLMRequestRejectedError(
                f"vLLM rejected the request: {type(exc).__name__}"
            ) from exc
        except UnprocessableEntityError as exc:
            raise VLLMRequestRejectedError(
                f"vLLM rejected the request: {type(exc).__name__}"
            ) from exc
        except APIError as exc:
            # Connection refused, read timeout, 5xx
            raise VLLMError(f"vLLM request failed: {type(exc).__name__}") from exc

    async def first_token_probability(
        self,
        prompt_tokens: Sequence[int],
        token: str,
        *,
        timeout: float | None = None,
    ) -> float:
        """Probability of ``token`` as the next generated token from top-20 logprobs."""
        requested_model = await self.get_model()
        request = self.client.completions.create(
            model=requested_model,
            prompt=list(prompt_tokens),
            max_tokens=1,
            temperature=0.0,
            logprobs=20,
            timeout=_request_timeout(timeout),
        )
        # One token is the whole answer, so "length" is its normal finish_reason
        response = await self._execute(requested_model, request, length_expected=True)
        logprobs = response.choices[0].logprobs
        top_list = logprobs.top_logprobs if logprobs is not None else None
        if not top_list:
            return 0.0
        top = top_list[0]
        return math.exp(top[token]) if token in top else 0.0

    async def sample_completions(
        self,
        prompt_tokens: Sequence[int],
        *,
        n: int = 1,
        temperature: float = 0.0,
        max_tokens: int = 20_000,
        seed: int | None = 0,
        min_p: float = 0.0,
        top_p: float = 1.0,
        timeout: float | None = None,
    ) -> list[CompletionSample]:
        """Generate ``n`` completions from token IDs via ``/v1/completions``."""
        if n < 1:
            raise VLLMError("n must be at least 1")
        if max_tokens < 1:
            raise VLLMError("max_tokens must be at least 1")
        requested_model = await self.get_model()
        extra_body: dict[str, object] = {"skip_special_tokens": True}
        if min_p > 0:
            extra_body["min_p"] = min_p
        request = self.client.completions.create(
            model=requested_model,
            prompt=list(prompt_tokens),
            n=n,
            temperature=temperature,
            top_p=top_p,
            max_tokens=max_tokens,
            seed=omit if seed is None else seed,
            extra_body=extra_body,
            timeout=_request_timeout(timeout),
        )
        response = await self._execute(requested_model, request)
        ordered = sorted(response.choices, key=lambda choice: choice.index)
        return [
            CompletionSample(
                text=choice.text,
                truncated=choice.finish_reason == "length",
            )
            for choice in ordered
        ]


def _token_ids(body: dict[str, object]) -> list[int]:
    """Validate and return ``tokens`` from a vLLM ``/tokenize`` response."""
    raw = body.get("tokens")
    if not isinstance(raw, list) or any(
        isinstance(tok, bool) or not isinstance(tok, int) for tok in raw
    ):
        raise VLLMError("vLLM tokenize response did not include integer tokens")
    return list(raw)


def _reported_max_model_len(card: object) -> int | None:
    """A positive max_model_len from a vLLM model card, or none when it is absent."""
    extra = getattr(card, "model_extra", None)
    if not isinstance(extra, dict):
        return None
    value = extra.get("max_model_len")
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _server_root(base_url: str) -> str:
    """The server origin. OpenAI-compatible routes use ``/v1``. Tokenize is beside it."""
    trimmed = base_url.rstrip("/")
    if trimmed.endswith("/v1"):
        return trimmed[: -len("/v1")]
    return trimmed


def _request_timeout(timeout: float | None) -> float | NotGiven:
    """A caller's timeout, or the client's own when the caller does not pass one."""
    if timeout is None:
        return NOT_GIVEN
    return timeout


def _messages(prompt: str, system_prompt: str | None) -> list[ChatCompletionMessageParam]:
    messages: list[ChatCompletionMessageParam] = []
    if system_prompt is not None:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})
    return messages
