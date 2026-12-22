#!/usr/bin/env python3
"""wi-boot.sh: кэши закачек под HOME (java/prism/.tlauncher/.minecraft)
переживают сброс: save→wipe→restore байт-в-байт, повторный restore безопасен,
пустой fake-HOME без кэшей -> rc=0 и поведение не меняется (guards)."""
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


tmp = Path(tempfile.mkdtemp(prefix="wiboot_caches_"))
HOME = tmp / "home"; HOME.mkdir()
D = tmp / "D"; D.mkdir()
REPO = tmp / "repo"; REPO.mkdir()
(REPO / "wine.py").write_text("# stub\n")
STORE = D / "WI-STORE"
ROOTS = {"java": HOME / "java", "prism": HOME / "prism",
         "tlauncher": HOME / ".tlauncher", "minecraft": HOME / ".minecraft"}
CACHE_FILES = {
    "java": ROOTS["java"] / "jdk-17.0.13" / "bin" / "java",
    "prism": ROOTS["prism"] / "PrismLauncher" / "prism.exe",
    "tlauncher": ROOTS["tlauncher"] / "bin" / "legacy.jar",
    "minecraft": ROOTS["minecraft"] / "assets" / "indexes" / "17.json",
}
PAYLOADS = {}
for name, f in CACHE_FILES.items():
    f.parent.mkdir(parents=True, exist_ok=True)
    data = (name.encode() + b"\x00\xff") * 512
    f.write_bytes(data)
    PAYLOADS[f] = data


def run(sub, home=HOME, d=D):
    env = os.environ.copy()
    env.update({"HOME": str(home), "WI_D_ROOT": str(d), "WI_REPO": str(REPO),
                "USER": "tester", "WI_PYTHON": sys.executable})
    return subprocess.run(["bash", str(SCRIPT), sub], capture_output=True,
                          text=True, env=env, timeout=120)


print("== 1. save: кэши уехали на D ==")
r = run("save")
check("save rc=0", r.returncode == 0)
for name, f in CACHE_FILES.items():
    sc = STORE / "cache" / name / f.relative_to(ROOTS[name])
    check(f"save: {name} байт-в-байт", sc.exists() and sc.read_bytes() == PAYLOADS[f])

print("== 2. wipe + restore: кэши вернулись байт-в-байт ==")
for rt in ROOTS.values():
    shutil.rmtree(rt, ignore_errors=True)
r = run("restore")
check("restore rc=0", r.returncode == 0)
for name, f in CACHE_FILES.items():
    check(f"restore: {name} вернулся байт-в-байт",
          f.exists() and f.read_bytes() == PAYLOADS[f])

print("== 3. повторный restore идемпотентен, merge не удаляет чужое ==")
extra = ROOTS["java"] / "моё-не-удалять.txt"
extra.write_text("user-data")
r = run("restore")
check("повторный restore rc=0", r.returncode == 0)
check("кэши целы после повтора",
      all(f.exists() and f.read_bytes() == PAYLOADS[f] for f in CACHE_FILES.values()))
check("чужой файл не удалён (merge)", extra.exists())

print("== 4. пустой fake-HOME + пустой D: поведение не меняется ==")
H2 = tmp / "home2"; H2.mkdir()
D2 = tmp / "D2"; D2.mkdir()
r = run("save", home=H2, d=D2)
check("пустой HOME: save rc=0", r.returncode == 0)
r = run("restore", home=H2, d=D2)
check("пустой HOME: restore rc=0", r.returncode == 0)
check("каталоги кэшей не созданы",
      not any((H2 / x).exists() for x in ("java", "prism", ".tlauncher", ".minecraft")))
check("STORE/cache не создан", not (D2 / "WI-STORE" / "cache").exists())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ КЭШЕЙ WI-BOOT ПРОЙДЕНЫ")
