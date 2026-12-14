"""VLLMService logging and completion/tokenize behavior: numbers only, no prompt/key leaks."""

import itertools
import json
import logging
from collections.abc import Callable

import httpx2
import pytest
from stubs import Handler

from bioparser import logging_config
from bioparser.logging_config import JsonFormatter
from bioparser.services.vllm import config as vllm_config
from bioparser.services.vllm import vllm as vllm_module
from bioparser.services.vllm.vllm import (
    CompletionSample,
    VLLMContextLengthError,
    VLLMError,
    VLLMRequestRejectedError,
    VLLMService,
)

API_KEY = "sk-canary-api-key-7f3a"
PROMPT = "[b1] canary-prompt-text: adult body mass averaged 12.5 g"
FIELDS = frozenset(
    {"model", "latency_ms", "finish_reason", "prompt_tokens", "completion_tokens", "error"}
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def vllm_log(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> pytest.LogCaptureFixture:
    """Capture the client's records, with a clock that makes every request take 250 ms."""
    caplog.set_level(logging.INFO, logger=vllm_module.__name__)
    monkeypatch.setattr(logging_config, "perf_counter", itertools.count(100.0, 0.25).__next__)
    return caplog


def _text_completion(
    finish_reason: str = "stop", text: str = "=Study 2026\tvalue=12.5\n"
) -> dict[str, object]:
    return {
        "id": "cmpl-1",
        "object": "text_completion",
        "created": 0,
        "model": "stub-model",
        "choices": [
            {
                "index": 0,
                "text": text,
                "finish_reason": finish_reason,
            }
        ],
        "usage": {"prompt_tokens": 120, "completion_tokens": 34, "total_tokens": 154},
    }


@pytest.fixture
def make_service(
    vllm_transport: Callable[[Handler], None],
) -> Callable[[Handler], VLLMService]:
    """A real VLLMService built from Settings, answered by [handler]."""

    def make(handler: Handler) -> VLLMService:
        vllm_transport(handler)
        service = VLLMService()
        service.model = "stub-model"  # skip model discovery
        return service

    return make


async def _sample_one(service: VLLMService) -> list[CompletionSample]:
    try:
        return await service.sample_completions([1, 2, 3], n=1, max_tokens=64)
    finally:
        await service.aclose()


def _completions(caplog: pytest.LogCaptureFixture) -> list[tuple[int, dict[str, object]]]:
    """(level, fields) of every record the client logged."""
    return [
        (record.levelno, {k: v for k, v in vars(record).items() if k in FIELDS})
        for record in caplog.records
        if record.name == vllm_module.__name__
    ]


@pytest.mark.anyio
async def test_a_completion_logs_latency_finish_reason_and_usage(
    vllm_log: pytest.LogCaptureFixture, make_service: Callable[[Handler], VLLMService]
) -> None:
    service = make_service(lambda _request: httpx2.Response(200, json=_text_completion()))

    await _sample_one(service)

    assert _completions(vllm_log) == [
        (
            logging.INFO,
            {
                "model": "stub-model",
                "latency_ms": 250.0,
                "finish_reason": "stop",
                "prompt_tokens": 120,
                "completion_tokens": 34,
            },
        )
    ]


@pytest.mark.anyio
async def test_a_completion_cut_off_by_max_tokens_logs_a_warning(
    vllm_log: pytest.LogCaptureFixture, make_service: Callable[[Handler], VLLMService]
) -> None:
    service = make_service(lambda _request: httpx2.Response(200, json=_text_completion("length")))

    samples = await _sample_one(service)

    assert samples == [CompletionSample(text="=Study 2026\tvalue=12.5\n", truncated=True)]
    [(level, fields)] = _completions(vllm_log)
    assert (level, fields["finish_reason"]) == (logging.WARNING, "length")


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("finish_reason", "level"),
    [("length", logging.INFO), ("abort", logging.WARNING)],
    ids=["length", "abort"],
)
async def test_the_one_token_gate_expects_length_and_warns_on_other_finishes(
    vllm_log: pytest.LogCaptureFixture,
    make_service: Callable[[Handler], VLLMService],
    finish_reason: str,
    level: int,
) -> None:
    # max_tokens=1, so "length" is the normal end of a gate call, not a cut-off answer
    body = {
        "id": "cmpl-gate",
        "object": "text_completion",
        "created": 0,
        "model": "stub-model",
        "choices": [{"index": 0, "text": "no", "finish_reason": finish_reason}],
        "usage": {"prompt_tokens": 2712, "completion_tokens": 1, "total_tokens": 2713},
    }
    service = make_service(lambda _request: httpx2.Response(200, json=body))
    try:
        await service.first_token_probability([1, 2, 3], "no")
    finally:
        await service.aclose()

    assert _completions(vllm_log) == [
        (
            level,
            {
                "model": "stub-model",
                "latency_ms": 250.0,
                "finish_reason": finish_reason,
                "prompt_tokens": 2712,
                "completion_tokens": 1,
            },
        )
    ]


@pytest.mark.anyio
async def test_a_completion_without_choices_is_a_vllm_error(
    vllm_log: pytest.LogCaptureFixture, make_service: Callable[[Handler], VLLMService]
) -> None:
    body = _text_completion() | {"choices": []}
    service = make_service(lambda _request: httpx2.Response(200, json=body))

    with pytest.raises(VLLMError, match="no choices"):
        await _sample_one(service)

    [(level, fields)] = _completions(vllm_log)
    assert (level, fields["finish_reason"]) == (logging.WARNING, None)


@pytest.mark.anyio
@pytest.mark.parametrize("status", [400, 422])
async def test_a_rejected_request_is_not_an_outage(
    vllm_log: pytest.LogCaptureFixture,
    make_service: Callable[[Handler], VLLMService],
    status: int,
) -> None:
    service = make_service(lambda _request: httpx2.Response(status, json={"error": "rejected"}))

    with pytest.raises(VLLMRequestRejectedError):
        await _sample_one(service)

    [(level, fields)] = _completions(vllm_log)
    assert level == logging.WARNING
    assert fields["error"] in {"BadRequestError", "UnprocessableEntityError"}
    assert fields["latency_ms"] == 250.0


def _models(data: list[dict[str, str]] | None = None) -> dict[str, object]:
    return {"object": "list", "data": [{"id": "stub-model"}] if data is None else data}


@pytest.mark.anyio
async def test_ping_is_true_when_the_server_lists_models(
    make_service: Callable[[Handler], VLLMService],
) -> None:
    service = make_service(lambda _request: httpx2.Response(200, json=_models()))

    assert await service.ping() is True
    await service.aclose()


@pytest.mark.anyio
async def test_ping_is_false_when_the_server_is_down(
    make_service: Callable[[Handler], VLLMService],
) -> None:
    service = make_service(lambda _request: httpx2.Response(503, json={"error": "down"}))

    assert await service.ping() is False
    await service.aclose()


def _refused(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("connection refused", request=request)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("handler", "error"),
    [
        (
            lambda _request: httpx2.Response(503, json={"error": "overloaded"}),
            "InternalServerError",
        ),
        (_refused, "APIConnectionError"),
    ],
    ids=["503", "unreachable"],
)
async def test_a_failed_request_logs_a_warning_with_the_error_type(
    vllm_log: pytest.LogCaptureFixture,
    make_service: Callable[[Handler], VLLMService],
    handler: Handler,
    error: str,
) -> None:
    service = make_service(handler)

    with pytest.raises(VLLMError):
        await _sample_one(service)

    assert _completions(vllm_log) == [(logging.WARNING, {"latency_ms": 250.0, "error": error})]


@pytest.mark.anyio
@pytest.mark.parametrize("status", [200, 401], ids=["ok", "rejected-key"])
async def test_neither_the_configured_api_key_nor_the_prompt_is_logged(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    vllm_transport: Callable[[Handler], None],
    status: int,
) -> None:
    monkeypatch.setenv("BIOPARSER_VLLM_API_KEY", API_KEY)
    caplog.set_level(logging.DEBUG)
    sent_headers: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent_headers.append(request.headers["authorization"])
        if request.url.path.endswith("/models"):
            return httpx2.Response(200, json={"object": "list", "data": [{"id": "stub-model"}]})
        if request.url.path.endswith("/tokenize"):
            return httpx2.Response(200, json={"count": 3, "tokens": [1, 2, 3]})
        body = _text_completion() if status == 200 else {"error": {"message": "invalid api key"}}
        return httpx2.Response(status, json=body)

    vllm_transport(handler)
    service = VLLMService()
    try:
        tokens = await service.tokenize_chat(PROMPT, system_prompt="sys")
        try:
            await service.sample_completions(tokens, n=1, max_tokens=64)
        except VLLMError:
            pass
    finally:
        await service.aclose()

    assert sent_headers == [f"Bearer {API_KEY}"] * 3
    rendered = "\n".join(JsonFormatter().format(record) for record in caplog.records)
    assert "vllm completion finished" in rendered or "vllm request failed" in rendered
    assert API_KEY not in rendered
    assert "canary-prompt-text" not in rendered


def test_the_api_key_is_masked_when_settings_are_printed() -> None:
    settings = vllm_config.Settings(vllm_api_key=API_KEY)  # type: ignore[arg-type]

    assert API_KEY not in repr(settings)
    assert API_KEY not in str(settings)
    assert settings.vllm_api_key.get_secret_value() == API_KEY


def _model_list(card: dict[str, object]) -> dict[str, object]:
    return {"object": "list", "data": [card]}


@pytest.mark.anyio
async def test_a_reported_context_window_is_the_servers_max_model_len(
    vllm_transport: Callable[[Handler], None],
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/models"):
            return httpx2.Response(
                200,
                json=_model_list({"id": "served-model", "max_model_len": 4096}),
            )
        return httpx2.Response(200, json=_text_completion())

    vllm_transport(handler)
    service = VLLMService()
    try:
        assert await service.get_model() == "served-model"
        assert await service.get_max_model_len() == 4096
    finally:
        await service.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "card",
    [
        {"id": "stub-model"},
        {"id": "stub-model", "max_model_len": None},
        {"id": "stub-model", "max_model_len": 0},
        {"id": "stub-model", "max_model_len": True},
    ],
    ids=["omitted", "null", "zero", "bool"],
)
async def test_a_missing_context_window_does_not_block_completions(
    vllm_transport: Callable[[Handler], None],
    card: dict[str, object],
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/models"):
            return httpx2.Response(200, json=_model_list(card))
        return httpx2.Response(200, json=_text_completion())

    vllm_transport(handler)
    service = VLLMService()
    try:
        assert await service.get_model() == "stub-model"
        with pytest.raises(VLLMError, match="max_model_len"):
            await service.get_max_model_len()
        samples = await service.sample_completions([1, 2, 3], n=1, max_tokens=16)
        assert samples == [CompletionSample(text="=Study 2026\tvalue=12.5\n", truncated=False)]
    finally:
        await service.aclose()


@pytest.mark.anyio
async def test_a_404_replaces_the_cached_context_window(
    vllm_transport: Callable[[Handler], None],
) -> None:
    discoveries = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal discoveries
        if request.url.path.endswith("/models"):
            discoveries += 1
            model = "old-model" if discoveries == 1 else "new-model"
            window = 4096 if discoveries == 1 else 8192
            return httpx2.Response(
                200,
                json=_model_list({"id": model, "max_model_len": window}),
            )
        body = json.loads(request.content)
        if body["model"] == "old-model":
            return httpx2.Response(
                404,
                json={
                    "error": {
                        "message": "model not found",
                        "type": "invalid_request_error",
                        "code": "model_not_found",
                    }
                },
            )
        return httpx2.Response(200, json=_text_completion() | {"model": "new-model"})

    vllm_transport(handler)
    service = VLLMService()
    try:
        assert await service.get_max_model_len() == 4096
        with pytest.raises(VLLMError):
            await service.sample_completions([1, 2, 3], n=1, max_tokens=16)
        assert service.model is None
        assert await service.get_max_model_len() == 8192
        assert service.model == "new-model"
    finally:
        await service.aclose()


def test_the_client_has_no_concurrency_cap() -> None:
    assert "max_concurrency" not in vllm_config.Settings.model_fields
    assert "vllm_model" not in vllm_config.Settings.model_fields
    assert "vllm_enable_thinking" not in vllm_config.Settings.model_fields


@pytest.mark.anyio
@pytest.mark.parametrize("max_tokens", [0, -1])
async def test_a_non_positive_token_count_is_rejected(
    make_service: Callable[[Handler], VLLMService],
    max_tokens: int,
) -> None:
    service = make_service(lambda _request: httpx2.Response(500, json={"error": "unused"}))
    try:
        with pytest.raises(VLLMError, match="at least 1"):
            await service.sample_completions([1, 2], n=1, max_tokens=max_tokens)
    finally:
        await service.aclose()


@pytest.mark.anyio
async def test_a_tokenize_404_clears_the_cached_model_and_rediscovers_it(
    vllm_transport: Callable[[Handler], None],
) -> None:
    discoveries = 0
    requested: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal discoveries
        if request.url.path.endswith("/models"):
            discoveries += 1
            model = "old-model" if discoveries == 1 else "new-model"
            return httpx2.Response(
                200,
                json=_model_list({"id": model, "max_model_len": 4096}),
            )
        body = json.loads(request.content)
        requested.append(body["model"])
        if body["model"] == "old-model":
            return httpx2.Response(404, json={"error": {"message": "model not found"}})
        return httpx2.Response(200, json={"count": 3, "tokens": [1, 2, 3]})

    vllm_transport(handler)
    service = VLLMService()
    try:
        with pytest.raises(VLLMError, match="404"):
            await service.tokenize_chat("hello")
        assert service.model is None
        assert await service.tokenize_chat("hello") == [1, 2, 3]
    finally:
        await service.aclose()

    assert discoveries == 2
    assert requested == ["old-model", "new-model"]


@pytest.mark.anyio
async def test_a_restarted_server_reports_a_new_context_window(
    vllm_transport: Callable[[Handler], None],
) -> None:
    windows = iter((4096, 28672))

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/models"):
            return httpx2.Response(
                200,
                json=_model_list({"id": "served-model", "max_model_len": next(windows)}),
            )
        return httpx2.Response(200, json={"count": 1, "tokens": [1]})

    vllm_transport(handler)
    service = VLLMService()
    try:
        assert await service.get_max_model_len() == 4096
        assert await service.get_max_model_len() == 28672
        assert service.model == "served-model"
    finally:
        await service.aclose()


@pytest.mark.anyio
async def test_a_listed_model_replaces_a_stale_cached_id(
    vllm_transport: Callable[[Handler], None],
) -> None:
    requested: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/models"):
            return httpx2.Response(
                200,
                json=_model_list({"id": "new-model", "max_model_len": 4096}),
            )
        body = json.loads(request.content)
        requested.append(body["model"])
        return httpx2.Response(200, json={"count": 3, "tokens": [1, 2, 3]})

    vllm_transport(handler)
    service = VLLMService()
    service.model = "old-model"
    try:
        assert await service.get_max_model_len() == 4096
        assert await service.tokenize_chat("hello") == [1, 2, 3]
    finally:
        await service.aclose()

    assert service.model == "new-model"
    assert requested == ["new-model"]


@pytest.mark.anyio
async def test_a_context_length_rejection_is_its_own_error(
    make_service: Callable[[Handler], VLLMService],
) -> None:
    message = (
        "This model's maximum context length is 4096 tokens. "
        "However, you requested 5000 tokens (4000 in the messages, 1000 in the completion)."
    )
    service = make_service(
        lambda _request: httpx2.Response(
            400,
            json={"error": {"message": message, "type": "invalid_request_error"}},
        )
    )
    try:
        with pytest.raises(VLLMContextLengthError, match="context window") as raised:
            await service.sample_completions([1, 2, 3], n=1, max_tokens=64)
    finally:
        await service.aclose()

    assert "4096" not in str(raised.value)
    assert "4000" not in str(raised.value)


@pytest.mark.anyio
async def test_tokenize_chat_and_tokenize_text_return_token_ids(
    make_service: Callable[[Handler], VLLMService],
) -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append(body)
        if "messages" in body:
            return httpx2.Response(200, json={"count": 3, "tokens": [10, 20, 30]})
        return httpx2.Response(200, json={"count": 1, "tokens": [99]})

    service = make_service(handler)
    try:
        chat_ids = await service.tokenize_chat("hello", system_prompt="sys")
        no_sys_ids = await service.tokenize_chat("hi", enable_thinking=True, timeout=5.0)
        ref_ids = await service.tokenize_text("ref")
    finally:
        await service.aclose()

    assert chat_ids == [10, 20, 30]
    assert no_sys_ids == [10, 20, 30]
    assert ref_ids == [99]
    assert seen[0] == {
        "model": "stub-model",
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hello"},
        ],
        "add_generation_prompt": True,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    assert seen[1] == {
        "model": "stub-model",
        "messages": [{"role": "user", "content": "hi"}],
        "add_generation_prompt": True,
        "chat_template_kwargs": {"enable_thinking": True},
    }
    assert seen[2] == {"model": "stub-model", "prompt": "ref", "add_special_tokens": False}


@pytest.mark.anyio
async def test_sample_completions_omits_seed_when_none(
    make_service: Callable[[Handler], VLLMService],
) -> None:
    seen_bodies: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_bodies.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "id": "cmpl-noseed",
                "object": "text_completion",
                "created": 0,
                "model": "stub-model",
                "choices": [{"index": 0, "text": "sampled", "finish_reason": "stop"}],
            },
        )

    service = make_service(handler)
    try:
        samples = await service.sample_completions(
            [1, 2], n=1, temperature=0.7, max_tokens=16, seed=None
        )
    finally:
        await service.aclose()

    assert samples[0].text == "sampled"
    assert "seed" not in seen_bodies[0]


