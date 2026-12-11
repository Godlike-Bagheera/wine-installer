#!/usr/bin/env python3
"""Пакет багфиксов: 416-ретрай сохраняет Accept/Auth; _taken_names учитывается
в _unique_name; logf закрывается при ошибке gamescope-ретрая и в ветке
stdout=None; логи двух запусков в одну секунду не затирают друг друга;
history.json с битыми числами не роняет update_history. Сеть замокана."""
import io
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_bugfix_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import download as dl, launcher, settings, state, gamestate  # noqa: E402
from modules import d3d_detect, gamescope, autofix  # noqa: E402
import modules.config as cfg  # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="bugfix_"))

print("== 1. 416-ретрай: Accept/Authorization сохраняются, Range убирается ==")
url = "https://api.github.com/repos/o/r/releases/assets/42"
dest = tmp / "asset.bin"
dest.write_bytes(b"x" * 2048)
data = b"B" * 4096
reqs = []


class Resp:
    status = 200

    def __init__(self, payload):
        self.headers = {"Content-Length": str(len(payload))}
        self._buf = io.BytesIO(payload)

    def read(self, n=-1):
        return self._buf.read(n)

    def close(self):
        pass


def fake_open(req, timeout):
    reqs.append(req)
    if len(reqs) == 1:
        raise urllib.error.HTTPError(url, 416, "Range Not Satisfiable", {}, None)
    return Resp(data)


with mock.patch.object(dl, "_gh_token", return_value="tok123"), \
     mock.patch.object(dl, "open_checked", side_effect=fake_open), \
     redirect_stdout(io.StringIO()):
    r = dl.try_download_manual("api", url, dest, silent=True)
check("скачалось после 416", r is True and dest.read_bytes() == data)
check("первый запрос с Range", reqs[0].get_header("Range") is not None)
check("ретрай БЕЗ Range", reqs[1].get_header("Range") is None)
check("ретрай с Accept octet-stream", reqs[1].get_header("Accept") == "application/octet-stream")
check("ретрай с Authorization", reqs[1].get_header("Authorization") == "token tok123")
reqs.clear()
dest2 = tmp / "custom.bin"
dest2.write_bytes(b"y" * 1024)
url2 = "https://example.com/f.bin"


def fake_open2(req, timeout):
    reqs.append(req)
    if len(reqs) == 1:
        raise urllib.error.HTTPError(url2, 416, "Range Not Satisfiable", {}, None)
    return Resp(data)


with mock.patch.object(dl, "open_checked", side_effect=fake_open2), \
     redirect_stdout(io.StringIO()):
    r2 = dl.try_download_manual("m", url2, dest2, silent=True, headers={"X-Custom": "1"})
check("кастомные заголовки тоже сохранены", r2 is True and reqs[1].get_header("X-custom") == "1")

print("== 2. _unique_name уважает _taken_names и живые процессы ==")
launcher._taken_names.clear()
gamestate._running.clear()
check("свободное имя", launcher._unique_name("game") == "game")
launcher._taken_names.add("game")
check("зарезервированное -> #2", launcher._unique_name("game") == "game#2")
launcher._taken_names.add("game#2")
check("два резерва -> #3", launcher._unique_name("game") == "game#3")


class LiveProc:
    pid = 777

    def poll(self):
        return None


gamestate.register("live", LiveProc(), tmp / "live.exe")
check("живой процесс -> #2", launcher._unique_name("live") == "live#2")
gamestate.unregister("live")
launcher._taken_names.clear()


class FakeProc:
    def __init__(self, rc=None, stdout=None):
        self.stdout = stdout if stdout is not None else io.StringIO("err:seh:Unhandled exception\n")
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


def enter_base(st):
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
    st.enter_context(mock.patch.object(autofix, "get_fixes", return_value={}))
    st.enter_context(mock.patch.object(d3d_detect, "detect",
                                       return_value={"ok": True, "imports": []}))
    st.enter_context(mock.patch.object(d3d_detect, "needs_vkd3d", return_value=False))
    st.enter_context(mock.patch.object(state, "USE_GAMESCOPE", False, create=True))
    st.enter_context(mock.patch.object(state, "USE_TTS_NOTIFY", False, create=True))


