#!/usr/bin/env python3
"""Проверки автофикс-модулей: зеркала/selfupdate, HTML-отбраковка, Vulkan-probe,
активация DXVK в реестре, KWin без попапа, честный отчёт, sync_off, netcheck.

Без сети: загрузки/subprocess мокаются. Positive probe проверяется на
stub-библиотеке libvulkan (gcc), если компилятор доступен. Стиль — как в
test_fixes.py (standalone-скрипт, conftest гоняет его subprocess'ом).
"""
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_af_")
os.environ["WI_FAKE_HOME"] = "1"

import modules.config as cfg            # noqa: E402
from modules import download            # noqa: E402
from modules import wine                # noqa: E402
from modules import prefix              # noqa: E402
from modules import smooth              # noqa: E402
from modules import autofix             # noqa: E402
from modules import vulkan_probe as vp  # noqa: E402
from modules import netcheck            # noqa: E402
import modules.ui as ui                 # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="af_"))

print("== 1. Зеркала архива репозитория / selfupdate ==")
m = cfg.make_repo_archive_mirrors("Godlike-Bagheera/wine-installer", "refs/heads/main")
check("архив-зеркала непустые", len(m) > 0)
check("codeload первый", m[0][0] == "codeload.github.com")
check("codeload URL корректный", m[0][1].endswith("/tar.gz/refs/heads/main"))
check("есть gh-прокси", any("ghfast.top" in u for _, u in m))
mg = cfg.make_github_mirrors(
    "https://github.com/Godlike-Bagheera/wine-installer/archive/refs/heads/main.tar.gz")
check("make_github_mirrors(archive) больше НЕ пустой (баг selfupdate)", len(mg) > 0)
mr = cfg.make_github_mirrors("https://github.com/a/b/releases/download/v1/f.zip")
check("release-зеркала = gh_proxies (без изменений)",
      [n for n, _ in mr] == [n for n, _ in cfg.gh_proxies()])
captured = {}


def _dl(mirrors, dest, label, min_size_mb=10, silent=False):
    captured["min"] = min_size_mb
    captured["mirrors"] = list(mirrors)
    return False


with mock.patch.object(download, "download_file", side_effect=_dl):
    from modules import commands
    commands.cmd_selfupdate()
check("selfupdate: min_size_mb=0 (тарбол ~192КБ < 1МБ)", captured.get("min") == 0)
check("selfupdate: зеркала codeload", captured["mirrors"][0][0] == "codeload.github.com")

print("== 2. HTML-заглушки ==")
html = tmp / "stub.tar.gz"
html.write_bytes(b"<!DOCTYPE html><html>proxy block</html>" * 50)
check("HTML под видом .tar.gz распознан", download._looks_html(html))
sh = tmp / "ok.sh"
sh.write_text("#!/bin/sh\necho hi\n")
check("shell-скрипт НЕ считается HTML", not download._looks_html(sh))
realhtml = tmp / "page.html"
realhtml.write_bytes(b"<html>ok</html>")
check(".html не отбраковывается", not download._looks_html(realhtml))
gz = tmp / "real.tar.gz"
gz.write_bytes(b"\x1f\x8b\x08\x00rest")
check("gzip НЕ считается HTML", not download._looks_html(gz))

print("== 3. Vulkan-probe: честный отказ без загрузчика ==")
# Изоляция от системного libvulkan (на CI-раннере он установлен): форсируем
# отказ загрузчика, чтобы тест был детерминированным на любой ОС.
with mock.patch.object(vp.C, "CDLL", side_effect=OSError("libvulkan.so.1: cannot open shared object")):
    res = vp.vulkan_probe(libdirs=[str(tmp / "nolib")])
check("probe возвращает dict", isinstance(res, dict))
check("без загрузчика ok=False", res["ok"] is False)
check("без загрузчика есть error", bool(res["error"]))
lines = vp.format_probe(res)
check("format_probe: строка LOADER НЕТ", any("LOADER: НЕТ" in l for l in lines))
fake = {"gpus": [{"name": "llvmpipe (LLVM 15)", "api": (1, 3, 0)}]}
check("software_vulkan_names ловит llvmpipe", bool(vp.software_vulkan_names(fake)))
check("probe_best_api = (1,3)", vp.probe_best_api(fake) == (1, 3))

