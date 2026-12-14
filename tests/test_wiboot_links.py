#!/usr/bin/env python3
"""wi-boot.sh save/restore: ссылки на игры и лаунчер (H2, H3, H5).

H2: save обязан писать realpath игр, а restore — не создавать петлю ELOOP
    (ln -sfn ~/games/GameA ~/games/GameA), когда games.txt содержит путь
    самой ссылки; повторный restore (cmd_play зовёт его каждый раз) идемпотентен.
H3: реальный каталог ~/wine-installer (обычный клон) restore не трогает —
    иначе внутри появляется repo-симлинк, а find_repo берёт старый клон.
H5: две игры с одинаковым basename из разных корней не перетирают друг друга.
"""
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
    print(("OK   " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="wi_lk_"))
HOME = tmp / "home"
HOME.mkdir()
D = tmp / "D"
D.mkdir()
STORE = D / "WI-STORE"
REPO = tmp / "repo"
REPO.mkdir()
(REPO / "wine.py").write_text("# stub launcher\n", encoding="utf-8")
WD = HOME / "wine-portable"
WD.mkdir()
DGAME = D / "Games" / "GameA" / "game.exe"
DGAME.parent.mkdir(parents=True)
DGAME.write_text("MZ", encoding="utf-8")
(WD / "history.json").write_text(json.dumps({"games": [{"path": str(DGAME)}]}),
                                 encoding="utf-8")


def run(sub, extra=None):
    env = os.environ.copy()
    env.update({"HOME": str(HOME), "WI_D_ROOT": str(D), "WI_REPO": str(REPO),
                "USER": "tester", "WI_PYTHON": sys.executable})
    if extra:
        env.update(extra)
    return subprocess.run(["bash", str(SCRIPT), sub], capture_output=True,
                          text=True, env=env, timeout=120)


print("== H2. save пишет realpath, повторный restore не ломает ссылку ==")
(HOME / "games").mkdir()
(HOME / "games" / "GameA").symlink_to(DGAME.parent, target_is_directory=True)
r = run("save")
check("save rc=0", r.returncode == 0)
gt = (STORE / "games.txt").read_text(encoding="utf-8")
check("games.txt содержит реальную игру с D", str(DGAME.parent) in gt)
check("games.txt НЕ содержит путь самой ссылки", str(HOME / "games") not in gt)
r = run("restore")
r = run("restore")
link = HOME / "games" / "GameA"
check("после двух restore ссылка рабочая (не ELOOP)",
      link.is_symlink()
      and os.path.realpath(link) == os.path.realpath(DGAME.parent)
      and (link / "game.exe").exists())

print("== H2. обратная совместимость: старый games.txt с путём ссылки ==")
(STORE / "games.txt").write_text(str(HOME / "games" / "GameA") + "\n", encoding="utf-8")
r = run("restore")
check("старый games.txt не создаёт петлю",
      link.is_symlink()
      and os.path.realpath(link) == os.path.realpath(DGAME.parent)
      and (link / "game.exe").exists())

print("== H3. реальный каталог ~/wine-installer не трогаем ==")
inst = HOME / "wine-installer"
if inst.is_symlink() or inst.exists():
    inst.unlink()
inst.mkdir()
(inst / "wine.py").write_text("# real clone\n", encoding="utf-8")
r = run("restore")
out = r.stdout + r.stderr
check("restore rc=0", r.returncode == 0)
check("вложенный repo-симлинк НЕ создан", not (inst / "repo").exists())
check("реальный клон не тронут", (inst / "wine.py").read_text(encoding="utf-8") == "# real clone\n")
check("в выводе есть пояснение про каталог", "каталог" in out)
shutil.rmtree(inst)
r = run("restore")
check("когда цели нет — ссылка ставится", inst.is_symlink())

print("== H5. одинаковые basename из разных корней ==")
E = tmp / "E"
E.mkdir()
g1 = D / "Games" / "Same" / "game.exe"
g2 = E / "Games" / "Same" / "game.exe"
for g in (g1, g2):
    g.parent.mkdir(parents=True)
    g.write_text("MZ", encoding="utf-8")
(WD / "history.json").write_text(
    json.dumps({"games": [{"path": str(g1)}, {"path": str(g2)}]}), encoding="utf-8")
shutil.rmtree(HOME / "games", ignore_errors=True)
r = run("save")
r = run("restore")
games_dir = HOME / "games"
targets = {}
for p in sorted(games_dir.iterdir()):
    targets[p.name] = os.path.realpath(p)
check("обе игры доступны (разные имена)",
      set(targets.values()) == {os.path.realpath(g1.parent), os.path.realpath(g2.parent)})
check("имена не конфликтуют", len(targets) == 2)
r = run("restore")
targets2 = {p.name: os.path.realpath(p) for p in sorted(games_dir.iterdir())}
check("повторный restore идемпотентен (имена/цели те же)", targets2 == targets)
check("exe читается через обе ссылки",
      all((games_dir / n / "game.exe").exists() for n in targets2))

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ WIBOOT-LINKS ПРОЙДЕНЫ")
