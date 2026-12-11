#!/usr/bin/env python3
"""Автофикс v2: Unity swapchain-хвост, steamfix-подсказки, новые DLL-правила,
DXVK legacy при Vulkan 1.1/1.2, Unity Player.log, печать плана + анти-цикл
(персистентный autofix_tries, максимум 3 попытки на игру). Сеть замокана."""
import io
import json
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_afv2_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import autofix, prefix, winetricks, launcher  # noqa: E402
from modules import wine as wine_mod  # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="afv2_"))


def plan_for(text):
    p = tmp / "crash.log"
    p.write_text(text, encoding="utf-8")
    return autofix.plan_from_log(p)


def make_exe(name):
    p = tmp / name
    p.write_bytes(b"MZ")
    return p


print("== 1. Unity-краш после swapchain ==")
crash_lines = (["Initialize engine version: 2021.3.1f1",
                "GfxDevice: creating device client; threaded=1",
                "d3d11: CreateDevice OK"]
               + [f"warn: DXGI: CreateDXGIFactory2 stub {i}" for i in range(6)]
               + ["warn: DXGI: Failed to create swapchain: DXGI_ERROR_DEVICE_REMOVED",
                  "warn: D3D11: CreateSwapChain failed",
                  "warn: DXGI: swapchain teardown"])
crash_text = "\n".join(crash_lines)
healthy_text = "info: DXGI: CreateSwapChain OK\n" + "\n".join(f"frame {i} rendered" for i in range(40))
check("swapchain в хвосте -> True", autofix.unity_swapchain_crash(crash_text) is True)
check("healthy (swapchain в начале + 40 строк) -> False",
      autofix.unity_swapchain_crash(healthy_text) is False)
check("без swapchain -> False", autofix.unity_swapchain_crash("all fine\nframe 1\n") is False)
check("пустой текст -> False", autofix.unity_swapchain_crash("") is False)
check("граница: swapchain + 14 строк -> True",
      autofix.unity_swapchain_crash("swapchain created\n" + "\n".join(f"l{i}" for i in range(14))) is True)
check("граница: swapchain + 15 строк -> False",
      autofix.unity_swapchain_crash("swapchain created\n" + "\n".join(f"l{i}" for i in range(15))) is False)
pl = plan_for(crash_text)
check("Unity-краш -> d3dcompiler_47", "d3dcompiler_47" in pl["verbs"])
check("Unity-краш -> vcrun2019", "vcrun2019" in pl["verbs"])
check("Unity-краш -> _has_fixes", autofix._has_fixes(pl))
plh = plan_for(healthy_text)
check("healthy -> без Unity-verbs", not plh["verbs"] and not autofix._has_fixes(plh))

print("== 2. steam_api -> подсказка steamfix, не авто-фикс ==")
pl = plan_for("err:module:import_dll Library steam_api64.dll (which is needed) not found")
check("hints непустые", bool(pl["hints"]))
check("подсказка про steamfix", any("steamfix" in h for h in pl["hints"]))
check("hints НЕ авто-применяются (_has_fixes False)", not autofix._has_fixes(pl))
check("verbs пустые (не тупик, но и не рестарт)", not pl["verbs"])
pl = plan_for("err:module:import_dll Library steam_api.dll not found")
check("steam_api.dll (32 бита) тоже ловится", any("steamfix" in h for h in pl["hints"]))
pl = plan_for("Loaded steam_api64.dll at 0x7fff0000\nGame running fine")
check("успешная загрузка steam_api -> без подсказки", not pl["hints"])
exe_hint = make_exe("hintgame.exe")
log = tmp / "hint.log"
log.write_text("err:module:import_dll Library steam_api64.dll not found\n", encoding="utf-8")
buf = io.StringIO()
autofix._retried.clear()
with mock.patch.object(launcher, "launch") as la, \
     mock.patch.object(prefix, "get_prefix_path", lambda exe_path=None: tmp / "no_pref"), \
     redirect_stdout(buf):
    r = autofix.try_autofix(exe_hint, log)
check("hints-only: перезапуска НЕТ", r is False and not la.called)
check("подсказка напечатана", "steamfix" in buf.getvalue())
check("счётчик не растёт от подсказки", autofix._tries_count(exe_hint) == 0)

print("== 3. Новые DLL-правила ==")
for dll, verb in [("xinput1_3.dll", "xinput"), ("xinput1_4.dll", "xinput"),
                  ("xinput9_1_0.dll", "xinput"), ("concrt140.dll", "vcrun2019"),
                  ("vcomp140.dll", "vcrun2019"), ("vcruntime140_1.dll", "vcrun2019"),
                  ("x3daudio1_7.dll", "xact")]:
    pl = plan_for(f"err:module:import_dll Library {dll} not found")
    check(f"{dll} -> {verb}", verb in pl["verbs"])
