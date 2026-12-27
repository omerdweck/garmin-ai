"""A certificate authority and one server certificate for the faked hosts, for this run only."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

out, hosts = Path(sys.argv[1]), sys.argv[2:]
out.mkdir(parents=True, exist_ok=True)
now = datetime.now(timezone.utc)


def build(name: str, key, issuer, signer, extensions):
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(issuer).public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=60))
    )
    for extension, critical in extensions:
        builder = builder.add_extension(extension, critical)
    return builder.sign(signer, hashes.SHA256())


ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "loadtest CA")])
usage = x509.KeyUsage(False, False, False, False, False, True, True, False, False)
ca = build("loadtest CA", ca_key, ca_name, ca_key, [
    (x509.BasicConstraints(ca=True, path_length=0), True), (usage, True),
    (x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False),
])
server = build("loadtest", key, ca_name, ca_key, [
    (x509.SubjectAlternativeName([x509.DNSName(h) for h in hosts]), False),
    (x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False),
])
pem = serialization.Encoding.PEM
(out / "ca.pem").write_bytes(ca.public_bytes(pem))
(out / "server.pem").write_bytes(
    key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()) + server.public_bytes(pem)
)
