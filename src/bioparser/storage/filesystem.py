from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import threading
import time
import uuid
import weakref
from pathlib import Path

from pydantic import Field, ValidationError

from bioparser.artifact_paths import (
    ArtifactPathError,
    ArtifactPathTraversalError,
    validate_artifact_path,
)
from bioparser.hashing import sha256_bytes
from bioparser.storage.errors import (
    ArtifactAlreadyExistsError,
    ArtifactNotFoundError,
    InvalidArtifactPathError,
    StorageConfigurationError,
    StorageError,
    StoragePathTraversalError,
    StoragePayloadError,
)
from bioparser.storage.models import (
    ArtifactMetadata,
    StoredArtifact,
)

LOGGER = logging.getLogger(__name__)
# Windows NTFS raises transient PermissionError when os.replace() and open() race on
# the same metadata file, or when open() races with unlink() on a superseded data blob.
_RETRY_ON_PERMISSION_ERROR = os.name == "nt"
# On Windows, Path.resolve() asks for the final path of a file two times. When a concurrent
# os.replace() or unlink() changes the file between the two calls, Path.resolve() returns
# the extended-length form (\\?\C:\...). That form is not relative to root_path.
_EXTENDED_PATH_PREFIX = "\\\\?\\"
_EXTENDED_UNC_PATH_PREFIX = "\\\\?\\UNC\\"


def _resolve_path(path: Path) -> Path:
    """Resolve ``path`` like ``Path.resolve()``, but without a Windows extended-length prefix."""
    resolved = path.resolve()
    text = str(resolved)
    if text.startswith(_EXTENDED_UNC_PATH_PREFIX):
        return Path("\\\\" + text.removeprefix(_EXTENDED_UNC_PATH_PREFIX))
    if text.startswith(_EXTENDED_PATH_PREFIX):
        return Path(text.removeprefix(_EXTENDED_PATH_PREFIX))
    return resolved


class FileBlobMetadata(ArtifactMetadata):
    """Storage-local metadata envelope tracking the active filesystem blob."""

    blob_id: str = Field(min_length=1)

    def to_artifact_metadata(self) -> ArtifactMetadata:
        """Convert to public ArtifactMetadata contract without internal storage fields."""
        data = self.model_dump()
        data.pop("blob_id", None)
        return ArtifactMetadata.model_validate(data)


class _PathLock:
    """Weak-referenceable lock wrapper for serializing in-process replace() calls per path."""

    def __init__(self) -> None:
        self.lock = threading.Lock()