print("== 4. Vulkan-probe: positive на stub-библиотеке (gcc) ==")
if shutil.which("gcc"):
    stub_dir = tmp / "stublib"
    stub_dir.mkdir()
    csrc = stub_dir / "stub.c"
    csrc.write_text(r"""
#include <stdint.h>
#include <string.h>
typedef struct { uint32_t s; void* p; const char* an; uint32_t av;
                 const char* en; uint32_t ev; uint32_t api; } AI;
typedef struct { uint32_t s; void* p; uint32_t f; AI* ai; uint32_t lc;
                 void* ll; uint32_t ec; void* el; } CI;
int vkEnumerateInstanceVersion(uint32_t* v){ *v=(1u<<22)|(3u<<12)|289; return 0; }
int vkCreateInstance(CI* ci, void* a, void** inst){ *inst=(void*)0x1234; return 0; }
int vkEnumeratePhysicalDevices(void* i, uint32_t* n, void** d){
    if(!d){ *n=1; return 0; } d[0]=(void*)0x5678; return 0; }
void vkGetPhysicalDeviceProperties(void* dev, void* props){
    uint32_t* p=(uint32_t*)props; p[0]=(1u<<22)|(3u<<12)|289; p[2]=0x10de; p[4]=2;
    strcpy((char*)props+20, "NVIDIA GeForce GTX 1660 (stub)"); }
void vkDestroyInstance(void* i, void* a){}
""")
    so = stub_dir / "libvulkan.so.1"
    rc = subprocess.run(["gcc", "-shared", "-fPIC", "-o", str(so), str(csrc)],
                        capture_output=True).returncode
    if rc == 0 and so.exists():
        pres = vp.vulkan_probe(libdirs=[str(stub_dir)])
        check("stub: loader найден", bool(pres["loader"]))
        check("stub: ok=True", pres["ok"] is True)
        check("stub: instance API 1.3.289", pres["instance_api"] == (1, 3, 289))
        check("stub: 1 GPU", len(pres["gpus"]) == 1)
        check("stub: имя GPU прочитано", "GTX 1660" in pres["gpus"][0]["name"])
        check("stub: apiVersion GPU 1.3", pres["gpus"][0]["api"][:2] == (1, 3))
        check("stub: vendor NVIDIA 0x10de", pres["gpus"][0]["vendor"] == 0x10de)
    else:
        print("  OK  (gcc не собрал stub — пропуск positive-проверки)")
else:
    print("  OK  (gcc отсутствует — пропуск positive-проверки)")

print("== 5. DXVK: активация в реестре + честная проверка ==")
reg_out = ("HKEY_CURRENT_USER\\Software\\Wine\\DllOverrides\n"
           "    d3d11    REG_SZ    native\n"
           "    dxgi    REG_SZ    native\n")
fake_wine = tmp / "wine.AppImage"
fake_wine.write_bytes(b"#!/bin/sh\n")
fake_wine.chmod(0o755)
pref = tmp / "prefix"
(pref / "drive_c" / "windows" / "system32").mkdir(parents=True)
(pref / "drive_c" / "windows" / "syswow64").mkdir(parents=True)
dxvk_dir = tmp / "dxvk"
(dxvk_dir / "x64").mkdir(parents=True)
(dxvk_dir / "x32").mkdir(parents=True)
(dxvk_dir / "x64" / "d3d11.dll").write_bytes(b"DXVK" + b"x" * 300000)
(dxvk_dir / "x64" / "dxgi.dll").write_bytes(b"DXVK" + b"x" * 300000)
(dxvk_dir / "x32" / "d3d9.dll").write_bytes(b"DXVK" + b"x" * 300000)


def _reg_run(cmd, **kw):
    if "query" in cmd:
        return subprocess.CompletedProcess(cmd, 0, stdout=reg_out, stderr="")
    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")


with mock.patch.object(wine, "WINE_BIN", fake_wine), \
     mock.patch.object(wine.subprocess, "run", side_effect=_reg_run):
    check("dxvk_registry_active: reg query подтверждает", wine.dxvk_registry_active(pref, fake_wine))
with mock.patch.object(wine, "WINE_BIN", fake_wine), \
     mock.patch.object(wine.subprocess, "run", side_effect=_reg_run) as mr:
    wine._dxvk_registry_activate(pref, fake_wine)
    calls = [c.args[0] for c in mr.call_args_list]
    check("reg add вызван для d3d11", any("add" in c and "d3d11" in c for c in calls))
    check("reg add вызван для dxgi", any("add" in c and "dxgi" in c for c in calls))
    check("reg add пишет DllOverrides=native",
          any("DllOverrides" in " ".join(c) and "native" in c for c in calls))
with mock.patch.object(wine, "WINE_BIN", fake_wine), \
     mock.patch.object(wine.subprocess, "run",
                       return_value=subprocess.CompletedProcess([], 0, stdout="пусто", stderr="")):
    check("dxvk_registry_active: без native -> False", not wine.dxvk_registry_active(pref, fake_wine))
