# Exelia Core

سیستم مرکزی دیجیتال RP اکسلیا - The digital nervous system of Exelia RP world.

## Overview

Exelia Core is a comprehensive Telegram bot system for managing an RP world. It handles:

- **Character System**: Races, Sylvaris, Specializations, Stats, Levels, Combat Ranks
- **Combat System**: D100-based combat with HP, Stamina, Mana, Critical hits, Skills
- **Economy System**: Bank accounts, transactions, transfers, salaries, shops
- **Inventory System**: Items, equipment, consumables, materials
- **Skill System**: Skill trees, unlocks, cooldowns, specializations
- **Mission System**: Missions, objectives, rewards, GM management
- **World System**: Regions, Nexus, Nexarians, Events, Organizations
- **Permission System**: Player/GM/Admin/Owner roles with granular permissions
- **Audit Logging**: All important actions logged for accountability

## Architecture

```
Telegram Bot (Interface)
        ↓
Command/Callback Handlers
        ↓
Service Layer (Business Logic)
        ↓
Game Logic (Rules & Calculations)
        ↓
SQLite Database (Persistence)
```

## Project Structure

```
exelia-core/
├── bot.py                 # Main entry point
├── requirements.txt       # Python dependencies
├── .env.example          # Environment configuration template
├── config/
│   ├── settings.py       # Bot configuration from env
│   └── game_config.py    # Game rules, races, stats, formulas
├── database/
│   └── database.py       # SQLite database with full schema
├── services/
│   ├── character_service.py   # Character management
│   ├── economy_service.py     # Bank, transactions, transfers
│   ├── inventory_service.py   # Items, equipment, shops
│   ├── combat_service.py      # Combat engine
│   ├── mission_service.py     # Missions & objectives
│   ├── shop_service.py        # Shop management
│   ├── skill_service.py       # Skills & skill trees
│   ├── permissions.py         # Role-based access control
│   └── logging_service.py     # Audit & game logging
└── handlers/
    ├── main_handlers.py   # Telegram command/callback handlers
    └── keyboards.py       # Inline keyboard builders
```

## Installation

1. **Clone and navigate**:
```bash
cd exelia-core
```

2. **Install dependencies**:
```bash
pip install -r requirements.txt
```

3. **Configure environment**:
```bash
cp .env.example .env
# Edit .env with your bot token and IDs
```

4. **Run the bot**:
```bash
python bot.py
```

## Environment Variables

| Variable | Description | Required |
|----------|-------------|----------|
| `EXELIA_BOT_TOKEN` | Telegram Bot Token from @BotFather | Yes |
| `EXELIA_OWNER_IDS` | Comma-separated Telegram IDs with Owner role | Yes |
| `EXELIA_ADMIN_IDS` | Comma-separated Telegram IDs with Admin role | No |
| `EXELIA_GM_IDS` | Comma-separated Telegram IDs with GM role | No |
| `EXELIA_LOG_LEVEL` | Logging level (DEBUG/INFO/WARNING/ERROR) | No (default: INFO) |

## Key Features

### Character Creation
- 5 Races: Elf, Dragon, Crystalline, Syphra, Phantalis
- All characters are Sylvaris (mandatory)
- 4 Types (assigned only by Admin/Owner, multiple per character): Thinker, Techno-Constructor, Warrior, Healer
- 8 Base Stats with racial modifiers
- Level progression with Stat/Skill points

### Combat System (D100)
- Light/Heavy Attack, Dodge, Full Defense, Skills, Items
- Stamina management (regenerates per turn)
- Critical hits on roll > 95 (2x damage)
- Defense = Dexterity + Vigor + Armor + Effects
- Combat logs with full action history

### Economy
- Currency: XEL (Exelian Credit)
- Atomic transactions with full audit trail
- Transfers with 1% fee
- Daily salaries based on Level + Rank
- Shop purchases with tax

### Permissions
| Role | Capabilities |
|------|-------------|
| Player | Own character, combat, inventory, bank, skills, missions |
| GM | + Create combat, manage missions, approve rewards, NPCs, events |
| Admin | + Economy admin, character editing, items, database, audit logs |
| Owner | Full system access |

## Game Rules (Data-Driven)

All formulas and values are configurable in `config/game_config.py`:

- HP = 100 + (Vigor × 10)
- Stamina costs: Light=10, Heavy=25, Dodge=15, Skill=30, Defense=20
- Critical threshold: 95 (2x multiplier)
- XP per level: 100 × level^1.5
- Stat points per level: 5
- Each stat point = +5 to stat

## Database Schema

Key tables:
- `users` - Telegram users
- `user_roles` - Permission roles
- `characters` - RP characters
- `accounts` - Bank accounts
- `transactions` - All money movements
- `items` / `inventories` - Items and character inventory
- `shops` / `shop_items` - Shop system
- `skills` / `character_skills` - Skill system
- `combat_sessions` / `combat_logs` - Combat tracking
- `missions` / `mission_participants` / `mission_objectives` - Missions
- `regions` / `rifts` / `nexarians` - World state
- `organizations` / `organization_members` - Guilds/factions
- `audit_logs` - Security audit trail

## Development

### Adding a New Race
1. Add to `Race` enum in `config/game_config.py`
2. Add `RaceAttributes` in `RACE_ATTRIBUTES` dict
3. Run migration or restart (auto-creates in DB)

### Adding a New Skill
1. Add to `_init_default_skills()` in `skill_service.py`
2. Or insert directly into `skills` table

### Adding a New Item
1. Add to `_init_default_items()` in `inventory_service.py`
2. Or insert directly into `items` table

## Commands

- `/start` - Main menu / Character creation

## Callbacks (Inline Buttons)

All interactions use inline keyboards. Key callbacks:
- `profile` - Character profile
- `combat_menu` - Combat system
- `bank` - Economy
- `inventory` - Items & equipment
- `skills_menu` - Skills & trees
- `missions` - Mission board
- `shops` - Shop system
- `world` - World info
- `gm_panel` / `admin_panel` - Management

## Philosophy

> "ربات قرار نیست جای RP را بگیرد؛ قرار است داور و زیرساخت RP باشد."
> 
> The bot doesn't replace RP; it's the referee and infrastructure.

- **RP = Story decisions** (done by players/GMs)
- **Bot = Calculation, storage, rule enforcement** (done by system)

No `/kill`, `/marry`, `/friend` commands - these are narrative decisions.
Commands like `/roll`, `/balance`, `/combat`, `/transfer` are system tasks.

## License

Proprietary - Exelia RP Project