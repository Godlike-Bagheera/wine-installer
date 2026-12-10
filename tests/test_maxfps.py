"""Тесты для команды maxfps: регистрация, поведение on/off, консистентность реестров."""
import os
import sys
import shutil
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

# Изолированное окружение
os.environ["WI_FAKE_HOME"] = "1"
_test_home = tempfile.mkdtemp(prefix="wi_test_")
os.environ["HOME"] = _test_home

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from modules.settings import load_settings, save_settings, apply_settings
from modules.commands_extra import cmd_maxfps
from modules.config import EXPECTED_COMMANDS
from modules.ui import ARGS_COMMANDS
from modules.help import COMMAND_HELP, ALIASES


class TestMaxfpsCommand(unittest.TestCase):
    """Проверка команды maxfps: регистрация, on/off, алиасы."""

    def test_registration_in_expected_commands(self):
        """maxfps должен быть в EXPECTED_COMMANDS."""
        self.assertIn("maxfps", EXPECTED_COMMANDS)

    def test_registration_in_args_commands(self):
        """maxfps и алиасы turbo/макс/максимум должны быть в ARGS_COMMANDS."""
        self.assertIn("maxfps", ARGS_COMMANDS)
        self.assertIn("turbo", ARGS_COMMANDS)
        self.assertIn("макс", ARGS_COMMANDS)
        self.assertIn("максимум", ARGS_COMMANDS)

    def test_help_description_length(self):
        """Описание maxfps в COMMAND_HELP должно быть <= 90 символов."""
        self.assertIn("maxfps", COMMAND_HELP)
        desc = COMMAND_HELP["maxfps"]
        self.assertLessEqual(len(desc), 90, f"Описание слишком длинное ({len(desc)}): {desc}")

    def test_aliases_in_aliases(self):
        """Алиасы turbo/макс/максимум должны указывать на maxfps в ALIASES."""
        self.assertIn("turbo", ALIASES)
        self.assertIn("макс", ALIASES)
        self.assertIn("максимум", ALIASES)
        self.assertEqual(ALIASES["turbo"], "maxfps")
        self.assertEqual(ALIASES["макс"], "maxfps")
        self.assertEqual(ALIASES["максимум"], "maxfps")

    def test_maxfps_on_profile(self):
        """maxfps без аргументов: gamescope/fsr/gplasync=True, mangohud=False."""
        s = load_settings()
        s["use_gamescope"] = False
        s["use_gamescope_fsr"] = False
        s["use_dxvk_gplasync"] = False
        s["use_mangohud"] = True
        save_settings(s)
        apply_settings()

        result = cmd_maxfps("")
        self.assertTrue(result)

        s2 = load_settings()
        self.assertTrue(s2["use_gamescope"])
        self.assertTrue(s2["use_gamescope_fsr"])
        self.assertTrue(s2["use_dxvk_gplasync"])
        self.assertFalse(s2["use_mangohud"])
        # use_gamemode зависит от наличия gamemoderun — не ассертим

    def test_maxfps_off_profile(self):
        """maxfps off: gplasync=False, mangohud=True; gamescope/fsr остаются True."""
        s = load_settings()
        s["use_gamescope"] = False
        s["use_gamescope_fsr"] = False
        s["use_dxvk_gplasync"] = True
        s["use_mangohud"] = False
        save_settings(s)
        apply_settings()

        result = cmd_maxfps("off")
        self.assertTrue(result)

        s2 = load_settings()
        self.assertTrue(s2["use_gamescope"])
        self.assertTrue(s2["use_gamescope_fsr"])
        self.assertFalse(s2["use_dxvk_gplasync"])
        self.assertTrue(s2["use_mangohud"])

    def test_maxfps_off_variants(self):
        """maxfps off работает с вариантами: off, выкл, 0, balanced."""
        for arg in ("off", "выкл", "0", "balanced", "OFF", "Выкл"):
            s = load_settings()
            s["use_dxvk_gplasync"] = True
            s["use_mangohud"] = False
            save_settings(s)
            apply_settings()

            cmd_maxfps(arg)
            s2 = load_settings()
            self.assertFalse(s2["use_dxvk_gplasync"], f"Аргумент {arg} не выключил gplasync")
            self.assertTrue(s2["use_mangohud"], f"Аргумент {arg} не включил mangohud")


if __name__ == "__main__":
    unittest.main(verbosity=2)
