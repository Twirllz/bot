import json
from dataclasses import dataclass
from typing import Optional, List, Dict, Any
from enum import Enum
from datetime import datetime, timedelta

from database.database import DB
from config.game_config import GAME_CONFIG, CombatRank
from services.logging_service import LOGGER, LogCategory
from services.permissions import PERMISSION_SERVICE, Permission
from services.character_service import CHARACTER_SERVICE
from services.economy_service import ECONOMY_SERVICE, TransactionType
from services.locking import RESOURCE_LOCK


class MissionStatus(str, Enum):
    AVAILABLE = "available"
    ACTIVE = "active"
    OBJECTIVES_COMPLETE = "objectives_complete"
    PENDING_REVIEW = "pending_review"
    COMPLETED = "completed"
    FAILED = "failed"
    ARCHIVED = "archived"


class MissionDifficulty(str, Enum):
    D = "D"
    C = "C"
    B = "B"
    A = "A"
    S = "S"
    SS = "SS"


class ParticipantStatus(str, Enum):
    ACTIVE = "active"
    COMPLETED = "completed"
    FAILED = "failed"
    LEFT = "left"


class ObjectiveType(str, Enum):
    KILL = "kill"
    COLLECT = "collect"
    DELIVER = "deliver"
    EXPLORE = "explore"
    INTERACT = "interact"
    SURVIVE = "survive"
    REACH_LOCATION = "reach_location"
    USE_SKILL = "use_skill"
    COMPLETE_COMBAT = "complete_combat"
    DEFEAT_BOSS = "defeat_boss"
    ESCORT = "escort"
    PATROL = "patrol"


class CompletionRule(str, Enum):
    """When a mission's objectives count as satisfied (evaluated per-player).

    * ``all``       - every ACTIVE participant has completed their objectives.
    * ``any``       - at least one participant has completed theirs.
    * ``threshold`` - at least ``min_participants`` completed theirs.
    """
    ALL = "all"
    ANY = "any"
    THRESHOLD = "threshold"


# ---------------------------------------------------------------------------
# Objective target_data validation rules.  Validation is deliberately light:
# it guards the mission-design surface, not the objective logic itself.
# ---------------------------------------------------------------------------
OBJECTIVE_TARGET_RULES: Dict[str, List[str]] = {
    ObjectiveType.KILL.value: [],                    # optional {"enemy": key}
    ObjectiveType.DEFEAT_BOSS.value: [],
    ObjectiveType.COLLECT.value: ["item_id"],
    ObjectiveType.DELIVER.value: ["item_id", "target"],
    ObjectiveType.EXPLORE.value: ["location"],
    ObjectiveType.REACH_LOCATION.value: ["location"],
    ObjectiveType.USE_SKILL.value: ["skill_id"],
}


@dataclass
class Mission:
    id: int
    mission_code: str
    name: str
    description: str
    difficulty: MissionDifficulty
    mission_type: str
    recommended_level: int
    max_participants: int
    min_participants: int
    xel_reward: int
    xp_reward: int
    stat_points_reward: int
    skill_points_reward: int
    item_rewards: List[Dict]
    required_races: List[str]
    required_specializations: List[str]
    prerequisite_missions: List[int]
    status: MissionStatus
    assigned_gm_id: Optional[int]
    created_at: datetime
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
    ends_at: Optional[datetime]
    auto_complete: bool
    completion_rule: CompletionRule


@dataclass
class MissionParticipant:
    id: int
    mission_id: int
    character_id: int
    role: str
    status: ParticipantStatus
    joined_at: datetime
    completed_at: Optional[datetime]
    contribution: int


@dataclass
class MissionObjective:
    id: int
    mission_id: int
    description: str
    objective_type: str
    target_data: Dict
    required_count: int
    current_count: int
    is_completed: bool
    order_index: int


@dataclass
class MissionParticipantObjective:
    id: Optional[int]
    mission_id: int
    objective_id: int
    character_id: int
    current_count: int
    is_completed: bool


