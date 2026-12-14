#!/usr/bin/env python3
"""Авто-steamfix в launch(): все ветки (эмулятор есть/нет, не скачался,
нет steam-импортов, appid авто/спрос/запомнен, не-tty). Старый test_steamfix
не трогаем — это отдельный файл."""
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
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_sfa_")

from modules import launcher, state, autofix, d3d_detect, goldberg  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="sfa_"))
exe = tmp / "game.exe"
exe.write_bytes(b"MZ")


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


def base(st, imports, fixes=None):
    st.enter_context(mock.patch.object(launcher.gamestate, "register"))
    st.enter_context(mock.patch.object(launcher, "update_history"))
    st.enter_context(mock.patch.object(launcher.gamestate, "running", return_value={}))
    st.enter_context(mock.patch.object(launcher, "load_settings", return_value={}))
    st.enter_context(mock.patch.object(launcher, "ensure_prefix", return_value=True))
    st.enter_context(mock.patch.object(launcher, "get_wine_env",
                                       return_value={"WINEPREFIX": str(tmp / "pref")}))
    st.enter_context(mock.patch.object(launcher, "smooth_env", return_value={}))
    st.enter_context(mock.patch.object(launcher, "pre_launch"))
    st.enter_context(mock.patch.object(launcher, "post_launch"))
    st.enter_context(mock.patch.object(launcher, "start_compositor_blocker"))
    st.enter_context(mock.patch.object(launcher.threading, "Thread", DummyThread))
    st.enter_context(mock.patch.object(launcher.subprocess, "Popen",
                                       return_value=FakeProc(rc=None)))
    st.enter_context(mock.patch.object(autofix, "get_fixes",
                                       return_value=dict(fixes or {"dxvk_off": True})))
    st.enter_context(mock.patch.object(d3d_detect, "detect",
                                       return_value={"ok": True, "imports": imports}))
    st.enter_context(mock.patch.object(d3d_detect, "needs_vkd3d", return_value=False))
    st.enter_context(mock.patch.object(state, "USE_GAMESCOPE", False, create=True))
    st.enter_context(mock.patch.object(state, "USE_TTS_NOTIFY", False, create=True))
    st.enter_context(mock.patch.object(state, "USE_MANGOHUD", False, create=True))


def run_launch(imports, has_emu=False, install_n=2, appid="12345",
               fixes=None, tty=False, input_val="777"):
    buf = io.StringIO()
    calls = {}
    with ExitStack() as st:
        base(st, imports, fixes)
        st.enter_context(mock.patch.object(goldberg, "has_emulator", return_value=has_emu))
        st.enter_context(mock.patch.object(goldberg, "detect_appid",
                                           side_effect=lambda *a, **k: calls.setdefault("detect", 0) or appid))
        st.enter_context(mock.patch.object(goldberg, "install_for_exe",
                                           side_effect=lambda p, appid=None: calls.update(install=appid) or install_n))
        st.enter_context(mock.patch.object(autofix, "set_fix",
                                           side_effect=lambda p, k, v: calls.update(set_fix=(k, v))))
        fake_stdin = mock.Mock()
        fake_stdin.isatty.return_value = tty
        st.enter_context(mock.patch.object(launcher.sys, "stdin", fake_stdin))
        st.enter_context(mock.patch("builtins.input", return_value=input_val))
        with redirect_stdout(buf):
            launcher.launch(exe)
    return buf.getvalue(), calls


print("== 1. нет steam-импортов -> эмулятор не ставится ==")
out, c = run_launch(["d3d11.dll", "dxgi.dll"])
check("install_for_exe не вызван", "install" not in c)

print("== 2. эмулятор уже есть -> ничего не качаем ==")
out, c = run_launch(["steam_api64.dll"], has_emu=True)
check("install_for_exe не вызван (эмулятор есть)", "install" not in c)

print("== 3. steam-импорты, эмулятора нет -> установка, ok ==")
out, c = run_launch(["steam_api.dll"], has_emu=False, install_n=2, appid="12345")
check("install_for_exe вызван", "install" in c)
check("appid авто передан", c.get("install") == "12345")
check("ok-сообщение", "Goldberg установлен" in out)

print("== 4. не скачался (0 DLL) -> launch_problems ==")
out, c = run_launch(["steam_api.dll"], has_emu=False, install_n=0)
check("проблема озвучена", "Goldberg не скачался" in out and "Что не получилось подготовить" in out)

print("== 5. appid 480 + tty -> спросить и запомнить ==")
out, c = run_launch(["steam_api.dll"], appid="480", tty=True, input_val="777")
check("appid из ввода", c.get("install") == "777")
check("запомнен per-game", c.get("set_fix") == ("steam_appid", "777"))

print("== 6. appid уже запомнен -> не спрашиваем, не детектим ==")
out, c = run_launch(["steam_api.dll"], fixes={"dxvk_off": True, "steam_appid": "999"}, tty=True)
check("appid из fixes", c.get("install") == "999")
check("detect_appid не вызван", "detect" not in c)
check("set_fix не вызван", "set_fix" not in c)

print("== 7. 480 + не-tty -> без вопроса, appid 480 ==")
out, c = run_launch(["steam_api.dll"], appid="480", tty=False)
check("appid 480 без ввода", c.get("install") == "480")
check("set_fix не вызван (не спрашивали)", "set_fix" not in c)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ВЕТКИ АВТО-STEAMFIX ПРОЙДЕНЫ")
