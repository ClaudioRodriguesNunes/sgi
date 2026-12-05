from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass
from secrets import token_bytes


MINIMUM_PASSWORD_LENGTH = 8
MAXIMUM_PASSWORD_LENGTH = 128


class PasswordPolicyError(ValueError):
    """Raised when a local SGI password does not satisfy the active policy."""


def validate_plain_password(plain_password: str) -> None:
    if not plain_password:
        raise PasswordPolicyError("Password cannot be empty.")
    if len(plain_password) < MINIMUM_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"A senha deve ter pelo menos {MINIMUM_PASSWORD_LENGTH} caracteres."
        )
    if len(plain_password) > MAXIMUM_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"A senha deve ter no máximo {MAXIMUM_PASSWORD_LENGTH} caracteres."
        )


@dataclass(frozen=True, slots=True)
class ScryptPasswordHasher:
    n: int = 2**14
    r: int = 8
    p: int = 1
    salt_size: int = 16
    dklen: int = 64

    def hash_password(self, plain_password: str) -> str:
        validate_plain_password(plain_password)

        salt = token_bytes(self.salt_size)
        password_hash = hashlib.scrypt(
            plain_password.encode("utf-8"),
            salt=salt,
            n=self.n,
            r=self.r,
            p=self.p,
            dklen=self.dklen,
        )
        encoded_salt = base64.urlsafe_b64encode(salt).decode("ascii")
        encoded_hash = base64.urlsafe_b64encode(password_hash).decode("ascii")
        return (
            f"scrypt${self.n}${self.r}${self.p}${self.dklen}"
            f"${encoded_salt}${encoded_hash}"
        )

    def verify_password(self, plain_password: str, stored_hash: str) -> bool:
        algorithm, n, r, p, dklen, encoded_salt, encoded_hash = stored_hash.split("$")
        if algorithm != "scrypt":
            raise ValueError("Unsupported password hashing algorithm.")

        expected_hash = base64.urlsafe_b64decode(encoded_hash.encode("ascii"))
        salt = base64.urlsafe_b64decode(encoded_salt.encode("ascii"))
        candidate_hash = hashlib.scrypt(
            plain_password.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=int(dklen),
        )
        return hmac.compare_digest(candidate_hash, expected_hash)
