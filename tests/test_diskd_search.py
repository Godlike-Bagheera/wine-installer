#!/usr/bin/env python3
"""Поиск игр на «Диске D» и съёмных томах + запуск по номеру (games <N>).

Self-contained: fake HOME, моки точек монтирования и worlds.find_disk_d.
Проверяет инвариант гибкости: лаунчер где угодно, игры где угодно (в т.ч. D).
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_dd_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import launcher, worlds, ui  # noqa: E402
from modules.config import HOME  # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


def touch_exe(p, size=2048):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"MZ" + b"\x00" * size)
    return p


tmp = Path(tempfile.mkdtemp(prefix="wi_dd_roots_"))
real_walk = os.walk

print("== A. game_search_roots ==")
desk_ru = HOME / "Рабочий стол"
disk_d_cyr = desk_ru / "Диск Д"
disk_d_cyr.mkdir(parents=True)
mnt = tmp / "mnt"; mnt.mkdir()
vol_d = tmp / "vol_d"; vol_d.mkdir()
old_cwd = os.getcwd()
os.chdir(str(tmp))
with mock.patch.object(launcher, "_mount_roots", return_value=[mnt]), \
     mock.patch.object(worlds, "find_disk_d", return_value=vol_d):
    roots = launcher.game_search_roots()
resolved = [str(r.resolve()) for r in roots]
check("том /mnt в корнях", str(mnt.resolve()) in resolved)
check("find_disk_d том в корнях", str(vol_d.resolve()) in resolved)
check("кириллический «Рабочий стол/Диск Д» в корнях", str(disk_d_cyr.resolve()) in resolved)
check("дедуп корней (нет повторов)", len(resolved) == len(set(resolved)))
check("только существующие корни", all(r.is_dir() for r in roots))
os.chdir(old_cwd)

print("== B. scan_games ==")
rootB = tmp / "rootB"
touch_exe(rootB / "Моя Игра" / "Моя Игра.exe")
touch_exe(rootB / "OnlySetup" / "setup.exe")
touch_exe(rootB / "OnlySetup" / "sub" / "real.exe")
touch_exe(rootB / "WithSetup" / "setup.exe")
touch_exe(rootB / "WithSetup" / "game.exe", size=8192)
touch_exe(rootB / ".hidden" / "h.exe")
touch_exe(rootB / "node_modules" / "n.exe")
with mock.patch.object(launcher, "game_search_roots", return_value=[rootB]):
    launcher._scan_cache = None
    games = launcher.scan_games(refresh=True)
names = {p.name for p in games}
check("кириллическая игра найдена", "Моя Игра.exe" in names)
check("вложенная под junk-only найдена", "real.exe" in names)
check("главный exe выбран (не setup)", "game.exe" in names and "setup.exe" not in names)
check("dot-каталог пропущен", "h.exe" not in names)
check("служебный каталог пропущен", "n.exe" not in names)
check("папка только с setup.exe пропущена", not any(p.parent.name == "OnlySetup" for p in games))

print("== C. недоступная точка ==")
bad = tmp / "bad"; bad.mkdir()
good = tmp / "good"; touch_exe(good / "G" / "g.exe")


def walk_guard(root, *a, **kw):
    if str(root) == str(bad):
        raise PermissionError("no access")
    return real_walk(root, *a, **kw)


with mock.patch.object(launcher, "game_search_roots", return_value=[bad, good]), \
     mock.patch.object(launcher.os, "walk", walk_guard):
    launcher._scan_cache = None
    games_c = launcher.scan_games(refresh=True)
check("недоступная точка не роняет скан", any(p.name == "g.exe" for p in games_c))

print("== D. кэш ==")
calls = {"n": 0}


def walk_count(root, *a, **kw):
    calls["n"] += 1
    return real_walk(root, *a, **kw)


with mock.patch.object(launcher, "game_search_roots", return_value=[good]), \
     mock.patch.object(launcher.os, "walk", walk_count):
    launcher._scan_cache = None
    first = launcher.scan_games(refresh=True)
    n_after_first = calls["n"]
    second = launcher.scan_games()
    check("повтор из кэша (walk не звался)", calls["n"] == n_after_first)
    check("кэш отдаёт тот же список", first == second)
    launcher.scan_games(refresh=True)
    check("refresh пересканирует", calls["n"] > n_after_first)

print("== E. games <номер> ==")
rootE = tmp / "rootE"
e1 = touch_exe(rootE / "Alpha" / "alpha.exe")
e2 = touch_exe(rootE / "Beta" / "beta.exe")
launched = []
with mock.patch.object(launcher, "game_search_roots", return_value=[rootE]), \
     mock.patch.object(launcher, "launch", side_effect=lambda p, **kw: launched.append(p)):
    launcher._scan_cache = None
    launcher.cmd_games_list("1")
    check("games 1 -> запуск первой игры", launched and launched[-1] == e1)
    h, a = ui.resolve_command("games 2")
    check("resolve_command('games 2') -> аргумент '2'", h is not None and a == "2")
    ui.process_input("games 2", None)
    check("process_input('games 2') -> запуск второй", launched[-1] == e2)
    launcher._scan_cache = None
    launcher.cmd_games_list("99")
    check("games 99 (нет такой) -> без запуска", launched[-1] == e2)

called = {}
orig = ui.cmd_games_list
ui.cmd_games_list = lambda: called.update(fn="games")
try:
    ui.process_input("games", None)
    check("games (без арг) -> нуларный вызов сохранён", called.get("fn") == "games")
    called.clear()
    ui.process_input("игры", None)
    check("игры (синоним) -> нуларный вызов сохранён", called.get("fn") == "games")
finally:
    ui.cmd_games_list = orig

print("== F. гибкость ==")
d_game = touch_exe(vol_d / "DGame" / "dgame.exe")
home_game = touch_exe(HOME / "games" / "HomeGame" / "homegame.exe")
os.chdir(str(desk_ru))
with mock.patch.object(launcher, "game_search_roots", return_value=[vol_d]), \
     mock.patch.object(launcher, "launch", side_effect=lambda p, **kw: launched.append(p)):
    launcher._scan_cache = None
    ui.process_input("games 1", None)
    check("лаунчер на столе + игра на D -> запуск с D", launched[-1] == d_game)
os.chdir(str(vol_d))
with mock.patch.object(launcher, "_mount_roots", return_value=[mnt]), \
     mock.patch.object(worlds, "find_disk_d", return_value=vol_d):
    found_home = launcher.find_exe("homegame")
    check("лаунчер на D + игра в home -> найдена", any(p.name == "homegame.exe" for p in found_home))
os.chdir(old_cwd)

print("== G. find_exe на D ==")
with mock.patch.object(launcher, "_mount_roots", return_value=[mnt]), \
     mock.patch.object(worlds, "find_disk_d", return_value=vol_d):
    res = launcher.find_exe("dgame")
check("find_exe('dgame') находит на D", any(p.name == "dgame.exe" for p in res))

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ПОИСКА НА ДИСКЕ D ПРОЙДЕНЫ")
