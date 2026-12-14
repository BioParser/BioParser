from threading import Event

from bioparser.extract.backend.factory import get_extractor
from bioparser.extract.protocol import Extractor
from bioparser.jobs.queue import ExtractJobMessage, JobConsumer
from bioparser.jobs.queue.dramatiq import DramatiqJobConsumer
from bioparser.logging_config import setup_logging
from bioparser.services.vllm import VLLMService
from bioparser.storage.filesystem import FileSystemArtifactStorage
from bioparser.worker.health import LivenessServer
from bioparser.worker.process import install_shutdown

from .before_claim import vllm_before_claim
from .config import ExtractWorkerSettings
from .handler import ExtractJobHandler


def build_worker(
    settings: ExtractWorkerSettings,
) -> tuple[JobConsumer[ExtractJobMessage], ExtractJobHandler]:
    storage = FileSystemArtifactStorage(settings.artifact_storage_path)
    queue: JobConsumer[ExtractJobMessage] = DramatiqJobConsumer.from_redis(
        str(settings.redis_url),
        password=settings.redis_password,
        name=settings.extract_queue_name,
        model=ExtractJobMessage,
        timeout_s=settings.redis_timeout_seconds,
        time_limit_ms=round(settings.extract_time_limit_seconds * 1000),
        max_retries=settings.extract_max_retries,
    )
    vllm = VLLMService()
    default_config = settings.default_extractor_config()

    def extractor_factory(name: str) -> Extractor:
        return get_extractor(name, vllm=vllm, default_config=default_config)

    handler = ExtractJobHandler(
        database_url=str(settings.database_url),
        database_password=settings.database_password,
        storage=storage,
        extractor_factory=extractor_factory,
        max_claims=settings.extract_max_claims,
        vllm=vllm,
        before_claim=vllm_before_claim(vllm),
    )
    return queue, handler


def main() -> None:
    settings = ExtractWorkerSettings()  # type: ignore[call-arg]
    setup_logging(settings.log_level)
    liveness = LivenessServer(settings.liveness_port)
    liveness.start()
    queue: JobConsumer[ExtractJobMessage] | None = None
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
