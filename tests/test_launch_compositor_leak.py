#!/usr/bin/env python3
"""launch(): сбой ПОСЛЕ pre_launch() обязан вернуть композитор (post_launch).

Баг: pre_launch() увеличивает счётчик глубины и на MATE/XFCE гасит композитор.
Если затем не открылся лог (OSError) или Popen бросил исключение, launch()
делал return БЕЗ post_launch() -> счётчик зависал, композитор оставался
выключенным навсегда (и следующие игры не могли его вернуть, depth!=0).
Фикс: обе ранние ветки зовут post_launch(). RED->GREEN.
"""
import io
import os
import sys
import tempfile
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_comp_")

from modules import launcher, state, smooth  # noqa: E402
from modules import autofix, d3d_detect  # noqa: E402

fails = []


def check(name, cond):
    print(("OK   " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="comp_"))
exe = tmp / "game.exe"
exe.write_bytes(b"MZ")


class DummyThread:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


def base(st):
    st.enter_context(mock.patch.object(launcher.gamestate, "register"))
    st.enter_context(mock.patch.object(launcher, "update_history"))
    st.enter_context(mock.patch.object(launcher.gamestate, "running", return_value={}))
    st.enter_context(mock.patch.object(launcher, "load_settings", return_value={}))
    st.enter_context(mock.patch.object(launcher, "ensure_prefix", return_value=True))
    st.enter_context(mock.patch.object(launcher, "get_wine_env",
                                       return_value={"WINEPREFIX": str(tmp / "pref")}))
    st.enter_context(mock.patch.object(launcher, "smooth_env", return_value={}))
    st.enter_context(mock.patch.object(launcher, "start_compositor_blocker"))
    st.enter_context(mock.patch.object(launcher.threading, "Thread", DummyThread))
    st.enter_context(mock.patch.object(autofix, "get_fixes", return_value={"dxvk_off": True}))
    st.enter_context(mock.patch.object(d3d_detect, "detect",
                                       return_value={"ok": True, "imports": []}))
    st.enter_context(mock.patch.object(d3d_detect, "needs_vkd3d", return_value=False))
    st.enter_context(mock.patch.object(state, "USE_GAMESCOPE", False, create=True))
    st.enter_context(mock.patch.object(state, "USE_TTS_NOTIFY", False, create=True))
    st.enter_context(mock.patch.object(state, "USE_MANGOHUD", False, create=True))
    # реальные pre/post_launch, но без настоящих команд композитора
    st.enter_context(mock.patch.object(smooth, "detect_compositor", return_value="mate"))
    st.enter_context(mock.patch.object(smooth, "_kwin_running", return_value=False))
    st.enter_context(mock.patch.object(smooth, "_run"))


def reset_comp():
    smooth._comp_state["kind"] = ""
    smooth._comp_state["depth"] = 0


print("== 1. Popen бросил исключение -> композитор возвращён ==")
reset_comp()
buf = io.StringIO()
with ExitStack() as st:
    base(st)
    post = st.enter_context(mock.patch.object(launcher, "post_launch",
                                              wraps=smooth.post_launch))
    st.enter_context(mock.patch.object(launcher.subprocess, "Popen",
                                       side_effect=OSError("boom")))
    with redirect_stdout(buf):
        launcher.launch(exe)
check("post_launch вызван при сбое Popen", post.called)
check("счётчик композитора вернулся в 0", smooth._comp_state["depth"] == 0)
check("kind сброшен (композитор возвращён)", smooth._comp_state["kind"] == "")

print("== 2. не открылся лог (OSError) -> композитор возвращён ==")
reset_comp()
log_path = launcher.get_log_path(exe)
real_open = open


def bad_open(file, *a, **k):
    if str(file) == str(log_path):
        raise OSError("no log")
    return real_open(file, *a, **k)


buf = io.StringIO()
with ExitStack() as st:
    base(st)
    post = st.enter_context(mock.patch.object(launcher, "post_launch",
                                              wraps=smooth.post_launch))
    st.enter_context(mock.patch("builtins.open", side_effect=bad_open))
    with redirect_stdout(buf):
        launcher.launch(exe)
check("post_launch вызван при сбое лога", post.called)
check("счётчик композитора 0 (лог)", smooth._comp_state["depth"] == 0)
check("kind сброшен (лог)", smooth._comp_state["kind"] == "")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ КОМПОЗИТОРА ПРОЙДЕНЫ")
