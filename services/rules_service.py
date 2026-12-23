"""Rules versioning.

Every gameplay session records which rules version + signature it was played
under. On startup the current rule set is registered, so you can always tell
which old sessions were played with outdated balance rules.

- ``register_current()`` is called once at boot.
- ``combat_service.create_session()`` stamps ``rules_version`` /
  ``rules_signature`` on new sessions.
- ``check_session_current()`` flags sessions played under changed rules.
"""

from config.game_config import GAME_RULES_VERSION, rules_signature
from database.database import DB
from services.logging_service import LOGGER


class RulesService:
    def get_current(self) -> dict:
        return {"version": GAME_RULES_VERSION, "signature": rules_signature()}

    def register_current(self, notes: str = "", actor_id: int = None) -> dict:
        """Idempotently register the running rule set. If the same version was
        registered before but with a different signature, the balance changed
        without a version bump: we log the drift and update the signature so
        the registry always mirrors reality."""
        current = self.get_current()
        result = self.register_version(
            current["version"], notes=notes, actor_id=actor_id
        )
        return {
            "version": current["version"],
            "signature": current["signature"],
            "drift": result["signature_changed"],
            "registered": result["created"] or result["signature_changed"],
        }

    def register_version(
        self, version: int, notes: str = "", actor_id: int = None
    ) -> dict:
        """Register an explicit rules version under the running signature.

        Used by the admin action to declare a version bump in the registry,
        recording the signature of the code currently running (mirroring
        reality at declaration time). A pre-existing row with a different
        signature is overwritten (history mirror), exactly like
        ``register_current`` drift handling.
        """
        signature = rules_signature()

        row = DB.fetchone(
            "SELECT signature FROM rules_registry WHERE version = ?",
            (version,),
        )
        created = False
        signature_changed = False

        if row is None:
            DB.execute(
                "INSERT INTO rules_registry (version, signature, notes) VALUES (?, ?, ?)",
                (version, signature, notes),
            )
            created = True
        elif row["signature"] != signature:
            DB.execute(
                "UPDATE rules_registry SET signature = ?, notes = ?, updated_at = CURRENT_TIMESTAMP WHERE version = ?",
                (signature, notes, version),
            )
            signature_changed = True
        else:
            DB.execute(
                "UPDATE rules_registry SET notes = ?, updated_at = CURRENT_TIMESTAMP WHERE version = ?",
                (notes, version),
            )

        LOGGER.rules(
            f"Rules v{version} declared (signature {signature})",
            actor_id=actor_id,
            metadata={
                "version": version,
                "signature": signature,
                "created": created,
                "signature_changed": signature_changed,
                "notes": notes,
            },
        )
        return {
            "version": version,
            "signature": signature,
            "created": created,
            "signature_changed": signature_changed,
            "current_code_version": GAME_RULES_VERSION,
        }

    def list_registry(self) -> list[dict]:
        return [dict(r) for r in DB.fetchall(
            "SELECT version, signature, notes, registered_at, updated_at "
            "FROM rules_registry ORDER BY version DESC"
        )]

    def session_rules(self, session_id: int) -> dict:
        row = DB.fetchone(
            "SELECT rules_version, rules_signature FROM combat_sessions WHERE id = ?",
            (session_id,),
        )
        if not row:
            return {}
        return {
            "session_id": session_id,
            "rules_version": row["rules_version"],
            "rules_signature": row["rules_signature"],
        }

    def check_session_current(self, session_id: int) -> dict:
        """True if the session was created under the exact rules running now."""
        current = self.get_current()
        session = self.session_rules(session_id)
        if not session:
            return {"session_id": session_id, "exists": False, "is_current": False}
        is_current = (
            session["rules_version"] == current["version"]
            and session["rules_signature"] == current["signature"]
        )
        return {
            "session_id": session_id,
            "exists": True,
            "is_current": is_current,
            "session_version": session["rules_version"],
            "session_signature": session["rules_signature"],
            "current_version": current["version"],
            "current_signature": current["signature"],
        }


RULES_SERVICE = RulesService()