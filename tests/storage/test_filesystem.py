from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import NoReturn

import pytest
from pydantic import ValidationError

from bioparser.artifact_paths import ARTIFACT_PATH_MAX_SEGMENT_LENGTH
from bioparser.hashing import sha256_bytes
from bioparser.storage import (
    ArtifactAlreadyExistsError,
    ArtifactMetadata,
    ArtifactNotFoundError,
    ArtifactStorage,
    FileSystemArtifactStorage,
    InvalidArtifactPathError,
    StorageConfigurationError,
    StorageError,
    StoragePathTraversalError,
    StoragePayloadError,
)
from bioparser.storage.filesystem import FileBlobMetadata

pytestmark = pytest.mark.anyio


@pytest.fixture
def storage(tmp_path: Path) -> FileSystemArtifactStorage:
    root = tmp_path / "artifacts"
    return FileSystemArtifactStorage(root)


class TestProtocolConformance:
    async def test_implements_protocol(self, storage: FileSystemArtifactStorage) -> None:
        assert isinstance(storage, ArtifactStorage)


class TestBasicStorageOperations:
    async def test_store_and_retrieve_pdf(self, storage: FileSystemArtifactStorage) -> None:
        pdf_bytes = b"%PDF-1.4\n%some test pdf content\n%%EOF"

        artifact_path = "pdf/dummy_hash/1"
        metadata = ArtifactMetadata(
            artifact_path=artifact_path,
            media_type="application/pdf",
        )

        assert not await storage.exists(artifact_path)

        returned_id = await storage.store(pdf_bytes, metadata)
        assert returned_id == artifact_path

        # Verify blob-pointer flat layout on disk
        meta_json = (storage.root_path / f"{artifact_path}.meta.json").read_text(encoding="utf-8")
        blob_record = FileBlobMetadata.model_validate_json(meta_json)
        assert blob_record.blob_id is not None
        assert (storage.root_path / f"{artifact_path}.{blob_record.blob_id}.data").is_file()
        assert (storage.root_path / f"{artifact_path}.meta.json").is_file()

        assert await storage.exists(artifact_path)

        retrieved_bytes = await storage.retrieve(artifact_path)
        assert retrieved_bytes == pdf_bytes

        retrieved_meta = await storage.retrieve_metadata(artifact_path)
        assert retrieved_meta.artifact_path == artifact_path
        assert retrieved_meta.media_type == "application/pdf"

        assert retrieved_meta.size_bytes == len(pdf_bytes)
        assert retrieved_meta.checksum == sha256_bytes(pdf_bytes)

        stored_artifact = await storage.retrieve_artifact(artifact_path)
        assert stored_artifact.content == pdf_bytes
        assert stored_artifact.metadata == retrieved_meta

    async def test_store_and_retrieve_json_parser_output(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        json_bytes = b'{"schema_version": "1", "pages": []}'

        artifact_path = "pdf/dummy_hash/1"
        metadata = ArtifactMetadata(
            artifact_path=artifact_path,
            media_type="application/json",
            content_schema_version="1",
        )

        returned_id = await storage.store(json_bytes, metadata)
        assert returned_id == artifact_path
        assert await storage.exists(artifact_path)

        retrieved = await storage.retrieve(artifact_path)
        assert retrieved == json_bytes

        retrieved_meta = await storage.retrieve_metadata(artifact_path)
        assert retrieved_meta.content_schema_version == "1"
        assert retrieved_meta.media_type == "application/json"

    async def test_store_keeps_a_matching_checksum(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        content = b"%PDF-1.4\n%%EOF"
        checksum = sha256_bytes(content)
        metadata = ArtifactMetadata(
            artifact_path=f"pdf/{checksum}",
            media_type="application/pdf",
            checksum=checksum,
        )

        await storage.store(content, metadata)

        assert (await storage.retrieve_metadata(f"pdf/{checksum}")).checksum == checksum


class TestDuplicateUploadBehavior:
    async def test_store_duplicate_raises(self, storage: FileSystemArtifactStorage) -> None:

        artifact_path = "pdf/dummy_hash/1"
        metadata = ArtifactMetadata(
            artifact_path=artifact_path,
            media_type="application/pdf",
        )
        await storage.store(b"content", metadata)

        metadata2 = ArtifactMetadata(
            artifact_path=artifact_path,
            media_type="application/pdf",
        )
        with pytest.raises(ArtifactAlreadyExistsError) as exc_info:
            await storage.store(b"content", metadata2)
        assert artifact_path in str(exc_info.value)

        # Content should remain unchanged
        assert await storage.retrieve(artifact_path) == b"content"

    async def test_concurrent_exclusive_stores_race(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        import concurrent.futures

        content = b"race-content"
        artifact_path = "race_condition_test"

        metadata = ArtifactMetadata(
            artifact_path=artifact_path,
            media_type="application/pdf",
        )

        results = []
        errors = []

        def _worker(worker_id: int) -> None:
            asyncio.run(storage.store(content, metadata))
            results.append(worker_id)

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(_worker, i) for i in range(4)]
            for future in concurrent.futures.as_completed(futures):
                try:
                    future.result()
                except ArtifactAlreadyExistsError as exc:
                    errors.append(exc)

        assert len(results) == 1
        assert len(errors) == 3
        stored = await storage.retrieve_artifact(artifact_path)
        assert stored.content == content
        assert stored.metadata.size_bytes == len(stored.content)


class TestReplaceBehavior:
    async def test_replace_creates_and_overwrites_artifact_cleaning_old_blob(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        artifact_path = "jobs/3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34/ets-edits"
        meta = ArtifactMetadata(artifact_path=artifact_path, media_type="application/json")

        await storage.replace(b'{"schema_version":"1","rows":{"1":{"sex":"male"}}}', meta)
        assert await storage.retrieve(artifact_path) == (
            b'{"schema_version":"1","rows":{"1":{"sex":"male"}}}'
        )
        first_blobs = list(storage.root_path.glob(f"{artifact_path}.*.data"))
        assert len(first_blobs) == 1

        updated = b'{"schema_version":"1","rows":{"1":{"sex":"female"}}}'
        await storage.replace(updated, meta)
        assert await storage.retrieve(artifact_path) == updated
        second_blobs = list(storage.root_path.glob(f"{artifact_path}.*.data"))
        assert len(second_blobs) == 1
        assert second_blobs[0] != first_blobs[0]
        assert not first_blobs[0].exists()

    async def test_replace_preserves_previous_artifact_on_payload_error(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        artifact_path = "jobs/3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34/ets-edits"
        await storage.replace(
            b"original",
            ArtifactMetadata(artifact_path=artifact_path, media_type="application/json"),
        )
        with pytest.raises(StoragePayloadError, match="size_bytes"):
            await storage.replace(
                b"new",
                ArtifactMetadata(
                    artifact_path=artifact_path, media_type="application/json", size_bytes=999
                ),
            )
        assert await storage.retrieve(artifact_path) == b"original"

    async def test_concurrent_replace_and_retrieve(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        import concurrent.futures

        artifact_path = "jobs/3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34/ets-edits"
        meta = ArtifactMetadata(artifact_path=artifact_path, media_type="application/json")
        await storage.replace(b'{"v":0}', meta)

        def _writer() -> None:
            for idx in range(1, 25):
                asyncio.run(storage.replace(f'{{"v":{idx}}}'.encode(), meta))

        def _reader() -> list[bytes]:
            seen: list[bytes] = []
            for _ in range(25):
                seen.append(asyncio.run(storage.retrieve(artifact_path)))
            return seen

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            writer = executor.submit(_writer)
            readers = [executor.submit(_reader) for _ in range(2)]
            writer.result()
            for reader in readers:
                values = reader.result()
                assert all(v.startswith(b'{"v":') and v.endswith(b"}") for v in values)

        assert await storage.retrieve(artifact_path) == b'{"v":24}'

    async def test_concurrent_replaces_do_not_leak_superseded_blobs(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        import concurrent.futures

        artifact_path = "jobs/3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34/ets-edits"
        meta = ArtifactMetadata(artifact_path=artifact_path, media_type="application/json")

        def _writer(worker_id: int) -> None:
            for idx in range(15):
                asyncio.run(storage.replace(f'{{"w":{worker_id},"i":{idx}}}'.encode(), meta))

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            futures = [executor.submit(_writer, i) for i in range(4)]
            for future in futures:
                future.result()

        blobs = list(storage.root_path.glob(f"{artifact_path}.*.data"))
        assert len(blobs) == 1
        assert await storage.exists(artifact_path)

    async def test_replace_rejects_traversal_and_checksum_mismatch_and_cleans_up_on_write_error(
        self, storage: FileSystemArtifactStorage, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(StoragePathTraversalError):
            await storage.replace(
                b"bad",
                ArtifactMetadata.model_construct(
                    artifact_path="jobs/../escape", media_type="application/json"
                ),
            )

        artifact_path = "jobs/3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34/ets-edits"
        with pytest.raises(StoragePayloadError, match="checksum"):
            await storage.replace(
                b"content",
                ArtifactMetadata(
                    artifact_path=artifact_path,
                    media_type="application/json",
                    checksum=sha256_bytes(b"different"),
                ),
            )
        assert not await storage.exists(artifact_path)

        monkeypatch.setattr(Path, "write_text", _raise_os_error_with_planted_path)
        with pytest.raises(StorageError):
            await storage.replace(
                b"content",
                ArtifactMetadata(artifact_path=artifact_path, media_type="application/json"),
            )
        assert list(storage.root_path.glob(f"{artifact_path}.*.data")) == []
        assert (
            list(
                (storage.root_path / "jobs" / "3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34").glob(".tmp_*")
            )
            == []
        )

    async def test_windows_transient_permission_error_retries_metadata_read_and_replace(
        self, storage: FileSystemArtifactStorage, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import os

        from bioparser.storage import filesystem as fs_module

        artifact_path = "jobs/3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34/ets-edits"
        meta = ArtifactMetadata(artifact_path=artifact_path, media_type="application/json")
        await storage.replace(b'{"v":1}', meta)

        monkeypatch.setattr(fs_module, "_RETRY_ON_PERMISSION_ERROR", True)
        monkeypatch.setattr(FileSystemArtifactStorage, "_WINDOWS_IO_RETRY_DELAY_S", 0.0)

        real_read_text = Path.read_text
        read_failures = 2

        def flaky_read_text(self: Path, *args: object, **kwargs: object) -> str:
            nonlocal read_failures
            if self.name.endswith(".meta.json") and read_failures > 0:
                read_failures -= 1
                raise PermissionError(13, "Permission denied", str(self))
            return real_read_text(self, *args, **kwargs)  # type: ignore[arg-type]

        real_replace = os.replace
        replace_failures = 2

        def flaky_replace(src: object, dst: object) -> None:
            nonlocal replace_failures
            if replace_failures > 0:
                replace_failures -= 1
                raise PermissionError(13, "Permission denied", str(dst))
            real_replace(src, dst)  # type: ignore[arg-type]

        monkeypatch.setattr(Path, "read_text", flaky_read_text)
        monkeypatch.setattr(os, "replace", flaky_replace)

        await storage.replace(b'{"v":2}', meta)
        assert await storage.retrieve(artifact_path) == b'{"v":2}'
        assert read_failures == 0
        assert replace_failures == 0

    async def test_windows_permission_error_retries_when_blob_superseded(
        self, storage: FileSystemArtifactStorage, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from bioparser.storage import filesystem as fs_module

        artifact_path = "ets_edits/win-superseded"
        meta = ArtifactMetadata(artifact_path=artifact_path, media_type="application/json")
        await storage.store(b'{"v":1}', meta)
        old_blob_path = next(storage.root_path.glob(f"{artifact_path}.*.data"))

        monkeypatch.setattr(fs_module, "_RETRY_ON_PERMISSION_ERROR", True)

        real_read_bytes = Path.read_bytes
        injected = False

        def superseded_read_bytes(self: Path) -> bytes:
            nonlocal injected
            if self == old_blob_path and not injected:
                injected = True
                # Simulate a concurrent replace() rotating metadata while the old blob
                # is still delete-pending on Windows NTFS.
                storage._replace(b'{"v":2}', meta)
                raise PermissionError(13, "Permission denied", str(self))
            return real_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", superseded_read_bytes)

        assert await storage.retrieve(artifact_path) == b'{"v":2}'
        assert injected

        # Simulate a concurrent delete() removing metadata while the blob is delete-pending.
        new_blob_path = next(storage.root_path.glob(f"{artifact_path}.*.data"))

        def deleted_read_bytes(self: Path) -> bytes:
            if self == new_blob_path:
                storage._get_metadata_path(artifact_path).unlink()
                raise PermissionError(13, "Permission denied", str(self))
            return real_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", deleted_read_bytes)
        with pytest.raises(ArtifactNotFoundError, match="metadata not found"):
            await storage.retrieve(artifact_path)

        # A PermissionError on a still-current blob must still surface as StorageError.
        monkeypatch.setattr(Path, "read_bytes", real_read_bytes)
        await storage.replace(b'{"v":3}', meta)

        def always_denied(self: Path) -> bytes:
            raise PermissionError(13, "Permission denied", str(self))

        monkeypatch.setattr(Path, "read_bytes", always_denied)
        with pytest.raises(StorageError, match="Failed to read artifact"):
            await storage.retrieve(artifact_path)

    async def test_windows_extended_length_resolve_result_stays_inside_root(
        self, storage: FileSystemArtifactStorage, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # On Windows, Path.resolve() returns the extended-length form (\\?\C:\...) when a
        # concurrent os.replace() or unlink() changes the file during the call.
        artifact_path = "jobs/3f2b8c1e-9a4d-4f6b-8c2e-1d5a7b9c0e34/ets-edits"
        meta = ArtifactMetadata(artifact_path=artifact_path, media_type="application/json")
        await storage.replace(b'{"v":1}', meta)

        real_resolve = Path.resolve

        def extended_length_resolve(self: Path, strict: bool = False) -> Path:
            resolved = real_resolve(self, strict=strict)
            if self.name.endswith((".meta.json", ".data")):
                return Path("\\\\?\\" + str(resolved))
            return resolved

        monkeypatch.setattr(Path, "resolve", extended_length_resolve)

        await storage.replace(b'{"v":2}', meta)
        assert await storage.retrieve(artifact_path) == b'{"v":2}'
        assert (await storage.retrieve_metadata(artifact_path)).size_bytes == len(b'{"v":2}')
        assert await storage.exists(artifact_path)
        assert len(list(storage.root_path.glob(f"{artifact_path}.*.data"))) == 1


class TestErrorHandling:
    async def test_retrieve_non_existent_raises(self, storage: FileSystemArtifactStorage) -> None:
        with pytest.raises(ArtifactNotFoundError):
            await storage.retrieve("missing-id")

        with pytest.raises(ArtifactNotFoundError):
            await storage.retrieve_metadata("missing-id")

        with pytest.raises(ArtifactNotFoundError):
            await storage.retrieve_artifact("missing-id")

        assert not await storage.exists("missing-id")

    async def test_retrieve_requires_metadata_and_content_agreement(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        # Orphan content file without metadata
        (storage.root_path / "orphan.data").write_bytes(b"content only")
        assert not await storage.exists("orphan")
        with pytest.raises(ArtifactNotFoundError):
            await storage.retrieve("orphan")
        with pytest.raises(ArtifactNotFoundError):
            await storage.retrieve_metadata("orphan")

        # Metadata file exists without content
        meta = FileBlobMetadata(
            artifact_path="a" * 64,
            media_type="application/pdf",
            blob_id="nonexistent-blob",
        )
        (storage.root_path / "metaonly.meta.json").write_text(
            meta.model_dump_json(), encoding="utf-8"
        )
        assert await storage.exists("metaonly")
        with pytest.raises(ArtifactNotFoundError, match="content not found"):
            await storage.retrieve("metaonly")
        with pytest.raises(ArtifactNotFoundError, match="content not found"):
            await storage.retrieve_metadata("metaonly")

    async def test_corrupted_metadata_json_raises_storage_payload_error(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        artifact_path = "corrupted_metadata_test"
        (storage.root_path / f"{artifact_path}.meta.json").write_text(
            "invalid json content", encoding="utf-8"
        )
        # Metadata file exists, so artifact slot is occupied
        assert await storage.exists(artifact_path)
        with pytest.raises(StoragePayloadError, match="Corrupted metadata"):
            await storage.retrieve_metadata(artifact_path)

        meta = ArtifactMetadata(
            artifact_path=artifact_path,
            media_type="application/pdf",
        )
        with pytest.raises(ArtifactAlreadyExistsError):
            await storage.store(b"content", meta)

    async def test_retrieved_content_size_mismatch_raises_storage_payload_error(
        self, storage: FileSystemArtifactStorage
    ) -> None:

        artifact_path = "pdf/dummy_hash/1"
        meta = ArtifactMetadata(
            artifact_path=artifact_path,
            media_type="application/pdf",
        )
        await storage.store(b"expected-length-content", meta)
        blob_path = next(storage.root_path.glob(f"{artifact_path}.*.data"))

        # Truncate content file on disk
        blob_path.write_bytes(b"short")

        with pytest.raises(StoragePayloadError, match="content size .* does not match metadata"):
            await storage.retrieve(artifact_path)

    async def test_size_bytes_mismatch_raises_storage_payload_error(
        self, storage: FileSystemArtifactStorage
    ) -> None:

        artifact_path = "pdf/dummy_hash/1"
        metadata = ArtifactMetadata(
            artifact_path=artifact_path,
            media_type="application/pdf",
            size_bytes=999,
        )
        with pytest.raises(StoragePayloadError, match="Metadata size_bytes"):
            await storage.store(b"short", metadata)

    async def test_checksum_mismatch_raises_storage_payload_error(
        self, storage: FileSystemArtifactStorage
    ) -> None:

        artifact_path = "pdf/dummy_hash/1"
        metadata = ArtifactMetadata(
            artifact_path=artifact_path,
            media_type="application/pdf",
            checksum=sha256_bytes(b"other content"),
        )
        with pytest.raises(StoragePayloadError, match="Metadata checksum"):
            await storage.store(b"content", metadata)
        assert not await storage.exists(artifact_path)

    async def test_uninitialized_root_without_create_root_raises(self, tmp_path: Path) -> None:
        non_existent = tmp_path / "does_not_exist"
        with pytest.raises(StorageConfigurationError) as exc_info:
            FileSystemArtifactStorage(non_existent, create_root=False)
        assert "does_not_exist" not in str(exc_info.value)


PLANTED_PATH = "/srv/planted/secret/dir"


def _raise_os_error_with_planted_path(*_args: object, **_kwargs: object) -> NoReturn:
    raise PermissionError(13, "Permission denied", PLANTED_PATH)


def _assert_names_cause_type_only(
    error: BaseException, artifact_path: str, cause_type: type[BaseException]
) -> None:
    cause = error.__cause__
    assert isinstance(cause, cause_type)  # `from exc` keeps the cause on the chain
    assert PLANTED_PATH in str(cause)  # the text that used to be copied
    message = str(error)
    assert artifact_path in message
    assert cause_type.__name__ in message
    assert PLANTED_PATH not in message


class TestErrorMessagesHideCauseText:
    """Messages keep the artifact path and the cause's type, not the cause's text (#140)."""

    artifact_path = "pdf/dummy_hash/1"

    async def _store(self, storage: FileSystemArtifactStorage) -> None:
        await storage.store(
            b"content",
            ArtifactMetadata(artifact_path=self.artifact_path, media_type="application/pdf"),
        )

    async def test_metadata_read_error(
        self, storage: FileSystemArtifactStorage, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await self._store(storage)
        monkeypatch.setattr(Path, "read_text", _raise_os_error_with_planted_path)

        with pytest.raises(StorageError) as exc_info:
            await storage.retrieve_metadata(self.artifact_path)

        assert type(exc_info.value) is StorageError
        _assert_names_cause_type_only(exc_info.value, self.artifact_path, PermissionError)

    async def test_content_read_error(
        self, storage: FileSystemArtifactStorage, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await self._store(storage)
        monkeypatch.setattr(Path, "read_bytes", _raise_os_error_with_planted_path)

        with pytest.raises(StorageError) as exc_info:
            await storage.retrieve(self.artifact_path)

        assert type(exc_info.value) is StorageError
        _assert_names_cause_type_only(exc_info.value, self.artifact_path, PermissionError)

    async def test_write_error(
        self, storage: FileSystemArtifactStorage, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(Path, "write_bytes", _raise_os_error_with_planted_path)

        with pytest.raises(StorageError) as exc_info:
            await self._store(storage)

        assert type(exc_info.value) is StorageError
        _assert_names_cause_type_only(exc_info.value, self.artifact_path, PermissionError)

    async def test_corrupted_metadata_error_and_log_line(
        self, storage: FileSystemArtifactStorage, caplog: pytest.LogCaptureFixture
    ) -> None:
        # pydantic quotes the bad value, so the planted path is in its text.
        meta_path = storage.root_path / f"{self.artifact_path}.meta.json"
        meta_path.parent.mkdir(parents=True)
        meta_path.write_text(
            f'{{"artifact_path": "{self.artifact_path}", "media_type": "application/pdf",'
            f' "size_bytes": "{PLANTED_PATH}", "blob_id": "b"}}',
            encoding="utf-8",
        )

        with (
            caplog.at_level(logging.ERROR, logger="bioparser.storage.filesystem"),
            pytest.raises(StoragePayloadError) as exc_info,
        ):
            await storage.retrieve_metadata(self.artifact_path)

        _assert_names_cause_type_only(exc_info.value, self.artifact_path, ValidationError)
        assert "Corrupted metadata" in caplog.text
        assert PLANTED_PATH not in caplog.text


class TestPathTraversalDefense:
    @pytest.mark.parametrize(
        "malicious_id",
        [
            ".",
            "..",
        ],
    )
    async def test_path_traversal_tokens_raise(
        self, storage: FileSystemArtifactStorage, malicious_id: str
    ) -> None:
        with pytest.raises(StoragePathTraversalError):
            await storage.retrieve(malicious_id)

    @pytest.mark.parametrize(
        "invalid_id",
        [
            "",
            "   ",
            "\\windows\\path",
            "C:\\Windows\\System32",
            "D:/escaped",
            "C:file",
            "foo\0bar",
            "has space",
            "has@symbol",
            "has\\backslash",
            "has:colon",
            "a" * 513,  # exceeds 512 chars limit
            "/absolute/path",
            "a//b",  # empty segment
            "a/b/",  # trailing empty segment
            "a" * 201,  # exceeds max segment length (200)
        ],
    )
    async def test_invalid_artifact_paths_rejected_by_allowlist(
        self, storage: FileSystemArtifactStorage, invalid_id: str
    ) -> None:
        with pytest.raises(InvalidArtifactPathError):
            await storage.retrieve(invalid_id)

    @pytest.mark.parametrize(
        "invalid_id",
        [
            "../escaped",
            "../../etc/passwd",
            "something/../../root",
            "a/./b",
            "./x",
        ],
    )
    async def test_path_traversal_paths_rejected(
        self, storage: FileSystemArtifactStorage, invalid_id: str
    ) -> None:
        with pytest.raises(StoragePathTraversalError):
            await storage.retrieve(invalid_id)

    async def test_valid_ids_allowed(self, storage: FileSystemArtifactStorage) -> None:
        valid_ids = [
            "3fa85f64-5717-4562-b3fc-2c963f66afa6",
            "doc_123.v1-final",
            "SimpleArtifactID",
            "a" * 150 + "/" + "b" * 150 + "/" + "c" * 200,  # long path, but short segments
            "pdf/f2ca1bb6c7e907d06dafe4687e579fce76b37e4e93b7605022da52e6ccc26fd2/parsed/mineru/1.0",
            "a/b/c/d/e/f/g",
        ]
        for aid in valid_ids:
            storage._validate_artifact_path(aid)

    async def test_store_and_retrieve_with_nested_path(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        artifact_path = "pdf/checksum123/parsed/backend_v1"
        meta = ArtifactMetadata(
            artifact_path=artifact_path,
            media_type="application/json",
        )
        await storage.store(b"nested", meta)

        assert await storage.exists(artifact_path)
        assert await storage.retrieve(artifact_path) == b"nested"

    async def test_store_and_retrieve_with_max_length_last_segment(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        artifact_path = "pdf/" + "a" * ARTIFACT_PATH_MAX_SEGMENT_LENGTH
        meta = ArtifactMetadata(artifact_path=artifact_path, media_type="application/pdf")
        await storage.store(b"%PDF-1.4", meta)

        assert await storage.retrieve(artifact_path) == b"%PDF-1.4"

    async def test_non_string_path_rejected(self, storage: FileSystemArtifactStorage) -> None:
        with pytest.raises(InvalidArtifactPathError):
            await storage.retrieve(123)  # type: ignore[arg-type]

    async def test_path_traversal_attempt_is_logged(
        self, storage: FileSystemArtifactStorage, caplog: pytest.LogCaptureFixture
    ) -> None:
        with (
            caplog.at_level(logging.WARNING, logger="bioparser.storage.filesystem"),
            pytest.raises(StoragePathTraversalError),
        ):
            await storage.retrieve("a/../b")
        assert "Path traversal attempt blocked" in caplog.text

    async def test_path_traversal_log_and_error_leave_the_path_out(
        self, storage: FileSystemArtifactStorage, caplog: pytest.LogCaptureFixture
    ) -> None:
        planted = "planted/../\x1b[2J/home/user/.ssh\nfake log line"
        with (
            caplog.at_level(logging.WARNING, logger="bioparser.storage.filesystem"),
            pytest.raises(StoragePathTraversalError) as exc_info,
        ):
            await storage.retrieve(planted)

        assert "planted" not in caplog.text
        assert "planted" not in str(exc_info.value)

    async def test_invalid_path_error_leaves_the_path_out(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        with pytest.raises(InvalidArtifactPathError) as exc_info:
            await storage.retrieve("planted/has space\n\x1b[2J")

        assert "planted" not in str(exc_info.value)

    async def test_invalid_blob_id_in_metadata_is_left_out_of_the_error(
        self, storage: FileSystemArtifactStorage
    ) -> None:
        artifact_path = "pdf/dummy_hash/1"
        meta_path = storage.root_path / f"{artifact_path}.meta.json"
        meta_path.parent.mkdir(parents=True)
        meta_path.write_text(
            FileBlobMetadata(
                artifact_path=artifact_path,
                media_type="application/pdf",
                blob_id="planted/../secret",
            ).model_dump_json(),
            encoding="utf-8",
        )

        with pytest.raises(StoragePathTraversalError) as exc_info:
            await storage.retrieve(artifact_path)

        message = str(exc_info.value)
        assert artifact_path in message
        assert "planted" not in message

    async def test_symlink_out_of_the_root_is_rejected(
        self, storage: FileSystemArtifactStorage, tmp_path: Path
    ) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        try:
            (storage.root_path / "jobs").symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("this user cannot make symlinks")
        meta = ArtifactMetadata(artifact_path="jobs/escape", media_type="application/json")

        with pytest.raises(StoragePathTraversalError):
            await storage.store(b"x", meta)
        with pytest.raises(StoragePathTraversalError):
            await storage.replace(b"x", meta)
        assert list(outside.iterdir()) == []

    @pytest.mark.parametrize(
        ("extended", "expected"),
        [
            ("\\\\?\\C:\\data\\a.meta.json", "C:\\data\\a.meta.json"),
            ("\\\\?\\UNC\\server\\share\\a.meta.json", "\\\\server\\share\\a.meta.json"),
        ],
    )
    async def test_resolved_paths_drop_the_windows_extended_length_prefix(
        self, monkeypatch: pytest.MonkeyPatch, extended: str, expected: str
    ) -> None:
        from bioparser.storage import filesystem as fs_module

        real_resolve = Path.resolve

        def extended_length_resolve(self: Path, strict: bool = False) -> Path:
            if self.name == "a.meta.json":
                return Path(extended)
            return real_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", extended_length_resolve)
        assert str(fs_module._resolve_path(Path("a.meta.json"))) == expected
