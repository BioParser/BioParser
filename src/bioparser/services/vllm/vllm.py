import asyncio
import json
import logging
import math
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass

from httpx2 import AsyncClient, HTTPError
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
from openai.types.chat import ChatCompletion, ChatCompletionMessageParam
from openai.types.model import Model
from openai.types.shared_params.response_format_json_schema import ResponseFormatJSONSchema
from pydantic import BaseModel, ValidationError

from bioparser.logging_config import stopwatch

from .config import get_settings

LOGGER = logging.getLogger(__name__)

# Cap /tokenize responses so a misbehaving or compromised upstream cannot OOM the worker.
MAX_TOKENIZE_RESPONSE_BYTES = 16 * 1024 * 1024


class VLLMError(RuntimeError):
    """vLLM was unreachable, timed out, or returned an error status"""


class VLLMTruncatedError(VLLMError):
    """Generation stopped because it reached max_tokens."""


class VLLMRequestRejectedError(VLLMError):
    """vLLM rejected the request. Retrying the same input will fail again."""


class VLLMContextLengthError(VLLMRequestRejectedError):
    """The prompt and the reserved completion do not fit in the context window."""


class VLLMSchemaError(VLLMError):
    """The response body did not match the model. The server did accept the request."""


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
        self._max_tokens = settings.vllm_max_tokens
        self._lock = asyncio.Lock()
        self._discovery_timeout = settings.vllm_model_discovery_timeout_seconds

    def _token_ceiling(self, max_tokens: int | None) -> int:
        """The configured ceiling, or a caller's smaller positive count."""
        if max_tokens is None or max_tokens > self._max_tokens:
            return self._max_tokens
        if max_tokens < 1:
            raise VLLMError("max_tokens must be at least 1")
        return max_tokens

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

    async def _tokenize(self, payload: dict[str, object]) -> dict[str, object]:
        """POST ``/tokenize`` on the server root, forgetting cached model on 404."""
        model = await self.get_model()
        try:
            async with self._http.stream(
                "POST", "/tokenize", json={"model": model, **payload}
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

    async def count_chat_tokens(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        enable_thinking: bool = False,
    ) -> int:
        """Token count of the chat the completion would send. The tokenizer only.

        A 404 forgets the model id that was sent, as a chat completion does.
        """
        body = await self._tokenize(
            {
                "messages": _messages(prompt, system_prompt),
                "chat_template_kwargs": {"enable_thinking": enable_thinking},
            }
        )
        count = body.get("count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise VLLMError("vLLM tokenize response did not include a count")
        return count

    async def tokenize_chat(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        enable_thinking: bool = False,
    ) -> list[int]:
        """Token IDs of a chat prompt with generation prompt appended."""
        body = await self._tokenize(
            {
                "messages": _messages(prompt, system_prompt),
                "add_generation_prompt": True,
                "chat_template_kwargs": {"enable_thinking": enable_thinking},
            }
        )
        return _token_ids(body)

    async def tokenize_text(self, text: str, *, add_special_tokens: bool = False) -> list[int]:
        """Token IDs for a plain text fragment via vLLM's ``/tokenize`` endpoint."""
        body = await self._tokenize({"prompt": text, "add_special_tokens": add_special_tokens})
        return _token_ids(body)

    async def fit_prefix(
        self,
        parts: Sequence[str],
        *,
        system_prompt: str | None = None,
        separator: str = "\n\n",
        max_tokens: int | None = None,
        enable_thinking: bool = False,
    ) -> int:
        """How many leading parts fit in the context window.

        The empty chat is counted first. A byte-level tokenizer spends at most
        one token per byte, so every prefix inside that budget is kept without
        another call. The joined text then doubles until a call is over the
        budget. A binary search of the part index finds the longest prefix
        inside that interval. The system prompt is always counted, including
        when [parts] is empty.
        """
        window = await self.get_max_model_len()
        budget = window - self._token_ceiling(max_tokens)
        if budget < 1:
            raise VLLMError("the completion ceiling does not fit in the context window")

        base = await self.count_chat_tokens(
            "",
            system_prompt=system_prompt,
            enable_thinking=enable_thinking,
        )
        if base > budget:
            raise VLLMContextLengthError("the prompt does not fit in the context window")
        if not parts:
            return 0

        sizes = _prefix_nbytes(parts, separator)
        fit_end = _byte_fit_end(sizes, budget - base)
        if fit_end == len(parts):
            return fit_end

        target = sizes[fit_end - 1] if fit_end else 1
        miss_end: int | None = None
        while miss_end is None:
            target *= 2
            end = min(len(parts), max(_end_reaching(sizes, target), fit_end + 1))
            count = await self.count_chat_tokens(
                separator.join(parts[:end]),
                system_prompt=system_prompt,
                enable_thinking=enable_thinking,
            )
            if count > budget:
                miss_end = end
            else:
                fit_end = end
                if fit_end == len(parts):
                    return fit_end

        while miss_end > fit_end + 1:
            mid = (fit_end + miss_end) // 2
            count = await self.count_chat_tokens(
                separator.join(parts[:mid]),
                system_prompt=system_prompt,
                enable_thinking=enable_thinking,
            )
            if count <= budget:
                fit_end = mid
            else:
                miss_end = mid
        return fit_end

    def _forget_model(self) -> None:
        """Drop the cached model id so the next call discovers it."""
        self.model = None

    async def aclose(self) -> None:
        await self.client.close()
        await self._http.aclose()

    async def _logged[ResponseT: (ChatCompletion, Completion)](
        self, request: Awaitable[ResponseT], *, length_expected: bool = False
    ) -> ResponseT:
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
        # "length" means max_tokens cut the answer off; _chat_completion raises on it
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

    async def _execute[ResponseT: (ChatCompletion, Completion)](
        self,
        requested_model: str,
        request: Awaitable[ResponseT],
        *,
        length_expected: bool = False,
    ) -> ResponseT:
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

    async def _chat_completion(
        self,
        prompt: str,
        *,
        system_prompt: str | None,
        temperature: float,
        max_tokens: int | None,
        enable_thinking: bool,
        timeout: float | None,
        response_format: ResponseFormatJSONSchema | None = None,
    ) -> str:
        """One chat completion, as text. A 404 forgets the model id that was sent."""
        token_ceiling = self._token_ceiling(max_tokens)
        requested_model = await self.get_model()
        request = self.client.chat.completions.create(
            model=requested_model,
            messages=_messages(prompt, system_prompt),
            temperature=temperature,
            max_tokens=token_ceiling,
            # Qwen thinks unless the call says otherwise, so false is sent too.
            extra_body={"chat_template_kwargs": {"enable_thinking": enable_thinking}},
            timeout=_request_timeout(timeout),
            response_format=omit if response_format is None else response_format,
        )
        response = await self._execute(requested_model, request)

        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise VLLMTruncatedError(
                f"generation hit max_tokens={token_ceiling} (finish_reason=length)."
            )
        content = choice.message.content
        if content is None:
            raise VLLMError("vLLM returned an empty response")
        return content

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
        seed: int = 0,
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
            seed=seed,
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

    async def generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        enable_thinking: bool = False,
        timeout: float | None = None,
    ) -> str:
        return await self._chat_completion(
            prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            enable_thinking=enable_thinking,
            timeout=timeout,
        )

    async def generate_model[ModelT: BaseModel](
        self,
        prompt: str,
        response_model: type[ModelT],
        *,
        system_prompt: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        enable_thinking: bool = False,
        timeout: float | None = None,
    ) -> ModelT:
        """Ask for JSON matching [response_model] and return that model."""
        schema: ResponseFormatJSONSchema = {
            "type": "json_schema",
            "json_schema": {
                "name": response_model.__name__,
                "schema": response_model.model_json_schema(),
            },
        }
        content = await self._chat_completion(
            prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            enable_thinking=enable_thinking,
            timeout=timeout,
            response_format=schema,
        )
        try:
            return response_model.model_validate_json(content)
        except ValidationError as exc:
            codes = sorted({error["type"] for error in exc.errors(include_input=False)})
            raise VLLMSchemaError(f"response did not match the schema: {', '.join(codes)}") from exc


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
    """The server origin. Chat uses ``/v1``. Tokenize is beside it."""
    trimmed = base_url.rstrip("/")
    if trimmed.endswith("/v1"):
        return trimmed[: -len("/v1")]
    return trimmed


def _prefix_nbytes(parts: Sequence[str], separator: str) -> list[int]:
    """Joined byte length of each leading prefix, separator included."""
    sizes: list[int] = []
    used = 0
    gap = len(separator.encode())
    for index, part in enumerate(parts):
        used += len(part.encode()) if index == 0 else gap + len(part.encode())
        sizes.append(used)
    return sizes


def _byte_fit_end(sizes: Sequence[int], room: int) -> int:
    """How many leading prefixes fit in [room] bytes."""
    fitted = 0
    for size in sizes:
        if size > room:
            break
        fitted += 1
    return fitted


def _end_reaching(sizes: Sequence[int], target: int) -> int:
    """The shortest leading prefix whose joined text reaches [target] bytes."""
    for index, size in enumerate(sizes):
        if size >= target:
            return index + 1
    return len(sizes)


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
