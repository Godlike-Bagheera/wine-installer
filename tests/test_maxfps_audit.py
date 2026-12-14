#!/usr/bin/env python3
"""maxfps-аудит: агрессивное само не включается, bench ничего не меняет,
governor — только подсказка (root), откат возвращает ВСЕ ключи."""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_mfa_")

from modules import smooth, state, bench, settings  # noqa: E402
from modules.config import DEFAULT_SETTINGS  # noqa: E402
import modules.commands_extra as ce  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


print("== 1. агрессивное по умолчанию выключено ==")
check("maxfps_mode по умолчанию пуст", DEFAULT_SETTINGS.get("maxfps_mode", "") == "")
check("state.MAXFPS_MODE пуст на старте", not getattr(state, "MAXFPS_MODE", ""))

print("== 2. governor — только подсказка, /sys не трогаем ==")
with mock.patch("pathlib.Path.read_text", return_value="powersave"):
    h = smooth.governor_hint()
check("не performance -> подсказка есть", h is not None and "performance" in h)
check("подсказка mentions root", "root" in h)
with mock.patch("pathlib.Path.read_text", return_value="performance"):
    check("performance -> подсказки нет", smooth.governor_hint() is None)
with mock.patch("pathlib.Path.read_text", side_effect=OSError("no cpufreq")):
    check("нет cpufreq -> None (не падаем)", smooth.governor_hint() is None)

print("== 3. bench без MangoHud -> честно «замер невозможен», settings целы ==")
before = settings.load_settings()
with mock.patch("modules.mangohud.detect_mangohud", return_value=None):
    res = bench.run_bench(Path(tempfile.mkdtemp()) / "g.exe", 30)
check("bench вернул None", res is None)
check("settings.json не изменён bench-ем", settings.load_settings() == before)

print("== 4. откат maxfps возвращает ВСЕ ключи ==")
keys = ce.MAXFPS_KEYS
s = {k: True for k in keys}
s["maxfps_mode"] = "maxfps"
s["maxfps_backup"] = {k: False for k in keys}
with mock.patch.object(ce, "load_settings", return_value=dict(s)), \
     mock.patch.object(ce, "save_settings") as ms, \
     mock.patch.object(ce, "apply_settings"), \
     mock.patch("modules.smooth.reset_dxvk_conf"), \
     mock.patch("modules.mangohud.ensure_config"):
    ce.cmd_maxfps("off")
saved = ms.call_args.args[0]
check("все MAXFPS_KEYS возвращены к backup", all(saved.get(k) is False for k in keys))
check("maxfps_mode сброшен", saved.get("maxfps_mode") == "")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ MAXFPS-АУДИТА ПРОЙДЕНЫ")
