import pytest
from cryptography import x509
from cryptography.x509 import verification

from robotics_integration_tests.utilities.certificates import CertificateAuthority


def _verify(authority: CertificateAuthority, certificate: str, hostname: str) -> None:
    store = verification.Store(
        [x509.load_pem_x509_certificate(authority.certificate.encode())]
    )
    verifier = (
        verification.PolicyBuilder()
        .store(store)
        .build_server_verifier(x509.DNSName(hostname))
    )
    verifier.verify(x509.load_pem_x509_certificate(certificate.encode()), [])


def test_server_certificate_passes_strict_verification_for_each_hostname():
    """Python and browsers reject a chain lacking key identifiers or key usage."""
    authority = CertificateAuthority()
    hostnames = ["flotilla.armada.test", "login.armada.test"]

    server = authority.issue_server_certificate(hostnames)

    for hostname in hostnames:
        _verify(authority, server.certificate, hostname)


def test_server_certificate_is_rejected_for_other_hostnames_and_authorities():
    authority = CertificateAuthority()
    server = authority.issue_server_certificate(["flotilla.armada.test"])

    with pytest.raises(verification.VerificationError):
        _verify(authority, server.certificate, "sara.armada.test")
    with pytest.raises(verification.VerificationError):
        _verify(CertificateAuthority(), server.certificate, "flotilla.armada.test")
