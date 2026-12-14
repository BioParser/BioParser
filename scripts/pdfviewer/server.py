from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from bioparser.parser import (
    DEFAULT_PARSER_NAME,
    PARSER_BACKENDS,
    ParserArtifact,
    ParserBackendUnavailableError,
    ParserProcessError,
    ParserTimeoutError,
    UnsupportedDocumentError,
    parse_pdf_bytes,
)
from bioparser.parser.backend.factory import get_parser
from bioparser.parser_names import MINERU_PARSER_NAME
from bioparser.services.mineru.client import (
    DEFAULT_BASE_URL,
    DEFAULT_TIER,
    MINERU_TIERS,
    MinerUClient,
    MinerUError,
    MinerUTier,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MiB
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}
_PDF_HEADERS = {
    **_SECURITY_HEADERS,
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "Content-Disposition": 'inline; filename="document.pdf"',
}
logger = logging.getLogger(__name__)


def _mineru_base_url() -> str:
    return os.environ.get("BIOPARSER_MINERU_BASE_URL", DEFAULT_BASE_URL)


def _artifact_key(backend: str, mineru_tier: MinerUTier) -> str:
    if backend == MINERU_PARSER_NAME:
        return f"{backend}:{mineru_tier}"
    return backend


@dataclass
class _Document:
    pdf_bytes: bytes
    artifacts: dict[str, ParserArtifact]


@dataclass
class _Store:
    backend: str = DEFAULT_PARSER_NAME
    mineru_tier: MinerUTier = DEFAULT_TIER
    document: _Document | None = field(default=None)


def _normalize_backend(name: str | None, fallback: str) -> str:
    chosen = fallback if name is None or name == "" else name
    if chosen not in PARSER_BACKENDS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown parser backend {chosen!r}. Choose one of: {', '.join(PARSER_BACKENDS)}.",
        )
    return chosen


def _normalize_mineru_tier(tier: str | None, fallback: MinerUTier) -> MinerUTier:
    chosen = fallback if tier is None or tier == "" else tier
    if chosen not in MINERU_TIERS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown MinerU tier {chosen!r}. Choose one of: {', '.join(MINERU_TIERS)}.",
        )
    return chosen


def _parse_target(request: Request, store: _Store) -> tuple[str, MinerUTier, str]:
    """Backend, MinerU tier and cache key a request asks for. Missing parts keep the last choice."""
    backend = _normalize_backend(request.query_params.get("backend"), store.backend)
    tier = _normalize_mineru_tier(request.query_params.get("tier"), store.mineru_tier)
    return backend, tier, _artifact_key(backend, tier)