pl = plan_for("xaudio2_7.dll missing\nx3daudio1_7.dll missing\n")
check("xact без дублей", pl["verbs"].count("xact") == 1)
pl = plan_for("msvcp140.dll missing\nconcrt140.dll missing\nvcomp140.dll missing\nvcruntime140_1.dll missing\n")
check("vcrun2019 без дублей", pl["verbs"].count("vcrun2019") == 1)
pl = plan_for("xinput1_3.dll missing\nxinput1_4.dll missing\nxinput9_1_0.dll missing\n")
check("xinput без дублей", pl["verbs"].count("xinput") == 1)
pl = plan_for("d3dcompiler_47.dll missing\nmsvcp140.dll missing\n")
check("старые правила живы (43+47)", "d3dcompiler_43" in pl["verbs"] and "d3dcompiler_47" in pl["verbs"])
check("старые правила живы (vcrun2019)", pl["verbs"].count("vcrun2019") == 1)

print("== 4. DXVK legacy при живом Vulkan 1.1/1.2 ==")
vk_text = "err:vulkan: vkCreateInstance failed: VK_ERROR_INCOMPATIBLE_DRIVER"
for ver, want_legacy in [((1, 1), True), ((1, 2), True), (None, False), ((1, 0), False), ((1, 3), False)]:
    with mock.patch.object(prefix, "vulkan_api_version", return_value=ver):
        pl = plan_for(vk_text)
    check(f"Vulkan {ver}: legacy={want_legacy}",
          pl["dxvk_legacy"] is want_legacy and pl["dxvk_off"] is (not want_legacy))
with mock.patch.object(prefix, "vulkan_api_version", return_value=(1, 2)):
    pl = plan_for("err:vulkan: no suitable vulkan physical device found")
check("no suitable vulkan + 1.2 -> legacy", pl["dxvk_legacy"] is True and pl["dxvk_off"] is False)
check("_has_fixes(legacy-only)", autofix._has_fixes(
    {"verbs": [], "dxvk_off": False, "wine_alt": False, "sync_off": False, "dxvk_legacy": True}))
exe_leg = make_exe("leggame.exe")
legacy_plan = {"verbs": [], "dxvk_off": False, "wine_alt": False, "sync_off": False,
               "dxvk_legacy": True, "hints": []}
with mock.patch.object(wine_mod, "download_dxvk", return_value=True) as dd, \
     mock.patch.object(wine_mod, "cmd_dxvk") as cd, \
     mock.patch.object(winetricks, "download_winetricks") as dw, \
     redirect_stdout(io.StringIO()):
    ok_apply = autofix.apply_plan(exe_leg, legacy_plan)
check("apply_plan(legacy) -> True", ok_apply is True)
check("legacy качается per-game (legacy=True)",
      dd.call_count == 1 and dd.call_args.kwargs.get("legacy") is True)
check("глобальная ветка НЕ переключается (cmd_dxvk не зван)", not cd.called)
check("winetricks не трогали (verbs пуст)", not dw.called)
check("dxvk_legacy сохранён per-exe", autofix.get_fixes(exe_leg).get("dxvk_legacy") is True)
check("dxvk_off не включён", not autofix.get_fixes(exe_leg).get("dxvk_off"))
exe_off = make_exe("offgame.exe")
with mock.patch.object(wine_mod, "cmd_dxvk") as cd, \
     mock.patch.object(wine_mod, "download_dxvk") as dd, redirect_stdout(io.StringIO()):
    autofix.apply_plan(exe_off, {"verbs": [], "dxvk_off": True, "wine_alt": False,
                                 "sync_off": False, "dxvk_legacy": False, "hints": []})
check("dxvk_off: cmd_dxvk НЕ вызывается", not cd.called)
check("dxvk_off: legacy-кэш НЕ качается", not dd.called)
check("dxvk_off сохранён", autofix.get_fixes(exe_off).get("dxvk_off") is True)

print("== 5. Unity Player.log: свежий + подмешивание verbs ==")
pref = tmp / "pref"
base = pref / "drive_c" / "users" / "steamuser" / "AppData" / "LocalLow"
old_log = base / "OldCo" / "OldGame" / "Player.log"
new_log = base / "DefaultCompany" / "MyGame" / "Player.log"
old_log.parent.mkdir(parents=True)
new_log.parent.mkdir(parents=True)
old_log.write_text("d3dx9_43.dll missing\n", encoding="utf-8")
new_log.write_text("err:module:import_dll Library msvcp140.dll not found\n"
                   "err:module:import_dll Library steam_api64.dll not found\n", encoding="utf-8")
