import argparse
import asyncio
import sys

from httpx2 import ConnectError, TimeoutException
from openai import APIConnectionError, APITimeoutError

from bioparser.services.vllm import VLLMService
from bioparser.services.vllm.config import get_settings
from bioparser.services.vllm.vllm import VLLMError


def vllm_unreachable_message(base_url: str) -> str:
    return (
        f"Could not connect to vLLM at {base_url}. "
        "The server may still be loading the model (first start can take several minutes). "
        "Wait until curl http://127.0.0.1:8000/health succeeds, then retry. "
        "If the host port is not 8000, set BIOPARSER_VLLM_BASE_URL."
    )


async def run_prompt(
    prompt: str,
    *,
    system_prompt: str | None = None,
    temperature: float = 0.0,
    max_tokens: int | None = None,
    enable_thinking: bool = False,
    timeout: float | None = None,
) -> str:
    effective_max = get_settings().vllm_max_tokens
    if max_tokens is not None:
        if max_tokens < 1:
            raise ValueError("max_tokens must be at least 1")
        effective_max = min(max_tokens, effective_max)
    service = VLLMService()
    try:
        await service.get_model()
        tokens = await service.tokenize_chat(
            prompt,
            system_prompt=system_prompt,
            enable_thinking=enable_thinking,
            timeout=timeout,
        )
        samples = await service.sample_completions(
            tokens,
            n=1,
            temperature=temperature,
            max_tokens=effective_max,
            seed=None if temperature > 0 else 0,
            timeout=timeout,
        )
        if samples[0].truncated:
            print(
                f"Warning: completion truncated at {effective_max} tokens.",
                file=sys.stderr,
            )
        return samples[0].text
    finally:
        await service.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Send a test prompt to the local vLLM service.")
    parser.add_argument("prompt")
    parser.add_argument("--system-prompt")
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help="Fewer generation tokens than BIOPARSER_VLLM_MAX_TOKENS. A larger value is capped.",
    )
    parser.add_argument(
        "--thinking", action="store_true", help="Enable Qwen thinking for this prompt."
    )
    parser.add_argument("--timeout", type=float, default=None, help="Seconds for this request.")
    args = parser.parse_args()

    try:
        response = asyncio.run(
            run_prompt(
                args.prompt,
                system_prompt=args.system_prompt,
                temperature=args.temperature,
                max_tokens=args.max_tokens,
                enable_thinking=args.thinking,
                timeout=args.timeout,
            )
        )
    except VLLMError as exc:
        if not isinstance(
            exc.__cause__,
            (APIConnectionError, APITimeoutError, ConnectError, TimeoutException),
        ):
            raise
        print(vllm_unreachable_message(get_settings().vllm_base_url), file=sys.stderr)
        raise SystemExit(1) from None

    print(response)


if __name__ == "__main__":
    main()