class MissionService:
    def __init__(self):
        pass

    # ------------------------------------------------------------------
    # Creation
    # ------------------------------------------------------------------
    def create_mission(
        self,
        name: str,
        description: str,
        difficulty: MissionDifficulty,
        mission_type: str,
        gm_id: int,
        xel_reward: int = 0,
        xp_reward: int = 0,
        stat_points_reward: int = 0,
        skill_points_reward: int = 0,
        recommended_level: int = 1,
        max_participants: int = 6,
        min_participants: int = 1,
        item_rewards: List[Dict] = None,
        required_races: List[str] = None,
        required_specializations: List[str] = None,
        prerequisite_missions: List[int] = None,
        ends_at: Optional[datetime] = None,
        auto_complete: bool = False,
        completion_rule: str = CompletionRule.ALL.value,
    ) -> Optional[int]:
        if not PERMISSION_SERVICE.has_permission(gm_id, Permission.MISSION_CREATE):
            return None

        try:
            rule = CompletionRule(completion_rule)
        except ValueError:
            LOGGER.mission(
                f"Mission create rejected: unknown completion_rule {completion_rule!r}",
                actor_id=gm_id, target_type="mission",
            )
            return None

        # Economy guardrails (Mission 2.0): reward magnitudes must respect the
        # per-difficulty ceiling derived from gameplay config.
        xel_cap = int(
            GAME_CONFIG.mission.base_xel_reward_cap
            * GAME_CONFIG.economy.mission_reward_multiplier.get(difficulty.value, 1.0)
        )
        if xel_reward > xel_cap:
            LOGGER.mission(
                f"Mission create rejected: xel_reward {xel_reward} exceeds cap {xel_cap} "
                f"(difficulty {difficulty.value})",
                actor_id=gm_id,
                target_type="mission",
                metadata={"difficulty": difficulty.value},
            )
            return None

        xp_cap = int(
            GAME_CONFIG.mission.base_xp_reward_cap
            * GAME_CONFIG.economy.mission_reward_multiplier.get(difficulty.value, 1.0)
        )
        if xp_reward > xp_cap:
            LOGGER.mission(
                f"Mission create rejected: xp_reward {xp_reward} exceeds cap {xp_cap} "
                f"(difficulty {difficulty.value})",
                actor_id=gm_id,
                target_type="mission",
                metadata={"difficulty": difficulty.value},
            )
            return None

        max_row = DB.fetchone(
            "SELECT MAX(CAST(SUBSTR(mission_code, 5) AS INTEGER)) as max_num FROM missions"
        )
        next_num = (max_row["max_num"] or 0) + 1
        mission_code = f"MIS-{next_num:03d}"

        duration = GAME_CONFIG.mission.type_durations_seconds.get(mission_type)
        if ends_at is None and duration:
            ends_at = datetime.utcnow() + timedelta(seconds=duration)

        cursor = DB.execute(
            """
            INSERT INTO missions (
                mission_code, name, description, difficulty, mission_type,
                recommended_level, max_participants, min_participants,
                xel_reward, xp_reward, stat_points_reward, skill_points_reward,
                item_rewards, required_races, required_specializations,
                prerequisite_missions, assigned_gm_id, status, ends_at,
                auto_complete, completion_rule
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mission_code, name, description, difficulty.value, mission_type,
                recommended_level, max_participants, min_participants,
                xel_reward, xp_reward, stat_points_reward, skill_points_reward,
                json.dumps(item_rewards or []), json.dumps(required_races or []),
                json.dumps(required_specializations or []), json.dumps(prerequisite_missions or []),
                gm_id, MissionStatus.AVAILABLE.value,
                ends_at.isoformat() if ends_at else None,
                int(auto_complete), rule.value,
            )
        )

        mission_id = cursor.lastrowid

        LOGGER.mission(
            f"Mission created: {mission_code} - {name}",
            actor_id=gm_id,
            target_type="mission",
            target_id=str(mission_id),
            metadata={"difficulty": difficulty.value, "type": mission_type,
                      "auto_complete": auto_complete, "completion_rule": rule.value}
        )

        return mission_id

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    def get_mission(self, mission_id: int) -> Optional[Mission]:
        row = DB.fetchone("SELECT * FROM missions WHERE id = ?", (mission_id,))
        if not row:
            return None
        return self._row_to_mission(row)

    def get_mission_by_code(self, mission_code: str) -> Optional[Mission]:
        row = DB.fetchone("SELECT * FROM missions WHERE mission_code = ?", (mission_code,))
        if not row:
            return None
        return self._row_to_mission(row)

    def _row_to_mission(self, row: Dict) -> Mission:
        return Mission(
            id=row["id"],
            mission_code=row["mission_code"],
            name=row["name"],
            description=row["description"],
            difficulty=MissionDifficulty(row["difficulty"]),
            mission_type=row["mission_type"],
            recommended_level=row["recommended_level"],
            max_participants=row["max_participants"],
            min_participants=row["min_participants"],
            xel_reward=row["xel_reward"],
            xp_reward=row["xp_reward"],
            stat_points_reward=row["stat_points_reward"],
            skill_points_reward=row["skill_points_reward"],
            item_rewards=json.loads(row["item_rewards"]) if row["item_rewards"] else [],
            required_races=json.loads(row["required_races"]) if row["required_races"] else [],
            required_specializations=json.loads(row["required_specializations"]) if row["required_specializations"] else [],
            prerequisite_missions=json.loads(row["prerequisite_missions"]) if row["prerequisite_missions"] else [],
            status=MissionStatus(row["status"]),
            assigned_gm_id=row["assigned_gm_id"],
            created_at=datetime.fromisoformat(row["created_at"]) if row["created_at"] else None,
            started_at=datetime.fromisoformat(row["started_at"]) if row["started_at"] else None,
            completed_at=datetime.fromisoformat(row["completed_at"]) if row["completed_at"] else None,
            ends_at=datetime.fromisoformat(row["ends_at"]) if row["ends_at"] else None,
            auto_complete=bool(row["auto_complete"]),
            completion_rule=CompletionRule(row["completion_rule"] or CompletionRule.ALL.value),
        )

    def list_missions(
        self,
        status: MissionStatus = None,
        difficulty: MissionDifficulty = None,
        limit: int = 20,
    ) -> List[Mission]:
        query = "SELECT * FROM missions WHERE 1=1"
        params = []

        if status:
            query += " AND status = ?"
            params.append(status.value)
        if difficulty:
            query += " AND difficulty = ?"
            params.append(difficulty.value)

        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)

        rows = DB.fetchall(query, tuple(params))
        return [self._row_to_mission(row) for row in rows]

    # ------------------------------------------------------------------
    # Assignment
    # ------------------------------------------------------------------
    def assign_mission(
        self,
        mission_id: int,
        character_ids: List[int],
        gm_id: int,
    ) -> tuple[bool, str]:
        with RESOURCE_LOCK.locked(("mission", mission_id)):
            return self._assign_mission_locked(mission_id, character_ids, gm_id)

    def _cycle_key(self, mission_type: str, when: datetime) -> str:
        if mission_type == "weekly":
            return f"{when.strftime('%Y')}-W{when.isocalendar()[1]:02d}"
        return when.strftime("%Y-%m-%d")

    def _assign_mission_locked(
        self,
        mission_id: int,
        character_ids: List[int],
        gm_id: int,
    ) -> tuple[bool, str]:
        if not PERMISSION_SERVICE.has_permission(gm_id, Permission.MISSION_MANAGE):
            return False, "شما اجازه مدیریت مأموریت را ندارید"

        mission = self.get_mission(mission_id)
        if not mission:
            return False, "ماموریت یافت نشد"

        if mission.status != MissionStatus.AVAILABLE:
            return False, "این مأموریت قابل تخصیص نیست"

        if mission.ends_at and mission.ends_at < datetime.utcnow():
            return False, "این مأموریت منقضی شده است"

        if len(character_ids) < mission.min_participants:
            return False, f"حداقل {mission.min_participants} بازیکن لازم است"

        if len(character_ids) > mission.max_participants:
            return False, f"حداکثر {mission.max_participants} بازیکن مجاز است"

        for char_id in character_ids:
            char = CHARACTER_SERVICE.get_character(char_id)
            if not char:
                return False, f"کاراکتر {char_id} یافت نشد"

            if char.level < mission.recommended_level:
                return False, f"{char.name} لول {mission.recommended_level} مورد نیاز دارد"

            if mission.required_races and char.race.value not in mission.required_races:
                return False, f"{char.name} نژاد مجاز نیست"

            if mission.required_specializations and not any(t.value in mission.required_specializations for t in char.types):
                return False, f"{char.name} تخصص مجاز نیست"

            for prereq in mission.prerequisite_missions:
                completed = DB.fetchone(
                    """
                    SELECT 1 FROM mission_participants
                    WHERE mission_id = ? AND character_id = ? AND status = ?
                    """,
                    (prereq, char_id, ParticipantStatus.COMPLETED.value)
                )
                if not completed:
                    return False, f"{char.name} مأموریت پیش‌نیاز را کامل نکرده"

            existing = DB.fetchone(
                "SELECT 1 FROM mission_participants WHERE mission_id = ? AND character_id = ?",
                (mission_id, char_id)
            )
            if existing:
                return False, f"{char.name} قبلاً در این مأموریت است"

            if mission.mission_type in ("daily", "weekly"):
                limit = (
                    GAME_CONFIG.mission.max_active_daily_per_character
                    if mission.mission_type == "daily"
                    else GAME_CONFIG.mission.max_active_weekly_per_character
                )
                concurrent = DB.fetchone(
                    """
                    SELECT COUNT(*) as n
                    FROM mission_participants mp
                    JOIN missions m ON mp.mission_id = m.id
                    WHERE mp.character_id = ? AND mp.status = ?
                      AND m.status = ? AND m.mission_type = ?
                    """,
                    (char_id, ParticipantStatus.ACTIVE.value,
                     MissionStatus.ACTIVE.value, mission.mission_type)
                )["n"]
                if concurrent >= limit:
                    return False, (
                        f"{char.name} سقف مأموریت‌های {mission.mission_type} فعال را پر کرده "
                        f"({limit} عدد)"
                    )

                cycle_limit = (
                    GAME_CONFIG.mission.daily_completions_per_cycle
                    if mission.mission_type == "daily"
                    else GAME_CONFIG.mission.weekly_completions_per_cycle
                )
                key = self._cycle_key(mission.mission_type, datetime.utcnow())
                done_this_cycle = DB.fetchone(
                    "SELECT COUNT(*) as n FROM mission_cycle_completions "
                    "WHERE character_id = ? AND mission_type = ? AND cycle_key = ?",
                    (char_id, mission.mission_type, key)
                )["n"]
                if done_this_cycle >= cycle_limit:
                    return False, (
                        f"{char.name} سهم {mission.mission_type} این چرخه را کامل کرده "
                        f"({done_this_cycle}/{cycle_limit})"
                    )

        for char_id in character_ids:
            DB.execute(
                """
                INSERT INTO mission_participants (mission_id, character_id, role, status)
                VALUES (?, ?, ?, ?)
                """,
                (mission_id, char_id, "member", ParticipantStatus.ACTIVE.value)
            )

        DB.execute(
            "UPDATE missions SET status = ?, started_at = CURRENT_TIMESTAMP WHERE id = ?",
            (MissionStatus.ACTIVE.value, mission_id)
        )

        LOGGER.mission(
            f"Mission assigned: {mission.mission_code} to {len(character_ids)} characters",
            actor_id=gm_id,
            target_type="mission",
            target_id=str(mission_id),
        )

        return True, f"ماموریت {mission.mission_code} به {len(character_ids)} نفر اختصاص یافت"

    # ------------------------------------------------------------------
    # Objectives
    # ------------------------------------------------------------------
    def add_objective(
        self,
        mission_id: int,
        description: str,
        objective_type: str,
        target_data: Dict,
        required_count: int = 1,
        order_index: int = 0,
        gm_id: int = None,
    ) -> Optional[int]:
        if gm_id and not PERMISSION_SERVICE.has_permission(gm_id, Permission.MISSION_MANAGE):
            return None

        try:
            otype = ObjectiveType(objective_type)
        except ValueError:
            LOGGER.mission(
                f"Objective rejected: unknown objective type {objective_type!r}",
                target_type="mission", target_id=str(mission_id),
            )
            return None

        target_data = target_data or {}
        for required_key in OBJECTIVE_TARGET_RULES.get(otype.value, []):
            if required_key not in target_data:
                LOGGER.mission(
                    f"Objective rejected: {otype.value} requires target_data[{required_key!r}]",
                    target_type="mission", target_id=str(mission_id),
                )
                return None

        cursor = DB.execute(
            """
            INSERT INTO mission_objectives (mission_id, description, objective_type, target_data, required_count, order_index)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (mission_id, description, otype.value, json.dumps(target_data), required_count, order_index)
        )
        return cursor.lastrowid

    def get_objectives(self, mission_id: int, character_id: int = None) -> List[MissionObjective]:
        """Objective definitions plus progress.  With ``character_id`` the
        progress is that character's personal one; without it, the aggregated
        progress across all participants (max count / all-done)."""
        rows = DB.fetchall(
            "SELECT * FROM mission_objectives WHERE mission_id = ? ORDER BY order_index",
            (mission_id,)
        )
        objectives = []
        for row in rows:
            objectives.append(self._row_to_objective(row, character_id))
        return objectives

    def _row_to_objective(self, row: Dict, character_id: Optional[int] = None) -> MissionObjective:
        current_count = 0
        is_completed = False
        if character_id is not None:
            po = DB.fetchone(
                "SELECT current_count, is_completed FROM mission_participant_objectives "
                "WHERE objective_id = ? AND character_id = ?",
                (row["id"], character_id)
            )
            if po:
                current_count = po["current_count"]
                is_completed = bool(po["is_completed"])
        else:
            agg = DB.fetchone(
                "SELECT COALESCE(MAX(current_count), 0) as maxc, "
                "       COALESCE(MIN(is_completed), 0) as alldone "
                "FROM mission_participant_objectives WHERE objective_id = ?",
                (row["id"],)
            )
            current_count = agg["maxc"] or 0
            is_completed = bool(agg["alldone"])

        return MissionObjective(
            id=row["id"],
            mission_id=row["mission_id"],
            description=row["description"],
            objective_type=row["objective_type"],
            target_data=json.loads(row["target_data"]) if row["target_data"] else {},
            required_count=row["required_count"],
            current_count=current_count,
            is_completed=is_completed,
            order_index=row["order_index"],
        )

    def get_participant_objectives(self, mission_id: int, character_id: int) -> List[MissionParticipantObjective]:
        """The per-character progress rows (may be empty before first update)."""
        rows = DB.fetchall(
            """
            SELECT o.id as objective_id, COALESCE(po.current_count, 0) as current_count,
                   COALESCE(po.is_completed, 0) as is_completed
            FROM mission_objectives o
            LEFT JOIN mission_participant_objectives po
              ON po.objective_id = o.id AND po.character_id = ?
            WHERE o.mission_id = ?
            ORDER BY o.order_index
            """,
            (character_id, mission_id)
        )
        return [
            MissionParticipantObjective(
                id=None,
                mission_id=mission_id,
                objective_id=r["objective_id"],
                character_id=character_id,
                current_count=r["current_count"],
                is_completed=bool(r["is_completed"]),
            )
            for r in rows
        ]

    def update_objective_progress(
        self,
        mission_id: int,
        objective_id: int,
        character_id: int,
        increment: int = 1,
    ) -> bool:
        with RESOURCE_LOCK.locked(("mission", mission_id)):
            return self._update_objective_progress_locked(mission_id, objective_id, character_id, increment)

    def _update_objective_progress_locked(
        self,
        mission_id: int,
        objective_id: int,
        character_id: int,
        increment: int = 1,
    ) -> bool:
        participant = DB.fetchone(
            "SELECT * FROM mission_participants WHERE mission_id = ? AND character_id = ?",
            (mission_id, character_id)
        )
        if not participant or participant["status"] != ParticipantStatus.ACTIVE.value:
            return False

        objective = DB.fetchone(
            "SELECT * FROM mission_objectives WHERE id = ? AND mission_id = ?",
            (objective_id, mission_id)
        )
        if not objective:
            return False

        po = DB.fetchone(
            "SELECT * FROM mission_participant_objectives WHERE objective_id = ? AND character_id = ?",
            (objective_id, character_id)
        )
        if po and po["is_completed"]:
            return False

        new_count = min((po["current_count"] if po else 0) + increment, objective["required_count"])
        is_completed = new_count >= objective["required_count"]

        if po:
            DB.execute(
                "UPDATE mission_participant_objectives SET current_count = ?, is_completed = ?, "
                "completed_at = CASE WHEN ? = 1 THEN CURRENT_TIMESTAMP ELSE completed_at END WHERE id = ?",
                (new_count, int(is_completed), int(is_completed), po["id"])
            )
        else:
            DB.execute(
                """
                INSERT INTO mission_participant_objectives
                    (mission_id, objective_id, character_id, current_count, is_completed, completed_at)
                VALUES (?, ?, ?, ?, ?, CASE WHEN ? = 1 THEN CURRENT_TIMESTAMP ELSE NULL END)
                """,
                (mission_id, objective_id, character_id, new_count, int(is_completed), int(is_completed))
            )

        # Keep the legacy aggregate columns on the definition row in sync with
        # per-participant progress (max count / all-participants-any → done).
        agg = DB.fetchone(
            "SELECT COALESCE(MAX(current_count), 0) as maxc, COALESCE(MIN(is_completed), 0) as alldone "
            "FROM mission_participant_objectives WHERE objective_id = ?",
            (objective_id,)
        )
        DB.execute(
            "UPDATE mission_objectives SET current_count = ?, is_completed = ? WHERE id = ?",
            (agg["maxc"] or 0, 1 if agg["alldone"] else 0, objective_id)
        )

        DB.execute(
            "UPDATE mission_participants SET contribution = contribution + ? WHERE id = ?",
            (increment, participant["id"])
        )
        self._record_contribution(mission_id, character_id, "objective", increment)

        self._check_mission_completion(mission_id)
        return True

    # ------------------------------------------------------------------
    # Contributions
    # ------------------------------------------------------------------
    def _record_contribution(self, mission_id: int, character_id: int, source: str, amount: int = 1):
        DB.execute(
            "INSERT INTO mission_contributions (mission_id, character_id, source, amount) VALUES (?, ?, ?, ?)",
            (mission_id, character_id, source, amount)
        )

    def add_contribution(self, mission_id: int, character_id: int, source: str, amount: int = 1) -> bool:
        """Public contribution reporter for game systems (damage, healing,
        delivered items, support, ...). Future reward distribution can weight
        per-source contributions."""
        participant = DB.fetchone(
            "SELECT id FROM mission_participants WHERE mission_id = ? AND character_id = ? AND status = ?",
            (mission_id, character_id, ParticipantStatus.ACTIVE.value)
        )
        if not participant:
            return False
        DB.execute(
            "UPDATE mission_participants SET contribution = contribution + ? WHERE id = ?",
            (amount, participant["id"])
        )
        self._record_contribution(mission_id, character_id, source, amount)
        return True

    def get_contributions(self, mission_id: int, character_id: int = None) -> List[Dict]:
        query = "SELECT * FROM mission_contributions WHERE mission_id = ?"
        params = [mission_id]
        if character_id is not None:
            query += " AND character_id = ?"
            params.append(character_id)
        query += " ORDER BY id"
        return [dict(r) for r in DB.fetchall(query, tuple(params))]

    # ------------------------------------------------------------------
    # Kill wiring (combat → mission events)
    # ------------------------------------------------------------------
    def register_kill(
        self,
        character_id: int,
        entity_type: str,
        entity_key: str,
        increment: int = 1,
    ) -> int:
        """Advance the killer's first incomplete 'kill' objective in each ACTIVE
        mission.  An objective matches when ``target_data['enemy']`` is absent
        (= any enemy), equals ``entity_key``, or is the group tag ``"player"``
        while ``entity_type == "player"``.  Returns objectives advanced."""
        updated = 0
        missions = self.get_character_missions(character_id, status=MissionStatus.ACTIVE)

        for mission in missions:
            for objective in self.get_objectives(mission.id, character_id):
                if objective.objective_type != ObjectiveType.KILL.value or objective.is_completed:
                    continue
                target_enemy = objective.target_data.get("enemy")
                if target_enemy and target_enemy != entity_key:
                    if not (target_enemy == "player" and entity_type == "player"):
                        continue
                with RESOURCE_LOCK.locked(("mission", mission.id)):
                    ok = self._update_objective_progress_locked(
                        mission.id, objective.id, character_id, increment
                    )
                if ok:
                    self._record_contribution(mission.id, character_id, "kill", increment)
                    updated += 1
                break

        return updated

    def register_defeat_boss(
        self,
        character_ids: List[int],
        boss_key: str,
        increment: int = 1,
    ) -> int:
        """Advance every ACTIVE 'defeat_boss' objective for each contributor.

        A DEFEAT_BOSS objective matches when ``target_data['enemy']`` is absent
        (= any boss) or equals the defeated boss's key. Returns progressions."""
        updated = 0
        for character_id in character_ids:
            missions = self.get_character_missions(character_id, status=MissionStatus.ACTIVE)
            for mission in missions:
                for objective in self.get_objectives(mission.id, character_id):
                    if (
                        objective.objective_type != ObjectiveType.DEFEAT_BOSS.value
                        or objective.is_completed
                    ):
                        continue
                    target_boss = objective.target_data.get("enemy")
                    if target_boss and target_boss != boss_key:
                        continue
                    with RESOURCE_LOCK.locked(("mission", mission.id)):
                        ok = self._update_objective_progress_locked(
                            mission.id, objective.id, character_id, increment
                        )
                    if ok:
                        self._record_contribution(mission.id, character_id, "defeat_boss", increment)
                        updated += 1
                    break
        return updated

    # ------------------------------------------------------------------
    # Completion + review flow
    # ------------------------------------------------------------------
    def _check_mission_completion(self, mission_id: int):
        """Evaluate per-participant objective progress against the mission's
        completion rule.  On success: OBJECTIVES_COMPLETE, then either
        auto-approve (auto_complete) or enter PENDING_REVIEW."""
        with RESOURCE_LOCK.locked(("mission", mission_id)):
            mission = self.get_mission(mission_id)
            if not mission or mission.status != MissionStatus.ACTIVE:
                return
            if not self.get_objectives(mission_id):
                return  # a mission with no objectives follows the GM path only

            participants = DB.fetchall(
                "SELECT character_id FROM mission_participants "
                "WHERE mission_id = ? AND status = ?",
                (mission_id, ParticipantStatus.ACTIVE.value)
            )
            if not participants:
                return

            done = []
            for p in participants:
                row = DB.fetchone(
                    """
                    SELECT COUNT(*) as total,
                           COALESCE(SUM(CASE WHEN po.is_completed = 1 THEN 1 ELSE 0 END), 0) as done
                    FROM mission_objectives o
                    LEFT JOIN mission_participant_objectives po
                      ON po.objective_id = o.id AND po.character_id = ?
                    WHERE o.mission_id = ?
                    """,
                    (p["character_id"], mission_id)
                )
                if row["total"] and row["total"] == row["done"]:
                    done.append(p["character_id"])

            satisfied = False
            rule = mission.completion_rule
            if rule == CompletionRule.ANY:
                satisfied = len(done) >= 1
            elif rule == CompletionRule.THRESHOLD:
                satisfied = len(done) >= mission.min_participants
            else:
                satisfied = len(done) == len(participants)

            if not satisfied:
                return

            DB.execute(
                "UPDATE missions SET status = ? WHERE id = ? AND status = ?",
                (MissionStatus.OBJECTIVES_COMPLETE.value, mission_id, MissionStatus.ACTIVE.value)
            )
            LOGGER.mission(
                f"Mission objectives complete ({rule.value} rule): {mission.mission_code}",
                target_type="mission", target_id=str(mission_id),
                metadata={"rule": rule.value, "done": done},
            )

            if mission.auto_complete:
                self._distribute_rewards_locked(mission_id, mission, done_ids=done)
            else:
                DB.execute(
                    "UPDATE missions SET status = ? WHERE id = ?",
                    (MissionStatus.PENDING_REVIEW.value, mission_id)
                )
                LOGGER.mission(
                    f"Mission {mission.mission_code} now PENDING_REVIEW",
                    target_type="mission", target_id=str(mission_id),
                )

    def approve_mission(self, mission_id: int, gm_id: int) -> tuple[bool, str]:
        with RESOURCE_LOCK.locked(("mission", mission_id)):
            return self._approve_mission_locked(mission_id, gm_id)

    def _approve_mission_locked(self, mission_id: int, gm_id: int) -> tuple[bool, str]:
        if gm_id and not PERMISSION_SERVICE.has_permission(gm_id, Permission.MISSION_REWARD_APPROVE):
            return False, "شما اجازه تأیید پاداش مأموریت را ندارید"

        mission = self.get_mission(mission_id)
        if not mission:
            return False, "ماموریت یافت نشد"

        if mission.status not in (MissionStatus.PENDING_REVIEW, MissionStatus.OBJECTIVES_COMPLETE):
            return False, "این مأموریت برای تأیید آماده نیست"

        participants = DB.fetchall(
            "SELECT character_id FROM mission_participants WHERE mission_id = ? AND status = ?",
            (mission_id, ParticipantStatus.ACTIVE.value)
        )
        done = [p["character_id"] for p in participants]
        return self._distribute_rewards_locked(mission_id, mission, done_ids=done, gm_id=gm_id)

    def complete_mission(self, mission_id: int, gm_id: int) -> tuple[bool, str]:
        """GM-approval completion.  For missions WITH objectives this is the
        review gate (they must be OBJECTIVES_COMPLETE/PENDING_REVIEW first);
        missions WITHOUT objectives complete directly from ACTIVE."""
        with RESOURCE_LOCK.locked(("mission", mission_id)):
            return self._complete_mission_locked(mission_id, gm_id)

    def _complete_mission_locked(self, mission_id: int, gm_id: int) -> tuple[bool, str]:
        if gm_id and not PERMISSION_SERVICE.has_permission(gm_id, Permission.MISSION_REWARD_APPROVE):
            return False, "شما اجازه تأیید پاداش مأموریت را ندارید"

        mission = self.get_mission(mission_id)
        if not mission:
            return False, "ماموریت یافت نشد"

        if mission.status in (MissionStatus.PENDING_REVIEW, MissionStatus.OBJECTIVES_COMPLETE):
            return self._approve_mission_locked(mission_id, gm_id)

        if mission.status != MissionStatus.ACTIVE:
            return False, "این مأموریت فعال نیست"

        return self._distribute_rewards_locked(mission_id, mission, gm_id=gm_id)

    # ------------------------------------------------------------------
    # Atomic reward engine
    # ------------------------------------------------------------------
    def _distribute_rewards_locked(
        self,
        mission_id: int,
        mission: Mission,
        done_ids: List[int] = None,
        gm_id: int = None,
    ) -> tuple[bool, str]:
        """Distribute rewards to the fully-complete participants in ONE
        database transaction (money, XP, stat/skill points, items, statuses,
        reward ledger + cycle records commit or roll back together).  Every
        reward is recorded in ``mission_rewards`` with a deterministic
        reference, making the whole grant idempotent and crash-safe."""
        gm_id = gm_id or mission.assigned_gm_id

        participants = DB.fetchall(
            "SELECT character_id FROM mission_participants WHERE mission_id = ? AND status = ?",
            (mission_id, ParticipantStatus.ACTIVE.value)
        )
        targets = participants
        if done_ids is not None:
            targets = [p for p in participants if p["character_id"] in done_ids]

        if not targets:
            return False, "شرکت‌کنندهٔ واجد پاداش یافت نشد"

        # Lock every player's character row before opening the transaction
        # (lock ordering: in-process locks first, then the DB write lock).
        managers = [RESOURCE_LOCK.locked(("char", p["character_id"])) for p in targets]
        entered = []
        try:
            for m in managers:
                m.__enter__()
                entered.append(m)

            with DB.transaction() as conn:
                cur = conn.cursor()
                for p in targets:
                    cid = p["character_id"]

                    if mission.stat_points_reward > 0:
                        cur.execute(
                            "UPDATE characters SET unallocated_stat_points = unallocated_stat_points + ? WHERE id = ?",
                            (mission.stat_points_reward, cid)
                        )
                        if cur.rowcount == 0:
                            raise RuntimeError(f"character {cid} not found")
                        self._insert_reward_record(cur, mission_id, cid, "stat_points", mission.stat_points_reward)

                    if mission.skill_points_reward > 0:
                        cur.execute(
                            "UPDATE characters SET unallocated_skill_points = unallocated_skill_points + ? WHERE id = ?",
                            (mission.skill_points_reward, cid)
                        )
                        if cur.rowcount == 0:
                            raise RuntimeError(f"character {cid} not found")
                        self._insert_reward_record(cur, mission_id, cid, "skill_points", mission.skill_points_reward)

                    if mission.xp_reward > 0:
                        self._grant_xp_in_tx(cur, mission_id, cid, mission.xp_reward)

                    for item_reward in mission.item_rewards:
                        item_id = item_reward.get("item_id")
                        quantity = item_reward.get("quantity", 1)
                        if item_id:
                            self._grant_item_in_tx(cur, mission_id, cid, item_id, quantity)

                    if mission.xel_reward > 0:
                        ok, _msg, _bal = ECONOMY_SERVICE.deposit(
                            conn=conn,
                            character_id=cid,
                            amount=mission.xel_reward,
                            transaction_type=TransactionType.MISSION_REWARD,
                            reason=f"Mission Reward: {mission.mission_code}",
                            reference_id=f"{mission_id}:{cid}",
                            reference_type="MISSION",
                            admin_id=gm_id,
                            metadata={"mission_id": mission_id, "mission_code": mission.mission_code},
                        )
                        if not ok:
                            raise RuntimeError(_msg)
                        self._insert_reward_record(cur, mission_id, cid, "xel", mission.xel_reward)

                    # Daily / weekly: record the completion in the current cycle.
                    if mission.mission_type in ("daily", "weekly"):
                        cur.execute(
                            "INSERT OR IGNORE INTO mission_cycle_completions "
                            "(character_id, mission_type, mission_id, cycle_key) VALUES (?, ?, ?, ?)",
                            (cid, mission.mission_type, mission_id,
                             self._cycle_key(mission.mission_type, datetime.utcnow()))
                        )

                    cur.execute(
                        "UPDATE mission_participants SET status = ?, completed_at = CURRENT_TIMESTAMP "
                        "WHERE mission_id = ? AND character_id = ?",
                        (ParticipantStatus.COMPLETED.value, mission_id, cid)
                    )

                cur.execute(
                    "UPDATE missions SET status = ?, completed_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (MissionStatus.COMPLETED.value, mission_id)
                )
        except Exception as e:
            LOGGER.mission(
                f"Reward distribution failed for mission {mission_id}: {e} - rolled back",
                target_type="mission", target_id=str(mission_id), metadata={"error": str(e)},
            )
            if LOGGER and False:
                pass
            return False, f"توزیع پاداش ناموفق بود: {e}"
        finally:
            for m in reversed(entered):
                m.__exit__(None, None, None)

        LOGGER.mission(
            f"Rewards distributed for {mission.mission_code} to {len(targets)} participants",
            actor_id=gm_id,
            target_type="mission",
            target_id=str(mission_id),
            metadata={"participants": [p["character_id"] for p in targets],
                      "xel": mission.xel_reward, "xp": mission.xp_reward},
        )

        return True, f"ماموریت {mission.mission_code} کامل شد! پاداش‌ها توزیع گردید."

    @staticmethod
    def _insert_reward_record(cur, mission_id: int, character_id: int, reward_type: str, amount: int):
        cur.execute(
            """
            INSERT INTO mission_rewards (mission_id, character_id, reward_type, amount, reward_ref, granted_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (mission_id, character_id, reward_type, amount,
             f"MISSION:{mission_id}:CHAR:{character_id}:{reward_type}")
        )

    def _grant_xp_in_tx(self, cur, mission_id: int, character_id: int, amount: int):
        """Level-up replica of CHARACTER_SERVICE.add_xp, executed on the caller's
        transaction cursor so XP + level + points commit atomically with the
        rest of the reward.  Keep in sync with Character.can_level_up()."""
        cur.execute(
            "SELECT level, xp, unallocated_stat_points, unallocated_skill_points "
            "FROM characters WHERE id = ?",
            (character_id,)
        )
        row = cur.fetchone()
        if not row:
            raise RuntimeError(f"character {character_id} not found")

        level = row["level"]
        xp = row["xp"] + amount
        stat_points = row["unallocated_stat_points"]
        skill_points = row["unallocated_skill_points"]

        while xp >= GAME_CONFIG.level.xp_per_level_base * (level ** GAME_CONFIG.level.xp_per_level_multiplier):
            xp -= int(GAME_CONFIG.level.xp_per_level_base * (level ** GAME_CONFIG.level.xp_per_level_multiplier))
            level += 1
            stat_points += GAME_CONFIG.level.stat_points_per_level
            skill_points += GAME_CONFIG.level.skill_points_per_level

        cur.execute(
            "UPDATE characters SET level = ?, xp = ?, unallocated_stat_points = ?, unallocated_skill_points = ? WHERE id = ?",
            (level, xp, stat_points, skill_points, character_id)
        )
        self._insert_reward_record(cur, mission_id, character_id, "xp", amount)

    def _grant_item_in_tx(self, cur, mission_id: int, character_id: int, item_id: str, quantity: int):
        """Item grant replica of inventory_service.add_item on the caller's tx
        cursor.  Keeps stacking + max_stack semantics."""
        cur.execute("SELECT stackable, max_stack FROM items WHERE id = ?", (item_id,))
        item = cur.fetchone()
        if not item:
            raise RuntimeError(f"item {item_id} not found")
        stackable = bool(item["stackable"])
        if not stackable:
            quantity = 1

        cur.execute(
            "SELECT * FROM inventories WHERE character_id = ? AND item_id = ? AND is_equipped = 0 AND slot IS NULL",
            (character_id, item_id)
        )
        existing = cur.fetchone()

        if existing and stackable:
            new_qty = min(existing["quantity"] + quantity, item["max_stack"])
            cur.execute("UPDATE inventories SET quantity = ? WHERE id = ?", (new_qty, existing["id"]))
            granted = new_qty - existing["quantity"]
        else:
            if existing and not stackable:
                raise RuntimeError(f"non-stackable item {item_id} already owned")
            cur.execute(
                "INSERT INTO inventories (character_id, item_id, quantity, slot, is_equipped, durability, max_durability) "
                "VALUES (?, ?, ?, NULL, 0, ?, ?)",
                (character_id, item_id, quantity, item["max_stack"] if stackable else 100, 100)
            )
            granted = quantity

        self._insert_reward_record(cur, mission_id, character_id, f"item:{item_id}", granted)

    # ------------------------------------------------------------------
    # Failure / leave
    # ------------------------------------------------------------------
    def fail_mission(self, mission_id: int, gm_id: int) -> tuple[bool, str]:
        with RESOURCE_LOCK.locked(("mission", mission_id)):
            return self._fail_mission_locked(mission_id, gm_id)

    def _fail_mission_locked(self, mission_id: int, gm_id: int) -> tuple[bool, str]:
        if not PERMISSION_SERVICE.has_permission(gm_id, Permission.MISSION_MANAGE):
            return False, "شما اجازه مدیریت مأموریت را ندارید"

        mission = self.get_mission(mission_id)
        if not mission:
            return False, "ماموریت یافت نشد"

        DB.execute(
            "UPDATE missions SET status = ? WHERE id = ?",
            (MissionStatus.FAILED.value, mission_id)
        )

        DB.execute(
            "UPDATE mission_participants SET status = ? WHERE mission_id = ? AND status = ?",
            (ParticipantStatus.FAILED.value, mission_id, ParticipantStatus.ACTIVE.value)
        )

        return True, f"ماموریت {mission.mission_code} ناموفق بود"

    def leave_mission(self, mission_id: int, character_id: int) -> tuple[bool, str]:
        with RESOURCE_LOCK.locked(("mission", mission_id)):
            return self._leave_mission_locked(mission_id, character_id)

    def _leave_mission_locked(self, mission_id: int, character_id: int) -> tuple[bool, str]:
        mission = self.get_mission(mission_id)
        if not mission:
            return False, "ماموریت یافت نشد"

        if mission.status != MissionStatus.ACTIVE:
            return False, "این مأموریت فعال نیست"

        participant = DB.fetchone(
            "SELECT * FROM mission_participants WHERE mission_id = ? AND character_id = ?",
            (mission_id, character_id)
        )
        if not participant:
            return False, "شما در این مأموریت نیستید"
        if participant["status"] != ParticipantStatus.ACTIVE.value:
            return False, "این شرکت‌کننده دیگر فعال نیست"

        DB.execute(
            "UPDATE mission_participants SET status = ? WHERE id = ?",
            (ParticipantStatus.LEFT.value, participant["id"])
        )

        active_count = DB.fetchone(
            "SELECT COUNT(*) as n FROM mission_participants WHERE mission_id = ? AND status = ?",
            (mission_id, ParticipantStatus.ACTIVE.value)
        )["n"]

        if active_count < mission.min_participants:
            DB.execute(
                "UPDATE missions SET status = ? WHERE id = ?",
                (MissionStatus.FAILED.value, mission_id)
            )
            DB.execute(
                "UPDATE mission_participants SET status = ? WHERE mission_id = ? AND status = ?",
                (ParticipantStatus.FAILED.value, mission_id, ParticipantStatus.ACTIVE.value)
            )
            LOGGER.mission(
                f"Mission auto-failed after {character_id} left: not enough participants",
                target_type="mission",
                target_id=str(mission_id),
            )
            return True, "از مأموریت خارج شدید؛ مأموریت به دلیل کمبود نفرات ناموفق شد"

        return True, "از مأموریت خارج شدید"

    # ------------------------------------------------------------------
    # Deadlines
    # ------------------------------------------------------------------
    def expire_missions(self, now: Optional[datetime] = None) -> int:
        """Sweeper for mission deadlines: missions past their ends_at are
        terminated.  ACTIVE objects fail (participants -> FAILED); AVAILABLE
        ones are archived; review-stage ones (OBJECTIVES_COMPLETE/PENDING_REVIEW)
        are marked FAILED so they cannot hang forever."""
        now = now or datetime.utcnow()
        changed = 0

        rows = DB.fetchall(
            "SELECT id, status, ends_at FROM missions "
            "WHERE ends_at IS NOT NULL AND status IN (?, ?, ?, ?)",
            (MissionStatus.ACTIVE.value, MissionStatus.AVAILABLE.value,
             MissionStatus.OBJECTIVES_COMPLETE.value, MissionStatus.PENDING_REVIEW.value)
        )
        for row in rows:
            ends_at = datetime.fromisoformat(row["ends_at"])
            if not ends_at or ends_at >= now:
                continue

            if row["status"] == MissionStatus.AVAILABLE.value:
                DB.execute(
                    "UPDATE missions SET status = ? WHERE id = ?",
                    (MissionStatus.ARCHIVED.value, row["id"])
                )
            else:
                DB.execute(
                    "UPDATE missions SET status = ? WHERE id = ?",
                    (MissionStatus.FAILED.value, row["id"])
                )
                DB.execute(
                    "UPDATE mission_participants SET status = ? WHERE mission_id = ? AND status = ?",
                    (ParticipantStatus.FAILED.value, row["id"], ParticipantStatus.ACTIVE.value)
                )
            changed += 1

        if changed:
            LOGGER.mission(
                f"Mission expiration sweep: {changed} mission(s) transitioned",
                metadata={"now": now.isoformat()},
            )

        return changed

    # ------------------------------------------------------------------
    # Participants / character-facing reads
    # ------------------------------------------------------------------
    def get_participants(self, mission_id: int) -> List[MissionParticipant]:
        rows = DB.fetchall(
            """
            SELECT mp.*, c.name as character_name, c.race_id, c.specialization_id
            FROM mission_participants mp
            JOIN characters c ON mp.character_id = c.id
            WHERE mp.mission_id = ?
            """,
            (mission_id,)
        )
        return [
            MissionParticipant(
                id=row["id"],
                mission_id=row["mission_id"],
                character_id=row["character_id"],
                role=row["role"],
                status=ParticipantStatus(row["status"]),
                joined_at=datetime.fromisoformat(row["joined_at"]) if row["joined_at"] else None,
                completed_at=datetime.fromisoformat(row["completed_at"]) if row["completed_at"] else None,
                contribution=row["contribution"],
            )
            for row in rows
        ]

    def get_character_missions(self, character_id: int, status: MissionStatus = None) -> List[Mission]:
        query = """
            SELECT m.* FROM missions m
            JOIN mission_participants mp ON m.id = mp.mission_id
            WHERE mp.character_id = ?
        """
        params = [character_id]

        if status:
            query += " AND m.status = ?"
            params.append(status.value)

        query += " ORDER BY m.created_at DESC"
        rows = DB.fetchall(query, tuple(params))
        return [self._row_to_mission(row) for row in rows]


MISSION_SERVICE = MissionService()