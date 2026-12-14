#!/usr/bin/env python3
"""wi-boot.sh save: лаунчер-симлинк на внешний носитель должен копироваться
СОДЕРЖИМЫМ, а не ссылкой — иначе после сброса/отключения флешки хранилище
на D остаётся с битой ссылкой и лаунчер теряется.
"""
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
    print(("OK   " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="wi_sl_"))
HOME = tmp / "home"
HOME.mkdir()
D = tmp / "Диск D"
D.mkdir()
STORE = D / "WI-STORE"
flash = tmp / "flash" / "wine-installer"
flash.mkdir(parents=True)
(flash / "wine.py").write_text("# launcher on flash\n", encoding="utf-8")
(flash / "modules").mkdir()
(flash / "modules" / "ui.py").write_text("# ui\n", encoding="utf-8")
inst = HOME / "wine-installer"
inst.symlink_to(flash, target_is_directory=True)


def run(sub, extra=None):
    env = os.environ.copy()
    env.update({"HOME": str(HOME), "WI_D_ROOT": str(D), "WI_REPO": "",
                "USER": "tester", "WI_PYTHON": sys.executable})
    if extra:
        env.update(extra)
    return subprocess.run(["bash", str(SCRIPT), sub], capture_output=True,
                          text=True, env=env, timeout=120)


print("== save из симлинка на флешку ==")
r = run("save")
check("save rc=0", r.returncode == 0)
check("хранилище — каталог, а не симлинк", (STORE / "repo").is_dir()
      and not (STORE / "repo").is_symlink())
check("wine.py скопирован содержимым", (STORE / "repo" / "wine.py").is_file()
      and not (STORE / "repo" / "wine.py").is_symlink())

print("== носитель исчез (сброс/флешку вынули) — копия на D жива ==")
shutil.rmtree(tmp / "flash")
check("wine.py читается из хранилища", (STORE / "repo" / "wine.py").exists()
      and (STORE / "repo" / "wine.py").read_text(encoding="utf-8").startswith("# launcher"))
check("вложенные файлы на месте", (STORE / "repo" / "modules" / "ui.py").exists())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ SAVE-SYMLINK ПРОЙДЕНЫ")
