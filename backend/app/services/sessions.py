from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass


SESSION_COOKIE_NAME = "sgi_session"


class InvalidSessionError(ValueError):
    """Raised when a signed SGI session token cannot be trusted."""


@dataclass(frozen=True, slots=True)
class SessionPayload:
    user_id: str
    issued_at: int
    identity_version: int = 0


class SignedSessionService:
    def __init__(self, secret: str, ttl_seconds: int = 8 * 60 * 60) -> None:
        if not secret:
            raise ValueError("Session secret cannot be empty.")
        self._secret = secret.encode("utf-8")
        self.ttl_seconds = ttl_seconds

    def create_session_token(self, user_id: str, *, identity_version: int = 0) -> str:
        issued_at = int(time.time())
        payload = {"user_id": user_id, "iat": issued_at, "iv": identity_version}
        payload_bytes = json.dumps(
            payload,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        encoded_payload = self._encode(payload_bytes)
        encoded_signature = self._encode(self._sign(encoded_payload.encode("ascii")))
        return f"{encoded_payload}.{encoded_signature}"

    def verify_session_token(self, token: str) -> SessionPayload:
        try:
            encoded_payload, encoded_signature = token.split(".", maxsplit=1)
        except ValueError as exc:
            raise InvalidSessionError("Sessão inválida.") from exc

        expected_signature = self._encode(self._sign(encoded_payload.encode("ascii")))
        if not hmac.compare_digest(encoded_signature, expected_signature):
            raise InvalidSessionError("Sessão inválida.")

        try:
            payload = json.loads(self._decode(encoded_payload).decode("utf-8"))
            user_id = str(payload["user_id"])
            issued_at = int(payload["iat"])
            identity_version = int(payload.get("iv", 0))
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise InvalidSessionError("Sessão inválida.") from exc

        if int(time.time()) - issued_at > self.ttl_seconds:
            raise InvalidSessionError("Sessão expirada.")

        return SessionPayload(
            user_id=user_id,
            issued_at=issued_at,
            identity_version=identity_version,
        )

    def _sign(self, encoded_payload: bytes) -> bytes:
        return hmac.new(self._secret, encoded_payload, hashlib.sha256).digest()

    def _encode(self, value: bytes) -> str:
        return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")

    def _decode(self, value: str) -> bytes:
        padding = "=" * (-len(value) % 4)
        return base64.urlsafe_b64decode((value + padding).encode("ascii"))