orig_pp = prefix.get_prefix_path
prefix.get_prefix_path = lambda exe_path=None: pref
try:
    with mock.patch.object(wine, "WINE_BIN", fake_wine), \
         mock.patch.object(wine, "DXVK_DIR", dxvk_dir), \
         mock.patch.object(wine.subprocess, "run", side_effect=_reg_run):
        check("install_dxvk_to_wine -> True (реестр подтверждён)",
              wine.install_dxvk_to_wine() is True)
        check("DLL скопирована в system32", (pref / "drive_c" / "windows" / "system32" / "d3d11.dll").exists())
        check("маркер записан", (pref / ".dxvk_installed").exists())
    (pref / ".dxvk_installed").unlink()
    with mock.patch.object(wine, "WINE_BIN", fake_wine), \
         mock.patch.object(wine, "DXVK_DIR", dxvk_dir), \
         mock.patch.object(wine.subprocess, "run",
                           return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")):
        check("install: реестр не подтверждён -> False", wine.install_dxvk_to_wine() is False)
finally:
    prefix.get_prefix_path = orig_pp
check("smooth.dxvk_active: файлы (wine нет) -> True", smooth.dxvk_active(pref, tmp / "no-wine"))
with mock.patch.object(wine.subprocess, "run",
                       return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")):
    check("smooth.dxvk_active: wine есть, реестр пуст -> False",
          not smooth.dxvk_active(pref, fake_wine))

print("== 6. KWin: нет глобального suspend, точечная блокировка ==")
src = (ROOT / "modules" / "smooth.py").read_text(encoding="utf-8")
check("в smooth.py нет Compositing.suspend", "Compositing.suspend" not in src)
check("есть compositor_prepare", hasattr(smooth, "compositor_prepare"))
check("есть compositor_block_window", hasattr(smooth, "compositor_block_window"))
check("есть start_compositor_blocker", hasattr(smooth, "start_compositor_blocker"))
calls = []
with mock.patch.object(smooth, "detect_compositor", return_value="kde"), \
     mock.patch.object(smooth, "_kwin_running", return_value=True), \
     mock.patch.object(smooth, "compositor_prepare", side_effect=lambda: calls.append("prepare")), \
     mock.patch.object(smooth, "_run", side_effect=lambda c, timeout=8: (calls.append(c), (0, ""))[1]):
    smooth._comp_state.update(kind="", depth=0)
    smooth.pre_launch()
    check("KWin pre_launch -> compositor_prepare (не suspend)", "prepare" in calls)
    check("KWin: никаких qdbus suspend в вызовах",
          not any("suspend" in " ".join(c) for c in calls if isinstance(c, list)))
    smooth.post_launch()
calls2 = []
with mock.patch.object(smooth, "detect_compositor", return_value="mate"), \
     mock.patch.object(smooth, "_run", side_effect=lambda c, timeout=8: (calls2.append(c), (0, ""))[1]):
    smooth._comp_state.update(kind="", depth=0)
    smooth.pre_launch()
    check("MATE: композитор гасится (false)", any("false" in c for c in calls2[-1]))
    smooth.post_launch()
    check("MATE: композитор возвращён (true)", any("true" in c for c in calls2[-1]))

print("== 7. Честный отчёт: без литералов True/False ==")
st = smooth.collect()
buf = io.StringIO()
with redirect_stdout(buf):
    smooth.print_report(st)
out = buf.getvalue()
check("print_report: нет 'файлы True'", "файлы True" not in out)
check("print_report: нет литерала True/False", not re.search(r"\b(True|False)\b", out))
check("print_report: DXVK файлы да/нет", "файлы да" in out or "файлы нет" in out)

print("== 8. autofix sync_off ==")
log = tmp / "game.log"
log.write_text("err: esync: failed to create eventfd\n", encoding="utf-8")
plan = autofix.plan_from_log(log)
check("esync fail -> sync_off", plan.get("sync_off") is True)
check("_has_fixes(sync_off)", autofix._has_fixes(plan))

print("== 9. netcheck зарегистрирован ==")
check("netcheck в EXPECTED_COMMANDS", "netcheck" in cfg.EXPECTED_COMMANDS)
check("netcheck в COMMAND_REGISTRY", "netcheck" in ui.COMMAND_REGISTRY)
check("сеть -> netcheck алиас", ui.COMMAND_REGISTRY.get("сеть") is not None)
with mock.patch.object(netcheck, "_probe", return_value=(True, 0.1, "HTTP 200")), \
     mock.patch.object(netcheck, "remember_mirror_speed", lambda *a: None):
    buf = io.StringIO()
    with redirect_stdout(buf):
        netcheck.cmd_netcheck()
    check("netcheck печатает OK", "OK" in buf.getvalue())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ АВТОФИКС-МОДУЛЕЙ ПРОЙДЕНЫ")
