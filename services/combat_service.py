import json
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any
from enum import Enum
from datetime import datetime, timedelta

from database.database import DB
from config.game_config import (
    GAME_CONFIG,
    CombatRank,
    RACE_ATTRIBUTES,
    NPC_TEMPLATES,
    COMBAT_REWARDS,
)
from services.logging_service import LOGGER, LogCategory
from services.character_service import CHARACTER_SERVICE, Character
from services.rules_service import RULES_SERVICE
from services.permissions import PERMISSION_SERVICE, Permission
from services.locking import RESOURCE_LOCK
from services.combat.engine import (
    COMBAT_RULES,
    ActionInput,
    ActionType,
    ActionResult,
    Combatant,
    CombatantState,
    CombatantStats,
)
from services.combat_event_bus import COMBAT_EVENT_BUS, CombatEventType


class CombatSessionType(str, Enum):
    PVP = "pvp"
    PVE = "pve"
    DUEL = "duel"
    TOURNAMENT = "tournament"
    TRAINING = "training"


class CombatSessionStatus(str, Enum):
    WAITING = "waiting"
    ACTIVE = "active"
    PAUSED = "paused"
    FINISHED = "finished"
    CANCELLED = "cancelled"


class ActionType(str, Enum):
    LIGHT_ATTACK = "light_attack"
    HEAVY_ATTACK = "heavy_attack"
    DODGE = "dodge"
    FULL_DEFENSE = "full_defense"
    SKILL = "skill"
    MAGIC = "magic"
    ITEM_USE = "item_use"
    SKIP_TURN = "skip_turn"


class ActionResult(str, Enum):
    HIT = "hit"
    MISS = "miss"
    CRITICAL = "critical"
    BLOCKED = "blocked"
    DODGED = "dodged"
    PARRIED = "parried"


@dataclass
class CombatParticipant:
    id: int
    session_id: int
    character_id: int
    character: Character
    team_id: int
    position: int
    initiative: int
    current_hp: int
    max_hp: int
    current_stamina: int
    max_stamina: int
    current_mana: int
    max_mana: int
    status_effects: List[Dict] = field(default_factory=list)
    is_active: bool = True
    has_acted: bool = False
    entity_type: str = "player"
    entity_key: Optional[str] = None

    @property
    def is_npc(self) -> bool:
        return self.entity_type != "player"


@dataclass
class CombatAction:
    actor_id: int
    action_type: ActionType
    target_id: Optional[int] = None
    skill_id: Optional[str] = None
    item_id: Optional[str] = None
    data: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CombatLogEntry:
    session_id: int
    round_number: int
    turn_number: int
    actor_id: int
    action_type: str
    action_data: Dict
    dice_roll: int
    dice_modifier: int
    final_roll: int
    target_id: Optional[int]
    target_defense: int
    result: ActionResult
    damage: int
    damage_type: str
    hp_before: int
    hp_after: int
    stamina_before: int
    stamina_after: int
    mana_before: int
    mana_after: int
    description: str


def session_winner_label(session: Dict) -> str:
    if session["status"] == CombatSessionStatus.FINISHED.value and session["winner_id"] is not None:
        winner_team = session["winner_id"]
        if winner_team < 0:
            return "🤝 تساوی / بدون برنده"
        return f"🏆 تیم {winner_team} برنده شد"
    return f"وضعیت: {session['status']}"

