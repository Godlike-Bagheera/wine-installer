#!/usr/bin/env python3
"""Бутылка и игра: exe внутри drive_c бутылки запускается В НЕЙ (репак
поставил игру в префикс установщика — пустой новый префикс не создаётся),
скан видит игры в per-game бутылках и не считает системные exe Wine играми.

Self-contained: fake HOME. Реальной сети/wine нет."""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_pfx_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import launcher, prefix, state  # noqa: E402
from modules.config import PREFIXES_DIR, WINE_PREFIX  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


bottle = PREFIXES_DIR / "setup_abcd1234"
game_dir = bottle / "drive_c" / "Program Files" / "MyGame"
game_dir.mkdir(parents=True)
exe = game_dir / "game.exe"
exe.write_bytes(b"MZ" + b"\x00" * 4096)

print("== 1. exe внутри бутылки -> эта бутылка (per-game включён) ==")
state.USE_PER_GAME_PREFIX = True
check("игра в бутылке установщика -> та же бутылка",
      prefix.get_prefix_path(exe) == bottle)
check("детерминированно", prefix.get_prefix_path(exe) == bottle)

print("== 2. exe в общем префиксе -> общий префикс ==")
shared_dir = WINE_PREFIX / "drive_c" / "Games" / "Other"
shared_dir.mkdir(parents=True)
exe2 = shared_dir / "other.exe"
exe2.write_bytes(b"MZ")
check("игра в общем drive_c -> общий префикс",
      prefix.get_prefix_path(exe2) == WINE_PREFIX)

print("== 3. exe снаружи бутылок -> обычная hash-бутылка ==")
outside = Path(tempfile.mkdtemp(prefix="wi_pfx_out_")) / "game.exe"
outside.write_bytes(b"MZ")
p_out = prefix.get_prefix_path(outside)
check("снаружи: новая бутылка в PREFIXES_DIR",
      p_out != bottle and str(p_out).startswith(str(PREFIXES_DIR)))
check("снаружи: имя по stem+hash", p_out.name.startswith("game-"))

print("== 4. per-game выключен: exe в бутылке всё равно в ней ==")
state.USE_PER_GAME_PREFIX = False
check("правило бутылки не зависит от флага",
      prefix.get_prefix_path(exe) == bottle)
check("без exe -> общий префикс", prefix.get_prefix_path(None) == WINE_PREFIX)
state.USE_PER_GAME_PREFIX = True

print("== 5. симлинк на exe в бутылке -> та же бутылка ==")
link = Path(tempfile.mkdtemp(prefix="wi_pfx_lnk_")) / "link.exe"
link.symlink_to(exe)
check("симлинк резолвится в бутылку", prefix.get_prefix_path(link) == bottle)

print("== 6. game_search_roots видит drive_c бутылок ==")
roots = launcher.game_search_roots()
check("drive_c бутылки в корнях поиска",
      any(r.resolve() == (bottle / "drive_c").resolve() for r in roots))

print("== 7. скан: игра в бутылке найдена, системные exe Wine — нет ==")
sys32 = bottle / "drive_c" / "windows" / "system32"
sys32.mkdir(parents=True)
(sys32 / "notepad.exe").write_bytes(b"MZ" + b"\x00" * (1 << 20))
with mock.patch.object(launcher, "game_search_roots",
                       return_value=[bottle / "drive_c"]):
    launcher._scan_cache = None
    found = launcher.scan_games(refresh=True)
check("игра из бутылки найдена", any(p.resolve() == exe.resolve() for p in found))
check("notepad.exe из system32 не считается игрой",
      not any(p.name == "notepad.exe" for p in found))

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for name in fails:
        print("  FAIL:", name)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ БУТЫЛОК ПРОЙДЕНЫ")
