import json
import uuid
from dataclasses import dataclass
from typing import Optional, List, Dict, Any
from enum import Enum
from datetime import datetime

from database.database import DB
from config.game_config import GAME_CONFIG
from services.logging_service import LOGGER, LogCategory
from services.permissions import PERMISSION_SERVICE, Permission
from services.economy_service import ECONOMY_SERVICE, TransactionType
from services.inventory_service import INVENTORY_SERVICE, Item
from services.locking import RESOURCE_LOCK


@dataclass
class Shop:
    id: str
    name: str
    description: str
    shop_type: str
    owner_id: Optional[int]
    location: str
    is_active: bool
    tax_rate: float
    created_at: datetime


@dataclass
class ShopItem:
    id: int
    shop_id: str
    item_id: str
    item: Item
    price: int
    stock: int
    restock_time: int
    last_restock: Optional[datetime]
    is_available: bool


class ShopService:
    def __init__(self):
        self._init_default_shops()

    def _init_default_shops(self):
        default_shops = [
            {
                "id": "blacksmith",
                "name": "Blacksmith",
                "description": "آهن‌گری شهر اکسلیا - سلاح و زره",
                "shop_type": "blacksmith",
                "owner_id": None,
                "location": "Exelia Center",
                "tax_rate": 0.05,
            },
            {
                "id": "alchemist",
                "name": "Alchemist's Lab",
                "description": "آب‌ریختن و نوشیدنی‌ها",
                "shop_type": "alchemist",
                "owner_id": None,
                "location": "Exelia Center",
                "tax_rate": 0.1,
            },
            {
                "id": "general_store",
                "name": "General Store",
                "description": "فروشگاه عمومی - مواد غذایی و ابزار",
                "shop_type": "general",
                "owner_id": None,
                "location": "Exelia Center",
                "tax_rate": 0.02,
            },
            {
                "id": "crystal_trader",
                "name": "Crystal Trader",
                "description": "تجارت کریستال و مواد نایاب",
                "shop_type": "specialty",
                "owner_id": None,
                "location": "Crystal District",
                "tax_rate": 0.15,
            },
        ]

        for shop in default_shops:
            DB.execute(
                """
                INSERT OR IGNORE INTO shops (id, name, description, shop_type, owner_id, location, tax_rate)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (shop["id"], shop["name"], shop["description"], shop["shop_type"],
                 shop["owner_id"], shop["location"], shop["tax_rate"])
            )

        shop_items = [
            ("blacksmith", "iron_sword", 1200, -1),
            ("blacksmith", "steel_sword", 3500, 5),
            ("blacksmith", "leather_armor", 800, 10),
            ("blacksmith", "chainmail", 2500, 3),
            ("alchemist", "healing_potion_small", 50, 50),
            ("alchemist", "healing_potion_medium", 150, 20),
            ("alchemist", "stamina_potion", 80, 30),
            ("alchemist", "mana_potion", 100, 20),
            ("general_store", "ration", 20, 100),
            ("general_store", "iron_ore", 30, 50),
            ("crystal_trader", "crystal_blade", 12000, 1),
            ("crystal_trader", "crystal_armor", 45000, 1),
            ("crystal_trader", "crystal_shard", 200, 20),
            ("crystal_trader", "fentalis_essence", 5000, 5),
        ]

        for shop_id, item_id, price, stock in shop_items:
            DB.execute(
                """
                INSERT INTO shop_items (shop_id, item_id, price, stock, is_available)
                VALUES (?, ?, ?, ?, 1)
                ON CONFLICT(shop_id, item_id) DO UPDATE SET price = excluded.price
                """,
                (shop_id, item_id, price, stock)
            )

    def get_shop(self, shop_id: str) -> Optional[Shop]:
        row = DB.fetchone("SELECT * FROM shops WHERE id = ? AND is_active = 1", (shop_id,))
        if not row:
            return None
        return Shop(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            shop_type=row["shop_type"],
            owner_id=row["owner_id"],
            location=row["location"],
            is_active=bool(row["is_active"]),
            tax_rate=row["tax_rate"],
            created_at=datetime.fromisoformat(row["created_at"]) if row["created_at"] else None,
        )

    def list_shops(self) -> List[Shop]:
        rows = DB.fetchall("SELECT * FROM shops WHERE is_active = 1 ORDER BY shop_type, name")
        return [
            Shop(
                id=row["id"], name=row["name"], description=row["description"],
                shop_type=row["shop_type"], owner_id=row["owner_id"],
                location=row["location"], is_active=bool(row["is_active"]),
                tax_rate=row["tax_rate"],
                created_at=datetime.fromisoformat(row["created_at"]) if row["created_at"] else None,
            )
            for row in rows
        ]

    def get_shop_items(self, shop_id: str) -> List[ShopItem]:
        rows = DB.fetchall(
            """
            SELECT si.*, i.name, i.description, i.item_type, i.sub_type, i.rarity,
                   i.value, i.weight, i.stackable, i.max_stack,
                   i.attack_bonus, i.defense_bonus, i.hp_bonus,
                   i.stamina_bonus, i.mana_bonus, i.effects,
                   i.required_level, i.required_stats, i.required_race,
                   i.required_specialization, i.is_tradeable, i.is_droppable, i.is_destroyable
            FROM shop_items si
            JOIN items i ON si.item_id = i.id
            WHERE si.shop_id = ? AND si.is_available = 1
            ORDER BY i.item_type, i.value
            """,
            (shop_id,)
        )

        result = []
        for row in rows:
            item = INVENTORY_SERVICE.get_item(row["item_id"])
            if item:
                result.append(ShopItem(
                    id=row["id"],
                    shop_id=row["shop_id"],
                    item_id=row["item_id"],
                    item=item,
                    price=row["price"],
                    stock=row["stock"],
                    restock_time=row["restock_time"],
                    last_restock=datetime.fromisoformat(row["last_restock"]) if row["last_restock"] else None,
                    is_available=bool(row["is_available"]),
                ))
        return result

    def buy_item(
        self,
        character_id: int,
        shop_id: str,
        shop_item_id: int,
        quantity: int = 1,
    ) -> tuple[bool, str]:
        # Phase 3 / C0.7: serialize per character + per shop item so two
        # concurrent buyers of the last stock unit cannot both pass the stock
        # and balance checks before either one deducts.
        if quantity <= 0:
            return False, "تعداد باید مثبت باشد"
        with RESOURCE_LOCK.locked(("inv", character_id), ("shop_item", shop_item_id)):
            return self._buy_item_locked(character_id, shop_id, shop_item_id, quantity)

    def _buy_item_locked(
        self,
        character_id: int,
        shop_id: str,
        shop_item_id: int,
        quantity: int = 1,
    ) -> tuple[bool, str]:
        shop = self.get_shop(shop_id)
        if not shop:
            return False, "فروشگاه یافت نشد"

        shop_item_row = DB.fetchone(
            "SELECT * FROM shop_items WHERE id = ? AND shop_id = ? AND is_available = 1",
            (shop_item_id, shop_id)
        )
        if not shop_item_row:
            return False, "آیتم در فروشگاه یافت نشد"

        if shop_item_row["stock"] != -1 and shop_item_row["stock"] < quantity:
            return False, f"موجودی فروشگاه کافی نیست (موجود: {shop_item_row['stock']})"

        item = INVENTORY_SERVICE.get_item(shop_item_row["item_id"])
        if not item:
            return False, "اطلاعات آیتم یافت نشد"

        total_price = shop_item_row["price"] * quantity
        tax = int(total_price * shop.tax_rate)
        final_price = total_price + tax

        char_balance = ECONOMY_SERVICE.get_balance(character_id)
        if char_balance < final_price:
            return False, f"موجودی کافی نیست (قیمت: {final_price} XEL شامل کارمزد {tax} XEL)"

        success, msg, _ = ECONOMY_SERVICE.remove_money(
            character_id, final_price,
            TransactionType.SHOP_PURCHASE,
            f"Purchase from {shop.name}: {item.name} x{quantity}",
            reference_id=uuid.uuid4().hex,
            reference_type="SHOP"
        )

        if not success:
            return False, msg

        success, msg = INVENTORY_SERVICE.add_item(character_id, item.id, quantity)
        if not success:
            ECONOMY_SERVICE.add_money(
                character_id, final_price,
                TransactionType.REFUND,
                f"Refund for failed purchase: {item.name}",
                reference_id=uuid.uuid4().hex,
                reference_type="SHOP"
            )
            return False, msg

        if shop_item_row["stock"] != -1:
            DB.execute(
                "UPDATE shop_items SET stock = stock - ? WHERE id = ?",
                (quantity, shop_item_id)
            )

        LOGGER.inventory(
            f"Shop purchase: {item.name} x{quantity} for {final_price} XEL",
            actor_id=character_id,
            target_type="shop",
            target_id=shop_id,
            metadata={"item_id": item.id, "quantity": quantity, "price": final_price, "tax": tax}
        )

        return True, f"خرید موفق: {item.name} x{quantity} به قیمت {final_price} XEL (شامل مالیات {tax} XEL)"

    def sell_item(
        self,
        character_id: int,
        shop_id: str,
        item_id: str,
        quantity: int = 1,
    ) -> tuple[bool, str]:
        if quantity <= 0:
            return False, "تعداد باید مثبت باشد"
        with RESOURCE_LOCK.locked(("inv", character_id)):
            return self._sell_item_locked(character_id, shop_id, item_id, quantity)

    def _sell_item_locked(
        self,
        character_id: int,
        shop_id: str,
        item_id: str,
        quantity: int = 1,
    ) -> tuple[bool, str]:
        shop = self.get_shop(shop_id)
        if not shop:
            return False, "فروشگاه یافت نشد"

        item = INVENTORY_SERVICE.get_item(item_id)
        if not item:
            return False, "آیتم یافت نشد"

        if not item.is_tradeable:
            return False, "این آیتم قابل فروش نیست"

        inv_items = INVENTORY_SERVICE.get_inventory(character_id)
        owned = [i for i in inv_items if i.item_id == item_id and not i.is_equipped]
        total_owned = sum(i.quantity for i in owned)

        if total_owned < quantity:
            return False, f"شما فقط {total_owned} عدد دارید"

        sell_price = int(item.value * 0.5)
        total_price = sell_price * quantity

        success, msg = INVENTORY_SERVICE.remove_item(character_id, item_id, quantity)
        if not success:
            return False, msg

        success, msg, _ = ECONOMY_SERVICE.add_money(
            character_id, total_price,
            TransactionType.SHOP_SALE,
            f"Sale to {shop.name}: {item.name} x{quantity}",
            reference_id=uuid.uuid4().hex,
            reference_type="SHOP"
        )

        if not success:
            INVENTORY_SERVICE.add_item(character_id, item_id, quantity)
            return False, msg

        LOGGER.inventory(
            f"Shop sale: {item.name} x{quantity} for {total_price} XEL",
            actor_id=character_id,
            target_type="shop",
            target_id=shop_id,
            metadata={"item_id": item_id, "quantity": quantity, "price": total_price}
        )

        return True, f"فروش موفق: {item.name} x{quantity} به قیمت {total_price} XEL"

    def create_shop(
        self,
        shop_id: str,
        name: str,
        description: str,
        shop_type: str,
        location: str,
        tax_rate: float,
        admin_id: int,
    ) -> tuple[bool, str]:
        if not PERMISSION_SERVICE.has_permission(admin_id, Permission.ECONOMY_SHOP_MANAGE):
            return False, "شما اجازه مدیریت فروشگاه را ندارید"

        existing = DB.fetchone("SELECT 1 FROM shops WHERE id = ?", (shop_id,))
        if existing:
            return False, "شناسه فروشگاه قبلاً استفاده شده"

        DB.execute(
            """
            INSERT INTO shops (id, name, description, shop_type, location, tax_rate)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (shop_id, name, description, shop_type, location, tax_rate)
        )

        return True, f"فروشگاه {name} ایجاد شد"

    def add_shop_item(
        self,
        shop_id: str,
        item_id: str,
        price: int,
        stock: int,
        admin_id: int,
    ) -> tuple[bool, str]:
        if not PERMISSION_SERVICE.has_permission(admin_id, Permission.ECONOMY_SHOP_MANAGE):
            return False, "شما اجازه مدیریت فروشگاه را ندارید"

        shop = self.get_shop(shop_id)
        if not shop:
            return False, "فروشگاه یافت نشد"

        item = INVENTORY_SERVICE.get_item(item_id)
        if not item:
            return False, "آیتم یافت نشد"

        existing = DB.fetchone(
            "SELECT 1 FROM shop_items WHERE shop_id = ? AND item_id = ?",
            (shop_id, item_id)
        )
        if existing:
            return False, "این آیتم در فروشگاه وجود دارد"

        DB.execute(
            """
            INSERT INTO shop_items (shop_id, item_id, price, stock, is_available)
            VALUES (?, ?, ?, ?, 1)
            """,
            (shop_id, item_id, price, stock)
        )

        return True, f"{item.name} به فروشگاه {shop.name} اضافه شد"

    def get_shop_display(self, shop_id: str) -> str:
        shop = self.get_shop(shop_id)
        if not shop:
            return "فروشگاه یافت نشد"

        items = self.get_shop_items(shop_id)

        lines = [
            f"🏪 **{shop.name}**",
            f"📍 {shop.location}",
            f"📝 {shop.description}",
            f"💰 مالیات: {int(shop.tax_rate * 100)}%",
            "",
            "**آیتم‌های موجود:**",
            ""
        ]

        by_type = {}
        for si in items:
            t = si.item.item_type.value
            if t not in by_type:
                by_type[t] = []
            by_type[t].append(si)

        type_icons = {
            "weapon": "⚔️",
            "armor": "🛡",
            "consumable": "🧪",
            "material": "💎",
            "food": "🍖",
            "misc": "📦",
        }

        for t, type_items in by_type.items():
            icon = type_icons.get(t, "📦")
            lines.append(f"{icon} **{t.capitalize()}**")
            for si in type_items:
                stock_str = f" (موجود: {si.stock})" if si.stock != -1 else " (نامحدود)"
                rarity_icon = {"common": "⚪", "uncommon": "🟢", "rare": "🔵", "epic": "🟣", "legendary": "🟠", "mythic": "🔴"}.get(si.item.rarity.value, "⚪")
                lines.append(
                    f"  {rarity_icon} {si.item.name} - {si.price} XEL{stock_str}"
                    f" [ID: {si.id}]"
                )
            lines.append("")

        return "\n".join(lines)


SHOP_SERVICE = ShopService()