#!/usr/bin/env python3
"""wi-boot.sh: save/restore/play/disk на ПК со сбросом. Fake HOME + fake D.
Инвариант: лаунчер где угодно, игры на D линкуются, префикс в home (Linux-ФС)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "wi-boot.sh"

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="wi_boot_"))
HOME = tmp / "home"
HOME.mkdir()
D = tmp / "D"
D.mkdir()
REPO = tmp / "repo"
REPO.mkdir()
(REPO / "wine.py").write_text("# stub launcher\n")
WD = HOME / "wine-portable"
(WD / "bin").mkdir(parents=True)
(WD / "bin" / "aria2c").write_text("bin")
(WD / "dxvk" / "x64").mkdir(parents=True)
(WD / "dxvk" / "x64" / "d3d11.dll").write_text("dll")
(WD / "prefix" / "drive_c" / "windows" / "system32").mkdir(parents=True)
(WD / "prefix" / "drive_c" / "windows" / "system32" / "kernel32.dll").write_text("k")
dgame = D / "Games" / "MyGame" / "game.exe"
dgame.parent.mkdir(parents=True)
dgame.write_text("MZ")
(WD / "history.json").write_text(json.dumps({"games": [{"path": str(dgame)}]}))
hgame = HOME / "games" / "LocalGame" / "local.exe"
hgame.parent.mkdir(parents=True)
hgame.write_text("MZ")

STORE = D / "WI-STORE"


def run(sub, extra_env=None, args=None):
    env = os.environ.copy()
    env.update({"HOME": str(HOME), "WI_D_ROOT": str(D), "WI_REPO": str(REPO),
                "USER": "tester", "WI_PYTHON": sys.executable})
    if extra_env:
        env.update(extra_env)
    cmd = ["bash", str(SCRIPT), sub] + (args or [])
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=120)


print("== 1. disk ==")
r = run("disk")
check("disk rc=0", r.returncode == 0)
check("disk показывает D", str(D) in r.stdout)

print("== 2. save ==")
r = run("save")
check("save rc=0", r.returncode == 0)
check("репо сохранено", (STORE / "repo" / "wine.py").exists())
check("portable сохранён", (STORE / "portable" / "bin" / "aria2c").exists())
check("префикс НЕ в portable (отдельно)", not (STORE / "portable" / "prefix").exists())
check("prefix.tar.gz создан", (STORE / "prefix.tar.gz").exists())
gt = (STORE / "games.txt").read_text()
check("games.txt содержит игру с D", str(dgame) in gt)
check("скрипт скопирован на D", (D / "wi-boot.sh").exists())

print("== 3. restore (после «сброса» home) ==")
shutil.rmtree(WD)
inst = HOME / "wine-installer"
if inst.exists() or inst.is_symlink():
    inst.unlink()
shutil.rmtree(HOME / "games", ignore_errors=True)
r = run("restore")
check("restore rc=0", r.returncode == 0)
check("лаунчер слинкован в home", inst.is_symlink())
check("portable возвращён", (WD / "bin" / "aria2c").exists())
check("префикс распакован в home",
      (WD / "prefix" / "drive_c" / "windows" / "system32" / "kernel32.dll").exists())
link = HOME / "games" / "MyGame"
check("игра с D слинкована",
      link.is_symlink() and os.path.realpath(link) == os.path.realpath(dgame.parent))

print("== 4. повторный restore идемпотентен ==")
r = run("restore")
check("повтор restore rc=0", r.returncode == 0)

print("== 5. play передаёт команду лаунчеру ==")
playlog = tmp / "play.log"
stub = tmp / "pystub.sh"
stub.write_text("#!/bin/sh\ncat > '" + str(playlog) + "'\n")
stub.chmod(0o755)
r = run("play", extra_env={"WI_PYTHON": str(stub)}, args=["MyGame"])
check("play rc=0", r.returncode == 0)
check("лаунчер получил имя игры", playlog.exists() and "MyGame" in playlog.read_text())

print("== 6. токен с диска D НЕ читается: .wi_token и WI_TOKEN игнорируются ==")
(D / ".wi_token").write_text("SECRET_TOKEN_X\n")
(D / ".wi_token").chmod(0o644)
(WD / "settings.json").write_text(json.dumps({"gh_token": ""}))
r = run("restore", extra_env={"WI_TOKEN": "SECRET_ENV_TOKEN"})
s = json.loads((WD / "settings.json").read_text())
check("restore rc=0", r.returncode == 0)
check("токен из .wi_token НЕ подставлен в settings", s.get("gh_token") == "")
check("WI_TOKEN из окружения НЕ подставлен", "SECRET_ENV_TOKEN" not in (WD / "settings.json").read_text())
check(".wi_token не тронут (права 644 как были)", (D / ".wi_token").stat().st_mode & 0o777 == 0o644)
check("токена нет в репо", "SECRET_TOKEN_X" not in (REPO / "wine.py").read_text())

print("== 7. инвариант: лаунчер НЕ на D тоже работает ==")
check("репо вне D сохранён и восстановлен",
      (STORE / "repo" / "wine.py").exists()
      and os.path.realpath(inst) == os.path.realpath(STORE / "repo"))

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ WI-BOOT ПРОЙДЕНЫ")
