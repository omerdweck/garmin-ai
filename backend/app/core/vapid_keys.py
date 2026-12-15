"""
Makes this server's Web Push key pair, once:

    docker compose run --rm --no-deps -T worker python -m app.core.vapid_keys

prints two .env lines - VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY - in the
form browsers and pywebpush take: the public key as the raw uncompressed
P-256 point, the private key as the raw 32-byte scalar, both base64url
without padding.

Changing the pair later disconnects every subscribed phone (each browser
subscribed against the old public key), so it's made once and kept.
"""

import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def generate() -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return _b64url(public), _b64url(private)


if __name__ == "__main__":
    public_key, private_key = generate()
    print(f"VAPID_PUBLIC_KEY={public_key}")
    print(f"VAPID_PRIVATE_KEY={private_key}")