class FileSystemArtifactStorage:
    """Local filesystem implementation of the ArtifactStorage interface.

    Stores artifacts within a configurable root directory using a blob-pointer layout:
      - Payload content: `{artifact_path}.{blob_id}.data`
      - Metadata JSON:   `{artifact_path}.meta.json`

    Payloads are written as immutable blobs first, then the metadata JSON file is
    atomically published as the single commit point:
      - ``store()`` uses exclusive ``os.link`` and raises ``ArtifactAlreadyExistsError`` if
        the artifact already exists (used for immutable pipeline artifacts).
      - ``replace()`` uses atomic ``os.replace`` to update mutable artifacts (such as curator
        ETS edits) and removes superseded blobs after the commit.
    All operations validate that generated paths remain strictly within the storage root.
    """

    _MAX_REPLACE_RETRIES = 10
    _WINDOWS_IO_RETRIES = 20
    _WINDOWS_IO_RETRY_DELAY_S = 0.01

    def __init__(self, root_path: Path | str, *, create_root: bool = True) -> None:
        self.root_path = _resolve_path(Path(root_path))
        self._replace_locks_guard = threading.Lock()
        self._replace_locks: weakref.WeakValueDictionary[str, _PathLock] = (
            weakref.WeakValueDictionary()
        )
        if create_root:
            self.root_path.mkdir(parents=True, exist_ok=True)
        elif not self.root_path.is_dir():
            raise StorageConfigurationError("Configured storage root directory does not exist")

    def _get_replace_lock(self, artifact_path: str) -> _PathLock:
        with self._replace_locks_guard:
            entry = self._replace_locks.get(artifact_path)
            if entry is None:
                entry = _PathLock()
                self._replace_locks[artifact_path] = entry
            return entry

    def _validate_artifact_path(self, artifact_path: str) -> None:
        try:
            validate_artifact_path(artifact_path)
        except ArtifactPathTraversalError as exc:
            LOGGER.warning("Path traversal attempt blocked")
            raise StoragePathTraversalError(str(exc)) from exc
        except ArtifactPathError as exc:
            raise InvalidArtifactPathError(str(exc)) from exc

    def _get_metadata_path(self, artifact_path: str) -> Path:
        self._validate_artifact_path(artifact_path)
        metadata_path = _resolve_path(self.root_path / f"{artifact_path}.meta.json")
        if not metadata_path.is_relative_to(self.root_path) or metadata_path == self.root_path:
            raise StoragePathTraversalError(
                f"Generated artifact path escapes storage root: {artifact_path}"
            )
        return metadata_path

    def _get_blob_data_path(self, artifact_path: str, blob_id: str) -> Path:
        self._validate_artifact_path(artifact_path)
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", blob_id):
            raise StoragePathTraversalError(f"Invalid blob ID in metadata for {artifact_path}")
        content_path = _resolve_path(self.root_path / f"{artifact_path}.{blob_id}.data")
        if not content_path.is_relative_to(self.root_path) or content_path == self.root_path:
            raise StoragePathTraversalError(
                f"Generated artifact path escapes storage root: {artifact_path}"
            )
        return content_path

    def _read_metadata_text(self, metadata_path: Path) -> str:
        # On Windows, opening metadata_path while a concurrent os.replace() commits can
        # briefly raise PermissionError; retry briefly before failing.
        for attempt in range(self._WINDOWS_IO_RETRIES):
            try:
                return metadata_path.read_text(encoding="utf-8")
            except PermissionError:
                if not _RETRY_ON_PERMISSION_ERROR or attempt == self._WINDOWS_IO_RETRIES - 1:
                    raise
                time.sleep(self._WINDOWS_IO_RETRY_DELAY_S)
        raise AssertionError("unreachable")

    def _read_file_blob_metadata(self, artifact_path: str) -> FileBlobMetadata:
        metadata_path = self._get_metadata_path(artifact_path)
        if not metadata_path.is_file():
            raise ArtifactNotFoundError(f"Artifact metadata not found: {artifact_path}")

        # Errors name the cause's type, not its text: OSError text holds absolute
        # paths and pydantic text holds parts of the file. The cause stays on the
        # chain (`from exc`), where the log formatter redacts its text.
        try:
            raw_json = self._read_metadata_text(metadata_path)
            return FileBlobMetadata.model_validate_json(raw_json)
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError(f"Artifact metadata not found: {artifact_path}") from exc
        except (ValidationError, ValueError) as exc:
            LOGGER.error(
                "Corrupted metadata for artifact %s: %s", artifact_path, type(exc).__name__
            )
            raise StoragePayloadError(
                f"Corrupted metadata for artifact {artifact_path}: {type(exc).__name__}"
            ) from exc
        except OSError as exc:
            LOGGER.exception("Filesystem OSError reading metadata for %s", artifact_path)
            raise StorageError(
                f"Failed to read metadata for {artifact_path}: {type(exc).__name__}"
            ) from exc

    def _read_content(self, artifact_path: str, meta: FileBlobMetadata) -> bytes:
        data_path = self._get_blob_data_path(artifact_path, meta.blob_id)
        if not data_path.is_file():
            raise ArtifactNotFoundError(f"Artifact content not found: {artifact_path}")

        try:
            content = data_path.read_bytes()
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError(f"Artifact content not found: {artifact_path}") from exc
        except PermissionError as exc:
            # On Windows, opening a superseded blob marked delete-pending by a concurrent
            # replace() or delete() raises PermissionError instead of FileNotFoundError.
            if _RETRY_ON_PERMISSION_ERROR:
                current_blob_id: str | None = None
                superseded = False
                try:
                    current_blob_id = self._read_file_blob_metadata(artifact_path).blob_id
                except ArtifactNotFoundError:
                    superseded = True
                except StorageError:
                    pass
                if superseded or (current_blob_id is not None and current_blob_id != meta.blob_id):
                    raise ArtifactNotFoundError(
                        f"Artifact content not found: {artifact_path}"
                    ) from exc
            raise StorageError(
                f"Failed to read artifact {artifact_path}: {type(exc).__name__}"
            ) from exc
        except OSError as exc:
            raise StorageError(
                f"Failed to read artifact {artifact_path}: {type(exc).__name__}"
            ) from exc

        if meta.size_bytes is not None and len(content) != meta.size_bytes:
            raise StoragePayloadError(
                f"Artifact {artifact_path} content size ({len(content)}) does not match "
                f"metadata size_bytes ({meta.size_bytes})"
            )

        return content

    def _prepare_metadata(self, content: bytes, metadata: ArtifactMetadata) -> ArtifactMetadata:
        if metadata.size_bytes is None:
            metadata = metadata.model_copy(update={"size_bytes": len(content)})
        elif metadata.size_bytes != len(content):
            raise StoragePayloadError(
                f"Metadata size_bytes ({metadata.size_bytes}) does not match "
                f"content length ({len(content)})"
            )

        checksum = sha256_bytes(content)
        if metadata.checksum is None:
            metadata = metadata.model_copy(update={"checksum": checksum})
        elif metadata.checksum != checksum:
            raise StoragePayloadError(
                f"Metadata checksum ({metadata.checksum}) does not match "
                f"content checksum ({checksum})"
            )
        return metadata

    def _store(
        self,
        content: bytes,
        metadata: ArtifactMetadata,
    ) -> str:
        aid = metadata.artifact_path

        metadata_path = self._get_metadata_path(aid)
        if metadata_path.is_file():
            LOGGER.debug("Artifact already exists: %s", aid)
            raise ArtifactAlreadyExistsError(f"Artifact already exists: {aid}")

        metadata = self._prepare_metadata(content, metadata)

        blob_id = uuid.uuid4().hex
        blob_meta = FileBlobMetadata(
            **metadata.model_dump(),
            blob_id=blob_id,
        )

        blob_data_path = self._get_blob_data_path(aid, blob_id)

        tmp_meta_path = metadata_path.parent / f".tmp_{blob_id}.meta.json"

        blob_written = False
        tmp_meta_written = False
        committed = False

        try:
            # Ensure parent directories exist for both metadata and data
            metadata_path.parent.mkdir(parents=True, exist_ok=True)
            blob_data_path.parent.mkdir(parents=True, exist_ok=True)

            blob_data_path.write_bytes(content)
            blob_written = True

            tmp_meta_path.write_text(blob_meta.model_dump_json(indent=2), encoding="utf-8")
            tmp_meta_written = True

            try:
                os.link(tmp_meta_path, metadata_path)
                committed = True
                LOGGER.debug("Successfully stored artifact: %s", aid)
            except FileExistsError as exc:
                LOGGER.debug("Artifact already exists (race collision): %s", aid)
                raise ArtifactAlreadyExistsError(f"Artifact already exists: {aid}") from exc

        except (ArtifactAlreadyExistsError, StoragePayloadError, InvalidArtifactPathError):
            raise
        except OSError as exc:
            LOGGER.exception("Filesystem OSError writing artifact %s", aid)
            raise StorageError(f"Failed to write artifact {aid}: {type(exc).__name__}") from exc
        finally:
            if tmp_meta_written:
                with contextlib.suppress(OSError):
                    tmp_meta_path.unlink(missing_ok=True)
            if not committed and blob_written:
                with contextlib.suppress(OSError):
                    blob_data_path.unlink(missing_ok=True)

        return aid

    def _atomic_replace_metadata(self, tmp_meta_path: Path, metadata_path: Path) -> None:
        # On Windows, os.replace can briefly raise PermissionError while a concurrent reader
        # holds metadata_path open; retry briefly before failing.
        for attempt in range(self._WINDOWS_IO_RETRIES):
            try:
                os.replace(tmp_meta_path, metadata_path)
                return
            except PermissionError:
                if not _RETRY_ON_PERMISSION_ERROR or attempt == self._WINDOWS_IO_RETRIES - 1:
                    raise
                time.sleep(self._WINDOWS_IO_RETRY_DELAY_S)

    def _replace(
        self,
        content: bytes,
        metadata: ArtifactMetadata,
    ) -> str:
        aid = metadata.artifact_path
        metadata_path = self._get_metadata_path(aid)
        metadata = self._prepare_metadata(content, metadata)

        path_lock = self._get_replace_lock(aid)
        with path_lock.lock:
            old_blob_id: str | None = None
            if metadata_path.is_file():
                with contextlib.suppress(StorageError):
                    old_blob_id = self._read_file_blob_metadata(aid).blob_id

            blob_id = uuid.uuid4().hex
            blob_meta = FileBlobMetadata(
                **metadata.model_dump(),
                blob_id=blob_id,
            )
            blob_data_path = self._get_blob_data_path(aid, blob_id)
            tmp_meta_path = metadata_path.parent / f".tmp_{blob_id}.meta.json"

            blob_written = False
            tmp_meta_written = False
            committed = False

            try:
                metadata_path.parent.mkdir(parents=True, exist_ok=True)
                blob_data_path.parent.mkdir(parents=True, exist_ok=True)

                blob_data_path.write_bytes(content)
                blob_written = True

                tmp_meta_path.write_text(blob_meta.model_dump_json(indent=2), encoding="utf-8")
                tmp_meta_written = True

                self._atomic_replace_metadata(tmp_meta_path, metadata_path)
                committed = True
                tmp_meta_written = False
                LOGGER.debug("Successfully replaced artifact: %s", aid)
            except OSError as exc:
                LOGGER.exception("Filesystem OSError replacing artifact %s", aid)
                raise StorageError(f"Failed to write artifact {aid}: {type(exc).__name__}") from exc
            finally:
                if tmp_meta_written:
                    with contextlib.suppress(OSError):
                        tmp_meta_path.unlink(missing_ok=True)
                if not committed and blob_written:
                    with contextlib.suppress(OSError):
                        blob_data_path.unlink(missing_ok=True)

            if old_blob_id is not None and old_blob_id != blob_id:
                with contextlib.suppress(
                    OSError, StoragePathTraversalError, InvalidArtifactPathError
                ):
                    self._get_blob_data_path(aid, old_blob_id).unlink(missing_ok=True)

        return aid

    def _read_current_artifact(self, artifact_path: str) -> tuple[FileBlobMetadata, bytes]:
        # Retry if a concurrent replace() swapped metadata and unlinked the old blob
        # between reading metadata and opening the blob file.
        record = self._read_file_blob_metadata(artifact_path)
        for _ in range(self._MAX_REPLACE_RETRIES):
            try:
                content = self._read_content(artifact_path, record)
                return record, content
            except ArtifactNotFoundError:
                refreshed = self._read_file_blob_metadata(artifact_path)
                if refreshed.blob_id == record.blob_id:
                    raise
                record = refreshed
        try:
            return record, self._read_content(artifact_path, record)
        except ArtifactNotFoundError as exc:
            refreshed = self._read_file_blob_metadata(artifact_path)
            if refreshed.blob_id != record.blob_id:
                raise StorageError(
                    f"Artifact {artifact_path} changed concurrently during read"
                ) from exc
            raise

    def _retrieve(self, artifact_path: str) -> bytes:
        _, content = self._read_current_artifact(artifact_path)
        return content

    def _retrieve_metadata(self, artifact_path: str) -> ArtifactMetadata:
        record = self._read_file_blob_metadata(artifact_path)
        for _ in range(self._MAX_REPLACE_RETRIES):
            blob_path = self._get_blob_data_path(artifact_path, record.blob_id)
            if blob_path.is_file():
                return record.to_artifact_metadata()
            refreshed = self._read_file_blob_metadata(artifact_path)
            if refreshed.blob_id == record.blob_id:
                raise ArtifactNotFoundError(f"Artifact content not found: {artifact_path}")
            record = refreshed
        blob_path = self._get_blob_data_path(artifact_path, record.blob_id)
        if not blob_path.is_file():
            refreshed = self._read_file_blob_metadata(artifact_path)
            if refreshed.blob_id != record.blob_id:
                raise StorageError(f"Artifact {artifact_path} changed concurrently during read")
            raise ArtifactNotFoundError(f"Artifact content not found: {artifact_path}")
        return record.to_artifact_metadata()

    def _retrieve_artifact(self, artifact_path: str) -> StoredArtifact:
        record, content = self._read_current_artifact(artifact_path)
        return StoredArtifact(content=content, metadata=record.to_artifact_metadata())

    def _exists(self, artifact_path: str) -> bool:
        self._validate_artifact_path(artifact_path)
        metadata_path = self._get_metadata_path(artifact_path)
        return metadata_path.is_file()

    # Local file I/O has no async form, so it runs on a thread.

    async def store(self, content: bytes, metadata: ArtifactMetadata) -> str:
        return await asyncio.to_thread(self._store, content, metadata)

    async def replace(self, content: bytes, metadata: ArtifactMetadata) -> str:
        return await asyncio.to_thread(self._replace, content, metadata)

    async def retrieve(self, artifact_path: str) -> bytes:
        return await asyncio.to_thread(self._retrieve, artifact_path)

    async def retrieve_metadata(self, artifact_path: str) -> ArtifactMetadata:
        return await asyncio.to_thread(self._retrieve_metadata, artifact_path)

    async def retrieve_artifact(self, artifact_path: str) -> StoredArtifact:
        return await asyncio.to_thread(self._retrieve_artifact, artifact_path)

    async def exists(self, artifact_path: str) -> bool:
        return await asyncio.to_thread(self._exists, artifact_path)