async def _parse_or_http_error(
    pdf_bytes: bytes, backend: str, mineru_tier: MinerUTier
) -> ParserArtifact:
    try:
        parser = get_parser(backend, mineru_tier=mineru_tier)
        return await parse_pdf_bytes(parser, pdf_bytes)
    except ParserBackendUnavailableError as exc:
        logger.warning("pdfviewer backend unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Parser backend unavailable") from exc
    except UnsupportedDocumentError as exc:
        logger.warning("pdfviewer unsupported document: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="Unsupported or invalid PDF document") from exc
    except ParserTimeoutError as exc:
        logger.warning("pdfviewer parse timed out")
        raise HTTPException(status_code=504, detail="Parser timed out") from exc
    except ParserProcessError as exc:
        logger.warning("pdfviewer parse failed: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Parser failed") from exc


async def _read_bounded_body(request: Request, limit: int = MAX_UPLOAD_BYTES) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail=f"Request body exceeds {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _load_path(path: Path, backend: str, mineru_tier: MinerUTier) -> _Document:
    pdf_path = path.expanduser().resolve()
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")
    pdf_bytes = pdf_path.read_bytes()
    parser = get_parser(backend, mineru_tier=mineru_tier)
    artifact = asyncio.run(parser.parse(pdf_path))
    key = _artifact_key(backend, mineru_tier)
    return _Document(pdf_bytes=pdf_bytes, artifacts={key: artifact})


def _initial_mineru_tier(value: MinerUTier | None) -> MinerUTier:
    tier = value or os.environ.get("BIOPARSER_MINERU_TIER", DEFAULT_TIER)
    if tier not in MINERU_TIERS:
        raise ParserBackendUnavailableError(
            f"Unknown MinerU tier {tier!r}. Choose one of: {', '.join(MINERU_TIERS)}."
        )
    return tier


def create_app(
    initial_pdf: Path | None = None,
    *,
    backend: str = DEFAULT_PARSER_NAME,
    mineru_tier: MinerUTier | None = None,
) -> FastAPI:
    store = _Store(
        backend=_normalize_backend(backend, DEFAULT_PARSER_NAME),
        mineru_tier=_initial_mineru_tier(mineru_tier),
    )
    if initial_pdf is not None:
        store.document = _load_path(initial_pdf, store.backend, store.mineru_tier)

    app = FastAPI(title="BioParser PDF viewer", docs_url=None, redoc_url=None)

    def _cached_artifact(cache_key: str) -> ParserArtifact:
        if store.document is None:
            raise HTTPException(status_code=404, detail="No document loaded")
        artifact = store.document.artifacts.get(cache_key)
        if artifact is None:
            raise HTTPException(
                status_code=404,
                detail=f"No cached parse for {cache_key!r}. Re-parse to create one.",
            )
        return artifact

    @app.get("/mineru-options.json")
    async def get_mineru_options() -> dict[str, object]:
        base_url = _mineru_base_url()
        reachable = False
        served: list[MinerUTier] = []
        error: str | None = None
        try:
            served = list(await MinerUClient.served_tiers(base_url))
            reachable = bool(served)
        except MinerUError:
            logger.exception("MinerU tier list unavailable")
            error = "probe failed"
            # Assume every tier might work until proven otherwise; do not disable flash on a probe error.
            served = list(MINERU_TIERS)
        return {
            "base_url": base_url,
            "tiers": list(MINERU_TIERS),
            "served": served,
            "active": store.mineru_tier,
            "reachable": reachable,
            "error": error,
        }

    @app.get("/cache.json")
    def get_cache() -> dict[str, object]:
        cached = list(store.document.artifacts) if store.document is not None else []
        return {"active": _artifact_key(store.backend, store.mineru_tier), "cached": cached}

    @app.get("/artifact.json")
    def get_artifact(request: Request) -> Response:
        backend, tier, cache_key = _parse_target(request, store)
        artifact = _cached_artifact(cache_key)
        store.backend = backend
        store.mineru_tier = tier
        return Response(content=artifact.model_dump_json(), media_type="application/json")

    @app.get("/document.pdf")
    def get_document() -> Response:
        if store.document is None:
            raise HTTPException(status_code=404, detail="No document loaded")
        return Response(
            content=store.document.pdf_bytes,
            media_type="application/pdf",
            headers=_PDF_HEADERS,
        )

    @app.post("/parse")
    async def parse_upload(request: Request) -> Response:
        backend, tier, cache_key = _parse_target(request, store)
        pdf_bytes = await _read_bounded_body(request)
        if not pdf_bytes:
            raise HTTPException(status_code=400, detail="Empty request body")
        artifact = await _parse_or_http_error(pdf_bytes, backend, tier)
        store.backend = backend
        store.mineru_tier = tier
        store.document = _Document(pdf_bytes=pdf_bytes, artifacts={cache_key: artifact})
        return Response(
            content=artifact.model_dump_json(),
            media_type="application/json",
            headers=_SECURITY_HEADERS,
        )

    @app.post("/reparse")
    async def reparse_current(request: Request) -> Response:
        document = store.document
        if document is None:
            raise HTTPException(status_code=404, detail="No document loaded")
        backend, tier, cache_key = _parse_target(request, store)
        artifact = await _parse_or_http_error(document.pdf_bytes, backend, tier)
        store.backend = backend
        store.mineru_tier = tier
        document.artifacts[cache_key] = artifact
        return Response(
            content=artifact.model_dump_json(),
            media_type="application/json",
            headers=_SECURITY_HEADERS,
        )

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers=_SECURITY_HEADERS)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
