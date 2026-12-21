# Encrypted credential storage helper. Fernet = AES-128-CBC + HMAC-SHA256 (authenticated), from `cryptography`.
# RCAI_SECRET_KEY may hold several comma-separated keys: the first encrypts, all decrypt (rotation).
from typing import List, Optional

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class SecretsUnavailable(Exception):
    """No RCAI_SECRET_KEY configured: refuse to store credentials rather than keep them in plaintext."""


def _keys(raw: Optional[str]) -> List[str]:
    return [k.strip() for k in (raw or "").split(",") if k.strip()]


class SecretBox:
    def __init__(self, raw_keys: Optional[str]):
        keys = _keys(raw_keys)
        self._f = MultiFernet([Fernet(k) for k in keys]) if keys else None

    @property
    def available(self) -> bool:
        return self._f is not None

    def encrypt(self, plaintext: str) -> str:
        if not self._f:
            raise SecretsUnavailable("RCAI_SECRET_KEY is not set; credentials cannot be stored")
        return self._f.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str) -> str:
        if not self._f:
            raise SecretsUnavailable("RCAI_SECRET_KEY is not set")
        try:
            return self._f.decrypt(token.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise SecretsUnavailable("stored secret cannot be decrypted with the configured keys") from exc

    def rotate(self, token: str) -> str:
        """Re-encrypt under the first (newest) key."""
        if not self._f:
            raise SecretsUnavailable("RCAI_SECRET_KEY is not set")
        return self._f.rotate(token.encode("ascii")).decode("ascii")


def generate_key() -> str:
    return Fernet.generate_key().decode("ascii")
