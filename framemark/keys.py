import base64
from pathlib import Path

from cryptography.exceptions import InvalidSignature as _CryptoInvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)

from .exceptions import InvalidSignatureError


class CreatorPublicKey:
    def __init__(self, key: Ed25519PublicKey):
        self._key = key

    @classmethod
    def from_pem(cls, pem: bytes) -> "CreatorPublicKey":
        return cls(load_pem_public_key(pem))

    @classmethod
    def load(cls, path: str | Path) -> "CreatorPublicKey":
        return cls.from_pem(Path(path).read_bytes())

    @classmethod
    def from_base64(cls, b64: str) -> "CreatorPublicKey":
        raw = base64.b64decode(b64)
        return cls(Ed25519PublicKey.from_public_bytes(raw))

    def to_pem(self) -> bytes:
        return self._key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)

    def to_base64(self) -> str:
        raw = self._key.public_bytes(Encoding.Raw, PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def save(self, path: str | Path) -> None:
        Path(path).write_bytes(self.to_pem())

    def verify(self, signature: bytes, data: bytes) -> None:
        try:
            self._key.verify(signature, data)
        except _CryptoInvalidSignature as e:
            raise InvalidSignatureError("Signature verification failed") from e


class CreatorKey:
    def __init__(self, key: Ed25519PrivateKey):
        self._key = key

    @classmethod
    def generate(cls) -> "CreatorKey":
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def from_pem(cls, pem: bytes, password: bytes | None = None) -> "CreatorKey":
        return cls(load_pem_private_key(pem, password=password))

    @classmethod
    def load(cls, path: str | Path, password: bytes | None = None) -> "CreatorKey":
        return cls.from_pem(Path(path).read_bytes(), password=password)

    def to_pem(self, password: bytes | None = None) -> bytes:
        encryption = BestAvailableEncryption(password) if password else NoEncryption()
        return self._key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, encryption)

    def save(self, path: str | Path, password: bytes | None = None) -> None:
        Path(path).write_bytes(self.to_pem(password))

    def sign(self, data: bytes) -> bytes:
        return self._key.sign(data)

    @property
    def public_key(self) -> CreatorPublicKey:
        return CreatorPublicKey(self._key.public_key())
