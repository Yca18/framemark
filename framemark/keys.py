import base64
import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature as _CryptoInvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)

from .exceptions import InvalidSignatureError

# Password hashing for protected key files, the same as the /claim page's. BestAvailableEncryption
# uses 2,048 rounds and has no setting for it, so the PKCS#8 wrapper is written here.
KDF_ITERATIONS = 600_000


def _der(tag: int, *parts: bytes) -> bytes:
    body = b"".join(parts)
    n = len(body)
    size = bytes([n]) if n < 128 else bytes([0x80 | (n.bit_length() + 7) // 8]) + n.to_bytes(
        (n.bit_length() + 7) // 8, "big")
    return bytes([tag]) + size + body


def _encrypt_pkcs8(der: bytes, password: bytes) -> bytes:
    """``der`` as a PEM EncryptedPrivateKeyInfo: PBES2 with PBKDF2-HMAC-SHA256 and AES-256-CBC
    (RFC 8018), which OpenSSL and the /claim page read."""
    def oid(hex_body: str) -> bytes:
        return _der(0x06, bytes.fromhex(hex_body))

    salt, iv = os.urandom(16), os.urandom(16)
    key = PBKDF2HMAC(hashes.SHA256(), 32, salt, KDF_ITERATIONS).derive(password)
    pad = 16 - len(der) % 16
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    data = enc.update(der + bytes([pad]) * pad) + enc.finalize()
    prf = _der(0x30, oid("2a864886f70d0209"), _der(0x05))  # hmacWithSHA256
    rounds = _der(0x02, KDF_ITERATIONS.to_bytes(KDF_ITERATIONS.bit_length() // 8 + 1, "big"))
    kdf = _der(0x30, oid("2a864886f70d01050c"), _der(0x30, _der(0x04, salt), rounds, prf))  # PBKDF2
    cipher = _der(0x30, oid("60864801650304012a"), _der(0x04, iv))  # aes256-CBC
    pbes2 = _der(0x30, oid("2a864886f70d01050d"), _der(0x30, kdf, cipher))
    b64 = base64.b64encode(_der(0x30, pbes2, _der(0x04, data))).decode()
    lines = [b64[i:i + 64] for i in range(0, len(b64), 64)]
    return "\n".join(["-----BEGIN ENCRYPTED PRIVATE KEY-----", *lines,
                      "-----END ENCRYPTED PRIVATE KEY-----", ""]).encode()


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
        if password:
            der = self._key.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption())
            return _encrypt_pkcs8(der, password)
        return self._key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())

    def save(self, path: str | Path, password: bytes | None = None) -> None:
        """Write the key to ``path`` (replacing any file there), readable only by its owner."""
        pem = self.to_pem(password)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags, 0o600), "wb") as f:
            os.chmod(path, 0o600)  # a file that was already there keeps its old mode otherwise
            f.write(pem)

    def sign(self, data: bytes) -> bytes:
        return self._key.sign(data)

    @property
    def public_key(self) -> CreatorPublicKey:
        return CreatorPublicKey(self._key.public_key())
