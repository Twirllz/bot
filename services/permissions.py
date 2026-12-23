from enum import Enum
from typing import Set, Dict, List
from dataclasses import dataclass, field
from config.settings import CONFIG


class Role(str, Enum):
    PLAYER = "player"
    GM = "gm"
    ADMIN = "admin"
    OWNER = "owner"
    CASINO = "casino"


class Permission(str, Enum):
    # Character permissions
    CHARACTER_VIEW_OWN = "character.view.own"
    CHARACTER_VIEW_ALL = "character.view.all"
    CHARACTER_CREATE = "character.create"
    CHARACTER_EDIT_OWN = "character.edit.own"
    CHARACTER_EDIT_ALL = "character.edit.all"
    CHARACTER_DELETE = "character.delete"
    CHARACTER_STATS_MODIFY = "character.stats.modify"

    # Combat permissions
    COMBAT_CREATE = "combat.create"
    COMBAT_JOIN = "combat.join"
    COMBAT_MANAGE = "combat.manage"
    COMBAT_LOG_VIEW = "combat.log.view"

    # Economy permissions
    ECONOMY_VIEW_OWN = "economy.view.own"
    ECONOMY_VIEW_ALL = "economy.view.all"
    ECONOMY_TRANSFER = "economy.transfer"
    ECONOMY_ADMIN = "economy.admin"
    ECONOMY_SHOP_MANAGE = "economy.shop.manage"
    # Economy 2.0 banking/escrow permissions (bank API / casino contract):
    # reward granting, account creation, balance mutation already covered by
    # ECONOMY_ADMIN, plus explicit void/refund and hold management.
    ECONOMY_REWARD = "economy.reward"
    ECONOMY_ACCOUNT_CREATE = "economy.account.create"
    ECONOMY_REFUND = "economy.refund"
    ECONOMY_HOLD = "economy.hold"

    # Inventory permissions
    INVENTORY_VIEW_OWN = "inventory.view.own"
    INVENTORY_VIEW_ALL = "inventory.view.all"
    INVENTORY_MANAGE_OWN = "inventory.manage.own"
    INVENTORY_ADMIN = "inventory.admin"

    # Mission permissions
    MISSION_VIEW = "mission.view"
    MISSION_CREATE = "mission.create"
    MISSION_MANAGE = "mission.manage"
    MISSION_REWARD_APPROVE = "mission.reward.approve"
    MISSION_NPC_MANAGE = "mission.npc.manage"

    # Skill permissions
    SKILL_VIEW = "skill.view"
    SKILL_UNLOCK_OWN = "skill.unlock.own"
    SKILL_ADMIN = "skill.admin"

    # World permissions
    WORLD_REGION_VIEW = "world.region.view"
    WORLD_REGION_MANAGE = "world.region.manage"
    WORLD_EVENT_CREATE = "world.event.create"
    WORLD_NEXUS_MANAGE = "world.nexus.manage"
    WORLD_ORG_MANAGE = "world.org.manage"

    # Admin permissions
    ADMIN_USER_MANAGE = "admin.user.manage"
    ADMIN_ROLE_ASSIGN = "admin.role.assign"
    ADMIN_DATABASE = "admin.database"
    ADMIN_CONFIG = "admin.config"
    ADMIN_AUDIT_LOG = "admin.audit.log"
    ADMIN_SYSTEM = "admin.system"
    ADMIN_USERS_VIEW = "admin.users.view"
    ADMIN_CHARACTERS_VIEW = "admin.characters.view"
    ADMIN_ITEMS_VIEW = "admin.items.view"
    ADMIN_ITEM_GRANT = "admin.item.grant"
    ADMIN_XEL_GRANT = "admin.xel.grant"
    ADMIN_ITEM_REMOVE = "admin.item.remove"
    ADMIN_CHARACTER_REVIVE = "admin.character.revive"
    ADMIN_STATS_MODIFY = "admin.stats.modify"