@pytest.mark.anyio
async def test_tokenize_rejects_malformed_token_list(
    make_service: Callable[[Handler], VLLMService],
) -> None:
    service = make_service(lambda _req: httpx2.Response(200, json={"count": 1, "tokens": [True]}))
    try:
        with pytest.raises(VLLMError, match="integer tokens"):
            await service.tokenize_text("ref")
    finally:
        await service.aclose()


@pytest.mark.anyio
async def test_first_token_probability_reads_top_logprobs_and_handles_missing_token(
    vllm_log: pytest.LogCaptureFixture,
    make_service: Callable[[Handler], VLLMService],
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        assert body["prompt"] == [1, 2, 3]
        assert body["max_tokens"] == 1
        assert body["logprobs"] == 20
        return httpx2.Response(
            200,
            json={
                "id": "cmpl-prob",
                "object": "text_completion",
                "created": 0,
                "model": "stub-model",
                "choices": [
                    {
                        "index": 0,
                        "text": "no",
                        "finish_reason": "length",
                        "logprobs": {"top_logprobs": [{"no": -0.5, "ref": -1.0}]},
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
            },
        )

    service = make_service(handler)
    try:
        p_no = await service.first_token_probability([1, 2, 3], "no")
        p_missing = await service.first_token_probability([1, 2, 3], "other")
    finally:
        await service.aclose()

    assert p_no == pytest.approx(0.6065306597)
    assert p_missing == 0.0
    assert len(_completions(vllm_log)) == 2


@pytest.mark.anyio
async def test_sample_completions_orders_choices_sends_min_p_and_logs_numbers_only(
    vllm_log: pytest.LogCaptureFixture,
    make_service: Callable[[Handler], VLLMService],
) -> None:
    sent: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        sent.append(body)
        return httpx2.Response(
            200,
            json={
                "id": "cmpl-batch",
                "object": "text_completion",
                "created": 0,
                "model": "stub-model",
                "choices": [
                    {"index": 1, "text": "canary-second", "finish_reason": "length"},
                    {"index": 0, "text": "canary-first", "finish_reason": "stop"},
                ],
                "usage": {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60},
            },
        )

    service = make_service(handler)
    try:
        samples = await service.sample_completions(
            [10, 20, 30], n=2, temperature=1.0, max_tokens=4000, seed=42, min_p=0.2, top_p=1.0
        )
    finally:
        await service.aclose()

    assert samples == [
        CompletionSample(text="canary-first", truncated=False),
        CompletionSample(text="canary-second", truncated=True),
    ]
    assert sent[0]["n"] == 2
    assert sent[0]["min_p"] == 0.2
    assert sent[0]["skip_special_tokens"] is True
    assert sent[0]["max_tokens"] == 4000
    rendered = "\n".join(JsonFormatter().format(record) for record in vllm_log.records)
    assert "canary-first" not in rendered and "canary-second" not in rendered
    assert any(
        r.levelname == "WARNING" and getattr(r, "finish_reason", None) == "length"
        for r in vllm_log.records
    )


@pytest.mark.anyio
async def test_sample_completions_forgets_model_on_404_and_rejects_bad_args(
    vllm_transport: Callable[[Handler], None],
) -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        if request.url.path.endswith("/models"):
            calls += 1
            return httpx2.Response(200, json=_model_list({"id": f"m-{calls}"}))
        body = json.loads(request.content)
        if body["model"] == "m-1":
            return httpx2.Response(404, json={"error": {"message": "gone"}})
        return httpx2.Response(
            200,
            json={
                "id": "cmpl-ok",
                "object": "text_completion",
                "created": 0,
                "model": "m-2",
                "choices": [{"index": 0, "text": "ok", "finish_reason": "stop"}],
            },
        )

    vllm_transport(handler)
    service = VLLMService()
    try:
        with pytest.raises(VLLMError, match="n must be at least 1"):
            await service.sample_completions([1], n=0)
        with pytest.raises(VLLMError):
            await service.sample_completions([1], n=1, max_tokens=16)
        assert service.model is None
        samples = await service.sample_completions([1], n=1, max_tokens=16)
    finally:
        await service.aclose()

    assert samples == [CompletionSample(text="ok", truncated=False)]
    assert calls == 2


@pytest.mark.anyio
@pytest.mark.parametrize("status", [400, 422])
async def test_tokenize_rejects_client_errors_as_permanent(
    make_service: Callable[[Handler], VLLMService],
    status: int,
) -> None:
    service = make_service(lambda _req: httpx2.Response(status, json={"error": "bad input"}))
    try:
        with pytest.raises(VLLMRequestRejectedError, match=str(status)):
            await service.tokenize_text("ref")
    finally:
        await service.aclose()
