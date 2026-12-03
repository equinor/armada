"""How a browser on the host becomes an external user of the gateway."""

from typing import List

from robotics_integration_tests.custom_containers.gateway import Gateway


def chromium_arguments(gateway: Gateway) -> List[str]:
    """Stand in for public DNS and a publicly trusted certificate.

    The resolver rules send the gateway's hostnames to its mapped port, so the
    browser's URLs are the public ones with no port. Chromium has no switch for
    trusting an extra authority, so the gateway's certificate is accepted by its
    public key instead, which accepts that certificate and no other.
    """
    address = f"127.0.0.1:{gateway.host_port}"
    rules = ", ".join(f"MAP {hostname} {address}" for hostname in gateway.hostnames)
    return [
        f"--host-resolver-rules={rules}",
        "--ignore-certificate-errors-spki-list="
        f"{gateway.server_certificate.public_key_fingerprint}",
    ]
