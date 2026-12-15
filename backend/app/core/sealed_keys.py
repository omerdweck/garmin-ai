"""
Makes the key pair for connecting Garmin from the website, once:

    docker compose run --rm --no-deps -T worker python -m app.core.sealed_keys

prints two .env lines, GARMIN_HANDOFF_PUBLIC_KEY and GARMIN_HANDOFF_PRIVATE_KEY.
A new pair can replace the old one at any time: a handoff lives for a
second or two, so at worst one connect in flight has to be retried.
"""

from app.core.sealed import generate_keypair

if __name__ == "__main__":
    private, public = generate_keypair()
    print(f"GARMIN_HANDOFF_PUBLIC_KEY={public}")
    print(f"GARMIN_HANDOFF_PRIVATE_KEY={private}")