os.utime(old_log, (1000000, 1000000))
os.utime(new_log, (2000000, 2000000))
with mock.patch.object(prefix, "get_prefix_path", lambda exe_path=None: pref):
    found = autofix.unity_player_log(make_exe("unity.exe"))
check("найден свежий Player.log", found == new_log)
with mock.patch.object(prefix, "get_prefix_path", lambda exe_path=None: tmp / "empty_pref"):
    check("нет Player.log -> None", autofix.unity_player_log(make_exe("nouser.exe")) is None)
exe_u = make_exe("unitygame.exe")
wine_log = tmp / "wine_u.log"
wine_log.write_text("err: esync: failed to create eventfd\n", encoding="utf-8")
installs = []
buf = io.StringIO()
autofix._retried.clear()
with mock.patch.object(prefix, "get_prefix_path", lambda exe_path=None: pref), \
     mock.patch.object(winetricks, "download_winetricks", return_value=True), \
     mock.patch.object(winetricks, "install_via_winetricks",
                       side_effect=lambda pkgs, already, exe_path=None: installs.append(list(pkgs))), \
     mock.patch.object(launcher, "launch") as la, \
     redirect_stdout(buf):
    r = autofix.try_autofix(exe_u, wine_log)
out = buf.getvalue()
check("перезапуск состоялся", r is True and la.call_count == 1)
fx = autofix.get_fixes(exe_u)
check("verbs из Player.log подмешаны", "vcrun2019" in fx.get("verbs", []))
check("winetricks получил vcrun2019", installs and "vcrun2019" in installs[0])
check("sync_off из основного лога сохранён", fx.get("sync_off") is True)
check("подсказка с путём Player.log", str(new_log) in out)
check("подсказка steamfix из Player.log", "steamfix" in out)

print("== 6. Печать плана + персистентный анти-цикл ==")
exe_c = make_exe("loopgame.exe")
log_c = tmp / "loop.log"
log_c.write_text("err:module:import_dll Library d3dx9_43.dll not found\n", encoding="utf-8")
buf = io.StringIO()
autofix._retried.clear()
with mock.patch.object(prefix, "get_prefix_path", lambda exe_path=None: tmp / "no_pref"), \
     mock.patch.object(winetricks, "download_winetricks", return_value=True), \
     mock.patch.object(winetricks, "install_via_winetricks", lambda *a, **k: None), \
     mock.patch.object(launcher, "launch") as la, \
     redirect_stdout(buf):
    r1 = autofix.try_autofix(exe_c, log_c)
    r_same = autofix.try_autofix(exe_c, log_c)   # та же сессия — _retried блокирует
out = buf.getvalue()
check("первая попытка applied", r1 is True and la.call_count == 1)
check("в той же сессии повтора нет (_retried жив)", r_same is False and la.call_count == 1)
check("план напечатан по-русски", "План автофикса" in out and "winetricks" in out and "d3dx9" in out)
check("счётчик = 1", autofix._tries_count(exe_c) == 1)
for i in range(2):   # ещё две «сессии»
    autofix._retried.clear()
    with mock.patch.object(prefix, "get_prefix_path", lambda exe_path=None: tmp / "no_pref"), \
         mock.patch.object(winetricks, "download_winetricks", return_value=True), \
         mock.patch.object(winetricks, "install_via_winetricks", lambda *a, **k: None), \
         mock.patch.object(launcher, "launch") as la, \
         redirect_stdout(io.StringIO()):
        ri = autofix.try_autofix(exe_c, log_c)
    check(f"сессия {i + 2}: применено", ri is True and la.call_count == 1)
check("счётчик = 3", autofix._tries_count(exe_c) == 3)
raw = json.loads(autofix.GAMEFIXES_FILE.read_text(encoding="utf-8"))
check("autofix_tries персистентно в gamefixes.json", raw[str(exe_c)].get("autofix_tries") == 3)
check("verbs не задвоились", raw[str(exe_c)]["verbs"].count("d3dx9") == 1)
autofix._retried.clear()
buf = io.StringIO()
with mock.patch.object(prefix, "get_prefix_path", lambda exe_path=None: tmp / "no_pref"), \
     mock.patch.object(winetricks, "download_winetricks", return_value=True), \
     mock.patch.object(winetricks, "install_via_winetricks", lambda *a, **k: None), \
     mock.patch.object(launcher, "launch") as la, \
     redirect_stdout(buf):
    r4 = autofix.try_autofix(exe_c, log_c)
check("4-я попытка заблокирована", r4 is False and not la.called)
check("написано про ручной разбор", "ручной разбор" in buf.getvalue())
check("счётчик не вырос после блока", autofix._tries_count(exe_c) == 3)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ АВТОФИКС-V2 ПРОЙДЕНЫ")
