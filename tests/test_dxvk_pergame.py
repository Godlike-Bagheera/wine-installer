#!/usr/bin/env python3
"""Per-game DXVK legacy: отдельный кэш 1.10.3, установка в префикс конкретной
игры без переключения глобальной ветки; launcher уважает dxvk_legacy из
gamefixes; REPL-команда «dxvk legacy|modern|auto» доходит до cmd_dxvk;
синонимы с пробелами («остановить игру X»); реальный vulkan-probe без моков
(консистентность) + парсинг настоящего вывода vulkaninfo-заглушки."""
import io
import os
import subprocess
import sys
import tempfile
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_pergame_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import autofix, launcher, prefix, state, winetricks  # noqa: E402
from modules import wine as wine_mod  # noqa: E402
from modules import net, config as cfg, download as dl, settings, ui  # noqa: E402
from modules import d3d_detect, gamescope  # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="pergame_"))


def make_exe(name):
    p = tmp / name
    p.write_bytes(b"MZ")
    return p


print("== 1. download_dxvk(legacy=True): отдельный кэш, глобальная ветка цела ==")
calls = []


def fake_download(mirrors, dest, label, **kw):
    calls.append((label, Path(dest).name))
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    Path(dest).write_bytes(b"fake-archive")
    return True


def fake_extract(archive, dest_dir):
    ver = calls[-1][0].split()[-1].lstrip("v")
    d = Path(dest_dir) / f"dxvk-{ver}"
    (d / "x64").mkdir(parents=True, exist_ok=True)
    (d / "x64" / "d3d11.dll").write_bytes(b"DLL" + ver.encode())
    if ver.startswith("1.10"):
        (d / "setup_dxvk.sh").write_text("#!/bin/sh\n")
    decoy = Path(dest_dir) / "dxvk-9.9.9"
    (decoy / "x64").mkdir(parents=True, exist_ok=True)


with mock.patch.object(prefix, "vulkan_api_version", return_value=(1, 2)), \
     mock.patch.object(prefix, "dxvk_legacy_needed", return_value=False), \
     mock.patch.object(wine_mod, "download_file", side_effect=fake_download), \
     mock.patch.object(net, "safe_extract_tar", side_effect=fake_extract), \
     mock.patch.object(cfg, "sha256_for", return_value=None), \
     mock.patch.object(dl, "github_asset_sha256", return_value=None), \
     redirect_stdout(io.StringIO()):
    ok1 = wine_mod.download_dxvk(silent=True, legacy=True)
    ok2 = wine_mod.download_dxvk(silent=True, legacy=True)
check("legacy скачался", ok1 is True)
check("кэш legacy создан (x64)", (cfg.DXVK_LEGACY_DIR / "x64").exists())
check("ветка именно 1.10.3 (setup_dxvk.sh на месте)", (cfg.DXVK_LEGACY_DIR / "setup_dxvk.sh").exists())
check("глобальный DXVK_DIR НЕ создан", not cfg.DXVK_DIR.exists())
check("запрос был только legacy-версии", calls and all("1.10.3" in c[0] for c in calls))
check("отдельный архив dxvk-legacy.tar.gz", calls and calls[0][1] == "dxvk-legacy.tar.gz")
check("повтор — из кэша, без скачивания", ok2 is True and len(calls) == 1)
check("decoy-каталог не съеден", (cfg.WINE_DIR / "dxvk-9.9.9").exists())
check("настройка dxvk_legacy НЕ тронута", "dxvk_legacy" not in settings.load_settings())
with mock.patch.object(prefix, "vulkan_api_version", return_value=(1, 2)), \
     mock.patch.object(prefix, "dxvk_legacy_needed", return_value=False), \
     mock.patch.object(wine_mod, "download_file", side_effect=fake_download), \
     mock.patch.object(net, "safe_extract_tar", side_effect=fake_extract), \
     mock.patch.object(cfg, "sha256_for", return_value=None), \
     mock.patch.object(dl, "github_asset_sha256", return_value=None), \
     redirect_stdout(io.StringIO()):
    okm = wine_mod.download_dxvk(silent=True)
