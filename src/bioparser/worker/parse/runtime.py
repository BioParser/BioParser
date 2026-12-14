from threading import Event
from uuid import UUID

from bioparser.jobs.queue import ExtractJobMessage, JobConsumer, JobSubmitter, ParseJobMessage
from bioparser.jobs.queue.dramatiq import DramatiqJobConsumer, DramatiqJobSubmitter
from bioparser.logging_config import setup_logging
from bioparser.parser.backend.factory import get_parser
from bioparser.parser.protocol import PdfParser
from bioparser.storage.filesystem import FileSystemArtifactStorage
from bioparser.worker.health import LivenessServer
from bioparser.worker.process import install_shutdown

from .before_claim import mineru_before_claim
from .config import WorkerSettings
from .handler import ParseJobHandler


def build_worker(
    settings: WorkerSettings,
) -> tuple[JobConsumer[ParseJobMessage], ParseJobHandler]:
    storage = FileSystemArtifactStorage(settings.artifact_storage_path)
    queue: JobConsumer[ParseJobMessage] = DramatiqJobConsumer.from_redis(
        str(settings.redis_url),
        password=settings.redis_password,
        name=settings.parse_queue_name,
        model=ParseJobMessage,
        timeout_s=settings.redis_timeout_seconds,
        time_limit_ms=round(settings.parse_time_limit_seconds * 1000),
        max_retries=settings.parse_max_retries,
    )
    # The extractor process owns retries and the time limit.
    extract_queue: JobSubmitter[ExtractJobMessage] = DramatiqJobSubmitter.from_redis(
        str(settings.redis_url),
        password=settings.redis_password,
        name=settings.extract_queue_name,
        timeout_s=settings.redis_timeout_seconds,
    )
    parser_timeout_s = settings.parser_timeout_seconds

    def parser_factory(name: str) -> PdfParser:
        return get_parser(
            name,
            timeout_s=parser_timeout_s,
            mineru_base_url=str(settings.mineru_base_url),
            mineru_tier=settings.mineru_tier,
        )

    async def enqueue_extraction(job_id: UUID) -> None:
        await extract_queue.submit(ExtractJobMessage(job_id=job_id))

    orig_close = getattr(queue, "close", None)

    def close_queues() -> None:
        try:
            if callable(orig_close):
                orig_close()
        finally:
            close_extract = getattr(extract_queue, "close", None)
            if callable(close_extract):
                close_extract()

    queue.close = close_queues  # type: ignore[attr-defined]

    handler = ParseJobHandler(
        database_url=str(settings.database_url),
        database_password=settings.database_password,
        storage=storage,
        parser_factory=parser_factory,
        max_claims=settings.parse_max_claims,
        before_claim=mineru_before_claim(str(settings.mineru_base_url)),
        enqueue_extraction=enqueue_extraction,
    )
    return queue, handler


def main() -> None:
    # Values come from the environment; mypy only sees the required fields.
    settings = WorkerSettings()  # type: ignore[call-arg]
    setup_logging(settings.log_level)
    liveness = LivenessServer(settings.liveness_port)
    liveness.start()
    queue: JobConsumer[ParseJobMessage] | None = None
    try:
        queue, handler = build_worker(settings)
        is_healthy = getattr(queue, "is_healthy", None)
        if callable(is_healthy):
            liveness.set_check(is_healthy)
        stop = Event()
        install_shutdown(stop)
        queue.consume(handler, stop=stop)
    finally:
        try:
            close_queue = getattr(queue, "close", None)
            if callable(close_queue):
                close_queue()
        finally:
            liveness.close()
