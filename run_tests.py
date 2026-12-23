"""Run the Exelia automated test suite.

Each test module runs in its own subprocess with a fresh, isolated SQLite
database so the modules cannot interfere with each other.

Usage:  python run_tests.py
"""

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))

MODULES = [
    "tests.test_combat_engine",
    "tests.test_economy",
    "tests.test_character",
    "tests.test_combat",
    "tests.test_inventory",
    "tests.test_rules",
    "tests.test_shop",
    "tests.test_missions",
    "tests.test_skills",
    "tests.test_concurrency",
    "tests.test_security",
    "tests.test_constraints",
    "tests.test_final_audit",
    "tests.test_combat_v2",
    "tests.test_missions_v2",
    "tests.test_missions_v3",
    "tests.test_derived_stats",
    "tests.test_damage_phase",
    "tests.test_resistance_phase",
    "tests.test_status_effects_phase",
    "tests.test_character_types",
]


def main() -> int:
    failures = []
    for module in MODULES:
        print(f"\n===== {module} =====")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["EXELIA_BOT_TOKEN"] = "test"
        env["EXELIA_OWNER_IDS"] = "1"
        result = subprocess.run(
            [sys.executable, "-m", "unittest", module, "-v"],
            cwd=ROOT,
            env=env,
        )
        if result.returncode != 0:
            failures.append(module)

    print("\n" + "=" * 50)
    if failures:
        print(f"FAILED MODULES: {', '.join(failures)}")
        return 1
    print("ALL TEST MODULES PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())