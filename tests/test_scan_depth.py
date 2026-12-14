#!/usr/bin/env python3
"""scan_games/_pick_game_exe: глубина ровно 10 и корень тома (off-by-one).

Регресс трёх дефектов обхода:
  1. игра на глубине РОВНО 10 не находилась (условие >= вместо >);
  2. случайный .exe в КОРНЕ тома обрезал обход (dirs[:] = [] на depth 0)
     и терял GameA/GameB — инвариант: игры в подпапках не теряются никогда;
  3. _pick_game_exe не видел exe на глубине РОВНО 3 (bin/x64/sub),
     хотя документированная глубина — «≤3».
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_sd_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import launcher  # noqa: E402

fails = []


def check(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


def touch_exe(p, size=2048):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"MZ" + b"\x00" * size)
    return p


def scan(root):
    with mock.patch.object(launcher, "game_search_roots", return_value=[root]):
        launcher._scan_cache = None
        return launcher.scan_games(refresh=True)


tmp = Path(tempfile.mkdtemp(prefix="wi_sd_roots_"))

print("== 1. случайный exe в корне тома не обрезает GameA/GameB ==")
vol = tmp / "vol"
touch_exe(vol / "root.exe", 16384)
touch_exe(vol / "GameA" / "a.exe", 8192)
touch_exe(vol / "GameB" / "b.exe", 4096)
names = {p.name for p in scan(vol)}
check("exe в корне тома найден", "root.exe" in names)
check("GameA/a.exe не потерян", "a.exe" in names)
check("GameB/b.exe не потерян", "b.exe" in names)

print("== 1b. МЕЛКИЙ exe в корне: игры всё равно найдены ==")
vol2 = tmp / "vol2"
touch_exe(vol2 / "tiny.exe", 1024)
touch_exe(vol2 / "GameA" / "a.exe", 8192)
touch_exe(vol2 / "GameB" / "b.exe", 4096)
names2 = {p.name for p in scan(vol2)}
check("GameA найден при мелком root.exe", "a.exe" in names2)
check("GameB найден при мелком root.exe", "b.exe" in names2)

print("== 1c. установщик в корне тома не обрезает подпапки ==")
vol3 = tmp / "vol3"
touch_exe(vol3 / "setup.exe", 16384)
touch_exe(vol3 / "GameC" / "c.exe", 4096)
check("GameC найден при setup.exe в корне", "c.exe" in {p.name for p in scan(vol3)})

print("== 2. глубина ровно 10 находится, 11 — нет ==")
deep = tmp / "deep"
p = deep
for i in range(1, 11):
    p = p / f"d{i}"
touch_exe(p / "game.exe")
check("d1..d10/game.exe найден", any(x.name == "game.exe" for x in scan(deep)))

deep11 = tmp / "deep11"
p = deep11
for i in range(1, 12):
    p = p / f"d{i}"
touch_exe(p / "game.exe")
check("d1..d11/game.exe НЕ найден (лимит глубины)",
      not any(x.name == "game.exe" for x in scan(deep11)))

print("== 3. _pick_game_exe: exe на глубине ровно 3 (bin/x64/sub) ==")
g = tmp / "GameDeep"
touch_exe(g / "bin" / "x64" / "sub" / "game.exe", 4096)
check("bin/x64/sub/game.exe выбран",
      any(x.name == "game.exe" for x in launcher._pick_game_exe(g)))
g4 = tmp / "GameTooDeep"
touch_exe(g4 / "bin" / "x64" / "sub" / "deeper" / "game.exe", 4096)
check("глубина 4 не выбирается (лимит ≤3)",
      not launcher._pick_game_exe(g4))

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ГЛУБИНЫ ПОИСКА ПРОЙДЕНЫ")
