"""Generate a self-signed TLS certificate and private key for local dev.

Usage::

    python scripts/gen_dev_certs.py [--out-dir DIR] [--cn HOSTNAME]

Requires the ``cryptography`` package. If it is not installed the script
prints a clear message and exits with code 1 (never crashes with an
unhandled ImportError).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import sys
from pathlib import Path

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
except ImportError:
    print(
        "ERROR: the 'cryptography' package is required to generate dev certs.\n"
        "Install it with:  uv pip install cryptography",
        file=sys.stderr,
    )
    raise SystemExit(1)


def generate(
    out_dir: Path,
    common_name: str = "localhost",
    validity_days: int = 365,
) -> tuple[Path, Path]:
    """Write ``dev.crt`` and ``dev.key`` into *out_dir* and return their paths."""
    out_dir.mkdir(parents=True, exist_ok=True)

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "OpenDoc Dev"),
        ]
    )
    now = _dt.datetime.now(_dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + _dt.timedelta(days=validity_days))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName(common_name),
                    x509.DNSName("localhost"),
                    x509.IPAddress(_ipaddress_loopback()),
                ]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )

    cert_path = out_dir / "dev.crt"
    key_path = out_dir / "dev.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def _ipaddress_loopback():
    import ipaddress

    return ipaddress.IPv4Address("127.0.0.1")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("data/tls"),
        help="Directory to write dev.crt and dev.key into (default: data/tls).",
    )
    parser.add_argument(
        "--cn",
        default="localhost",
        help="Common Name for the certificate (default: localhost).",
    )
    args = parser.parse_args(argv)
    cert_path, key_path = generate(args.out_dir, common_name=args.cn)
    print(f"Wrote {cert_path}")
    print(f"Wrote {key_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
