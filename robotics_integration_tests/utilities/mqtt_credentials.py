"""Generates the MQTT credentials for one test run, so that the suite needs none
from Azure Key Vault. The broker assembles them into its configuration on
startup; see broker/entrypoint.sh in equinor/flotilla.
"""

import secrets
from dataclasses import dataclass, field

from robotics_integration_tests.utilities.certificates import CertificateAuthority

# Must match broker/mosquitto/config/access_control in equinor/flotilla. A user
# missing here is caught at startup: the broker refuses to run when MQTT_PASSWORDS
# does not cover every user in that file, so the drift fails the suite loudly
# rather than silently leaving a service unable to authenticate.
MQTT_USERS = ["admin", "flotilla", "isar", "analytics", "sara"]


@dataclass(frozen=True)
class MqttCredentials:
    """Throwaway MQTT credentials for a single test session."""

    ca_certificate: str
    server_certificate: str
    server_key: str
    passwords: dict[str, str] = field(default_factory=dict)

    @property
    def broker_password_list(self) -> str:
        """The MQTT_PASSWORDS value the broker expects."""
        return ",".join(
            f"{user}:{password}" for user, password in self.passwords.items()
        )


def generate_mqtt_credentials(
    certificate_authority: CertificateAuthority, broker_hostname: str
) -> MqttCredentials:
    """Issue a server certificate and mint a password per MQTT user.

    The certificate is issued for broker_hostname, which is what ISAR verifies.
    """
    server = certificate_authority.issue_server_certificate([broker_hostname])

    # token_hex is alphanumeric, so it cannot contain the broker's separators.
    passwords = {user: secrets.token_hex(16) for user in MQTT_USERS}

    return MqttCredentials(
        ca_certificate=certificate_authority.certificate,
        server_certificate=server.certificate,
        server_key=server.key,
        passwords=passwords,
    )