check("обычный download_dxvk() всё ещё качает modern в DXVK_DIR",
      okm is True and (cfg.DXVK_DIR / "x64").exists() and "2.4.1" in calls[-1][0])
check("legacy-кэш не перетёрт modern-загрузкой", (cfg.DXVK_LEGACY_DIR / "setup_dxvk.sh").exists())

print("== 2. install: legacy в префикс игры, modern в дефолтный — сосуществуют ==")
for cache, tag in ((cfg.DXVK_LEGACY_DIR, b"LEGACY"), (cfg.DXVK_DIR, b"MODERN")):
    (cache / "x32").mkdir(parents=True, exist_ok=True)
    (cache / "x64" / "d3d11.dll").write_bytes(tag + b"64")
    (cache / "x32" / "d3d11.dll").write_bytes(tag + b"32")
exe_g = make_exe("legacygame.exe")
with mock.patch.object(state, "USE_PER_GAME_PREFIX", True, create=True):
    pref_g = prefix.get_prefix_path(exe_g)
    pref_d = prefix.get_prefix_path(None)
    for pref in (pref_g, pref_d):
        (pref / "drive_c" / "windows" / "system32").mkdir(parents=True, exist_ok=True)
        (pref / "drive_c" / "windows" / "syswow64").mkdir(parents=True, exist_ok=True)
    with redirect_stdout(io.StringIO()):
        r1 = wine_mod.install_dxvk_to_wine(exe_path=exe_g, legacy=True)
        r2 = wine_mod.install_dxvk_to_wine(exe_path=None)
        r3 = wine_mod.install_dxvk_to_wine(exe_path=exe_g, legacy=True)
    s32g = pref_g / "drive_c" / "windows" / "system32" / "d3d11.dll"
    swwg = pref_g / "drive_c" / "windows" / "syswow64" / "d3d11.dll"
    s32d = pref_d / "drive_c" / "windows" / "system32" / "d3d11.dll"
    check("legacy-установка в игру успешна", r1 is True and r3 is True)
    check("в игре legacy DLL (x64+x32)", s32g.read_bytes() == b"LEGACY64" and swwg.read_bytes() == b"LEGACY32")
    check("в дефолтном префиксе modern DLL", r2 is True and s32d.read_bytes() == b"MODERN64")
    check("игра не испорчена чужой установкой", s32g.read_bytes() == b"LEGACY64")
    mg = (pref_g / ".dxvk_installed").read_text().strip()
    md = (pref_d / ".dxvk_installed").read_text().strip()
    check("маркер игры = legacy-кэш:legacy", mg == f"{cfg.DXVK_LEGACY_DIR}:legacy")
    check("маркер дефолта = modern-кэш:modern", md == f"{cfg.DXVK_DIR}:modern")
    with redirect_stdout(io.StringIO()):
        r4 = wine_mod.install_dxvk_to_wine(exe_path=exe_g, legacy=False)
    check("пер-game переключение обратно на modern работает",
          r4 is True and s32g.read_bytes() == b"MODERN64"
          and (pref_g / ".dxvk_installed").read_text().strip() == f"{cfg.DXVK_DIR}:modern")
    bak = cfg.WINE_DIR / "dxvk-modern-bak"
    cfg.DXVK_DIR.rename(bak)
    try:
        with mock.patch.object(prefix, "vulkan_ok", return_value=True):
            env = prefix.get_wine_env(use_dxvk=True, exe_path=exe_g)
        check("env-оверрайды есть при только-legacy кэше", "WINEDLLOVERRIDES" in env)
    finally:
        bak.rename(cfg.DXVK_DIR)

print("== 3. launcher: per-game dxvk_legacy из gamefixes ==")


class FakeProc:
    def __init__(self, rc=None):
        self.stdout = io.StringIO("")
        self._rc = rc
        self.pid = 4242

    def wait(self, timeout=None):
        if self._rc is None:
            raise subprocess.TimeoutExpired(cmd="x", timeout=timeout or 0)
        return self._rc

    def poll(self):
        return self._rc


