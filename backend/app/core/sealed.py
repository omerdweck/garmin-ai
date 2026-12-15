"""
Public-key "sealing" for handing a Garmin token from the website to the worker.

The website is the only process exposed to the internet, so it holds no key
that can read a stored token. When a member connects Garmin there, the
website logs in, seals the token bundle with the worker's PUBLIC key and
writes the sealed blob to the database. Only the worker holds the PRIVATE
key: it opens the blob and re-encrypts the token with the usual Fernet key.
An attacker inside the website can therefore write a token, never read one.

The construction is the standard one (what libsodium calls a sealed box),
built from the `cryptography` package already in use:
  - a fresh X25519 key pair per message (the sender keeps nothing),
  - X25519 with the recipient's public key -> a shared secret,
  - HKDF-SHA256 over that secret, bound to both public keys -> an AES key,
  - AES-256-GCM, which also detects any tampering.

Wire format (base64url): ephemeral public key (32) | nonce (12) | ciphertext.
"""

import base64
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_INFO = b"garmin-ai token handoff v1"
_RAW = serialization.Encoding.Raw


class SealError(ValueError):
    """The key is malformed, or the blob was not sealed for this key or was altered."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode()


def _unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text.encode())
    except (ValueError, TypeError) as exc:
        raise SealError("not base64") from exc


def _public_bytes(key: X25519PublicKey) -> bytes:
    return key.public_bytes(_RAW, serialization.PublicFormat.Raw)


def _derive(shared: bytes, ephemeral_pub: bytes, recipient_pub: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO + ephemeral_pub + recipient_pub).derive(
        shared
    )


def generate_keypair() -> tuple[str, str]:
    """Returns (private, public), both base64url. Run once, on the server."""
    private = X25519PrivateKey.generate()
    raw_private = private.private_bytes(_RAW, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    return _b64(raw_private), _b64(_public_bytes(private.public_key()))


def seal(public_key: str, plaintext: str) -> str:
    try:
        recipient = X25519PublicKey.from_public_bytes(_unb64(public_key))
    except ValueError as exc:
        raise SealError("bad public key") from exc
    ephemeral = X25519PrivateKey.generate()
    ephemeral_pub = _public_bytes(ephemeral.public_key())
    key = _derive(ephemeral.exchange(recipient), ephemeral_pub, _public_bytes(recipient))
    nonce = os.urandom(12)
    return _b64(ephemeral_pub + nonce + AESGCM(key).encrypt(nonce, plaintext.encode(), None))


def open_sealed(private_key: str, sealed: str) -> str:
    try:
        private = X25519PrivateKey.from_private_bytes(_unb64(private_key))
    except ValueError as exc:
        raise SealError("bad private key") from exc
    blob = _unb64(sealed)
    if len(blob) < 32 + 12 + 16:
        raise SealError("too short")
    ephemeral_pub, nonce, ciphertext = blob[:32], blob[32:44], blob[44:]
    try:
        shared = private.exchange(X25519PublicKey.from_public_bytes(ephemeral_pub))
        key = _derive(shared, ephemeral_pub, _public_bytes(private.public_key()))
        return AESGCM(key).decrypt(nonce, ciphertext, None).decode()
    except (InvalidTag, ValueError) as exc:
        raise SealError("cannot open") from exc
