#!/usr/bin/env python3
"""wi-boot.sh save/restore: пер-игровые префиксы (prefixes/) и boot-lock.

H1: сейвы в prefixes/<имя>-<хеш>/drive_c/... обязаны переживать сброс home.
H4: служебный .wineboot_lock не должен переезжать в восстановленный префикс
    (иначе ensure_prefix ждёт «живой» чужой pid до 300 с).
Обратная совместимость: старый STORE, где prefix.tar.gz содержит только prefix
и упакованный внутрь lock.
"""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "wi-boot.sh"

fails = []


def check(n, c):
    print(("OK   " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="wi_pf_"))
HOME = tmp / "home"
HOME.mkdir()
D = tmp / "D"
D.mkdir()
STORE = D / "WI-STORE"
REPO = tmp / "repo"
REPO.mkdir()
(REPO / "wine.py").write_text("# stub launcher\n", encoding="utf-8")
WD = HOME / "wine-portable"
(WD / "bin").mkdir(parents=True)
(WD / "bin" / "aria2c").write_text("bin", encoding="utf-8")
(WD / "prefix" / "drive_c" / "windows" / "system32").mkdir(parents=True)
(WD / "prefix" / "drive_c" / "windows" / "system32" / "kernel32.dll").write_text("k", encoding="utf-8")
SAVE = WD / "prefixes" / "game-abc" / "drive_c" / "users" / "stud" / "Documents" / "saves" / "s.dat"
SAVE.parent.mkdir(parents=True)
SAVE.write_bytes(b"SAVEGAME")
(WD / "prefix" / ".wineboot_lock").write_text("1,9999999999", encoding="utf-8")
(WD / "prefixes" / "game-abc" / ".wineboot_lock").write_text("1,9999999999", encoding="utf-8")
(WD / "history.json").write_text(json.dumps({"games": []}), encoding="utf-8")


def run(sub, extra=None):
    env = os.environ.copy()
    env.update({"HOME": str(HOME), "WI_D_ROOT": str(D), "WI_REPO": str(REPO),
                "USER": "tester", "WI_PYTHON": sys.executable})
    if extra:
        env.update(extra)
    return subprocess.run(["bash", str(SCRIPT), sub], capture_output=True,
                          text=True, env=env, timeout=120)


print("== H1. save архивирует оба корня префиксов ==")
r = run("save")
check("save rc=0", r.returncode == 0)
check("portable сохранён без префиксов (не копируем гигабайты зря)",
      (STORE / "portable" / "bin" / "aria2c").exists()
      and not (STORE / "portable" / "prefix").exists()
      and not (STORE / "portable" / "prefixes").exists())
with tarfile.open(STORE / "prefix.tar.gz") as tf:
    names = tf.getnames()
check("prefix.tar.gz содержит сейв пер-игрового префикса",
      any("prefixes/" in n and n.endswith("s.dat") for n in names))
check("prefix.tar.gz содержит общий prefix",
      any(n.startswith("prefix/") and "kernel32.dll" in n for n in names))
check("H4: .wineboot_lock не упакован", not any(".wineboot_lock" in n for n in names))

print("== H1. сброс home -> restore возвращает сейв ==")
shutil.rmtree(WD)
r = run("restore")
check("restore rc=0", r.returncode == 0)
check("сейв пер-игрового префикса на месте",
      SAVE.exists() and SAVE.read_bytes() == b"SAVEGAME")
check("общий префикс на месте",
      (WD / "prefix" / "drive_c" / "windows" / "system32" / "kernel32.dll").exists())
check("H4: lock не восстановлен (prefix)", not (WD / "prefix" / ".wineboot_lock").exists())
check("H4: lock не восстановлен (prefixes)",
      not (WD / "prefixes" / "game-abc" / ".wineboot_lock").exists())

print("== обратная совместимость: старый STORE (только prefix, lock внутри) ==")
shutil.rmtree(WD)
old = tmp / "old_prefix"
(old / "drive_c").mkdir(parents=True)
(old / "drive_c" / "old.txt").write_text("old", encoding="utf-8")
(old / ".wineboot_lock").write_text("1,9999999999", encoding="utf-8")
with tarfile.open(STORE / "prefix.tar.gz", "w:gz") as tf:
    tf.add(str(old), arcname="prefix")
r = run("restore")
check("старый архив распакован", (WD / "prefix" / "drive_c" / "old.txt").exists())
check("lock из старого архива убран после распаковки",
      not (WD / "prefix" / ".wineboot_lock").exists())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ WIBOOT-PREFIXES ПРОЙДЕНЫ")
