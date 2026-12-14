#!/usr/bin/env python3
"""wi-boot.sh save: источник копирования может быть САМИМ хранилищем.

Два реальных сценария потери данных:
  A. WI_REPO указывает на $STORE/repo (лаунчер запущен из хранилища);
  B. после restore в home есть симлинк wine-installer -> $STORE/repo,
     и find_repo возвращает его — rm -rf "$STORE/repo" удаляет источник.
Путь D намеренно с пробелом и кириллицей («Диск D») — заодно кавычки.
"""
import os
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


tmp = Path(tempfile.mkdtemp(prefix="wi_bs_"))
HOME = tmp / "home"
HOME.mkdir()
D = tmp / "Диск D"
D.mkdir()
STORE = D / "WI-STORE"
REPO = STORE / "repo"
REPO.mkdir(parents=True)
(REPO / "wine.py").write_text("# precious launcher\n", encoding="utf-8")
(REPO / "data.bin").write_bytes(b"important")


def run(sub, extra_env=None):
    env = os.environ.copy()
    env.update({"HOME": str(HOME), "WI_D_ROOT": str(D), "WI_REPO": str(REPO),
                "USER": "tester", "WI_PYTHON": sys.executable})
    if extra_env:
        env.update(extra_env)
    return subprocess.run(["bash", str(SCRIPT), sub], capture_output=True,
                          text=True, env=env, timeout=120)


def intact():
    return ((REPO / "wine.py").exists()
            and (REPO / "data.bin").exists()
            and (REPO / "data.bin").read_bytes() == b"important")


print("== A. WI_REPO = $STORE/repo -> save не удаляет источник ==")
r = run("save")
check("save rc=0", r.returncode == 0)
check("репо-источник цел (wine.py + data.bin)", intact())
check("хранилище не стало симлинком-петлёй", not (STORE / "repo").is_symlink())

print("== B. restore -> save без WI_REPO (симлинк из home) ==")
r = run("restore")
check("restore rc=0", r.returncode == 0)
inst = HOME / "wine-installer"
check("лаунчер слинкован в home", inst.is_symlink())
r = run("save", extra_env={"WI_REPO": ""})
check("повторный save rc=0", r.returncode == 0)
check("репо в хранилище цело после save из симлинка", intact())
check("данные не потеряны", (REPO / "data.bin").exists()
      and (REPO / "data.bin").read_bytes() == b"important")

print("== C. обычное копирование из внешнего репо не сломано ==")
ext = tmp / "внешний репо"
ext.mkdir()
(ext / "wine.py").write_text("# external\n", encoding="utf-8")
(ext / "extra.txt").write_text("extra", encoding="utf-8")
r = run("save", extra_env={"WI_REPO": str(ext)})
check("save из внешнего репо rc=0", r.returncode == 0)
check("внешний репо скопирован в хранилище",
      (REPO / "wine.py").exists() and (REPO / "extra.txt").exists())
check("источник вне хранилища не тронут", (ext / "wine.py").exists())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ SAVE-SELF ПРОЙДЕНЫ")
