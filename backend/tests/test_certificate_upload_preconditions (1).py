from __future__ import annotations

import unittest

from fastapi import HTTPException, Response

from backend.app.api.academic import upload_certificate_file


class _TrackingRequest:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.stream_consumed = False

    async def stream(self):
        self.stream_consumed = True
        yield self.body


class _UnexpectedService:
    max_upload_bytes = 2_000_000

    def attach_file_for_student(self, *args, **kwargs):
        raise AssertionError("O serviço não deve ser chamado sem precondições válidas.")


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


if __name__ == "__main__":
    unittest.main()