class DummyThread:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


prefL = tmp / "prefL"
(prefL / "drive_c" / "windows" / "system32").mkdir(parents=True, exist_ok=True)


def run_launch(fixes):
    st = ExitStack()
    st.enter_context(mock.patch.object(launcher.gamestate, "register"))
    st.enter_context(mock.patch.object(launcher, "update_history"))
    st.enter_context(mock.patch.object(launcher.gamestate, "running", return_value={}))
    st.enter_context(mock.patch.object(launcher, "load_settings", return_value={}))
    st.enter_context(mock.patch.object(launcher, "ensure_prefix", return_value=True))
    st.enter_context(mock.patch.object(launcher, "get_wine_env",
                                       return_value={"WINEPREFIX": str(prefL)}))
    st.enter_context(mock.patch.object(launcher, "smooth_env", return_value={}))
    st.enter_context(mock.patch.object(launcher, "pre_launch"))
    st.enter_context(mock.patch.object(launcher, "post_launch"))
    st.enter_context(mock.patch.object(launcher, "start_compositor_blocker"))
    st.enter_context(mock.patch.object(launcher.threading, "Thread", DummyThread))
    st.enter_context(mock.patch.object(autofix, "get_fixes", return_value=fixes))
    st.enter_context(mock.patch.object(d3d_detect, "detect",
                                       return_value={"ok": True, "imports": []}))
    st.enter_context(mock.patch.object(d3d_detect, "needs_vkd3d", return_value=False))
    st.enter_context(mock.patch.object(state, "USE_GAMESCOPE", False, create=True))
    st.enter_context(mock.patch.object(state, "USE_TTS_NOTIFY", False, create=True))
    dd = st.enter_context(mock.patch.object(wine_mod, "download_dxvk", return_value=True))
    ins = st.enter_context(mock.patch.object(launcher, "install_dxvk_to_wine", return_value=True))
    st.enter_context(mock.patch.object(launcher.subprocess, "Popen", return_value=FakeProc()))
    buf = io.StringIO()
    with st, redirect_stdout(buf):
        launcher.launch(make_exe("lg.exe"))
    return dd, ins, buf.getvalue()


dd, ins, out = run_launch({"dxvk_legacy": True})
check("launcher качает legacy (silent, legacy=True)",
      dd.called and dd.call_args.kwargs.get("legacy") is True
      and dd.call_args.kwargs.get("silent") is True)
check("launcher ставит legacy в префикс игры",
      ins.called and ins.call_args.kwargs.get("legacy") is True)
check("строка про legacy показана", "DXVK legacy 1.10.3 для этой игры" in out)
dd, ins, out = run_launch({})
# DXVK_DIR к этому моменту уже есть (секция 1) — launcher берёт его из кэша:
# скачивание не нужно, установка идёт ОБЫЧНЫМ путём, без legacy.
check("без флага — обычный путь (legacy не зван)",
      (not dd.called or dd.call_args.kwargs.get("legacy") is None)
      and ins.called and ins.call_args.kwargs.get("legacy") is None)
dd, ins, out = run_launch({"dxvk_off": True, "dxvk_legacy": True})
check("dxvk_off важнее legacy: ничего не качается", not dd.called and not ins.called)
check("показано отключение DXVK", "DXVK отключён для этой игры" in out)

print("== 4. REPL: «dxvk legacy» доходит до cmd_dxvk; синонимы с пробелами ==")
h, a = ui.resolve_command("dxvk legacy")
check("resolve: dxvk legacy -> handler+arg", h is ui._cmd_dxvk and a == "legacy")
h, a = ui.resolve_command("dxvk")
check("resolve: просто dxvk", h is ui._cmd_dxvk and a == "")
h, a = ui.resolve_command("dxvk auto")
check("resolve: dxvk auto", h is ui._cmd_dxvk and a == "auto")
got = []
with mock.patch.object(wine_mod, "cmd_dxvk", side_effect=lambda arg="": got.append(arg)):
    last, cont = ui.process_input("dxvk legacy", None)
    last, cont2 = ui.process_input("dxvk", None)