ROLE_PERMISSIONS: Dict[Role, Set[Permission]] = {
    Role.PLAYER: {
        Permission.CHARACTER_VIEW_OWN,
        Permission.CHARACTER_CREATE,
        Permission.CHARACTER_EDIT_OWN,
        Permission.COMBAT_JOIN,
        Permission.COMBAT_LOG_VIEW,
        Permission.ECONOMY_VIEW_OWN,
        Permission.ECONOMY_TRANSFER,
        Permission.INVENTORY_VIEW_OWN,
        Permission.INVENTORY_MANAGE_OWN,
        Permission.MISSION_VIEW,
        Permission.SKILL_VIEW,
        Permission.SKILL_UNLOCK_OWN,
        Permission.WORLD_REGION_VIEW,
    },
    Role.GM: {
        Permission.CHARACTER_VIEW_ALL,
        Permission.CHARACTER_EDIT_ALL,
        Permission.COMBAT_CREATE,
        Permission.COMBAT_MANAGE,
        Permission.COMBAT_LOG_VIEW,
        Permission.ECONOMY_VIEW_ALL,
        Permission.ECONOMY_REWARD,
        Permission.ECONOMY_ACCOUNT_CREATE,
        Permission.INVENTORY_VIEW_ALL,
        Permission.MISSION_CREATE,
        Permission.MISSION_MANAGE,
        Permission.MISSION_REWARD_APPROVE,
        Permission.MISSION_NPC_MANAGE,
        Permission.SKILL_ADMIN,
        Permission.WORLD_REGION_VIEW,
        Permission.WORLD_EVENT_CREATE,
        Permission.WORLD_NEXUS_MANAGE,
    },
    Role.ADMIN: {
        Permission.CHARACTER_VIEW_ALL,
        Permission.CHARACTER_EDIT_ALL,
        Permission.CHARACTER_DELETE,
        Permission.CHARACTER_STATS_MODIFY,
        Permission.COMBAT_CREATE,
        Permission.COMBAT_MANAGE,
        Permission.ECONOMY_VIEW_ALL,
        Permission.ECONOMY_ADMIN,
        Permission.ECONOMY_SHOP_MANAGE,
        Permission.ECONOMY_REFUND,
        Permission.ECONOMY_HOLD,
        Permission.INVENTORY_VIEW_ALL,
        Permission.INVENTORY_ADMIN,
        Permission.MISSION_CREATE,
        Permission.MISSION_MANAGE,
        Permission.MISSION_REWARD_APPROVE,
        Permission.SKILL_ADMIN,
        Permission.WORLD_REGION_MANAGE,
        Permission.WORLD_EVENT_CREATE,
        Permission.WORLD_NEXUS_MANAGE,
        Permission.WORLD_ORG_MANAGE,
        Permission.ADMIN_USER_MANAGE,
        Permission.ADMIN_ROLE_ASSIGN,
        Permission.ADMIN_DATABASE,
        Permission.ADMIN_CONFIG,
        Permission.ADMIN_AUDIT_LOG,
        Permission.ADMIN_SYSTEM,
        Permission.ADMIN_USERS_VIEW,
        Permission.ADMIN_CHARACTERS_VIEW,
        Permission.ADMIN_ITEMS_VIEW,
        Permission.ADMIN_ITEM_GRANT,
        Permission.ADMIN_XEL_GRANT,
        Permission.ADMIN_ITEM_REMOVE,
        Permission.ADMIN_CHARACTER_REVIVE,
        Permission.ADMIN_STATS_MODIFY,
    },
    Role.OWNER: set(Permission),
    # Service account for the local Bank API: escrow holds, refunds, settlements
    # and the minimal read access those operations need. NEVER owner/admin - the
    # transport token is scoped on top of this (services.bank_api_server) so a
    # leaked casino token cannot reach transfers, admin esc rows or deposits.
    Role.CASINO: {
        Permission.ECONOMY_VIEW_ALL,
        Permission.ECONOMY_HOLD,
    },
}


@dataclass
class PermissionService:
    _user_roles: Dict[int, Role] = field(default_factory=dict)

    def __post_init__(self):
        self._load_roles_from_config()

    def _load_roles_from_config(self):
        for uid in CONFIG.OWNER_IDS:
            self._user_roles[uid] = Role.OWNER
        for uid in CONFIG.ADMIN_IDS:
            if uid not in self._user_roles:
                self._user_roles[uid] = Role.ADMIN
        for uid in CONFIG.GM_IDS:
            if uid not in self._user_roles:
                self._user_roles[uid] = Role.GM
        for uid in CONFIG.CASINO_SERVICE_IDS:
            if uid not in self._user_roles:
                self._user_roles[uid] = Role.CASINO

    def refresh_roles_from_config(self):
        """Re-merge service/owner/admin roles from the current CONFIG.

        Existing dynamic assignments (set_role) are preserved; config roles are
        only added when absent. Needed when CONFIG is re-read at boot or in
        tests after the singleton was already imported once.
        """
        self._load_roles_from_config()

    def get_role(self, telegram_id: int) -> Role:
        return self._user_roles.get(telegram_id, Role.PLAYER)

    def has_permission(self, telegram_id: int, permission: Permission) -> bool:
        role = self.get_role(telegram_id)
        return permission in ROLE_PERMISSIONS.get(role, set())

    def has_any_permission(self, telegram_id: int, permissions: List[Permission]) -> bool:
        return any(self.has_permission(telegram_id, p) for p in permissions)

    def has_all_permissions(self, telegram_id: int, permissions: List[Permission]) -> bool:
        return all(self.has_permission(telegram_id, p) for p in permissions)

    def set_role(self, telegram_id: int, role: Role, assigned_by: int) -> bool:
        if not self.has_permission(assigned_by, Permission.ADMIN_ROLE_ASSIGN):
            return False
        if role == Role.OWNER and not self.has_permission(assigned_by, Permission.ADMIN_SYSTEM):
            return False
        self._user_roles[telegram_id] = role
        return True

    def get_user_permissions(self, telegram_id: int) -> Set[Permission]:
        role = self.get_role(telegram_id)
        return ROLE_PERMISSIONS.get(role, set())

    def is_gm_or_above(self, telegram_id: int) -> bool:
        role = self.get_role(telegram_id)
        return role in (Role.GM, Role.ADMIN, Role.OWNER)

    def is_admin_or_above(self, telegram_id: int) -> bool:
        role = self.get_role(telegram_id)
        return role in (Role.ADMIN, Role.OWNER)

    def is_owner(self, telegram_id: int) -> bool:
        return self.get_role(telegram_id) == Role.OWNER


PERMISSION_SERVICE = PermissionService()