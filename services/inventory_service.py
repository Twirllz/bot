import json
from dataclasses import dataclass
from typing import Optional, List, Dict, Any
from enum import Enum

from database.database import DB
from services.logging_service import LOGGER
from services.locking import RESOURCE_LOCK


class ItemType(str, Enum):
    WEAPON = "weapon"
    ARMOR = "armor"
    CONSUMABLE = "consumable"
    MATERIAL = "material"
    QUEST = "quest"
    TOOL = "tool"
    GEM = "gem"
    RECIPE = "recipe"
    MISC = "misc"


class ItemRarity(str, Enum):
    COMMON = "common"
    UNCOMMON = "uncommon"
    RARE = "rare"
    EPIC = "epic"
    LEGENDARY = "legendary"
    MYTHIC = "mythic"


RARITY_COLORS = {
    ItemRarity.COMMON: "⚪",
    ItemRarity.UNCOMMON: "🟢",
    ItemRarity.RARE: "🔵",
    ItemRarity.EPIC: "🟣",
    ItemRarity.LEGENDARY: "🟠",
    ItemRarity.MYTHIC: "🔴",
}


@dataclass
class Item:
    id: str
    name: str
    description: str
    item_type: ItemType
    sub_type: str
    rarity: ItemRarity
    value: int
    weight: float
    stackable: bool
    max_stack: int
    attack_bonus: int
    defense_bonus: int
    hp_bonus: int
    stamina_bonus: int
    mana_bonus: int
    effects: Dict[str, Any]
    required_level: int
    required_stats: Dict[str, int]
    required_race: List[str]
    required_specialization: List[str]
    is_tradeable: bool
    is_droppable: bool
    is_destroyable: bool


@dataclass
class InventoryItem:
    id: int
    character_id: int
    item_id: str
    quantity: int
    slot: Optional[int]
    is_equipped: bool
    durability: int
    max_durability: int
    item: Optional[Item] = None


@dataclass
class EquipmentSlot:
    id: str
    name: str
    description: str
    allowed_item_types: List[ItemType]
    max_items: int


DEFAULT_SLOTS = [
    EquipmentSlot("main_hand", "Main Hand", "سلاح اصلی", [ItemType.WEAPON], 1),
    EquipmentSlot("off_hand", "Off Hand", "دست دوم", [ItemType.WEAPON, ItemType.ARMOR], 1),
    EquipmentSlot("head", "Head", "کاسکت/خود", [ItemType.ARMOR], 1),
    EquipmentSlot("chest", "Chest", "زیره/پوشاک", [ItemType.ARMOR], 1),
    EquipmentSlot("legs", "Legs", "پایین‌تن", [ItemType.ARMOR], 1),
    EquipmentSlot("feet", "Feet", "کفش/بوت", [ItemType.ARMOR], 1),
    EquipmentSlot("neck", "Neck", "گرده", [ItemType.ARMOR, ItemType.MISC], 1),
    EquipmentSlot("ring1", "Ring 1", "انگشتر 1", [ItemType.ARMOR, ItemType.MISC], 1),
    EquipmentSlot("ring2", "Ring 2", "انگشتر 2", [ItemType.ARMOR, ItemType.MISC], 1),
    EquipmentSlot("back", "Back", "کپسول/پرتو", [ItemType.ARMOR, ItemType.MISC], 1),
    EquipmentSlot("accessory1", "Accessory 1", "اکسسوری 1", [ItemType.MISC], 1),
    EquipmentSlot("accessory2", "Accessory 2", "اکسسوری 2", [ItemType.MISC], 1),
]


