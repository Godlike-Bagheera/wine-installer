"""Тесты maxfps: регистрация, toggle-поведение, fsr-режим, возврат настроек."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

# Изолированное окружение
os.environ["WI_FAKE_HOME"] = "1"
_test_home = tempfile.mkdtemp(prefix="wi_test_")
os.environ["HOME"] = _test_home

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from modules.settings import load_settings, save_settings, apply_settings  # noqa: E402
from modules.commands_extra import cmd_maxfps, MAXFPS_KEYS  # noqa: E402
from modules.config import EXPECTED_COMMANDS, SETTINGS_FILE  # noqa: E402
from modules.ui import ARGS_COMMANDS  # noqa: E402
from modules.help import COMMAND_HELP, ALIASES  # noqa: E402
from modules.gamemode import gamemode_available  # noqa: E402


class TestMaxfpsCommand(unittest.TestCase):
    """maxfps: регистрация, включение/повторное выключение, fsr, возврат."""

    def setUp(self):
        # Чистый лист настроек перед каждым тестом.
        try:
            SETTINGS_FILE.unlink()
        except FileNotFoundError:
            pass
        apply_settings()

    def test_registration_in_expected_commands(self):
        """maxfps должен быть в EXPECTED_COMMANDS."""
        self.assertIn("maxfps", EXPECTED_COMMANDS)

    def test_registration_in_args_commands(self):
        """maxfps и алиасы turbo/макс/максимум должны быть в ARGS_COMMANDS."""
        self.assertIn("maxfps", ARGS_COMMANDS)
        self.assertIn("turbo", ARGS_COMMANDS)
        self.assertIn("макс", ARGS_COMMANDS)
        self.assertIn("максимум", ARGS_COMMANDS)
        self.assertIn("fps", ARGS_COMMANDS)
        self.assertIn("фпс", ARGS_COMMANDS)

    def test_help_description_length(self):
        """Описание maxfps в COMMAND_HELP должно быть <= 90 символов."""
        self.assertIn("maxfps", COMMAND_HELP)
        desc = COMMAND_HELP["maxfps"]
        self.assertLessEqual(len(desc), 90, f"Описание слишком длинное ({len(desc)}): {desc}")

    def test_aliases_in_aliases(self):
        """Алиасы turbo/макс/максимум должны указывать на maxfps в ALIASES."""
        self.assertEqual(ALIASES["turbo"], "maxfps")
        self.assertEqual(ALIASES["макс"], "maxfps")
        self.assertEqual(ALIASES["максимум"], "maxfps")
        self.assertEqual(ALIASES["fps"], "maxfps")
        self.assertEqual(ALIASES["фпс"], "maxfps")

    def test_fps_alias_resolves_with_arg(self):
        """fps/фпс — синонимы maxfps: аргумент fsr доходит до обработчика."""
        from modules.ui import resolve_command
        for inp in ("fps", "фпс", "fps fsr", "фпс fsr"):
            h, a = resolve_command(inp)
            self.assertIs(h, ARGS_COMMANDS["maxfps"], inp)
            self.assertEqual(a, "fsr" if "fsr" in inp else "", inp)

    def test_maxfps_on_profile(self):
        """maxfps: gamescope+gplasync, без FSR, mangohud выкл, бэкап сохранён."""
        s = load_settings()
        s["use_mangohud"] = True
        save_settings(s)

        self.assertTrue(cmd_maxfps(""))

        s2 = load_settings()
        self.assertEqual(s2["maxfps_mode"], "maxfps")
        self.assertTrue(s2["use_gamescope"])
        self.assertFalse(s2["use_gamescope_fsr"])
        self.assertTrue(s2["use_dxvk_gplasync"])
        self.assertFalse(s2["use_mangohud"])
        self.assertEqual(s2["use_gamemode"], gamemode_available())
        self.assertTrue(s2["maxfps_backup"]["use_mangohud"])

    def test_maxfps_toggle_off_restores(self):
        """Повтор той же команды выключает и возвращает значения как были."""
        s = load_settings()
        s["use_mangohud"] = True
        s["use_gamescope"] = False
        save_settings(s)
        before = {k: load_settings().get(k) for k in MAXFPS_KEYS}

        cmd_maxfps("")
        cmd_maxfps("")

        s2 = load_settings()
        self.assertEqual(s2.get("maxfps_mode", ""), "")
        self.assertNotIn("maxfps_backup", s2)
        for k in MAXFPS_KEYS:
            self.assertEqual(s2.get(k), before[k], f"Ключ {k} не возвращён")

    def test_fsr_mode_and_toggle(self):
        """maxfps fsr: gamescope+FSR; повтор maxfps fsr — выкл с возвратом."""
        cmd_maxfps("fsr")
        s = load_settings()
        self.assertEqual(s["maxfps_mode"], "fsr")
        self.assertTrue(s["use_gamescope"])
        self.assertTrue(s["use_gamescope_fsr"])
        self.assertTrue(s["use_dxvk_gplasync"])
        self.assertFalse(s["use_mangohud"])

        cmd_maxfps("fsr")
        s2 = load_settings()
        self.assertEqual(s2.get("maxfps_mode", ""), "")
        self.assertFalse(s2["use_gamescope_fsr"])
        self.assertFalse(s2["use_gamescope"])
        self.assertNotIn("maxfps_backup", s2)

    def test_mode_switch_keeps_backup(self):
        """maxfps -> fsr -> maxfps -> выкл: исходные настройки возвращаются."""
        s = load_settings()
        s["use_mangohud"] = True
        save_settings(s)

        cmd_maxfps("")
        cmd_maxfps("fsr")
        s = load_settings()
        self.assertEqual(s["maxfps_mode"], "fsr")
        self.assertTrue(s["use_gamescope_fsr"])
        self.assertTrue(s["maxfps_backup"]["use_mangohud"])

        cmd_maxfps("")
        s = load_settings()
        self.assertEqual(s["maxfps_mode"], "maxfps")
        self.assertFalse(s["use_gamescope_fsr"])

        cmd_maxfps("")
        s = load_settings()
        self.assertEqual(s.get("maxfps_mode", ""), "")
        self.assertTrue(s["use_mangohud"])

    def test_explicit_off_variants(self):
        """Явный off (off/выкл/0/fsr off) выключает из любого режима."""
        for arg in ("off", "выкл", "0", "OFF", "Выкл", "fsr off"):
            cmd_maxfps("fsr")
            cmd_maxfps(arg)
            s = load_settings()
            self.assertEqual(s.get("maxfps_mode", ""), "", f"Аргумент {arg}")
            self.assertFalse(s["use_dxvk_gplasync"], f"Аргумент {arg}")

    def test_off_when_already_off(self):
        """off при выключенном maxfps — не падает и ничего не ломает."""
        self.assertTrue(cmd_maxfps("off"))
        s = load_settings()
        self.assertEqual(s.get("maxfps_mode", ""), "")
        self.assertNotIn("maxfps_backup", s)

    def test_on_is_idempotent(self):
        """maxfps on при включённом режиме не выключает его (в отличие от повтора)."""
        cmd_maxfps("")
        cmd_maxfps("on")
        s = load_settings()
        self.assertEqual(s["maxfps_mode"], "maxfps")
        self.assertTrue(s["use_dxvk_gplasync"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
