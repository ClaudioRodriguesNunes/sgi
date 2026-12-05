from __future__ import annotations

import asyncio
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi import HTTPException, Response

from backend.app.api.academic import upload_certificate_file
from backend.app.domain.certificates import CertificateFileReference


class _TrackingRequest:
    def __init__(self, body: bytes, *, timeout_seconds: float = 10.0) -> None:
        self.body = body
        self.stream_consumed = False
        self.app = SimpleNamespace(
            state=SimpleNamespace(
                certificate_upload_read_timeout_seconds=timeout_seconds,
            )
        )

    async def stream(self):
        self.stream_consumed = True
        yield self.body


class _BlockingRequest(_TrackingRequest):
    async def stream(self):
        self.stream_consumed = True
        await asyncio.Future()
        yield b""  # pragma: no cover - the injected timeout always cancels first.


class _UnexpectedService:
    max_upload_bytes = 2_000_000

    def attach_file_for_student(self, *args, **kwargs):
        raise AssertionError("O serviço não deve ser chamado sem precondições válidas.")


class _SuccessfulService:
    max_upload_bytes = 2_000_000

    def __init__(self) -> None:
        self.calls = 0

    def attach_file_for_student(self, account, **kwargs):
        self.calls += 1
        content = kwargs["content"]
        return CertificateFileReference(
            file_id="file-timeout-retry",
            metadata_id=kwargs["metadata_id"],
            user_id="student-1",
            original_filename=kwargs["original_filename"],
            storage_reference="ev1_timeout_retry",
            content_hash_algorithm="sha256",
            content_hash="0" * 64,
            extension="pdf",
            size_bytes=len(content),
            mime_type="application/pdf",
            uploaded_at=datetime.now(UTC),
            draft_position=1,
            idempotency_key=kwargs["idempotency_key"],
            request_fingerprint="1" * 64,
            draft_version=2,
        )


class CertificateUploadPreconditionTests(unittest.IsolatedAsyncioTestCase):
    async def _assert_rejected_before_body(
        self,
        *,
        if_match: str | None,
        idempotency_key: str | None,
        content_length: str | None = None,
        body: bytes = b"%PDF-1.4\nconteudo",
        expected_status: int,
    ) -> HTTPException:
        request = _TrackingRequest(body)

        with self.assertRaises(HTTPException) as raised:
            await upload_certificate_file(
                metadata_id="metadata-1",
                request=request,  # type: ignore[arg-type]
                response=Response(),
                x_sgi_filename="certificado.pdf",
                content_type="application/pdf",
                content_length=content_length,
                if_match=if_match,
                idempotency_key=idempotency_key,
                current_account=object(),  # type: ignore[arg-type]
                service=_UnexpectedService(),  # type: ignore[arg-type]
            )

        self.assertEqual(raised.exception.status_code, expected_status)
        self.assertFalse(request.stream_consumed)
        return raised.exception

    async def test_missing_if_match_with_idempotency_key_does_not_consume_body(self) -> None:
        error = await self._assert_rejected_before_body(
            if_match=None,
            idempotency_key="upload-key-1",
            expected_status=428,
        )

        self.assertEqual(error.detail["code"], "PRECONDITION_REQUIRED")

    async def test_missing_idempotency_key_with_if_match_does_not_consume_body(self) -> None:
        error = await self._assert_rejected_before_body(
            if_match='"1"',
            idempotency_key=None,
            expected_status=428,
        )

        self.assertEqual(error.detail["code"], "PRECONDITION_REQUIRED")

    async def test_missing_both_preconditions_does_not_consume_body(self) -> None:
        await self._assert_rejected_before_body(
            if_match=None,
            idempotency_key=None,
            expected_status=428,
        )

    async def test_invalid_if_match_is_rejected_before_body(self) -> None:
        error = await self._assert_rejected_before_body(
            if_match="invalid",
            idempotency_key="upload-key-1",
            expected_status=412,
        )

        self.assertEqual(error.detail["code"], "VERSION_CONFLICT")

    async def test_missing_if_match_precedes_oversized_content_length(self) -> None:
        await self._assert_rejected_before_body(
            if_match=None,
            idempotency_key="upload-key-1",
            content_length="2000001",
            body=b"",
            expected_status=428,
        )

    async def test_read_timeout_has_zero_effect_and_same_intention_can_retry(self) -> None:
        service = _SuccessfulService()
        timed_out_request = _BlockingRequest(
            b"%PDF-1.4\nconteudo",
            timeout_seconds=0.001,
        )
        idempotency_key = "upload-timeout-retry-key"

        with self.assertRaises(HTTPException) as raised:
            await upload_certificate_file(
                metadata_id="metadata-1",
                request=timed_out_request,  # type: ignore[arg-type]
                response=Response(status_code=201),
                x_sgi_filename="certificado.pdf",
                content_type="application/pdf",
                content_length=None,
                if_match='"1"',
                idempotency_key=idempotency_key,
                current_account=object(),  # type: ignore[arg-type]
                service=service,  # type: ignore[arg-type]
            )

        self.assertEqual(raised.exception.status_code, 408)
        self.assertEqual(raised.exception.detail["code"], "UPLOAD_TIMEOUT")
        self.assertTrue(timed_out_request.stream_consumed)
        self.assertEqual(service.calls, 0)

        response = Response(status_code=201)
        retried = await upload_certificate_file(
            metadata_id="metadata-1",
            request=_TrackingRequest(b"%PDF-1.4\nconteudo"),  # type: ignore[arg-type]
            response=response,
            x_sgi_filename="certificado.pdf",
            content_type="application/pdf",
            content_length=None,
            if_match='"1"',
            idempotency_key=idempotency_key,
            current_account=object(),  # type: ignore[arg-type]
            service=service,  # type: ignore[arg-type]
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers["etag"], '"2"')
        self.assertEqual(retried.file_id, "file-timeout-retry")
        self.assertEqual(service.calls, 1)


if __name__ == "__main__":
    unittest.main()
