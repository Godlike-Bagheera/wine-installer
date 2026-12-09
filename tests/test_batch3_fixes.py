#!/usr/bin/env python3
"""Батч 3: selfupdate, cleanup, пресет лёгких шейдеров, mc-server, регистрация.

Без сети: загрузки/vulkaninfo/Paper API мокаются. Стиль — как в test_fixes.py.
"""
import hashlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import commands          # noqa: E402
from modules import shaders           # noqa: E402
from modules import config as cfg     # noqa: E402
import modules.minecraft as mc        # noqa: E402
import modules.download as dlmod      # noqa: E402
import modules.hash_utils as humod    # noqa: E402
import modules.ui as ui               # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="batch3_"))

print("== 1. selfupdate: _apply_update ==")
root = tmp / "new"
(root / "modules").mkdir(parents=True)
(root / "modules" / "a.py").write_text("x = 1\n", encoding="utf-8")
(root / "wine.py").write_text("y = 2\n", encoding="utf-8")
app = tmp / "app"
(app / "modules").mkdir(parents=True)
(app / "modules" / "a.py").write_text("old\n", encoding="utf-8")
(app / "wine.py").write_text("old\n", encoding="utf-8")
bak = tmp / "bak"
check("валидный код -> True", commands._apply_update(root, app, bak) is True)
check("modules заменён", (app / "modules" / "a.py").read_text() == "x = 1\n")
check("wine.py заменён", (app / "wine.py").read_text() == "y = 2\n")
check("бэкап старого modules", (bak / "modules" / "a.py").read_text() == "old\n")
bad = tmp / "bad"
(bad / "modules").mkdir(parents=True)
(bad / "modules" / "broken.py").write_text("def f(:\n", encoding="utf-8")
(bad / "wine.py").write_text("ok\n", encoding="utf-8")
app2 = tmp / "app2"
(app2 / "modules").mkdir(parents=True)
(app2 / "modules" / "a.py").write_text("keep\n", encoding="utf-8")
check("битый код -> False (отмена)", commands._apply_update(bad, app2, tmp / "bak2") is False)
check("при отмене код не тронут", (app2 / "modules" / "a.py").read_text() == "keep\n")
empty = tmp / "empty"
empty.mkdir()
check("нет modules/wine.py -> False", commands._apply_update(empty, app2, tmp / "bak3") is False)
with mock.patch.object(dlmod, "download_file", return_value=False):
    check("selfupdate: сбой закачки -> False", commands.cmd_selfupdate() is False)

print("== 2. cleanup ==")
wd = tmp / "wineport"
wd.mkdir()
(wd / "dxvk.tar.gz").write_bytes(b"a" * 100)
(wd / "jdk17.tar.gz").write_bytes(b"b" * 100)
(wd / "keep.zip").write_bytes(b"c" * 100)
with mock.patch.object(commands, "WINE_DIR", wd):
    cands = commands._cleanup_candidates()
    names = sorted(p.name for p in cands)
    check("кандидаты: dxvk+jdk17, keep.zip не тронут", names == ["dxvk.tar.gz", "jdk17.tar.gz"])
files = [wd / "dxvk.tar.gz", wd / "jdk17.tar.gz"]
with mock.patch.object(commands, "_cleanup_candidates", return_value=list(files)), \
     mock.patch("builtins.input", return_value="n"):
    commands.cmd_cleanup()
    check("отмена (n) -> файлы целы", all(p.exists() for p in files))
with mock.patch.object(commands, "_cleanup_candidates", return_value=list(files)), \
     mock.patch("builtins.input", return_value="y"):
    commands.cmd_cleanup()
    check("подтверждение (y) -> удалено", not any(p.exists() for p in files))

print("== 3. пресет лёгких шейдеров ==")
check("LOW_END_SHADERS непустой", len(shaders.LOW_END_SHADERS) >= 3)


def reset_weak():
    if hasattr(shaders._weak_gpu, "_cache"):
        delattr(shaders._weak_gpu, "_cache")


reset_weak()
with mock.patch.object(shaders.shutil, "which", return_value="/usr/bin/vulkaninfo"), \
     mock.patch.object(shaders.subprocess, "run",
                       return_value=subprocess.CompletedProcess([], 0, stdout="deviceName = Intel(R) UHD Graphics 620", stderr="")):
    check("Intel UHD -> weak True", shaders._weak_gpu() is True)
reset_weak()
with mock.patch.object(shaders.shutil, "which", return_value="/usr/bin/vulkaninfo"), \
     mock.patch.object(shaders.subprocess, "run",
                       return_value=subprocess.CompletedProcess([], 0, stdout="deviceName = NVIDIA GeForce GTX 1660", stderr="")):
    check("NVIDIA -> weak False", shaders._weak_gpu() is False)
reset_weak()
with mock.patch.object(shaders.shutil, "which", return_value=None):
    check("нет vulkaninfo -> weak False", shaders._weak_gpu() is False)
reset_weak()

print("== 4. mc-server ==")
srv_wd = tmp / "srvwd"
paper_sha = hashlib.sha256(b"paper").hexdigest()
api_data = {"builds": [{"build": 100, "downloads": {"application": {"name": "paper-1.20.1-100.jar", "sha256": paper_sha}}}]}


def paper_dl(mirrors, d, label, **kw):
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_bytes(b"paper")
    return True


with mock.patch.object(mc, "WINE_DIR", srv_wd), \
     mock.patch("builtins.input", return_value="1.20.1"), \
     mock.patch.object(mc, "_http_get_json", return_value=api_data), \
     mock.patch.object(mc, "download_file", side_effect=paper_dl), \
     mock.patch.object(humod, "verify_sha256", return_value=(True, paper_sha)):
    rc = mc.cmd_mc_server()
    srv = srv_wd / "mc-server"
    check("mc-server -> True", rc is True)
    check("paperclip.jar на месте", (srv / "paperclip.jar").exists())
    check("eula.txt = false", (srv / "eula.txt").read_text().strip() == "eula=false")
    check("start.sh создан", (srv / "start.sh").exists())
with mock.patch.object(mc, "WINE_DIR", tmp / "srvwd2"), \
     mock.patch("builtins.input", return_value="1.20.1"), \
     mock.patch.object(mc, "_http_get_json", side_effect=OSError("net down")):
    check("Paper API сбой -> False", mc.cmd_mc_server() is False)

print("== 5. регистрация команд ==")
for c in ("selfupdate", "cleanup", "mc-server"):
    check(f"EXPECTED_COMMANDS содержит {c}", c in cfg.EXPECTED_COMMANDS)
    check(f"COMMAND_REGISTRY содержит {c}", c in ui.COMMAND_REGISTRY)
check("Ely.by-подсказка в legacy", "Ely.by" in __import__("inspect").getsource(mc.setup_legacy_portable))

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for name in fails:
        print("  FAIL:", name)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ БАТЧА 3 ПРОЙДЕНЫ")
