#!/usr/bin/env python3
"""Не-ASCII «цифры»: REPL/games не падают, Steam AppID не портится.

str.isdigit() истинно для «²», но int("²") бросает ValueError — ввод «²»
ронял process_input и команду games. В вопросе Steam AppID «²» принимался
как номер и попадал в steam_appid.txt — эмулятор получал невалидный appid.
"""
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
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_ud_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import launcher, ui, state, autofix, d3d_detect, goldberg  # noqa: E402

fails = []


def check(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="wi_ud_roots_"))
exe = tmp / "game.exe"
exe.write_bytes(b"MZ")


class FakeProc:
    def __init__(self):
        self.stdout = io.StringIO("")
        self.pid = 4242

    def wait(self, timeout=None):
        raise subprocess.TimeoutExpired(cmd="x", timeout=timeout or 0)

    def poll(self):
        return None


class DummyThread:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


def appid_from_input(input_val):
    """launch() с авто-steamfix: appid 480 + tty -> спрашиваем номер."""
    calls = {}
    buf = io.StringIO()
    with ExitStack() as st:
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
                                           return_value=FakeProc()))
        st.enter_context(mock.patch.object(autofix, "get_fixes",
                                           return_value={"dxvk_off": True}))
        st.enter_context(mock.patch.object(d3d_detect, "detect",
                                           return_value={"ok": True,
                                                         "imports": ["steam_api.dll"]}))
        st.enter_context(mock.patch.object(d3d_detect, "needs_vkd3d", return_value=False))
        st.enter_context(mock.patch.object(state, "USE_GAMESCOPE", False, create=True))
        st.enter_context(mock.patch.object(state, "USE_TTS_NOTIFY", False, create=True))
        st.enter_context(mock.patch.object(state, "USE_MANGOHUD", False, create=True))
        st.enter_context(mock.patch.object(goldberg, "has_emulator", return_value=False))
        st.enter_context(mock.patch.object(goldberg, "detect_appid", return_value="480"))
        st.enter_context(mock.patch.object(goldberg, "install_for_exe",
                                           side_effect=lambda p, appid=None:
                                           calls.update(install=appid) or 2))
        st.enter_context(mock.patch.object(autofix, "set_fix",
                                           side_effect=lambda p, k, v:
                                           calls.update(set_fix=(k, v))))
        fake_stdin = mock.Mock()
        fake_stdin.isatty.return_value = True
        st.enter_context(mock.patch.object(launcher.sys, "stdin", fake_stdin))
        st.enter_context(mock.patch("builtins.input", return_value=input_val))
        with redirect_stdout(buf):
            launcher.launch(exe)
    return calls


print("== 1. process_input: «²» не роняет REPL ==")
with mock.patch.object(launcher, "game_search_roots", return_value=[]):
    try:
        ui.process_input("²", None)
        check("process_input('²') без исключения", True)
    except Exception as e:
        check(f"process_input('²') без исключения (упал: {type(e).__name__})", False)

print("== 2. cmd_games_list: «²» не роняет games ==")
with mock.patch.object(launcher, "scan_games", return_value=[]), \
     mock.patch.object(launcher, "load_history", return_value={"games": []}), \
     mock.patch.object(launcher.gamestate, "running", return_value={}):
    try:
        launcher.cmd_games_list("²")
        check("cmd_games_list('²') без исключения", True)
    except Exception as e:
        check(f"cmd_games_list('²') без исключения (упал: {type(e).__name__})", False)

print("== 3. обычные номера по-прежнему работают ==")
launched = []
with mock.patch.object(launcher, "scan_games", return_value=[exe]), \
     mock.patch.object(launcher, "launch", side_effect=lambda p, **k: launched.append(p)):
    launcher.cmd_games_list("1")
check("games 1 -> запуск", bool(launched) and launched[-1] == exe)
hist = tmp / "hist.exe"
hist.write_bytes(b"MZ")
with mock.patch.object(ui, "load_history",
                       return_value={"games": [{"path": str(hist)}]}), \
     mock.patch.object(ui, "launch", side_effect=lambda p, **k: launched.append(p)):
    ui.process_input("1", None)
check("номер из истории -> запуск", bool(launched) and launched[-1] == hist)

print("== 4. Steam AppID: «²» не принимается, «777» принимается ==")
c = appid_from_input("²")
check("appid не стал «²»", c.get("install") == "480")
check("per-game запомнен валидный appid", c.get("set_fix") == ("steam_appid", "480"))
c2 = appid_from_input("777")
check("обычный appid из ввода работает", c2.get("install") == "777")
check("обычный appid запомнен", c2.get("set_fix") == ("steam_appid", "777"))

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ UNICODE-DIGIT ПРОЙДЕНЫ")