class InventoryService:
    def __init__(self):
        self._init_default_slots()
        self._init_default_items()

    def _init_default_slots(self):
        for slot in DEFAULT_SLOTS:
            DB.execute(
                """
                INSERT OR REPLACE INTO equipment_slots (id, name, description, allowed_item_types, max_items)
                VALUES (?, ?, ?, ?, ?)
                """,
                (slot.id, slot.name, slot.description, json.dumps([t.value for t in slot.allowed_item_types]), slot.max_items)
            )

    def _init_default_items(self):
        default_items = [
            # Weapons
            Item(
                "iron_sword", "Iron Sword", "A sturdy iron sword",
                ItemType.WEAPON, "sword", ItemRarity.COMMON, 1200, 3.0,
                False, 1, 15, 0, 0, 0, 0, {},
                1, {}, [], [], True, True, True
            ),
            Item(
                "steel_sword", "Steel Sword", "A well-forged steel blade",
                ItemType.WEAPON, "sword", ItemRarity.UNCOMMON, 3500, 3.5,
                False, 1, 30, 0, 0, 0, 0, {},
                5, {"strength": 10}, [], [], True, True, True
            ),
            Item(
                "crystal_blade", "Crystal Blade", "A blade made of pure crystal",
                ItemType.WEAPON, "sword", ItemRarity.RARE, 12000, 2.0,
                False, 1, 55, 0, 0, 0, 10, {"energy_damage": 15},
                10, {"dexterity": 15, "intelligence": 10}, [], ["Warrior"], True, True, True
            ),
            # Armor
            Item(
                "leather_armor", "Leather Armor", "Light leather protection",
                ItemType.ARMOR, "light", ItemRarity.COMMON, 800, 2.0,
                False, 1, 0, 8, 20, 0, 0, {},
                1, {}, [], [], True, True, True
            ),
            Item(
                "chainmail", "Chainmail", "Interlinked metal rings",
                ItemType.ARMOR, "medium", ItemRarity.UNCOMMON, 2500, 8.0,
                False, 1, 0, 18, 50, -5, 0, {},
                5, {"vigor": 8}, [], [], True, True, True
            ),
            Item(
                "crystal_armor", "Crystal Armor", "Armor woven from crystalline fibers",
                ItemType.ARMOR, "heavy", ItemRarity.EPIC, 45000, 5.0,
                False, 1, 0, 40, 100, 0, 20, {"energy_resist": 25},
                15, {"vigor": 15, "faith": 10}, [], ["Warrior"], True, True, True
            ),
            # Consumables
            Item(
                "healing_potion_small", "Small Healing Potion", "Restores 50 HP",
                ItemType.CONSUMABLE, "potion", ItemRarity.COMMON, 50, 0.2,
                True, 20, 0, 0, 0, 0, 0, {"heal": 50},
                1, {}, [], [], True, True, True
            ),
            Item(
                "healing_potion_medium", "Medium Healing Potion", "Restores 150 HP",
                ItemType.CONSUMABLE, "potion", ItemRarity.UNCOMMON, 150, 0.2,
                True, 20, 0, 0, 0, 0, 0, {"heal": 150},
                5, {}, [], [], True, True, True
            ),
            Item(
                "stamina_potion", "Stamina Potion", "Restores 30 Stamina",
                ItemType.CONSUMABLE, "potion", ItemRarity.COMMON, 80, 0.2,
                True, 20, 0, 0, 0, 0, 0, {"stamina": 30},
                1, {}, [], [], True, True, True
            ),
            Item(
                "mana_potion", "Mana Potion", "Restores 50 Mana",
                ItemType.CONSUMABLE, "potion", ItemRarity.COMMON, 100, 0.2,
                True, 20, 0, 0, 0, 0, 0, {"mana": 50},
                1, {}, [], [], True, True, True
            ),
            # Materials
            Item(
                "iron_ore", "Iron Ore", "Raw iron ore for smelting",
                ItemType.MATERIAL, "ore", ItemRarity.COMMON, 30, 1.0,
                True, 50, 0, 0, 0, 0, 0, {},
                1, {}, [], [], True, True, True
            ),
            Item(
                "crystal_shard", "Crystal Shard", "A fragment of pure crystal",
                ItemType.MATERIAL, "gem", ItemRarity.UNCOMMON, 200, 0.1,
                True, 20, 0, 0, 0, 0, 0, {},
                1, {}, [], [], True, True, True
            ),
            Item(
                "fentalis_essence", "Fentalis Essence", "Concentrated Fentalis energy",
                ItemType.MATERIAL, "essence", ItemRarity.RARE, 5000, 0.05,
                True, 10, 0, 0, 0, 0, 0, {"fentalis_charge": 1},
                10, {}, [], [], True, True, True
            ),
            # Boss-exclusive drops (Boss reward/loot phase). These only come
            # from the loot table of their world boss, never from the shop.
            Item(
                "elite_heartstone", "Elite Heartstone", "Glimmering core carved from a slain Elite boss",
                ItemType.MATERIAL, "core", ItemRarity.RARE, 15000, 1.5,
                True, 10, 0, 0, 0, 0, 0, {"boss_essence": 1},
                8, {}, [], [], False, True, False
            ),
            Item(
                "storm_core", "Storm Core", "Crackling heart of the Storm Warden",
                ItemType.MATERIAL, "core", ItemRarity.EPIC, 45000, 2.0,
                True, 5, 0, 0, 0, 0, 0, {"storm_charge": 5},
                14, {}, [], [], False, True, False
            ),
            Item(
                "corruption_core", "Corruption Core", "Festering seed of the Ancient Corruptor",
                ItemType.MATERIAL, "core", ItemRarity.MYTHIC, 200000, 3.0,
                True, 1, 0, 0, 0, 0, 0, {"corruption_seed": 10},
                22, {}, [], [], False, True, False
            ),
            # Food
            Item(
                "ration", "Field Ration", "Basic military ration",
                ItemType.CONSUMABLE, "food", ItemRarity.COMMON, 20, 0.3,
                True, 10, 0, 0, 0, 0, 0, {"heal": 10, "stamina": 5},
                1, {}, [], [], True, True, True
            ),
        ]

        for item in default_items:
            DB.execute(
                """
                INSERT OR REPLACE INTO items (
                    id, name, description, item_type, sub_type, rarity, value, weight,
                    stackable, max_stack, attack_bonus, defense_bonus, hp_bonus,
                    stamina_bonus, mana_bonus, effects, required_level, required_stats,
                    required_race, required_specialization, is_tradeable, is_droppable, is_destroyable
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.id, item.name, item.description, item.item_type.value, item.sub_type,
                    item.rarity.value, item.value, item.weight,
                    int(item.stackable), item.max_stack,
                    item.attack_bonus, item.defense_bonus, item.hp_bonus,
                    item.stamina_bonus, item.mana_bonus,
                    json.dumps(item.effects), item.required_level,
                    json.dumps(item.required_stats),
                    json.dumps(item.required_race),
                    json.dumps(item.required_specialization),
                    int(item.is_tradeable), int(item.is_droppable), int(item.is_destroyable)
                )
            )

    def get_item(self, item_id: str) -> Optional[Item]:
        row = DB.fetchone("SELECT * FROM items WHERE id = ?", (item_id,))
        if not row:
            return None
        return self._row_to_item(row)

    def _row_to_item(self, row: Dict) -> Item:
        return Item(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            item_type=ItemType(row["item_type"]),
            sub_type=row["sub_type"],
            rarity=ItemRarity(row["rarity"]),
            value=row["value"],
            weight=row["weight"],
            stackable=bool(row["stackable"]),
            max_stack=row["max_stack"],
            attack_bonus=row["attack_bonus"],
            defense_bonus=row["defense_bonus"],
            hp_bonus=row["hp_bonus"],
            stamina_bonus=row["stamina_bonus"],
            mana_bonus=row["mana_bonus"],
            effects=json.loads(row["effects"]) if row["effects"] else {},
            required_level=row["required_level"],
            required_stats=json.loads(row["required_stats"]) if row["required_stats"] else {},
            required_race=json.loads(row["required_race"]) if row["required_race"] else [],
            required_specialization=json.loads(row["required_specialization"]) if row["required_specialization"] else [],
            is_tradeable=bool(row["is_tradeable"]),
            is_droppable=bool(row["is_droppable"]),
            is_destroyable=bool(row["is_destroyable"]),
        )

    def get_inventory(self, character_id: int) -> List[InventoryItem]:
        rows = DB.fetchall(
            """
            SELECT i.*, it.name, it.description, it.item_type, it.sub_type, it.rarity,
                   it.value, it.weight, it.stackable, it.max_stack,
                   it.attack_bonus, it.defense_bonus, it.hp_bonus,
                   it.stamina_bonus, it.mana_bonus, it.effects,
                   it.required_level, it.required_stats, it.required_race,
                   it.required_specialization, it.is_tradeable, it.is_droppable, it.is_destroyable
            FROM inventories i
            JOIN items it ON i.item_id = it.id
            WHERE i.character_id = ?
            ORDER BY i.is_equipped DESC, it.item_type, it.name
            """,
            (character_id,)
        )

        result = []
        for row in rows:
            item = self._row_to_item(row)
            inv_item = InventoryItem(
                id=row["id"],
                character_id=row["character_id"],
                item_id=row["item_id"],
                quantity=row["quantity"],
                slot=row["slot"],
                is_equipped=bool(row["is_equipped"]),
                durability=row["durability"],
                max_durability=row["max_durability"],
                item=item,
            )
            result.append(inv_item)
        return result

    def get_equipped_items(self, character_id: int) -> List[InventoryItem]:
        rows = DB.fetchall(
            """
            SELECT i.*, it.name, it.description, it.item_type, it.sub_type, it.rarity,
                   it.value, it.weight, it.stackable, it.max_stack,
                   it.attack_bonus, it.defense_bonus, it.hp_bonus,
                   it.stamina_bonus, it.mana_bonus, it.effects,
                   it.required_level, it.required_stats, it.required_race,
                   it.required_specialization, it.is_tradeable, it.is_droppable, it.is_destroyable
            FROM inventories i
            JOIN items it ON i.item_id = it.id
            WHERE i.character_id = ? AND i.is_equipped = 1
            """,
            (character_id,)
        )
        return [InventoryItem(
            id=row["id"], character_id=row["character_id"], item_id=row["item_id"],
            quantity=row["quantity"], slot=row["slot"], is_equipped=True,
            durability=row["durability"], max_durability=row["max_durability"],
            item=self._row_to_item(row)
        ) for row in rows]

    def add_item(self, character_id: int, item_id: str, quantity: int = 1, slot: int = None) -> tuple[bool, str]:
        with RESOURCE_LOCK.locked(("inv", character_id)):
            return self._add_item_locked(character_id, item_id, quantity, slot)

    def _add_item_locked(self, character_id: int, item_id: str, quantity: int = 1, slot: int = None) -> tuple[bool, str]:
        item = self.get_item(item_id)
        if not item:
            return False, "آیتم یافت نشد"

        if not item.stackable:
            quantity = 1

        existing = DB.fetchone(
            "SELECT * FROM inventories WHERE character_id = ? AND item_id = ? AND is_equipped = 0 AND (slot IS NULL OR slot = ?)",
            (character_id, item_id, slot)
        )

        if existing and item.stackable:
            new_qty = min(existing["quantity"] + quantity, item.max_stack)
            DB.execute(
                "UPDATE inventories SET quantity = ? WHERE id = ?",
                (new_qty, existing["id"])
            )
            added = new_qty - existing["quantity"]
        else:
            if existing and not item.stackable:
                return False, "این آیتم قابل انباشت نیست و شما قبلاً یکی دارید"

            DB.execute(
                """
                INSERT INTO inventories (character_id, item_id, quantity, slot, is_equipped, durability, max_durability)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                """,
                (character_id, item_id, quantity, slot, item.max_stack if item.stackable else 100, 100)
            )
            added = quantity

        LOGGER.inventory(
            f"Item added: {item.name} x{added}",
            actor_id=character_id,
            target_type="inventory",
            target_id=str(character_id),
            metadata={"item_id": item_id, "quantity": added}
        )

        return True, f"{item.name} x{added} به انبار اضافه شد"

    def remove_item(self, character_id: int, item_id: str, quantity: int = 1) -> tuple[bool, str]:
        with RESOURCE_LOCK.locked(("inv", character_id)):
            return self._remove_item_locked(character_id, item_id, quantity)

    def _remove_item_locked(self, character_id: int, item_id: str, quantity: int = 1) -> tuple[bool, str]:
        item = self.get_item(item_id)
        if not item:
            return False, "آیتم یافت نشد"

        existing = DB.fetchone(
            "SELECT * FROM inventories WHERE character_id = ? AND item_id = ? AND is_equipped = 0",
            (character_id, item_id)
        )

        if not existing:
            return False, "آیتم در انبار یافت نشد"

        if existing["quantity"] < quantity:
            return False, f"تعداد کافی نیست (دارید: {existing['quantity']})"

        new_qty = existing["quantity"] - quantity
        if new_qty <= 0:
            DB.execute("DELETE FROM inventories WHERE id = ?", (existing["id"],))
        else:
            DB.execute("UPDATE inventories SET quantity = ? WHERE id = ?", (new_qty, existing["id"]))

        LOGGER.inventory(
            f"Item removed: {item.name} x{quantity}",
            actor_id=character_id,
            target_type="inventory",
            target_id=str(character_id),
            metadata={"item_id": item_id, "quantity": quantity}
        )

        return True, f"{item.name} x{quantity} از انبار حذف شد"

    def remove_item_from_instance(
        self, character_id: int, inventory_id: int, quantity: int = 1
    ) -> tuple[bool, str]:
        """Remove a precise quantity from ONE unequipped inventory instance.

        Admin actions must be able to name the exact stack (instance) rather
        than "the first unequipped stack". Equipped rows are never touched;
        the caller must unequip first."""
        with RESOURCE_LOCK.locked(("inv", character_id)):
            return self._remove_instance_locked(
                character_id, inventory_id, quantity
            )

    def _remove_instance_locked(
        self, character_id: int, inventory_id: int, quantity: int = 1
    ) -> tuple[bool, str]:
        row = DB.fetchone(
            "SELECT * FROM inventories WHERE id = ? AND character_id = ?",
            (inventory_id, character_id),
        )
        if not row:
            return False, "آیتم یافت نشد"

        if row["is_equipped"]:
            return False, "این آیتم مجهز است؛ ابتدا جدا کنید"

        if quantity < 1:
            return False, "تعداد نامعتبر است"

        if row["quantity"] < quantity:
            return False, f"تعداد کافی نیست (دارید: {row['quantity']})"

        item = self.get_item(row["item_id"])
        new_qty = row["quantity"] - quantity
        if new_qty <= 0:
            DB.execute(
                "DELETE FROM inventories WHERE id = ?", (row["id"],)
            )
        else:
            DB.execute(
                "UPDATE inventories SET quantity = ? WHERE id = ?",
                (new_qty, row["id"]),
            )

        LOGGER.inventory(
            f"Item removed from instance {row['id']}: "
            f"{(item.name if item else row['item_id'])} x{quantity}",
            actor_id=character_id,
            target_type="inventory",
            target_id=str(character_id),
            metadata={
                "inventory_id": row["id"],
                "item_id": row["item_id"],
                "quantity": quantity,
            },
        )

        return True, (
            f"{(item.name if item else row['item_id'])} x{quantity} "
            f"از انبار حذف شد"
        )

    def repair_equipment(self, character_id: int, amount: int) -> tuple[bool, str, int]:
        """Restore durability of equipped items by `amount` (capped at each
        item's max_durability). Returns (ok, message, items_repaired)."""
        equipped = self.get_equipped_items(character_id)
        repaired = 0
        for entry in equipped:
            if entry.durability >= entry.max_durability:
                continue
            new_durability = min(entry.max_durability, entry.durability + amount)
            DB.execute(
                "UPDATE inventories SET durability = ? WHERE id = ?",
                (new_durability, entry.id),
            )
            repaired += 1
        if repaired:
            LOGGER.inventory(
                f"Equipment repaired +{amount} on {repaired} items",
                actor_id=character_id,
                target_type="inventory",
                target_id=str(character_id),
                metadata={"amount": amount, "items": repaired},
            )
            return True, f"{repaired} آیتم مجهز تعمیر شد", repaired
        return True, "هیچ آیتم مجهزی برای تعمیر یافت نشد", 0

    def equip_item(self, character_id: int, inventory_id: int) -> tuple[bool, str]:
        with RESOURCE_LOCK.locked(("inv", character_id)):
            return self._equip_item_locked(character_id, inventory_id)

    def _equip_item_locked(self, character_id: int, inventory_id: int) -> tuple[bool, str]:
        inv_item = DB.fetchone(
            "SELECT * FROM inventories WHERE id = ? AND character_id = ?",
            (inventory_id, character_id)
        )
        if not inv_item:
            return False, "آیتم یافت نشد"

        if inv_item["is_equipped"]:
            return False, "این آیتم قبلاً مجهز است"

        item = self.get_item(inv_item["item_id"])
        if not item:
            return False, "اطلاعات آیتم یافت نشد"

        char_service = __import__('services.character_service', fromlist=['CHARACTER_SERVICE']).CHARACTER_SERVICE
        char = char_service.get_character(character_id)
        if not char:
            return False, "کاراکتر یافت نشد"

        if char.level < item.required_level:
            return False, f"لول {item.required_level} مورد نیاز است"

        for stat, req in item.required_stats.items():
            if char.get_stat_with_race_mod(stat) < req:
                return False, f"{STATS_CONFIG[stat].name} {req} مورد نیاز است"

        if item.required_race and char.race.value not in item.required_race:
            return False, "نژاد شما مجاز به استفاده از این آیتم نیست"

        if item.required_specialization and not any(t.value in item.required_specialization for t in char.types):
            return False, "تخصص شما مجاز به استفاده از این آیتم نیست"

        slot = self._find_slot_for_item(item)
        if not slot:
            return False, "اسلات مناسب برای این آیتم یافت نشد"

        current_in_slot = DB.fetchone(
            "SELECT * FROM inventories WHERE character_id = ? AND slot = ? AND is_equipped = 1",
            (character_id, slot)
        )

        if current_in_slot:
            DB.execute("UPDATE inventories SET is_equipped = 0, slot = NULL WHERE id = ?", (current_in_slot["id"],))

        DB.execute(
            "UPDATE inventories SET is_equipped = 1, slot = ? WHERE id = ?",
            (slot, inventory_id)
        )

        LOGGER.inventory(
            f"Item equipped: {item.name} in slot {slot}",
            actor_id=character_id,
            target_type="inventory",
            target_id=str(inventory_id),
            metadata={"item_id": item.id, "slot": slot}
        )

        return True, f"{item.name} در اسلات {slot} مجهز شد"

    def unequip_item(self, character_id: int, inventory_id: int) -> tuple[bool, str]:
        with RESOURCE_LOCK.locked(("inv", character_id)):
            return self._unequip_item_locked(character_id, inventory_id)

    def _unequip_item_locked(self, character_id: int, inventory_id: int) -> tuple[bool, str]:
        inv_item = DB.fetchone(
            "SELECT * FROM inventories WHERE id = ? AND character_id = ? AND is_equipped = 1",
            (inventory_id, character_id)
        )
        if not inv_item:
            return False, "آیتم مجهز یافت نشد"

        DB.execute("UPDATE inventories SET is_equipped = 0, slot = NULL WHERE id = ?", (inventory_id,))

        item = self.get_item(inv_item["item_id"])
        LOGGER.inventory(
            f"Item unequipped: {item.name if item else 'Unknown'}",
            actor_id=character_id,
            target_type="inventory",
            target_id=str(inventory_id),
        )

        return True, "آیتم از حالت مجهز خارج شد"

    def _find_slot_for_item(self, item: Item) -> Optional[str]:
        if item.item_type == ItemType.WEAPON:
            return "main_hand"
        elif item.item_type == ItemType.ARMOR:
            if item.sub_type == "light":
                return "chest"
            elif item.sub_type == "medium":
                return "chest"
            elif item.sub_type == "heavy":
                return "chest"
            return "chest"
        return None

    def use_consumable(self, character_id: int, inventory_id: int) -> tuple[bool, str]:
        with RESOURCE_LOCK.locked(("inv", character_id)):
            return self._use_consumable_locked(character_id, inventory_id)

    def _use_consumable_locked(self, character_id: int, inventory_id: int) -> tuple[bool, str]:
        inv_item = DB.fetchone(
            "SELECT * FROM inventories WHERE id = ? AND character_id = ? AND is_equipped = 0",
            (inventory_id, character_id)
        )
        if not inv_item:
            return False, "آیتم یافت نشد"

        item = self.get_item(inv_item["item_id"])
        if not item or item.item_type != ItemType.CONSUMABLE:
            return False, "این آیتم قابل مصرف نیست"

        char_service = __import__('services.character_service', fromlist=['CHARACTER_SERVICE']).CHARACTER_SERVICE
        char = char_service.get_character(character_id)
        if not char:
            return False, "کاراکتر یافت نشد"

        effects = item.effects
        messages = []

        ok, details = char_service.modify_combat_state(
            character_id,
            hp_delta=effects.get("heal", 0) if "heal" in effects else 0,
            stamina_delta=effects.get("stamina", 0) if "stamina" in effects else 0,
            mana_delta=effects.get("mana", 0) if "mana" in effects else 0,
            reason="consumable",
            actor_id=character_id,
        )
        if not ok:
            return False, "مصرف آیتم ناموفق بود"

        if "heal" in effects:
            messages.append(f"❤️ +{details['hp']} HP")
        if "stamina" in effects:
            messages.append(f"⚡ +{details['stamina']} Stamina")
        if "mana" in effects:
            messages.append(f"🔮 +{details['mana']} Mana")
        if not messages:
            return False, "این آیتم اثری ندارد"

        if inv_item["quantity"] > 1:
            DB.execute("UPDATE inventories SET quantity = quantity - 1 WHERE id = ?", (inventory_id,))
        else:
            DB.execute("DELETE FROM inventories WHERE id = ?", (inventory_id,))

        LOGGER.inventory(
            f"Consumable used: {item.name}",
            actor_id=character_id,
            target_type="inventory",
            target_id=str(inventory_id),
            metadata={"effects": effects}
        )

        return True, f"{item.name} مصرف شد:\n" + "\n".join(messages)

    def get_inventory_summary(self, character_id: int) -> Dict[str, Any]:
        items = self.get_inventory(character_id)
        equipped = [i for i in items if i.is_equipped]
        backpack = [i for i in items if not i.is_equipped]

        by_type = {}
        for inv_item in backpack:
            t = inv_item.item.item_type.value
            if t not in by_type:
                by_type[t] = []
            by_type[t].append(inv_item)

        return {
            "equipped": equipped,
            "backpack": backpack,
            "by_type": by_type,
            "total_items": len(items),
            "total_weight": sum(i.item.weight * i.quantity for i in items),
        }


INVENTORY_SERVICE = InventoryService()

from config.game_config import STATS_CONFIG