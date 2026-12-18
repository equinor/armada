"""The people in custom_realms/robotics-realm.json. Each password is the username."""

from dataclasses import dataclass


@dataclass(frozen=True)
class User:
    username: str

    @property
    def password(self) -> str:
        return self.username


# Role.User.HUA: may operate robots on Huldra.
HULDRA_OPERATOR = User("operator-hua")
# Role.User.KAA: may operate robots on Kårstø, and sees nothing of Huldra.
KAARSTO_OPERATOR = User("operator-kaa")
# Role.ReadOnly.HUA: sees Huldra but may not operate its robots.
HULDRA_READER = User("readonly-hua")