class CombatService:
    def __init__(self):
        self.active_sessions: Dict[int, 'CombatSession'] = {}

    def create_session(
        self,
        session_type: CombatSessionType,
        initiator_id: int,
        participants: List[Dict],
        settings: Dict = None,
    ) -> Optional[int]:
        if len(participants) < 2:
            return None

        rules = RULES_SERVICE.get_current()
        cursor = DB.execute(
            """
            INSERT INTO combat_sessions (
                session_type, status, initiator_id, current_turn, current_round,
                max_rounds, turn_timeout, settings, rules_version, rules_signature
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_type.value, CombatSessionStatus.WAITING.value,
                initiator_id, 1, 1,
                settings.get("max_rounds", 50) if settings else 50,
                settings.get("turn_timeout", 120) if settings else 120,
                json.dumps(settings or {}),
                rules["version"], rules["signature"]
            )
        )

        session_id = cursor.lastrowid

        for i, p in enumerate(participants):
            char = CHARACTER_SERVICE.get_character(p["character_id"])
            if not char:
                continue
            self._insert_participant(
                session_id, char, p.get("team_id", 0), i,
                entity_type=p.get("entity_type", "player"),
                entity_key=p.get("entity_key"),
            )

        LOGGER.combat(
            f"Combat session created: {session_type.value} (ID: {session_id})",
            actor_id=initiator_id,
            target_type="combat_session",
            target_id=str(session_id),
            metadata={"type": session_type.value, "participants": len(participants)}
        )

        return session_id

    def _insert_participant(
        self,
        session_id: int,
        char: 'Character',
        team_id: int,
        position: int,
        entity_type: str = "player",
        entity_key: Optional[str] = None,
    ) -> Optional[int]:
        """Insert one combat participant row and return its id."""
        initiative = self._calculate_initiative(char)

        # NPCs are powered by their template blocks (hp/stamina/mana), NOT the
        # formula-derived player maxima, and their characters are re-seeded on
        # each session — so a template row that lost a previous fight cannot
        # spawn an already-dead participant.
        if entity_type == "npc":
            template = NPC_TEMPLATES.get(entity_key or "", {}) or {}
            hp = int(template.get("hp") or 0)
            stamina = int(template.get("stamina") or 0)
            mana = int(template.get("mana") or 0)
            cur_hp, max_hp = hp, hp
            cur_stamina, max_stamina = stamina, stamina
            cur_mana, max_mana = mana, mana
        else:
            cur_hp = char.combat_state.hp
            max_hp = char.combat_state.max_hp
            cur_stamina = char.combat_state.current_stamina
            max_stamina = char.combat_state.max_stamina
            cur_mana = char.combat_state.current_mana
            max_mana = char.combat_state.max_mana

        cursor = DB.execute(
            """
            INSERT INTO combat_participants (
                session_id, character_id, team_id, position, initiative,
                current_hp, max_hp, current_stamina, max_stamina,
                current_mana, max_mana, status_effects, entity_type, entity_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id, char.id, team_id, position, initiative,
                cur_hp, max_hp, cur_stamina, max_stamina,
                cur_mana, max_mana, json.dumps([]), entity_type, entity_key,
            )
        )
        return cursor.lastrowid

    # NPC telegram ids live in a reserved negative range; real Telegram ids are
    # always positive, so NPC characters can never collide with player-owned
    # characters. The offset derives from the template key length.
    _NPC_TELEGRAM_BASE: int = -100000000

    @classmethod
    def _npc_telegram_id(cls, template_id: str) -> int:
        return cls._NPC_TELEGRAM_BASE - (len(template_id) + ord(template_id[0]) if template_id else 0)

    def _ensure_npc_characters(self, template_id: str = None) -> None:
        """Seed users + characters + character_skills rows for NPC templates.
        The characters table has no UNIQUE telegram constraint, so an explicit
        existence check keeps repeated calls from duplicating the NPC rows.
        Safe to call before any PVE session or summon; NPC characters are full
        citizen rows so combat logging, FKs and stat pipelines work unchanged."""
        templates = (
            {template_id: NPC_TEMPLATES[template_id]}
            if template_id and template_id in NPC_TEMPLATES else NPC_TEMPLATES
        )
        for tid, template in templates.items():
            telegram_id = self._npc_telegram_id(tid)
            DB.execute(
                "INSERT OR IGNORE INTO users (telegram_id, username, first_name, language) VALUES (?, ?, ?, 'fa')",
                (telegram_id, f"npc_{tid}", template["name"]),
            )
            npc_row = DB.fetchone(
                "SELECT id FROM characters WHERE telegram_id = ?", (telegram_id,)
            )
            if not npc_row:
                stats = template["base_stats"]
                cursor = DB.execute(
                    """
                    INSERT INTO characters (
                        telegram_id, name, race_id, specialization_id, level,
                        strength, dexterity, vigor, stamina, intelligence, mana, faith, luck,
                        hp, max_hp, current_stamina, max_stamina, current_mana, max_mana
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        telegram_id, template["name"], template["race_id"],
                        template["specialization_id"], template["level"],
                        stats["strength"], stats["dexterity"], stats["vigor"],
                        stats["stamina"], stats["intelligence"], stats["mana"],
                        stats["faith"], stats["luck"],
                        template["hp"], template["hp"],
                        template["stamina"], template["stamina"],
                        template["mana"], template["mana"],
                    ),
                )
                npc_row = {"id": cursor.lastrowid}
            for skill_id in template.get("skills", []):
                DB.execute(
                    "INSERT OR IGNORE INTO character_skills (character_id, skill_id, current_cooldown, proficiency) VALUES (?, ?, 0, 0)",
                    (npc_row["id"], skill_id),
                )

    def _npc_character(self, template_id: str) -> Optional['Character']:
        template = NPC_TEMPLATES.get(template_id)
        if not template:
            return None
        self._ensure_npc_characters(template_id)
        row = DB.fetchone(
            "SELECT id FROM characters WHERE telegram_id = ?",
            (self._npc_telegram_id(template_id),),
        )
        return CHARACTER_SERVICE.get_character(row["id"]) if row else None

    def create_pve_session(
        self,
        initiator_id: int,
        template_id: str,
        party_character_ids: List[int],
        settings: Dict = None,
    ) -> Optional[int]:
        """Start a PVE combat: the party (team 0) vs one NPC (team 1)."""
        template = NPC_TEMPLATES.get(template_id)
        if not template or not party_character_ids:
            return None

        npc = self._npc_character(template_id)
        if not npc:
            return None

        rules = RULES_SERVICE.get_current()
        cursor = DB.execute(
            """
            INSERT INTO combat_sessions (
                session_type, status, initiator_id, current_turn, current_round,
                max_rounds, turn_timeout, settings, rules_version, rules_signature
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                CombatSessionType.PVE.value, CombatSessionStatus.WAITING.value,
                initiator_id, 1, 1,
                settings.get("max_rounds", 50) if settings else 50,
                settings.get("turn_timeout", 120) if settings else 120,
                json.dumps(settings or {}),
                rules["version"], rules["signature"],
            ),
        )
        session_id = cursor.lastrowid

        for i, char_id in enumerate(party_character_ids):
            char = CHARACTER_SERVICE.get_character(char_id)
            if not char:
                continue
            self._insert_participant(session_id, char, 0, i)

        npc_idx = len(party_character_ids)
        self._insert_participant(
            session_id, npc, 1, npc_idx,
            entity_type="npc", entity_key=template_id,
        )

        LOGGER.combat(
            f"PVE session created: {template_id} (ID: {session_id})",
            actor_id=initiator_id,
            target_type="combat_session",
            target_id=str(session_id),
            metadata={"template": template_id, "party": len(party_character_ids)}
        )
        return session_id

    def _calculate_initiative(self, char: Character) -> int:
        draft = self._to_engine_combatant(
            CombatParticipant(
                id=0, session_id=0, character_id=char.id, character=char,
                team_id=0, position=0, initiative=0,
                current_hp=char.combat_state.hp, max_hp=char.combat_state.max_hp,
                current_stamina=char.combat_state.current_stamina,
                max_stamina=char.combat_state.max_stamina,
                current_mana=char.combat_state.current_mana,
                max_mana=char.combat_state.max_mana,
            )
        )
        return COMBAT_RULES.calculate_initiative(draft.stats)

    def start_session(self, session_id: int, actor_id: int) -> bool:
        session = self.get_session(session_id)
        if not session:
            return False

        if session["initiator_id"] != actor_id and not PERMISSION_SERVICE.has_permission(actor_id, Permission.COMBAT_MANAGE):
            return False

        if session["status"] != CombatSessionStatus.WAITING:
            return False

        DB.execute(
            "UPDATE combat_sessions SET status = ?, started_at = CURRENT_TIMESTAMP WHERE id = ?",
            (CombatSessionStatus.ACTIVE.value, session_id)
        )

        self._recalculate_turn_order(session_id)
        self._record_round_state(session_id, 1)
        self._refresh_turn_deadline(session_id)
        # If an NPC wins initiative, drive its opening turn immediately so PVE
        # sessions never wait for a bot round-trip.
        self._auto_act_npcs(session_id)
        return True

    def _refresh_turn_deadline(self, session_id: int):
        session = self.get_session(session_id)
        if not session or not session["turn_timeout"]:
            return
        deadline = datetime.utcnow() + timedelta(seconds=session["turn_timeout"])
        DB.execute(
            "UPDATE combat_sessions SET turn_deadline_at = ? WHERE id = ?",
            (deadline.isoformat(), session_id),
        )

    def expire_timed_out_turns(self, now: Optional["datetime"] = None) -> int:
        """Forfeit the turn of any ACTIVE session whose current player missed
        the deadline. Returns the number of turns forfeited."""
        now = now or datetime.utcnow()
        rows = DB.fetchall(
            """
            SELECT id FROM combat_sessions
            WHERE status = ? AND turn_deadline_at IS NOT NULL AND turn_deadline_at <= ?
            """,
            (CombatSessionStatus.ACTIVE.value, now.isoformat()),
        )
        expired = 0
        for row in rows:
            with RESOURCE_LOCK.locked(("combat", row["id"])):
                session = self.get_session(row["id"])
                if not session or session["status"] != CombatSessionStatus.ACTIVE.value:
                    continue
                if not session["turn_deadline_at"] or session["turn_deadline_at"] > now.isoformat():
                    continue

                current = self.get_current_turn_participant(row["id"])
                if not current:
                    continue
                if current.has_acted:
                    self._refresh_turn_deadline(row["id"])
                    continue

                DB.execute(
                    "UPDATE combat_participants SET has_acted = 1 WHERE id = ? AND has_acted = 0",
                    (current.id,),
                )
                self._log_combat_action(
                    row["id"], current, None,
                    CombatAction(current.character_id, ActionType.SKIP_TURN),
                    0, 0, 0, 0, ActionResult.HIT, 0,
                )
                self._advance_turn(row["id"])
                self._check_round_end(row["id"])
                expired += 1
        return expired

    def _recalculate_turn_order(self, session_id: int):
        participants = DB.fetchall(
            "SELECT * FROM combat_participants WHERE session_id = ? AND is_active = 1 ORDER BY initiative DESC",
            (session_id,)
        )
        for i, p in enumerate(participants):
            DB.execute(
                "UPDATE combat_participants SET position = ? WHERE id = ?",
                (i, p["id"])
            )

    def get_session(self, session_id: int) -> Optional[Dict]:
        row = DB.fetchone("SELECT * FROM combat_sessions WHERE id = ?", (session_id,))
        return dict(row) if row else None

    def _load_participants(self, rows) -> List[CombatParticipant]:
        participants = []
        for row in rows:
            char = CHARACTER_SERVICE.get_character(row["character_id"])
            if char:
                participants.append(CombatParticipant(
                    id=row["id"],
                    session_id=row["session_id"],
                    character_id=row["character_id"],
                    character=char,
                    team_id=row["team_id"],
                    position=row["position"],
                    initiative=row["initiative"],
                    current_hp=row["current_hp"],
                    max_hp=row["max_hp"],
                    current_stamina=row["current_stamina"],
                    max_stamina=row["max_stamina"],
                    current_mana=row["current_mana"],
                    max_mana=row["max_mana"],
                    status_effects=json.loads(row["status_effects"]) if row["status_effects"] else [],
                    is_active=bool(row["is_active"]),
                    has_acted=bool(row["has_acted"]),
                    entity_type=row["entity_type"] or "player",
                    entity_key=row["entity_key"],
                ))
        return participants

    def get_participants(self, session_id: int) -> List[CombatParticipant]:
        rows = DB.fetchall(
            "SELECT * FROM combat_participants WHERE session_id = ? AND is_active = 1 ORDER BY position",
            (session_id,)
        )
        return self._load_participants(rows)

    def _get_all_participants(self, session_id: int) -> List[CombatParticipant]:
        rows = DB.fetchall(
            "SELECT * FROM combat_participants WHERE session_id = ? ORDER BY position",
            (session_id,)
        )
        return self._load_participants(rows)

    def get_current_turn_participant(self, session_id: int) -> Optional[CombatParticipant]:
        session = self.get_session(session_id)
        if not session or session["status"] != CombatSessionStatus.ACTIVE.value:
            return None

        participants = self.get_participants(session_id)
        if not participants:
            return None

        # current_turn is a 1-based pointer into the alive ordering.
        # Scan forward from that position for the first participant that
        # has not yet acted this round.
        idx = (session["current_turn"] - 1) % len(participants)
        for offset in range(len(participants)):
            candidate = participants[(idx + offset) % len(participants)]
            if not candidate.has_acted:
                return candidate
        return None

    def process_action(self, session_id: int, actor_id: int, action: CombatAction) -> Dict[str, Any]:
        # Phase 3 / C0.7: serialize the whole action per session so two
        # simultaneous callbacks (e.g. double-click on Attack) can never both
        # read "has_acted = 0" and fire twice.
        with RESOURCE_LOCK.locked(("combat", session_id)):
            session = self.get_session(session_id)
            if not session or session["status"] != CombatSessionStatus.ACTIVE.value:
                return {"success": False, "error": "جلسه مبارزه فعال نیست"}

            current = self.get_current_turn_participant(session_id)
            if not current or current.character_id != actor_id:
                return {"success": False, "error": "نوبت شما نیست"}

            if current.has_acted:
                return {"success": False, "error": "شما در این نوبت اقدام کرده‌اید"}

            result = self._execute_action(session_id, current, action)

            if not result.get("success"):
                # Phase 3 / C0.2: failed actions do NOT consume the turn.
                return result

            current.has_acted = True
            DB.execute(
                "UPDATE combat_participants SET has_acted = 1 WHERE id = ? AND has_acted = 0",
                (current.id,)
            )
            self._advance_turn(session_id)
            self._check_round_end(session_id)
            return result

    def _advance_turn(self, session_id: int):
        """Move current_turn to the next alive participant that has not acted yet."""
        session = self.get_session(session_id)
        if not session:
            return
        participants = self.get_participants(session_id)
        if not participants:
            return
        idx = (session["current_turn"] - 1) % len(participants)
        for offset in range(1, len(participants) + 1):
            candidate = participants[(idx + offset) % len(participants)]
            if not candidate.has_acted:
                new_turn = ((idx + offset) % len(participants)) + 1
                DB.execute(
                    "UPDATE combat_sessions SET current_turn = ? WHERE id = ?",
                    (new_turn, session_id),
                )
                self._refresh_turn_deadline(session_id)
                # After every pointer advance, let non-player participants take
                # their turns automatically (PVE NPCs, summoned turrets). This
                # drives the combat loop without any bot round-trip.
                self._auto_act_npcs(session_id)
                return

    def _auto_act_npcs(self, session_id: int):
        """Resolve every consecutive NPC turn until a human's turn (or the
        combat's end) is reached. Progress is guaranteed because every
        resolved NPC turn marks the participant acted and advances the turn."""
        while True:
            current = self.get_current_turn_participant(session_id)
            if not current or not current.is_npc:
                return
            self._resolve_npc_turn(session_id, current)

    def _resolve_npc_turn(self, session_id: int, npc: CombatParticipant) -> Dict[str, Any]:
        """Pick an action for an NPC participant and execute it."""
        result = None
        for _ in range(4):
            action = self._choose_npc_action(session_id, npc)
            result = self._execute_action(session_id, npc, action)
            if result.get("success"):
                break
        if not result or not result.get("success"):
            result = self._process_skip_turn(session_id, npc)
        DB.execute(
            "UPDATE combat_participants SET has_acted = 1 WHERE id = ? AND has_acted = 0",
            (npc.id,),
        )
        self._advance_turn(session_id)
        self._check_round_end(session_id)
        return result

    def _choose_npc_action(self, session_id: int, npc: CombatParticipant) -> CombatAction:
        """Simple deterministic-ish AI: focus the weakest alive opponent; use
        an off-cooldown template skill; fall back to magic or heavy/light."""
        participants = self.get_participants(session_id)
        enemies = [p for p in participants if p.is_active and p.team_id != npc.team_id]
        allies = [p for p in participants if p.is_active and p.team_id == npc.team_id and p.id != npc.id]
        if not enemies:
            return CombatAction(npc.character_id, ActionType.SKIP_TURN)
        target = min(enemies, key=lambda p: p.current_hp)

        skill_rows = DB.fetchall(
            """
            SELECT s.* FROM skills s
            JOIN character_skills cs ON cs.skill_id = s.id
            WHERE cs.character_id = ? AND cs.current_cooldown <= 0
            """,
            (npc.character_id,),
        )
        template = NPC_TEMPLATES.get(npc.entity_key or "") or {}
        preferred = template.get("skills", [])
        skill_by_id = {row["id"]: row for row in skill_rows}
        preferred_skills = [skill_by_id[sid] for sid in preferred if sid in skill_by_id]
        for row in preferred_skills:
            target_type = row["target_type"] or "enemy"
            if target_type == "enemy":
                return CombatAction(npc.character_id, ActionType.SKILL, target_id=target.character_id, skill_id=row["id"])
            if target_type in ("all_enemies", "area"):
                return CombatAction(npc.character_id, ActionType.SKILL, skill_id=row["id"])
            if target_type == "self":
                return CombatAction(npc.character_id, ActionType.SKILL, skill_id=row["id"])
            if target_type == "ally":
                ally = min(allies, key=lambda p: p.current_hp) if allies else None
                return CombatAction(npc.character_id, ActionType.SKILL, target_id=ally.character_id if ally else None, skill_id=row["id"])
            if target_type == "all_allies":
                return CombatAction(npc.character_id, ActionType.SKILL, skill_id=row["id"])
            return CombatAction(npc.character_id, ActionType.SKILL, target_id=target.character_id, skill_id=row["id"])

        combatant = self._to_engine_combatant(npc)
        if (
            combatant.state.mana >= COMBAT_RULES.magic_mana_cost
            and combatant.stats.get("intelligence") >= 8
        ):
            return CombatAction(npc.character_id, ActionType.MAGIC, target_id=target.character_id)
        if npc.current_stamina >= COMBAT_RULES.stamina_costs.get("heavy", 25):
            return CombatAction(npc.character_id, ActionType.HEAVY_ATTACK, target_id=target.character_id)
        return CombatAction(npc.character_id, ActionType.LIGHT_ATTACK, target_id=target.character_id)

    def _execute_action(self, session_id: int, actor: CombatParticipant, action: CombatAction) -> Dict[str, Any]:
        if action.action_type == ActionType.LIGHT_ATTACK:
            return self._process_attack(session_id, actor, action, "light")
        elif action.action_type == ActionType.HEAVY_ATTACK:
            return self._process_attack(session_id, actor, action, "heavy")
        elif action.action_type == ActionType.DODGE:
            return self._process_dodge(session_id, actor)
        elif action.action_type == ActionType.FULL_DEFENSE:
            return self._process_full_defense(session_id, actor)
        elif action.action_type == ActionType.SKIP_TURN:
            return self._process_skip_turn(session_id, actor)
        elif action.action_type == ActionType.SKILL:
            return self._process_skill(session_id, actor, action)
        elif action.action_type == ActionType.MAGIC:
            return self._process_magic(session_id, actor, action)
        elif action.action_type == ActionType.ITEM_USE:
            return self._process_item_use(session_id, actor, action)
        else:
            return {"success": False, "error": "نوع اقدام نامعتبر"}

    def _handle_defeat(self, session_id: int, defeated: 'CombatParticipant', killer: Optional['CombatParticipant'] = None):
        """Reflect an in-combat death to the owning Character immediately
        (Phase 3 / C0.3-C0.4).  Called when a participant's HP drops to 0.
        Training sessions are simulated: no persistent death."""
        session = self.get_session(session_id)
        if session and session["session_type"] == CombatSessionType.TRAINING.value:
            return

        char = defeated.character
        # NPC characters are synthetic per-session resources: their deaths are
        # re-seeded by `_insert_participant`, so they must not permanently zero
        # their (shared template) characters row.
        hp_to_remove = 0
        if not defeated.is_npc and char:
            hp_to_remove = char.combat_state.hp if char.combat_state.hp > 0 else 0
        killer_id = killer.character.telegram_id if killer and killer.character else None
        if hp_to_remove:
            CHARACTER_SERVICE.modify_combat_state(
                char.id,
                hp_delta=-hp_to_remove,
                reason="combat_defeat",
                actor_id=killer_id,
            )

        if killer is not None:
            # Combat Event Bus phase: mission progression hears about kills via
            # CHARACTER_KILLED -> MissionEventHandler -> register_kill. The
            # defeated entity is described structurally (entity_type +
            # entity_key) so objective matching is not hard-coded to "player".
            entity = self._defeated_entity(defeated)
            COMBAT_EVENT_BUS.emit(
                session_id,
                CombatEventType.CHARACTER_KILLED,
                event_id="character_killed:{0}:{1}".format(
                    session_id, defeated.character_id
                ),
                actor_character_id=killer.character_id,
                target_character_id=defeated.character_id,
                victim_type=entity["entity_type"],
                victim_template_id=entity["entity_key"],
                cause="combat",
            )

    def _defeated_entity(self, participant: 'CombatParticipant') -> Dict[str, str]:
        """Describe a defeated participant for mission kill matching.  Player
        characters report their id as the entity key; future NPC/enemy
        participants will populate entity_type/entity_key explicitly."""
        if participant.entity_key:
            return {"entity_type": participant.entity_type, "entity_key": participant.entity_key}
        return {"entity_type": "player", "entity_key": str(participant.character_id)}

    @staticmethod
    def _is_summon_participant(p: 'CombatParticipant') -> bool:
        """True for participants backed by a summon_only template (turrets),
        whose lifespan is bounded by the summon-timer status effect."""
        if not p.is_npc:
            return False
        template = NPC_TEMPLATES.get(p.entity_key or "", {}) or {}
        return bool(template.get("summon_only"))

    def _to_engine_combatant(self, p: 'CombatParticipant') -> Combatant:
        """Adapt a DB-backed CombatParticipant into a pure-engine Combatant."""
        char = p.character

        npc_bonuses: Dict[str, Any] = {}
        if p.is_npc:
            npc_bonuses = NPC_TEMPLATES.get(p.entity_key or "", {}) or {}
            weapon_bonus = npc_bonuses.get("weapon_bonus", 0)
            armor_bonus = npc_bonuses.get("armor_bonus", 0)
            resistances = dict(npc_bonuses.get("resistances") or {})
            equipment = {"hp": 0, "stamina": 0, "mana": 0}
        else:
            weapon_bonus = self._get_weapon_bonus(char.id)
            armor_bonus = self._get_armor_bonus(char.id)
            race_attrs = RACE_ATTRIBUTES.get(char.race)
            resistances = dict(race_attrs.resistances or {}) if race_attrs else {}
            equipment = self._get_equipment_bonuses(char.id)

        npc_stats = npc_bonuses.get("base_stats", {}) if p.is_npc else {}
        return Combatant(
            character_id=char.id,
            name=char.name,
            stats=CombatantStats(
                strength=npc_stats.get("strength", char.get_stat_with_race_mod("strength")),
                dexterity=npc_stats.get("dexterity", char.get_stat_with_race_mod("dexterity")),
                vigor=npc_stats.get("vigor", char.get_stat_with_race_mod("vigor")),
                intelligence=npc_stats.get("intelligence", char.get_stat_with_race_mod("intelligence")),
                stamina_stat=npc_stats.get("stamina", char.get_stat_with_race_mod("stamina")),
                mana_stat=npc_stats.get("mana", char.get_stat_with_race_mod("mana")),
                faith=npc_stats.get("faith", 5),
                luck=npc_stats.get("luck", 5),
            ),
            state=CombatantState(
                hp=p.current_hp,
                max_hp=p.max_hp + equipment.get("hp", 0),
                stamina=p.current_stamina,
                max_stamina=p.max_stamina + equipment.get("stamina", 0),
                mana=p.current_mana,
                max_mana=p.max_mana + equipment.get("mana", 0),
            ),
            team_id=p.team_id,
            weapon_bonus=weapon_bonus,
            armor_bonus=armor_bonus,
            status_effects=[dict(e) for e in p.status_effects],
            resistances=resistances,
            passive_effects=self._passive_effects_for(p),
        )

    def _get_equipment_bonuses(self, character_id: int) -> Dict[str, int]:
        """Sum hp/stamina/mana bonuses of all equipped items (Step 7). Attack
        and defense bonuses keep their dedicated weapon/armor helpers so the
        existing single-weapon semantics are preserved."""
        from services.inventory_service import INVENTORY_SERVICE
        equipped = INVENTORY_SERVICE.get_equipped_items(character_id)
        bonus = {"hp": 0, "stamina": 0, "mana": 0}
        for entry in equipped:
            item = entry.item
            bonus["hp"] += int(item.hp_bonus or 0)
            bonus["stamina"] += int(item.stamina_bonus or 0)
            bonus["mana"] += int(item.mana_bonus or 0)
        return bonus

    def _passive_effects_for(self, p: 'CombatParticipant') -> Dict[str, Any]:
        """Merge the effects of every passive skill the participant owns."""
        if p.is_npc:
            return {}
        rows = DB.fetchall(
            """
            SELECT s.skill_type, s.effects
            FROM skills s
            JOIN character_skills cs ON cs.skill_id = s.id
            WHERE cs.character_id = ?
            """,
            (p.character_id,),
        )
        merged: Dict[str, Any] = {}
        for row in rows:
            if (row["skill_type"] or "") != "passive":
                continue
            effects = json.loads(row["effects"] or "{}") if row["effects"] else {}
            merged.update(effects)
        return merged

    def _process_attack(self, session_id: int, actor: CombatParticipant, action: CombatAction, attack_type: str) -> Dict[str, Any]:
        target_id = action.target_id
        if not target_id:
            return {"success": False, "error": "هدف مشخص نشده"}

        target = self._get_participant_by_char_id(session_id, target_id)
        if not target or not target.is_active:
            return {"success": False, "error": "هدف معتبر نیست"}

        attacker = self._to_engine_combatant(actor)
        defender = self._to_engine_combatant(target)

        res = COMBAT_RULES.resolve_attack(attacker, defender, attack_type)
        if not res.success:
            return {"success": False, "error": res.error, "stamina_cost": res.stamina_cost}

        # write engine results back into DB-backed participants
        actor.current_stamina = attacker.state.stamina
        actor.current_hp = attacker.state.hp
        target.current_hp = defender.state.hp
        target.status_effects = defender.status_effects
        defeated = bool(res.damage and target.current_hp <= 0)
        if defeated:
            target.is_active = False
        # Reflection (crystal skin) damages the attacker too; persist it and
        # resolve a potential self-kill like any other in-combat death.
        actor_defeated = bool(res.reflect_damage and actor.current_hp <= 0)
        if actor_defeated:
            actor.is_active = False

        self._update_participant_stats(session_id, actor, target)
        if defeated:
            self._handle_defeat(session_id, target, actor)
        if actor_defeated:
            self._handle_defeat(session_id, actor)
        self._log_combat_action(session_id, actor, target, action, res.roll, res.modifier, res.final_roll, res.target_defense, res.result or ActionResult.MISS, res.damage, res.damage_type, res.reflect_damage, res.invulnerable_blocked)

        COMBAT_EVENT_BUS.emit(
            session_id,
            CombatEventType.ATTACK_RESOLVED,
            actor_character_id=actor.character_id,
            target_character_id=target.character_id,
            attack_type=attack_type,
            result=(res.result or ActionResult.MISS).value,
            is_critical=res.is_critical,
            final_roll=res.final_roll,
            target_defense=res.target_defense,
            shield_blocked=res.shield_blocked,
        )
        if res.damage > 0:
            COMBAT_EVENT_BUS.emit(
                session_id,
                CombatEventType.DAMAGE_DEALT,
                actor_character_id=actor.character_id,
                target_character_id=target.character_id,
                damage=res.damage,
                damage_type=res.damage_type,
                is_critical=res.is_critical,
                is_reflect=False,
                source="attack",
            )
        if res.reflect_damage > 0:
            COMBAT_EVENT_BUS.emit(
                session_id,
                CombatEventType.DAMAGE_DEALT,
                actor_character_id=target.character_id,
                target_character_id=actor.character_id,
                damage=res.reflect_damage,
                damage_type="physical",
                is_critical=False,
                is_reflect=True,
                source="attack",
            )

        return {
            "success": True,
            "result": (res.result or ActionResult.MISS).value,
            "dice_roll": res.roll,
            "modifier": res.modifier,
            "final_roll": res.final_roll,
            "target_defense": res.target_defense,
            "damage": res.damage,
            "damage_type": res.damage_type,
            "is_critical": res.is_critical,
            "damage_roll": res.damage_roll,
            "base_damage": res.base_damage,
            "damage_reduction": res.damage_reduction,
            "resistance_applied": res.resistance_applied,
            "min_damage": res.min_damage,
            "max_damage": res.max_damage,
            "shield_blocked": res.shield_blocked,
            "reflect_damage": res.reflect_damage,
            "invulnerable_blocked": res.invulnerable_blocked,
            "target_hp": target.current_hp,
            "stamina_cost": res.stamina_cost,
        }

    def _process_dodge(self, session_id: int, actor: CombatParticipant) -> Dict[str, Any]:
        combatant = self._to_engine_combatant(actor)
        res = COMBAT_RULES.resolve_dodge(combatant)
        if not res.success:
            return {"success": False, "error": res.error, "stamina_cost": res.stamina_cost}

        actor.current_stamina = combatant.state.stamina
        actor.status_effects = [dict(e) for e in combatant.status_effects]

        self._update_participant_stats(session_id, actor)
        self._log_combat_action(session_id, actor, None, CombatAction(actor.character_id, ActionType.DODGE), 0, 0, 0, 0, ActionResult.HIT, 0)

        return {"success": True, "result": "dodge", "message": "حالت جاخالی فعال شد", "stamina_cost": res.stamina_cost}

    def _process_full_defense(self, session_id: int, actor: CombatParticipant) -> Dict[str, Any]:
        combatant = self._to_engine_combatant(actor)
        res = COMBAT_RULES.resolve_full_defense(combatant)
        if not res.success:
            return {"success": False, "error": res.error, "stamina_cost": res.stamina_cost}

        actor.current_stamina = combatant.state.stamina
        actor.status_effects = [dict(e) for e in combatant.status_effects]

        self._update_participant_stats(session_id, actor)
        self._log_combat_action(session_id, actor, None, CombatAction(actor.character_id, ActionType.FULL_DEFENSE), 0, 0, 0, 0, ActionResult.HIT, 0)

        return {"success": True, "result": "full_defense", "message": "دفاع کامل فعال شد", "stamina_cost": res.stamina_cost}

    def _process_skip_turn(self, session_id: int, actor: CombatParticipant) -> Dict[str, Any]:
        combatant = self._to_engine_combatant(actor)
        COMBAT_RULES.resolve_skip_turn(combatant)

        actor.current_stamina = combatant.state.stamina

        self._update_participant_stats(session_id, actor)
        self._log_combat_action(session_id, actor, None, CombatAction(actor.character_id, ActionType.SKIP_TURN), 0, 0, 0, 0, ActionResult.HIT, 0)

        return {"success": True, "result": "skip", "message": f"نوبت رد شد، +{COMBAT_RULES.stamina_regen} استامینا", "stamina_regen": COMBAT_RULES.stamina_regen}

    def _process_skill(self, session_id: int, actor: CombatParticipant, action: CombatAction) -> Dict[str, Any]:
        skill_id = action.skill_id
        if not skill_id:
            return {"success": False, "error": "اسکیل مشخص نشده"}

        skill_row = DB.fetchone(
            "SELECT * FROM character_skills WHERE character_id = ? AND skill_id = ?",
            (actor.character_id, skill_id)
        )
        if not skill_row:
            return {"success": False, "error": "شما این اسکیل را ندارید"}

        if skill_row["current_cooldown"] > 0:
            return {"success": False, "error": f"اسکیل در کولدوین است ({skill_row['current_cooldown']} نوبت)"}

        skill_data = DB.fetchone("SELECT * FROM skills WHERE id = ?", (skill_id,))
        if not skill_data:
            return {"success": False, "error": "داده‌های اسکیل یافت نشد"}

        effects = json.loads(skill_data["effects"]) if skill_data["effects"] else {}
        target_type = skill_data["target_type"] or "enemy"

        if target_type in ("all_allies", "all_enemies", "area"):
            return self._process_skill_aoe(
                session_id, actor, action, skill_data, effects, target_type,
            )

        target_id = action.target_id
        target = None
        if target_id:
            target = self._get_participant_by_char_id(session_id, target_id)

        if target and target.team_id != actor.team_id and (effects.get("heal") or effects.get("cleanse")):
            return {"success": False, "error": "اسکیل درمانی فقط روی هم‌تیمی‌ها کار می‌کند"}
        if target and target.team_id != actor.team_id and effects.get("repair_durability"):
            return {"success": False, "error": "نمایشی‌توانید تجهیزات دشمن را تعمیر کنید"}

        attacker = self._to_engine_combatant(actor)
        defender = self._to_engine_combatant(target) if target else None

        res = COMBAT_RULES.resolve_skill(
            attacker,
            defender,
            ActionInput(
                action_type=ActionType.SKILL,
                target_id=target_id,
                skill_id=skill_id,
                skill_effects=effects,
                skill_stamina_cost=skill_data["stamina_cost"],
                skill_mana_cost=skill_data["mana_cost"],
                skill_scaling_stat=skill_data["scaling_stat"],
                skill_scaling_multiplier=skill_data["scaling_multiplier"],
            ),
        )
        if not res.success:
            return {"success": False, "error": res.error, "stamina_cost": res.stamina_cost, "mana_cost": res.mana_cost}

        actor.current_stamina = attacker.state.stamina
        actor.current_mana = attacker.state.mana
        actor.current_hp = attacker.state.hp
        actor.status_effects = [dict(e) for e in attacker.status_effects]
        defeated = False
        if target:
            target.current_hp = defender.state.hp
            if target.character_id == actor.character_id:
                # Self-targeted buffs/dots: the engine may surface the applied
                # effect on either copy, so merge them (de-duped by effect_id).
                # Effects stripped by a self-cast cleanse must not resurrect
                # from the stale attacker copy.
                merged = {}
                for fx in list(attacker.status_effects) + list(defender.status_effects):
                    fid = fx.get("effect_id") or fx.get("type")
                    if fid and fid not in merged and fid not in res.cleansed_effects:
                        merged[fid] = dict(fx)
                actor.status_effects = list(merged.values())
                target.status_effects = [dict(e) for e in actor.status_effects]
            else:
                target.status_effects = [dict(e) for e in defender.status_effects]
            if res.damage and target.current_hp <= 0:
                target.is_active = False
                defeated = True

        special = self._apply_skill_special_effects(session_id, actor, target, effects)

        DB.execute(
            "UPDATE character_skills SET current_cooldown = ? WHERE character_id = ? AND skill_id = ?",
            (skill_data["cooldown"], actor.character_id, skill_id)
        )

        self._update_participant_stats(session_id, actor, target)
        if defeated:
            self._handle_defeat(session_id, target, actor)
        if actor.current_hp <= 0 and actor.is_active:
            # Reflection from a skill can KO the caster as well.
            actor.is_active = False
            self._update_participant_stats(session_id, actor)
            self._handle_defeat(session_id, actor)
        self._log_combat_action(session_id, actor, target, action, 0, 0, 0, 0, res.result or ActionResult.HIT, res.damage, res.damage_type, res.reflect_damage, res.invulnerable_blocked)

        COMBAT_EVENT_BUS.emit(
            session_id,
            CombatEventType.SKILL_USED,
            actor_character_id=actor.character_id,
            target_character_id=target.character_id if target else None,
            skill_id=skill_id,
            target_type=target_type,
            result=(res.result or ActionResult.HIT).value,
        )
        if res.damage > 0:
            COMBAT_EVENT_BUS.emit(
                session_id,
                CombatEventType.DAMAGE_DEALT,
                actor_character_id=actor.character_id,
                target_character_id=target.character_id if target else None,
                damage=res.damage,
                damage_type=res.damage_type,
                is_critical=res.is_critical,
                is_reflect=False,
                source="skill",
                skill_id=skill_id,
            )
        if res.reflect_damage > 0:
            COMBAT_EVENT_BUS.emit(
                session_id,
                CombatEventType.DAMAGE_DEALT,
                actor_character_id=target.character_id if target else None,
                target_character_id=actor.character_id,
                damage=res.reflect_damage,
                damage_type="physical",
                is_critical=False,
                is_reflect=True,
                source="skill",
                skill_id=skill_id,
            )
        if res.healing > 0:
            healed_id = (
                target.character_id if target and target.character_id != actor.character_id
                else actor.character_id
            )
            COMBAT_EVENT_BUS.emit(
                session_id,
                CombatEventType.HEAL_PERFORMED,
                actor_character_id=actor.character_id,
                target_character_id=healed_id,
                healing=res.healing,
                source="skill",
                skill_id=skill_id,
            )

        return {
            "success": True,
            "result": (res.result or ActionResult.HIT).value,
            "damage": res.damage,
            "damage_type": res.damage_type,
            "damage_roll": res.damage_roll,
            "base_damage": res.base_damage,
            "resistance_applied": res.resistance_applied,
            "min_damage": res.min_damage,
            "max_damage": res.max_damage,
            "shield_blocked": res.shield_blocked,
            "reflect_damage": res.reflect_damage,
            "invulnerable_blocked": res.invulnerable_blocked,
            "healing": res.healing,
            "cleansed_effects": res.cleansed_effects,
            "status_effects_applied": res.status_effects_applied,
            "target_hp": target.current_hp if target else None,
            "stamina_cost": res.stamina_cost,
            "mana_cost": res.mana_cost,
            "special": special,
        }

    def _process_skill_aoe(
        self,
        session_id: int,
        actor: CombatParticipant,
        action: CombatAction,
        skill_data: Dict,
        effects: Dict[str, Any],
        target_type: str,
    ) -> Dict[str, Any]:
        """Area skills hit every opponent (whirlwind/deploy_turret) or every
        ally (battle_cry/mass_heal). Summon-only area skills skip targeting."""
        has_direct_effect = any(
            k in effects for k in ("damage", "heal", "status_effects", "cleanse")
        )
        if target_type == "area" and not has_direct_effect:
            attacker = self._to_engine_combatant(actor)
            attacker.state.stamina -= int(skill_data["stamina_cost"] or 0)
            attacker.state.mana -= int(skill_data["mana_cost"] or 0)
            if attacker.state.stamina < 0 or attacker.state.mana < 0:
                return {"success": False, "error": "استامینا یا منای کافی نیست", "stamina_cost": skill_data["stamina_cost"], "mana_cost": skill_data["mana_cost"]}
            actor.current_stamina = attacker.state.stamina
            actor.current_mana = attacker.state.mana
            special = self._apply_skill_special_effects(session_id, actor, None, effects)
            DB.execute(
                "UPDATE character_skills SET current_cooldown = ? WHERE character_id = ? AND skill_id = ?",
                (skill_data["cooldown"], actor.character_id, skill_data["id"]),
            )
            self._update_participant_stats(session_id, actor)
            self._log_combat_action(
                session_id, actor, None,
                CombatAction(actor.character_id, ActionType.SKILL, skill_id=skill_data["id"]),
                0, 0, 0, 0, ActionResult.HIT, 0,
            )
            COMBAT_EVENT_BUS.emit(
                session_id,
                CombatEventType.SKILL_USED,
                actor_character_id=actor.character_id,
                skill_id=skill_data["id"],
                target_type=target_type,
                result="summon",
            )
            return {
                "success": True, "result": "skill_aoe",
                "message": "اسکیل ناحیه‌ای",
                "stamina_cost": skill_data["stamina_cost"],
                "mana_cost": skill_data["mana_cost"],
                "damage": 0, "healing": 0, "targets": [], "special": special,
            }

        participants = self.get_participants(session_id)
        if target_type == "all_enemies" or target_type == "area":
            targets = [p for p in participants if p.is_active and p.team_id != actor.team_id]
        else:
            targets = [p for p in participants if p.is_active and p.team_id == actor.team_id]

        if not targets:
            return {"success": False, "error": "هیچ هدفی در محدوده نیست"}

        attacker = self._to_engine_combatant(actor)
        engine_targets = [self._to_engine_combatant(t) for t in targets]
        results = COMBAT_RULES.resolve_skill_multi(
            attacker,
            engine_targets,
            ActionInput(
                action_type=ActionType.SKILL,
                skill_id=skill_data["id"],
                skill_effects=effects,
                skill_stamina_cost=skill_data["stamina_cost"],
                skill_mana_cost=skill_data["mana_cost"],
                skill_scaling_stat=skill_data["scaling_stat"],
                skill_scaling_multiplier=skill_data["scaling_multiplier"],
            ),
        )
        if not results or not results[0].success:
            first = results[0] if results else None
            return {
                "success": False,
                "error": first.error if first else "اقدام ناموفق",
                "stamina_cost": skill_data["stamina_cost"],
                "mana_cost": skill_data["mana_cost"],
            }

        actor.current_stamina = attacker.state.stamina
        actor.current_mana = attacker.state.mana
        actor.current_hp = attacker.state.hp
        actor.status_effects = [dict(e) for e in attacker.status_effects]

        details = []
        total_damage = 0
        total_healing = 0
        total_reflect = 0
        aoe_invulnerable_blocked = False
        for t, res, engine_target in zip(targets, results, engine_targets):
            t.current_hp = engine_target.state.hp
            if t.character_id == actor.character_id:
                merged = {}
                for fx in list(attacker.status_effects) + list(engine_target.status_effects):
                    fid = fx.get("effect_id") or fx.get("type")
                    if fid and fid not in merged:
                        merged[fid] = dict(fx)
                actor.status_effects = list(merged.values())
                t.status_effects = [dict(e) for e in actor.status_effects]
            else:
                t.status_effects = [dict(e) for e in engine_target.status_effects]
            total_damage += res.damage
            total_healing += res.healing
            total_reflect += res.reflect_damage
            aoe_invulnerable_blocked = aoe_invulnerable_blocked or res.invulnerable_blocked
            details.append({
                "character_id": t.character_id,
                "damage": res.damage,
                "healing": res.healing,
                "shield_blocked": res.shield_blocked,
                "reflect_damage": res.reflect_damage,
                "invulnerable_blocked": res.invulnerable_blocked,
                "status_effects_applied": res.status_effects_applied,
                "cleansed_effects": res.cleansed_effects,
                "target_hp": t.current_hp,
            })
            if res.damage and t.current_hp <= 0 and t.is_active:
                t.is_active = False
                self._handle_defeat(session_id, t, actor)

        special = self._apply_skill_special_effects(session_id, actor, None, effects)

        DB.execute(
            "UPDATE character_skills SET current_cooldown = ? WHERE character_id = ? AND skill_id = ?",
            (skill_data["cooldown"], actor.character_id, skill_data["id"]),
        )
        self._update_participant_stats(session_id, actor)
        for t in targets:
            if not t.is_active:
                continue
            self._update_participant_stats(session_id, t)
        if actor.current_hp <= 0 and actor.is_active:
            # Reflected damage from several AoE targets can KO the caster.
            actor.is_active = False
            self._update_participant_stats(session_id, actor)
            self._handle_defeat(session_id, actor)
        self._log_combat_action(
            session_id, actor, targets[0] if targets else None,
            CombatAction(actor.character_id, ActionType.SKILL, skill_id=skill_data["id"]),
            0, 0, 0, 0, ActionResult.HIT, total_damage,
            reflect_damage=total_reflect, invulnerable_blocked=aoe_invulnerable_blocked,
        )

        COMBAT_EVENT_BUS.emit(
            session_id,
            CombatEventType.SKILL_USED,
            actor_character_id=actor.character_id,
            skill_id=skill_data["id"],
            target_type=target_type,
            result="skill_aoe",
            target_count=len(targets),
        )
        for t, res in zip(targets, results):
            if res.damage > 0:
                COMBAT_EVENT_BUS.emit(
                    session_id,
                    CombatEventType.DAMAGE_DEALT,
                    actor_character_id=actor.character_id,
                    target_character_id=t.character_id,
                    damage=res.damage,
                    damage_type=res.damage_type,
                    is_critical=res.is_critical,
                    is_reflect=False,
                    source="skill_aoe",
                    skill_id=skill_data["id"],
                )
            if res.reflect_damage > 0:
                COMBAT_EVENT_BUS.emit(
                    session_id,
                    CombatEventType.DAMAGE_DEALT,
                    actor_character_id=t.character_id,
                    target_character_id=actor.character_id,
                    damage=res.reflect_damage,
                    damage_type="physical",
                    is_critical=False,
                    is_reflect=True,
                    source="skill_aoe",
                    skill_id=skill_data["id"],
                )
            if res.healing > 0:
                COMBAT_EVENT_BUS.emit(
                    session_id,
                    CombatEventType.HEAL_PERFORMED,
                    actor_character_id=actor.character_id,
                    target_character_id=t.character_id,
                    healing=res.healing,
                    source="skill_aoe",
                    skill_id=skill_data["id"],
                )

        return {
            "success": True,
            "result": "skill_aoe",
            "damage": total_damage,
            "healing": total_healing,
            "reflect_damage": total_reflect,
            "invulnerable_blocked": aoe_invulnerable_blocked,
            "targets": details,
            "target_count": len(targets),
            "stamina_cost": skill_data["stamina_cost"],
            "mana_cost": skill_data["mana_cost"],
            "special": special,
        }

    def _apply_skill_special_effects(
        self,
        session_id: int,
        actor: CombatParticipant,
        target: Optional['CombatParticipant'],
        effects: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Out-of-combat effects attached to skills: escape (tactical_retreat),
        summon (deploy_turret) and equipment repair."""
        special: Dict[str, Any] = {}

        if effects.get("escape") and actor.is_active:
            actor.is_active = False
            DB.execute(
                "UPDATE combat_participants SET is_active = 0 WHERE id = ?",
                (actor.id,),
            )
            special["escaped"] = True

        if effects.get("summon"):
            summoned = self._summon_ally(
                session_id, actor, str(effects["summon"]),
                duration=self._summon_duration(effects),
            )
            special["summoned"] = summoned.get("participant_id") if summoned else None
            if summoned:
                special["summoned_name"] = summoned["name"]

        repair_amount = int(effects.get("repair_durability") or 0)
        if repair_amount:
            from services.inventory_service import INVENTORY_SERVICE
            target_char = (target.character_id if target else actor.character_id)
            ok, msg, items = INVENTORY_SERVICE.repair_equipment(target_char, repair_amount)
            special["repair"] = {"ok": ok, "message": msg, "items": items}

        return special

    @staticmethod
    def _summon_duration(effects: Dict[str, Any]) -> int:
        """Duration for a summoned minion (min 1 round). Missing or unparseable
        values fall back to the 5-round default; 0/negative are clamped to 1."""
        raw = effects.get("duration")
        if raw is None:
            return 5
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            return 5

    def _summon_ally(
        self,
        session_id: int,
        actor: CombatParticipant,
        summon_id: str,
        duration: int = 5,
    ) -> Optional[Dict[str, Any]]:
        """Deploy Turret: spawn an NPC participant on the caster's team from a
        summon-template NPC. Each cast clones a fresh character row so the
        UNIQUE(session_id, character_id) participant constraint is respected."""
        try:
            duration = max(1, int(duration or 5))
        except (TypeError, ValueError):
            duration = 5
        template = NPC_TEMPLATES.get(summon_id)
        if not template or not template.get("summon_only"):
            return None

        # The spawned clone rows reference the template's reserved telegram id,
        # so its user (and the canonical template character) must exist first.
        self._ensure_npc_characters(summon_id)

        telegram_id = self._npc_telegram_id(summon_id)
        stats = template["base_stats"]
        cursor = DB.execute(
            """
            INSERT INTO characters (
                telegram_id, name, race_id, specialization_id, level,
                strength, dexterity, vigor, stamina, intelligence, mana, faith, luck,
                hp, max_hp, current_stamina, max_stamina, current_mana, max_mana
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                telegram_id, template["name"] + "™", template["race_id"],
                template["specialization_id"], template["level"],
                stats["strength"], stats["dexterity"], stats["vigor"],
                stats["stamina"], stats["intelligence"], stats["mana"],
                stats["faith"], stats["luck"],
                template["hp"], template["hp"],
                template["stamina"], template["stamina"],
                template["mana"], template["mana"],
            ),
        )
        spawn_id = cursor.lastrowid
        for skill_id in template.get("skills", []):
            DB.execute(
                "INSERT OR IGNORE INTO character_skills (character_id, skill_id, current_cooldown, proficiency) VALUES (?, ?, 0, 0)",
                (spawn_id, skill_id),
            )
        spawned = CHARACTER_SERVICE.get_character(spawn_id)
        if not spawned:
            return None
        position = len(self.get_participants(session_id))
        participant_id = self._insert_participant(
            session_id, spawned, actor.team_id, position,
            entity_type="npc", entity_key=summon_id,
        )
        if participant_id is None:
            return None
        # Live for `duration` rounds: the summon-timer status effect is ticked
        # down by the normal round loop and the summon expires at 0.
        DB.execute(
            "UPDATE combat_participants SET status_effects = ? WHERE id = ?",
            (json.dumps([{"effect_id": "summon", "type": "summon", "duration": duration}]), participant_id),
        )
        return {
            "participant_id": participant_id,
            "character_id": spawn_id,
            "name": template["name"],
        }

    def _process_item_use(self, session_id: int, actor: CombatParticipant, action: CombatAction) -> Dict[str, Any]:
        item_id = action.item_id
        if not item_id:
            return {"success": False, "error": "آیتم مشخص نشده"}

        from services.inventory_service import INVENTORY_SERVICE

        item = INVENTORY_SERVICE.get_item(item_id)
        if not item:
            return {"success": False, "error": "آیتم یافت نشد"}
        if item.item_type.value != "consumable":
            return {"success": False, "error": "آیتم قابل مصرف در نبرد نیست"}

        has_stock = any(
            inv.item_id == item_id and inv.quantity >= 1
            for inv in INVENTORY_SERVICE.get_inventory(actor.character_id)
        )
        if not has_stock:
            return {"success": False, "error": "این آیتم در انبار نیست"}

        effects = item.effects or {}
        combatant = self._to_engine_combatant(actor)
        res = COMBAT_RULES.resolve_item_use(
            combatant,
            ActionInput(
                action_type=ActionType.ITEM_USE,
                item_heal=effects.get("heal", 0),
                item_stamina=effects.get("stamina", 0),
                item_mana=effects.get("mana", 0),
            ),
        )
        if not res.success:
            return {"success": False, "error": res.error, "stamina_cost": res.stamina_cost}

        actor.current_stamina = combatant.state.stamina
        actor.current_hp = combatant.state.hp
        actor.current_mana = combatant.state.mana

        ok, msg = INVENTORY_SERVICE.remove_item(actor.character_id, item_id, 1)
        if not ok:
            return {"success": False, "error": msg}

        self._update_participant_stats(session_id, actor)
        applied = res.effects_applied[0] if res.effects_applied else {}
        self._log_combat_action(
            session_id, actor, None,
            CombatAction(actor.character_id, ActionType.ITEM_USE, item_id=item_id,
                         data={"item_name": item.name}),
            0, 0, 0, 0, ActionResult.HIT, 0,
        )

        COMBAT_EVENT_BUS.emit(
            session_id,
            CombatEventType.ITEM_USED,
            actor_character_id=actor.character_id,
            item_id=item_id,
            item_name=item.name,
            consumed=1,
            effects=effects,
        )
        if (applied or {}).get("heal", 0) > 0:
            COMBAT_EVENT_BUS.emit(
                session_id,
                CombatEventType.HEAL_PERFORMED,
                actor_character_id=actor.character_id,
                target_character_id=actor.character_id,
                healing=applied.get("heal", 0),
                source="item",
                item_id=item_id,
            )

        return {
            "success": True,
            "result": "item_use",
            "message": f"🧪 {item.name} مصرف شد",
            "effects": applied,
            "hp": actor.current_hp,
            "stamina": actor.current_stamina,
            "mana": actor.current_mana,
            "stamina_cost": res.stamina_cost,
        }

    def _process_magic(self, session_id: int, actor: CombatParticipant, action: CombatAction) -> Dict[str, Any]:
        target_id = action.target_id
        if not target_id:
            return {"success": False, "error": "هدف مشخص نشده"}

        target = self._get_participant_by_char_id(session_id, target_id)
        if not target or not target.is_active:
            return {"success": False, "error": "هدف معتبر نیست"}

        attacker = self._to_engine_combatant(actor)
        defender = self._to_engine_combatant(target)

        res = COMBAT_RULES.resolve_magic(attacker, defender)
        if not res.success:
            return {"success": False, "error": res.error, "stamina_cost": res.stamina_cost, "mana_cost": res.mana_cost}

        actor.current_stamina = attacker.state.stamina
        actor.current_mana = attacker.state.mana
        actor.current_hp = attacker.state.hp
        target.current_hp = defender.state.hp
        target.status_effects = defender.status_effects
        defeated = bool(res.damage and target.current_hp <= 0)
        if defeated:
            target.is_active = False
        actor_defeated = bool(res.reflect_damage and actor.current_hp <= 0)
        if actor_defeated:
            actor.is_active = False

        self._update_participant_stats(session_id, actor, target)
        if defeated:
            self._handle_defeat(session_id, target, actor)
        if actor_defeated:
            self._handle_defeat(session_id, actor)
        self._log_combat_action(
            session_id, actor, target, action, res.roll, res.modifier,
            res.final_roll, res.target_defense, res.result or ActionResult.MISS, res.damage, res.damage_type,
            res.reflect_damage, res.invulnerable_blocked,
        )

        COMBAT_EVENT_BUS.emit(
            session_id,
            CombatEventType.ATTACK_RESOLVED,
            actor_character_id=actor.character_id,
            target_character_id=target.character_id,
            attack_type="magic",
            result=(res.result or ActionResult.MISS).value,
            is_critical=res.is_critical,
            final_roll=res.final_roll,
            target_defense=res.target_defense,
            shield_blocked=res.shield_blocked,
        )
        if res.damage > 0:
            COMBAT_EVENT_BUS.emit(
                session_id,
                CombatEventType.DAMAGE_DEALT,
                actor_character_id=actor.character_id,
                target_character_id=target.character_id,
                damage=res.damage,
                damage_type=res.damage_type,
                is_critical=res.is_critical,
                is_reflect=False,
                source="magic",
            )
        if res.reflect_damage > 0:
            COMBAT_EVENT_BUS.emit(
                session_id,
                CombatEventType.DAMAGE_DEALT,
                actor_character_id=target.character_id,
                target_character_id=actor.character_id,
                damage=res.reflect_damage,
                damage_type="physical",
                is_critical=False,
                is_reflect=True,
                source="magic",
            )

        return {
            "success": True,
            "result": (res.result or ActionResult.MISS).value,
            "dice_roll": res.roll,
            "modifier": res.modifier,
            "final_roll": res.final_roll,
            "target_defense": res.target_defense,
            "damage": res.damage,
            "damage_type": res.damage_type,
            "is_critical": res.is_critical,
            "damage_roll": res.damage_roll,
            "base_damage": res.base_damage,
            "resistance_applied": res.resistance_applied,
            "min_damage": res.min_damage,
            "max_damage": res.max_damage,
            "shield_blocked": res.shield_blocked,
            "reflect_damage": res.reflect_damage,
            "invulnerable_blocked": res.invulnerable_blocked,
            "target_hp": target.current_hp,
            "stamina_cost": res.stamina_cost,
            "mana_cost": res.mana_cost,
        }

    def _get_participant_by_char_id(self, session_id: int, character_id: int) -> Optional[CombatParticipant]:
        participants = self.get_participants(session_id)
        for p in participants:
            if p.character_id == character_id:
                return p
        return None

    def _get_weapon_bonus(self, character_id: int) -> int:
        from services.inventory_service import INVENTORY_SERVICE
        equipped = INVENTORY_SERVICE.get_equipped_items(character_id)
        for item in equipped:
            if item.item.item_type.value == "weapon":
                return item.item.attack_bonus
        return 0

    def _calculate_defense(self, target: CombatParticipant) -> int:
        base_def = target.character.get_stat_with_race_mod("dexterity") + target.character.get_stat_with_race_mod("vigor")
        armor_bonus = self._get_armor_bonus(target.character_id)

        for effect in target.status_effects:
            if effect.get("type") == "full_defense":
                base_def += effect.get("defense_bonus", 0)
            if effect.get("type") == "dodge":
                base_def += effect.get("evasion_bonus", 0)

        return base_def + armor_bonus

    def _get_armor_bonus(self, character_id: int) -> int:
        from services.inventory_service import INVENTORY_SERVICE
        equipped = INVENTORY_SERVICE.get_equipped_items(character_id)
        total = 0
        for item in equipped:
            if item.item.item_type.value == "armor":
                total += item.item.defense_bonus
        return total

    def get_attack_damage_preview(
        self,
        character_id: int,
        attack_type: str,
        target_defense: int = 0,
        is_critical: bool = False,
        target_resistances: Optional[Dict[str, int]] = None,
    ) -> Optional[Dict[str, int]]:
        """Min/max damage range for a character's attack, for the bot to show
        before acting. No session/DB mutation."""
        char = CHARACTER_SERVICE.get_character(character_id)
        if not char:
            return None
        stats = CombatantStats(
            strength=char.get_stat_with_race_mod("strength"),
            dexterity=char.get_stat_with_race_mod("dexterity"),
            vigor=char.get_stat_with_race_mod("vigor"),
            intelligence=char.get_stat_with_race_mod("intelligence"),
            stamina_stat=char.get_stat_with_race_mod("stamina"),
            mana_stat=char.get_stat_with_race_mod("mana"),
            faith=char.get_stat_with_race_mod("faith"),
            luck=char.get_stat_with_race_mod("luck"),
        )
        combatant = Combatant(
            character_id=char.id,
            name=char.name,
            stats=stats,
            state=CombatantState(
                hp=char.combat_state.hp, max_hp=char.combat_state.max_hp,
                stamina=char.combat_state.current_stamina,
                max_stamina=char.combat_state.max_stamina,
                mana=char.combat_state.current_mana,
                max_mana=char.combat_state.max_mana,
            ),
            weapon_bonus=self._get_weapon_bonus(character_id),
            armor_bonus=self._get_armor_bonus(character_id),
        )
        return COMBAT_RULES.damage_preview(
            combatant, attack_type, target_defense, is_critical,
            resistances=target_resistances,
        )

    def _update_participant_stats(self, session_id: int, actor: CombatParticipant, target: CombatParticipant = None):
        DB.execute(
            """
            UPDATE combat_participants SET
                current_hp = ?, current_stamina = ?, current_mana = ?,
                status_effects = ?, is_active = ?
            WHERE id = ?
            """,
            (actor.current_hp, actor.current_stamina, actor.current_mana,
             json.dumps(actor.status_effects), int(actor.is_active), actor.id)
        )
        self._sync_status_effects(session_id, actor)

        if target:
            DB.execute(
                """
                UPDATE combat_participants SET
                    current_hp = ?, current_stamina = ?, current_mana = ?,
                    status_effects = ?, is_active = ?
                WHERE id = ?
                """,
                (target.current_hp, target.current_stamina, target.current_mana,
                 json.dumps(target.status_effects), int(target.is_active), target.id)
            )
            self._sync_status_effects(session_id, target)

    def _sync_status_effects(self, session_id: int, participant: CombatParticipant):
        """Project a participant's live status_effects JSON into the queryable
        combat_status_effects table (kept as a denormalized mirror)."""
        definitions = COMBAT_RULES.status_effect_definitions or {}
        DB.execute(
            "DELETE FROM combat_status_effects WHERE session_id = ? AND character_id = ?",
            (session_id, participant.character_id)
        )
        for effect in participant.status_effects:
            effect_id = effect.get("effect_id") or effect.get("type", "effect")
            definition = definitions.get(effect_id) or {}
            name = effect.get("name") or definition.get("name") or effect_id
            description = effect.get("description") or definition.get("description")
            duration = effect.get("duration", 0)
            max_duration = effect.get("max_duration", duration)
            DB.execute(
                """
                INSERT INTO combat_status_effects
                    (session_id, character_id, effect_id, name, description,
                     duration, max_duration, effect_data)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (session_id, participant.character_id, effect_id, name,
                 description, duration, max_duration, json.dumps(effect))
            )

    def _log_combat_action(
        self,
        session_id: int,
        actor: CombatParticipant,
        target: Optional[CombatParticipant],
        action: CombatAction,
        dice_roll: int,
        dice_modifier: int,
        final_roll: int,
        target_defense: int,
        result: ActionResult,
        damage: int,
        damage_type: str = "physical",
        reflect_damage: int = 0,
        invulnerable_blocked: bool = False,
    ):
        session = self.get_session(session_id)
        round_num = session["current_round"]
        turn_num = session["current_turn"]

        description = self._generate_action_description(actor, target, action, result, damage, is_critical=(result == ActionResult.CRITICAL))

        DB.execute(
            """
            INSERT INTO combat_logs (
                session_id, round_number, turn_number, actor_id, action_type,
                action_data, dice_roll, dice_modifier, final_roll,
                target_id, target_defense, result, damage, damage_type,
                hp_before, hp_after, stamina_before, stamina_after,
                mana_before, mana_after, reflect_damage, invulnerable_blocked,
                description
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id, round_num, turn_num, actor.character_id, action.action_type.value,
                json.dumps(action.data), dice_roll, dice_modifier, final_roll,
                target.character_id if target else None, target_defense,
                result.value, damage, damage_type,
                actor.current_hp + (damage if target else 0), actor.current_hp,
                actor.current_stamina + COMBAT_RULES.stamina_costs.get(action.action_type.value, 0), actor.current_stamina,
                actor.current_mana, actor.current_mana,
                reflect_damage, int(invulnerable_blocked),
                description
            )
        )

    def _generate_action_description(
        self, actor: CombatParticipant, target: Optional[CombatParticipant],
        action: CombatAction, result: ActionResult, damage: int, is_critical: bool
    ) -> str:
        actor_name = actor.character.name
        target_name = target.character.name if target else "—"

        if action.action_type == ActionType.LIGHT_ATTACK:
            if result == ActionResult.CRITICAL:
                return f"⚔️ {actor_name} با حمله سبک **CRITICAL HIT** زد! {target_name} {damage} ضرر گرفت."
            elif result == ActionResult.HIT:
                return f"⚔️ {actor_name} با حمله سبک {target_name} را زد. ضرر: {damage}"
            else:
                return f"💨 {actor_name} حمله سبک کرد اما {target_name} جاخالی کرد."
        elif action.action_type == ActionType.HEAVY_ATTACK:
            if result == ActionResult.CRITICAL:
                return f"💥 {actor_name} با حمله سنگین **CRITICAL HIT** زد! {target_name} {damage} ضرر گرفت."
            elif result == ActionResult.HIT:
                return f"💥 {actor_name} با حمله سنگین {target_name} را زد. ضرر: {damage}"
            else:
                return f"💨 {actor_name} حمله سنگین کرد اما {target_name} جاخالی کرد."
        elif action.action_type == ActionType.DODGE:
            return f"💨 {actor_name} به حالت جاخالی درآمد."
        elif action.action_type == ActionType.FULL_DEFENSE:
            return f"🛡 {actor_name} دفاع کامل گرفت."
        elif action.action_type == ActionType.SKIP_TURN:
            return f"⏭ {actor_name} نوبت را رد کرد."
        elif action.action_type == ActionType.MAGIC:
            if result == ActionResult.CRITICAL:
                return f"🔮 {actor_name} با جادو **CRITICAL HIT** زد! {target_name} {damage} ضرر گرفت."
            elif result == ActionResult.HIT:
                return f"🔮 {actor_name} با جادو {target_name} را زد. ضرر: {damage}"
            else:
                return f"💨 {actor_name} جادو زد اما {target_name} جاخالی کرد."
        elif action.action_type == ActionType.ITEM_USE:
            item_name = action.data.get("item_name", "آیتم")
            return f"🧪 {actor_name} از {item_name} استفاده کرد."
        return f"{actor_name} اقدام نامشخص انجام داد."

    def _check_round_end(self, session_id: int):
        session = self.get_session(session_id)
        participants = self.get_participants(session_id)
        active_participants = [p for p in participants if p.is_active]

        teams = set(p.team_id for p in active_participants)
        if len(teams) <= 1:
            # Winning team 0 is legal (PVE parties), so draws use the -1 sentinel.
            self._end_session(session_id, list(teams)[0] if teams else -1)
            return

        all_acted = bool(active_participants) and all(p.has_acted for p in active_participants)
        if all_acted:
            if session["current_round"] >= (session["max_rounds"] or 50):
                # Phase 3 / C0.5: draw — no winner within max_rounds.
                self._end_session(session_id, -1)
                return
            self._start_new_round(session_id)

    def _start_new_round(self, session_id: int):
        session = self.get_session(session_id)
        participants = self.get_participants(session_id)
        killed = []
        for p in participants:
            if not p.is_active:
                continue
            # A stun robs the round's action BEFORE durations tick, so a stun
            # applied during the previous round keeps its full hold now.
            stunned = COMBAT_RULES.is_stunned(p)
            remaining, events = COMBAT_RULES.tick_status_effects(p.status_effects)
            p.status_effects = remaining
            if events:
                p.current_hp, _dmg, _heal = COMBAT_RULES.apply_status_events(
                    events, p.current_hp, p.max_hp
                )
            if self._is_summon_participant(p):
                timer = [
                    e for e in p.status_effects
                    if (e.get("effect_id") or e.get("type")) == "summon"
                ]
                if not timer:
                    # Summon timer expired: the turret fades out.
                    p.is_active = False
            p.current_stamina = min(p.max_stamina, p.current_stamina + COMBAT_RULES.stamina_regen)
            p.has_acted = stunned
            if p.current_hp <= 0:
                p.is_active = False
                killed.append(p)
            DB.execute(
                """
                UPDATE combat_participants
                SET has_acted = ?, current_stamina = ?, current_hp = ?,
                    is_active = ?, status_effects = ?
                WHERE id = ?
                """,
                (int(p.has_acted), p.current_stamina, p.current_hp,
                 int(p.is_active), json.dumps(p.status_effects), p.id)
            )
            self._sync_status_effects(session_id, p)
            # Phase 3 / C1.12: skill cooldowns tick down once per round.
            DB.execute(
                "UPDATE character_skills SET current_cooldown = MAX(0, current_cooldown - 1) WHERE character_id = ?",
                (p.character_id,)
            )

        for p in killed:
            self._handle_defeat(session_id, p)

        alive = [p for p in participants if p.is_active]
        teams = {p.team_id for p in alive}
        if len(teams) <= 1:
            self._end_session(session_id, list(teams)[0] if teams else -1)
            return

        new_round = session["current_round"] + 1
        DB.execute(
            "UPDATE combat_sessions SET current_round = ?, current_turn = 1 WHERE id = ?",
            (new_round, session_id)
        )
        self._record_round_state(session_id, new_round)
        self._refresh_turn_deadline(session_id)
        # A new round can open on an NPC's turn (e.g. a summoned turret that
        # out-initiates the party): resolve it automatically.
        self._auto_act_npcs(session_id)

    def _record_round_state(self, session_id: int, round_number: int):
        participants = self.get_participants(session_id)
        snapshot = [
            {
                "id": p.id,
                "character_id": p.character_id,
                "name": p.character.name,
                "team_id": p.team_id,
                "position": p.position,
                "initiative": p.initiative,
                "hp": p.current_hp,
                "max_hp": p.max_hp,
                "stamina": p.current_stamina,
                "mana": p.current_mana,
                "is_active": p.is_active,
            }
            for p in participants
        ]
        DB.execute(
            """
            INSERT OR IGNORE INTO combat_rounds (session_id, round_number, snapshot)
            VALUES (?, ?, ?)
            """,
            (session_id, round_number, json.dumps(snapshot))
        )

    def _end_session(self, session_id: int, winning_team: int):
        session = self.get_session(session_id)
        DB.execute(
            "UPDATE combat_sessions SET status = ?, finished_at = CURRENT_TIMESTAMP, winner_id = ? WHERE id = ?",
            (CombatSessionStatus.FINISHED.value, winning_team, session_id)
        )
        if session:
            DB.execute(
                "UPDATE combat_rounds SET winner_team_id = ? WHERE session_id = ? AND round_number = ?",
                (winning_team, session_id, session["current_round"])
            )

        participants = self._get_all_participants(session_id)
        is_training = bool(session) and session["session_type"] == CombatSessionType.TRAINING.value
        if not is_training:
            for p in participants:
                if p.is_npc:
                    continue
                char = p.character
                CHARACTER_SERVICE.modify_combat_state(
                    char.id,
                    hp_delta=p.current_hp - char.combat_state.hp,
                    stamina_delta=p.current_stamina - char.combat_state.current_stamina,
                    mana_delta=p.current_mana - char.combat_state.current_mana,
                    reason="combat_end",
                    actor_id=0,
                )

        if not is_training:
            self._grant_combat_rewards(session_id, winning_team, participants)

        if not is_training:
            COMBAT_EVENT_BUS.emit(
                session_id,
                CombatEventType.COMBAT_ENDED,
                event_id="combat_ended:{0}".format(session_id),
                winner_team_id=winning_team,
                session_type=session["session_type"] if session else "",
            )

        if session and session["session_type"] == CombatSessionType.PVE.value:
            from services.boss_service import BOSS_SERVICE
            BOSS_SERVICE.record_finished_session(session_id)

        LOGGER.combat(
            f"Combat session ended: {session_id}, winning team: {winning_team}",
            actor_id=0,
            target_type="combat_session",
            target_id=str(session_id),
        )

    def _grant_combat_rewards(
        self,
        session_id: int,
        winning_team: int,
        participants: List['CombatParticipant'],
    ) -> List[Dict[str, Any]]:
        """Combat Rewards phase: pay XP + XEL to surviving/participating players
        of a finished session. Idempotent: a UNIQUE(session_id, character_id)
        row in combat_rewards + the economy ledger's deterministic reference id
        make double-pay impossible. Training never pays out."""
        players = [p for p in participants if not p.is_npc]
        if not players:
            return []

        session = self.get_session(session_id)
        session_type = session["session_type"] if session else ""
        if session_type == CombatSessionType.TRAINING.value:
            return []

        npc_template = {}
        for p in participants:
            if p.is_npc and p.entity_key and p.entity_key in NPC_TEMPLATES:
                npc_template = NPC_TEMPLATES[p.entity_key]
                break

        from services.economy_service import ECONOMY_SERVICE, TransactionType

        granted = []
        for p in players:
            char = p.character
            if not char:
                continue

            if winning_team < 0:
                outcome = "draw"
                xp = COMBAT_REWARDS["draw_xp"]
                gold = COMBAT_REWARDS["draw_gold"]
            else:
                victor = (p.team_id == winning_team)
                outcome = "victory" if victor else "defeat"
                if victor:
                    if npc_template:
                        xp = int(npc_template.get("award_xp", 0))
                        gold = int(npc_template.get("award_gold", 0))
                    else:
                        opp_levels = [
                            q.character.level
                            for q in players if q.team_id != winning_team and q.character
                        ]
                        opp_avg = int(round(sum(opp_levels) / len(opp_levels))) if opp_levels else 0
                        delta = max(
                            0,
                            min(
                                COMBAT_REWARDS["max_opponent_level_delta"],
                                opp_avg - char.level,
                            ),
                        )
                        xp = (COMBAT_REWARDS["base_xp"]
                              + delta * COMBAT_REWARDS["level_xp_multiplier"]
                              + COMBAT_REWARDS["win_xp_bonus"])
                        gold = (COMBAT_REWARDS["base_gold"]
                                + delta * COMBAT_REWARDS["level_gold_multiplier"]
                                + COMBAT_REWARDS["win_gold_bonus"])
                else:
                    xp = COMBAT_REWARDS["loss_xp"]
                    gold = COMBAT_REWARDS["loss_gold"]

            db = DB.execute(
                """
                INSERT OR IGNORE INTO combat_rewards
                    (session_id, character_id, team_id, xp, gold, outcome)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id, p.character_id, p.team_id, int(xp), int(gold), outcome),
            )
            if db.rowcount > 0:
                if xp > 0:
                    CHARACTER_SERVICE.add_xp(char.id, int(xp), actor_id=0)
                if gold > 0:
                    ECONOMY_SERVICE.deposit(
                        char.id, int(gold),
                        TransactionType.COMBAT_REWARD,
                        reason=f"Combat reward for session {session_id}",
                        reference_id=f"combat:{session_id}:{char.id}",
                        reference_type="COMBAT",
                        metadata={"session_id": session_id, "outcome": outcome},
                    )
            granted.append({
                "character_id": p.character_id,
                "team_id": p.team_id,
                "outcome": outcome,
                "xp": int(xp),
                "gold": int(gold),
            })

        return granted

    def get_character_combat_sessions(self, character_id: int, limit: int = 10) -> List[Dict]:
        rows = DB.fetchall(
            """
            SELECT cs.id, cs.session_type, cs.status, cs.winner_id,
                   cs.started_at, cs.finished_at,
                   (SELECT COUNT(*) FROM combat_rounds cr WHERE cr.session_id = cs.id) AS round_count
            FROM combat_participants cp
            JOIN combat_sessions cs ON cs.id = cp.session_id
            WHERE cp.character_id = ?
            ORDER BY cs.id DESC
            LIMIT ?
            """,
            (character_id, limit)
        )
        return [dict(r) for r in rows]

    def get_combat_logs(self, session_id: int, round_number: int = None) -> List[Dict]:
        query = "SELECT * FROM combat_logs WHERE session_id = ?"
        params = [session_id]
        if round_number:
            query += " AND round_number = ?"
            params.append(round_number)
        query += " ORDER BY round_number, turn_number"
        rows = DB.fetchall(query, tuple(params))
        return [dict(row) for row in rows]

    def get_combat_history(self, session_id: int) -> List[Dict]:
        """Full combat history: each round with its start snapshot and actions."""
        rounds = DB.fetchall(
            "SELECT * FROM combat_rounds WHERE session_id = ? ORDER BY round_number",
            (session_id,)
        )
        actions = self.get_combat_logs(session_id)
        actions_by_round: Dict[int, List[Dict]] = {}
        for a in actions:
            actions_by_round.setdefault(a["round_number"], []).append(a)

        history = []
        for r in rounds:
            history.append(
                {
                    "round_number": r["round_number"],
                    "snapshot": json.loads(r["snapshot"]) if r["snapshot"] else [],
                    "winner_team_id": r["winner_team_id"],
                    "actions": actions_by_round.get(r["round_number"], []),
                }
            )
        return history

    def get_combat_replay(self, session_id: int) -> str:
        """Human-readable replay of a finished combat from its full history."""
        session = self.get_session(session_id)
        if not session:
            return "جلسه یافت نشد"

        history = self.get_combat_history(session_id)
        if not history and not self.get_combat_logs(session_id):
            return "تاریخچه‌ای برای این جلسه وجود ندارد"

        lines = [f"⚔️ **REPLAY — {session['session_type'].upper()} (Session #{session_id})**"]
        lines.append(f"Result: {session_winner_label(session)}")
        lines.append("")

        for r in history:
            lines.append(f"━━━ **ROUND {r['round_number']}** ━━━")
            alive = [f"🟢 **{s['name']}** {s['hp']}/{s['max_hp']} HP" for s in r["snapshot"] if s["is_active"]]
            if alive:
                lines.append("  " + " | ".join(alive))
            for a in r["actions"]:
                lines.append(f"  • {a['description']}")
            if not r["actions"]:
                lines.append("  • (بدون اقدام)")
            lines.append("")

        return "\n".join(lines)

    def get_session_display(self, session_id: int) -> str:
        session = self.get_session(session_id)
        if not session:
            return "جلسه یافت نشد"

        participants = self.get_participants(session_id)
        current = self.get_current_turn_participant(session_id)

        lines = [
            f"⚔️ **COMBAT — ROUND {session['current_round']}**",
            f"Type: {session['session_type'].upper()} | Status: {session['status']}",
            ""
        ]

        for p in participants:
            status = "🟢" if p.is_active else "🔴"
            turn_marker = " ⏳" if current and p.character_id == current.character_id else ""
            hp_bar = self._hp_bar(p.current_hp, p.max_hp)
            sta_bar = self._sta_bar(p.current_stamina, p.max_stamina)
            lines.append(f"{status} **{p.character.name}**{turn_marker}")
            lines.append(f"   HP: {hp_bar} {p.current_hp}/{p.max_hp}")
            lines.append(f"   STA: {sta_bar} {p.current_stamina}/{p.max_stamina}")
            if p.status_effects:
                effects_str = ", ".join(e.get("effect_id") or e.get("type", "؟") for e in p.status_effects)
                lines.append(f"   Effects: {effects_str}")
            lines.append("")

        return "\n".join(lines)

    def _hp_bar(self, current: int, max_val: int, length: int = 10) -> str:
        if max_val <= 0:
            return "▱" * length
        filled = int((current / max_val) * length)
        return "▰" * filled + "▱" * (length - filled)

    def _sta_bar(self, current: int, max_val: int, length: int = 10) -> str:
        if max_val <= 0:
            return "▱" * length
        filled = int((current / max_val) * length)
        return "▰" * filled + "▱" * (length - filled)


COMBAT_SERVICE = CombatService()