real_open = open
tracked = []


def track_open(file, *a, **k):
    f = real_open(file, *a, **k)
    if str(file).endswith(".log"):
        tracked.append(f)
    return f


exe = tmp / "g.exe"
exe.write_bytes(b"MZ")

print("== 3. gamescope-ретрай: ошибка Popen не оставляет logf открытым ==")
tracked.clear()
buf = io.StringIO()
with ExitStack() as st:
    enter_base(st)
    st.enter_context(mock.patch.object(state, "USE_GAMESCOPE", True, create=True))
    st.enter_context(mock.patch.object(gamescope, "find_gamescope", return_value="/x/gamescope"))
    st.enter_context(mock.patch.object(gamescope, "supports_flag", return_value=True))
    st.enter_context(mock.patch.object(gamescope, "build_wrapper",
                                       side_effect=lambda base, fsr=False, tearing=False: ["--"] + base))
    st.enter_context(mock.patch.object(launcher.subprocess, "Popen",
                                       side_effect=[FakeProc(rc=1), OSError("boom")]))
    st.enter_context(mock.patch("builtins.open", side_effect=track_open))
    with redirect_stdout(buf):
        launcher.launch(exe)
check("ошибка ретрая показана", "Ошибка запуска без gamescope" in buf.getvalue())
check("все log-хендлы закрыты", len(tracked) >= 2 and all(f.closed for f in tracked))

print("== 4. stdout=None: logf закрыт, игра зарегистрирована ==")
tracked.clear()
buf = io.StringIO()
with ExitStack() as st:
    enter_base(st)
    st.enter_context(mock.patch.object(launcher.subprocess, "Popen",
                                       return_value=FakeProc(rc=None, stdout=io.StringIO())))
    fp = FakeProc(rc=None)
    fp.stdout = None
    st.enter_context(mock.patch.object(launcher.subprocess, "Popen", return_value=fp))
    st.enter_context(mock.patch("builtins.open", side_effect=track_open))
    with redirect_stdout(buf):
        launcher.launch(exe)
check("ветка stdout=None отработала", "запущена в фоне" in buf.getvalue())
check("logf закрыт", len(tracked) >= 1 and all(f.closed for f in tracked))

print("== 5. два запуска в одну секунду — разные логи ==")
with mock.patch.object(launcher.time, "strftime", return_value="20261212_120000"):
    p1 = launcher.get_log_path(exe)
    p1.write_text("first", encoding="utf-8")
    p2 = launcher.get_log_path(exe)
check("пути различаются", p1 != p2)
check("суффикс _2", p2.name.endswith("_2.log"))
check("первый лог не затёрт", p1.read_text(encoding="utf-8") == "first")
check("glob autofix ловит оба", len(list(cfg.LOG_DIR.glob("g_*.log"))) >= 2)

print("== 6. history.json с битыми числами не роняет запуск ==")
cfg.HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
cfg.HISTORY_FILE.write_text(json.dumps({
    "games": [
        {"path": "/x/a.exe", "count": "oops", "last": None, "total_seconds": "5"},
        {"path": "/x/b.exe", "count": 2, "last": 123.5, "total_seconds": 10},
        "junk", {"nopath": 1},
    ],
    "last_game": None,
}), encoding="utf-8")
h = settings.load_history()
check("мусор отфильтрован", len(h["games"]) == 2)
g0 = h["games"][0]
check("битые числа приведены", g0["count"] == 0 and g0["last"] == 0.0 and g0["total_seconds"] == 5)
try:
    settings.update_history(Path("/x/a.exe"), status="ok", duration=3)
    crashed = False
except Exception:
    crashed = True
check("update_history не падает", not crashed)
h2 = settings.load_history()
ga = [g for g in h2["games"] if g["path"] == "/x/a.exe"][0]
check("счётчик/время обновились", ga["count"] == 1 and ga["total_seconds"] == 8)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ БАГФИКС-ПАКЕТА ПРОЙДЕНЫ")
