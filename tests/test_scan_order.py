#!/usr/bin/env python3
"""scan_games: стабильный порядок списка игр для `games <N>`.

Баг: порядок найденных игр брался из os.walk = порядок readdir файловой
системы, а не алфавитный. На разных машинах и после сброса ПК «games 1»
запускал РАЗНЫЕ игры (номер нестабилен). Фикс: результат сортируется
детерминированно (имя папки, имя exe, полный путь).
Регресс детерминированный: порядок обхода принудительно обратный через mock
os.walk, поэтому тест падает на баге на ЛЮБОЙ файловой системе.
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_so_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import launcher  # noqa: E402

fails = []


def check(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="wi_so_roots_"))
root = tmp / "vol"
for name in ("Alpha", "Beta", "Gamma", "Delta"):
    d = root / name
    d.mkdir(parents=True)
    (d / (name.lower() + ".exe")).write_bytes(b"MZ" + b"\x00" * 2048)

real_walk = os.walk


def fake_walk(top, *a, **k):
    if Path(top) == root:
        rows = list(real_walk(top))
        head = rows[0]
        rest = sorted(rows[1:], key=lambda r: Path(r[0]).name, reverse=True)
        yield (head[0], sorted(head[1], reverse=True), head[2])
        yield from rest
    else:
        yield from real_walk(top, *a, **k)


with mock.patch.object(launcher, "game_search_roots", return_value=[root]), \
     mock.patch.object(launcher.os, "walk", side_effect=fake_walk):
    launcher._scan_cache = None
    found = launcher.scan_games(refresh=True)
    names = [p.parent.name for p in found]
    check("порядок алфавитный несмотря на обратный обход",
          names == ["Alpha", "Beta", "Delta", "Gamma"])
    check("games 1 -> Alpha (стабильно на любой ФС)",
          bool(found) and found[0].parent.name == "Alpha")
    check("кэш сохраняет тот же порядок",
          [p.parent.name for p in launcher.scan_games()] == names)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ПОРЯДКА СКАНА ПРОЙДЕНЫ")
