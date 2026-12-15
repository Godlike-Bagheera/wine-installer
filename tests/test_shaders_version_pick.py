#!/usr/bin/env python3
"""shaders: выбор скачанной версии (Legacy + Prism, меню при нескольких),
гарантированное наличие BSL в каталоге и установка в shaderpacks ВЫБРАННОЙ игры.
Раньше pick_target_mc не видел Prism-инстансы (find_minecraft_dirs их не находит)
и не давал выбора версии. Локально, без сети."""
import os
import sys
import json
import tempfile
import builtins
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_shvp_")
os.environ["WI_FAKE_HOME"] = "1"

import modules.shaders as sh          # noqa: E402
import modules.modpacks as mp         # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="shvp_"))

prism = tmp / "prism"
for inst_name, mc, fabric in (("InstA", "1.20.1", True), ("InstB", "1.21.1", False)):
    inst = prism / "instances" / inst_name
    (inst / ".minecraft").mkdir(parents=True)
    comps = [{"uid": "net.minecraft", "version": mc}]
    if fabric:
        comps.append({"uid": "net.fabricmc.fabric-loader", "version": "0.15.11"})
    (inst / "mmc-pack.json").write_text(json.dumps({"components": comps}))
mp.PRISM_DIR = prism

legacy = tmp / "legacy" / ".minecraft"
for vid, prof in (("1.21.1", {"id": "1.21.1"}),
                  ("fabric-loader-0.15.11-1.20.1",
                   {"inheritsFrom": "1.20.1",
                    "libraries": [{"name": "net.fabricmc:fabric-loader:0.15.11"}]})):
    vd = legacy / "versions" / vid
    vd.mkdir(parents=True)
    (vd / f"{vid}.json").write_text(json.dumps(prof))
sh.find_minecraft_dirs = lambda limit=12: [legacy]

targets = sh._collect_shader_targets()
check("найдены Prism-инстансы", sum(1 for v in targets if v.get("prism")) == 2)
check("найдены Legacy-версии", sum(1 for v in targets if not v.get("prism")) == 2)
check("у каждой цели есть game_dir", all(v.get("game_dir") for v in targets))

orig_input = builtins.input
builtins.input = lambda *a: "1"
mc_dir, ver = sh.pick_shader_target()
check("выбор версии 1 -> game_dir первой цели",
      mc_dir is not None and Path(mc_dir) == Path(targets[0]["game_dir"]))
builtins.input = lambda *a: "0"
mc_dir0, ver0 = sh.pick_shader_target()
check("0 -> отмена (None, None)", mc_dir0 is None and ver0 is None)
builtins.input = orig_input

one = [{"id": "x", "mc": "1.20.1", "loader": "fabric", "game_dir": legacy}]
orig_collect = sh._collect_shader_targets
sh._collect_shader_targets = lambda: one
builtins.input = lambda *a: (_ for _ in ()).throw(AssertionError("не должен спрашивать"))
mc_one, ver_one = sh.pick_shader_target()
check("одна версия -> авто без input", Path(mc_one) == legacy and ver_one == "1.20.1")
builtins.input = orig_input

orig_fetch = sh.fetch_modrinth_shaders
sh.fetch_modrinth_shaders = lambda *a, **k: []
cat_off = [n for n, _ in sh.build_shader_catalog()]
check("BSL есть без сети", "BSL Shaders" in cat_off)
sh.fetch_modrinth_shaders = lambda *a, **k: [
    {"name": "SomeOtherPack", "downloads": 5, "desc": "", "urls": ["https://x/s.zip"]}]
cat_on = [n for n, _ in sh.build_shader_catalog()]
check("BSL есть и при онлайне", "BSL Shaders" in cat_on)
check("онлайн-пак добавлен", "SomeOtherPack" in cat_on)
sh.fetch_modrinth_shaders = orig_fetch

game = tmp / "chosen.minecraft"
game.mkdir()
sh._collect_shader_targets = lambda: [
    {"id": "c", "mc": "1.20.1", "loader": "fabric", "game_dir": game}]
sh.fetch_modrinth_shaders = lambda *a, **k: []
sh._weak_gpu = lambda: False
recorded = {}


def fake_install(name, url, shaderpacks_dir):
    recorded["name"] = name
    recorded["dir"] = Path(shaderpacks_dir)
    return True


sh._install_from_url = fake_install
builtins.input = lambda *a: "2"
sh.cmd_shaders("")
builtins.input = orig_input
sh._collect_shader_targets = orig_collect
check("cmd_shaders выбрал BSL", recorded.get("name") == "BSL Shaders")
check("пак лёг в shaderpacks выбранной игры",
      recorded.get("dir") == game / "shaderpacks")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)} -> {fails}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ SHADERS-ВЫБОР-ВЕРСИИ ПРОЙДЕНЫ")