check("process_input: cmd_dxvk получил legacy", cont and got and got[0] == "legacy")
check("process_input: просто dxvk -> пустой аргумент", cont2 and got[1] == "")
got2 = {}
with mock.patch.object(ui, "cmd_stopgame", side_effect=lambda arg="": got2.update(stop=arg)), \
     mock.patch.object(ui, "cmd_waitgame", side_effect=lambda arg="": got2.update(wait=arg)):
    ui.process_input("остановить игру mine", None)
    ui.process_input("стопигра mine", None)
    ui.process_input("ждать игру g2", None)
check("«остановить игру mine» -> stopgame(mine)", got2.get("stop") == "mine")
check("«стопигра mine» не сломан", got2.get("stop") == "mine")
check("«ждать игру g2» -> waitgame(g2)", got2.get("wait") == "g2")

print("== 5. РЕАЛЬНЫЙ vulkan-probe (без моков): консистентность плана ==")
v_real = prefix.vulkan_api_version()
print(f"  [факт] vulkan_api_version() на этой машине: {v_real}")
p = tmp / "vk.log"
p.write_text("err:vulkan: vkCreateInstance failed: VK_ERROR_INCOMPATIBLE_DRIVER\n", encoding="utf-8")
plan_real = autofix.plan_from_log(p)
if v_real is not None and (1, 1) <= v_real < (1, 3):
    check("реальный Vulkan 1.1/1.2 -> legacy", plan_real["dxvk_legacy"] and not plan_real["dxvk_off"])
else:
    check("реальный Vulkan None/1.0/1.3+ -> dxvk_off", plan_real["dxvk_off"] and not plan_real["dxvk_legacy"])


def reset_probe_cache():
    for fn in (prefix.vulkan_ok, prefix.vulkan_api_version):
        for attr in ("_cache", "_summary", "_probe_done", "_probe_api"):
            if hasattr(fn, attr):
                delattr(fn, attr)


print("== 6. Настоящий subprocess-парсинг: vulkaninfo-заглушка в PATH ==")
stub_dir = tmp / "stubbin"
stub_dir.mkdir()
stub = stub_dir / "vulkaninfo"
old_path = os.environ["PATH"]


def write_stub(api, rc=0):
    stub.write_text("#!/bin/sh\n"
                    f"echo 'Vulkan Instance Version: {api}'\n"
                    "echo 'GPU0:'\n"
                    f"echo '    apiVersion = {api}'\n"
                    "echo '    deviceName = llvmpipe (LLVM 15.0.7)'\n"
                    f"exit {rc}\n")
    stub.chmod(0o755)


try:
    os.environ["PATH"] = str(stub_dir) + os.pathsep + old_path
    write_stub("1.2.162")
    reset_probe_cache()
    v = prefix.vulkan_api_version()
    check("vulkaninfo 1.2 распарсен БЕЗ моков", v == (1, 2))
    plan = autofix.plan_from_log(p)
    check("план на реальном парсинге -> legacy", plan["dxvk_legacy"] and not plan["dxvk_off"])
    write_stub("1.1.3")
    reset_probe_cache()
    v = prefix.vulkan_api_version()
    check("vulkaninfo 1.1 распарсен БЕЗ моков", v == (1, 1))
    write_stub("1.3.280")
    reset_probe_cache()
    v = prefix.vulkan_api_version()
    check("vulkaninfo 1.3 -> modern (dxvk_off при ошибке)", v == (1, 3))
    plan = autofix.plan_from_log(p)
    check("1.3 -> не legacy", plan["dxvk_off"] and not plan["dxvk_legacy"])
finally:
    os.environ["PATH"] = old_path
    reset_probe_cache()

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ PER-GAME DXVK / REPL / VULKAN-PROBE ПРОЙДЕНЫ")
