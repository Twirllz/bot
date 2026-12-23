from services.character_service import CHARACTER_SERVICE, Character, CharacterStats, CharacterCombatState
from services.economy_service import ECONOMY_SERVICE, EconomyService, TransactionType
from services.bank_service import BANK_SERVICE, BankService
from services.inventory_service import INVENTORY_SERVICE, InventoryService, Item, InventoryItem, ItemType, ItemRarity
from services.combat_service import COMBAT_SERVICE, CombatService, CombatParticipant, CombatAction, CombatSessionType, CombatSessionStatus
from services.mission_service import MISSION_SERVICE, MissionService, Mission, MissionParticipant, MissionObjective
from services.shop_service import SHOP_SERVICE, ShopService, Shop, ShopItem
from services.skill_service import SKILL_SERVICE, SkillService, Skill, CharacterSkill, SkillType, TargetType
from services.permissions import PERMISSION_SERVICE, PermissionService, Role, Permission
from services.logging_service import LOGGER, LoggingService, LogCategory, LogLevel

# Wire combat domain events (mission progression subscribes to CHARACTER_KILLED).
from services.combat_event_bus import COMBAT_EVENT_BUS, CombatEventBus, CombatEvent, CombatEventType
from services.event_handlers import register_combat_event_handlers

register_combat_event_handlers()

__all__ = [
    "CHARACTER_SERVICE", "Character", "CharacterStats", "CharacterCombatState",
    "ECONOMY_SERVICE", "EconomyService", "TransactionType",
    "BANK_SERVICE", "BankService",
    "INVENTORY_SERVICE", "InventoryService", "Item", "InventoryItem", "ItemType", "ItemRarity",
    "COMBAT_SERVICE", "CombatService", "CombatParticipant", "CombatAction", "CombatSessionType", "CombatSessionStatus",
    "MISSION_SERVICE", "MissionService", "Mission", "MissionParticipant", "MissionObjective",
    "SHOP_SERVICE", "ShopService", "Shop", "ShopItem",
    "SKILL_SERVICE", "SkillService", "Skill", "CharacterSkill", "SkillType", "TargetType",
    "PERMISSION_SERVICE", "PermissionService", "Role", "Permission",
    "LOGGER", "LoggingService", "LogCategory", "LogLevel",
    "COMBAT_EVENT_BUS", "CombatEventBus", "CombatEvent", "CombatEventType",
]