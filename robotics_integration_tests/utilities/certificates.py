"""A throwaway certificate authority for one test, so that the suite needs no
certificates from Azure Key Vault.

One authority signs every server certificate of a test: the MQTT broker's and the
gateway's. Whatever verifies either of them trusts this authority and nothing else.
"""

import base64
import datetime
import hashlib
from dataclasses import dataclass
from typing import Sequence

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CERTIFICATE_VALIDITY = datetime.timedelta(days=1)
KEY_SIZE = 2048


@dataclass(frozen=True)
class ServerCertificate:
    certificate: str
    key: str

    @property
    def public_key_fingerprint(self) -> str:
        """Base64 SHA-256 of the public key, the form Chromium pins a certificate by."""
        public_key = x509.load_pem_x509_certificate(
            self.certificate.encode()
        ).public_key()
        return base64.b64encode(
            hashlib.sha256(
                public_key.public_bytes(
                    serialization.Encoding.DER,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            ).digest()
        ).decode()


def _generate_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=KEY_SIZE)


def _to_pem(certificate: x509.Certificate) -> str:
    return certificate.public_bytes(serialization.Encoding.PEM).decode()


def _key_to_pem(key: rsa.RSAPrivateKey) -> str:
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()


def _key_usage(*, signs_certificates: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=not signs_certificates,
        key_encipherment=not signs_certificates,
        key_cert_sign=signs_certificates,
        crl_sign=signs_certificates,
        content_commitment=False,
        data_encipherment=False,
        key_agreement=False,
        encipher_only=False,
        decipher_only=False,
    )


def _validity() -> tuple[datetime.datetime, datetime.datetime]:
    now = datetime.datetime.now(datetime.timezone.utc)
    return now - datetime.timedelta(minutes=5), now + CERTIFICATE_VALIDITY


class CertificateAuthority:
    def __init__(self) -> None:
        self._key = _generate_key()
        self._name = x509.Name(
            [x509.NameAttribute(NameOID.COMMON_NAME, "Armada integration tests CA")]
        )
        not_valid_before, not_valid_after = _validity()
        self.certificate: str = _to_pem(
            x509.CertificateBuilder()
            .subject_name(self._name)
            .issuer_name(self._name)
            .public_key(self._key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(not_valid_before)
            .not_valid_after(not_valid_after)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            # Python's default verification is strict, and rejects a chain
            # without key identifiers and key usage.
            .add_extension(_key_usage(signs_certificates=True), critical=True)
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(self._key.public_key()),
                critical=False,
            )
            .sign(self._key, hashes.SHA256())
        )

    def issue_server_certificate(self, hostnames: Sequence[str]) -> ServerCertificate:
        """Issue a certificate valid for every one of hostnames."""
        key = _generate_key()
        not_valid_before, not_valid_after = _validity()
        certificate = (
            x509.CertificateBuilder()
            .subject_name(
                x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostnames[0])])
            )
            .issuer_name(self._name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(not_valid_before)
            .not_valid_after(not_valid_after)
            .add_extension(
                x509.BasicConstraints(ca=False, path_length=None), critical=True
            )
            .add_extension(
                x509.SubjectAlternativeName(
                    [x509.DNSName(hostname) for hostname in hostnames]
                ),
                critical=False,
            )
            .add_extension(_key_usage(signs_certificates=False), critical=True)
            .add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                critical=False,
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    self._key.public_key()
                ),
                critical=False,
            )
            .sign(self._key, hashes.SHA256())
        )
        return ServerCertificate(certificate=_to_pem(certificate), key=_key_to_pem(key))
