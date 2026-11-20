"""Remember one delivery target so a background task can reach its owner.

AstrBot identifies a session as ``platform_id:message_type:session_id``. Timers
have no event, so the plugin stores the owner's own private session once it has
seen one, and never invents a target from a guess.
"""

from __future__ import annotations

import json
from pathlib import Path

FRIEND = "FriendMessage"


class Targets:
    """Persist exactly one private session string for background delivery."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> str | None:
        """Return the stored session, or None when it is absent or malformed."""
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        target = document.get("target") if isinstance(document, dict) else None
        return target if self._valid(target) else None

    def save(self, target: str, *, derived_from: str = "message") -> bool:
        """Store the session; returns False for a value AstrBot could not route."""
        if not self._valid(target):
            return False
        if self.load() != target:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(
                    {"target": target, "derived_from": derived_from},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        return True

    def derive_from_credentials(self, owners: list[dict]) -> str | None:
        """Fall back to the sole logged-in owner when no message has been seen.

        Timers used to wait for the owner to speak once before any push could be
        delivered. The stored actor already carries the trusted
        ``platform/bot/user`` triple from that real login event, so with exactly
        one owner the target is derived rather than guessed. A later real message
        overwrites the entry through :meth:`save`.

        Args:
            owners: ``credential_owners()`` output.

        Returns:
            The friend session string, or None when ownership is ambiguous.
        """
        actors = {owner.get("actor") for owner in owners or [] if owner.get("actor")}
        if len(actors) != 1:
            return None
        try:
            platform, bot, user = json.loads(next(iter(actors)))
        except (ValueError, TypeError):
            return None
        return self.private(platform, user)

    def ensure(self, owners: list[dict]) -> str | None:
        """Return the stored target, deriving it once from a sole credential owner."""
        stored = self.load()
        if stored:
            return stored
        derived = self.derive_from_credentials(owners)
        if derived:
            self.save(derived, derived_from="credentials")
        return self.load()

    @staticmethod
    def _valid(target) -> bool:
        if not isinstance(target, str):
            return False
        parts = target.split(":")
        return len(parts) == 3 and all(parts)

    @staticmethod
    def private(platform, user) -> str:
        """Build the friend session string for a one-to-one chat."""
        return f"{platform}:{FRIEND}:{user}"
