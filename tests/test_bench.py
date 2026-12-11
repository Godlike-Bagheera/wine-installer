#!/usr/bin/env python3
# maxfps bench: разбор CSV, честный отказ, настройки не меняются, маршрутизация.
import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_bench_")

from modules import bench, state  # noqa: E402
from modules import commands_extra as ce  # noqa: E402
from modules.settings import load_settings  # noqa: E402
import modules.smooth as smooth_mod  # noqa: E402
import modules.launcher as launcher_mod  # noqa: E402
import modules.prefix as prefix_mod  # noqa: E402
import modules.mangohud as mh_mod  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="bn_"))
exe = tmp / "game.exe"
exe.write_bytes(b"MZ")


def make_csv(path, fps_values):
    lines = ["sys,info,line", "fps,frametime"]
    for v in fps_values:
        lines.append(f"{v},{1000.0 / v:.2f}")
    path.write_text("\n".join(lines))


print("== 1. разбор CSV ==")
c1 = tmp / "a.csv"
make_csv(c1, [50, 50] + [100] * 198)
check("средний 99.5, 1% low 50", bench.parse_mangohud_csv(c1) == (99.5, 50.0))
c2 = tmp / "short.csv"
make_csv(c2, [60] * 5)
check("мало данных -> None", bench.parse_mangohud_csv(c2) is None)

print("== 2. нет MangoHud: честный отказ ==")
before = load_settings()
buf = io.StringIO()
with mock.patch.object(mh_mod, "detect_mangohud", return_value=None), redirect_stdout(buf):
    r = bench.run_bench(exe, 30)
check("None", r is None)
check("честный отказ", "Замер невозможен" in buf.getvalue())
check("настройки не тронуты", load_settings() == before)


class FakeProc:
    def poll(self):
        return 0

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def full_flow(dirA, dirB):
    state.MAXFPS_MODE = ""
    before = load_settings()
    buf = io.StringIO()
    with mock.patch.object(mh_mod, "detect_mangohud", return_value="/x/mangohud"), \
         mock.patch.object(prefix_mod, "ensure_prefix", return_value=True), \
         mock.patch.object(smooth_mod, "smooth_env", return_value={}), \
         mock.patch.object(launcher_mod, "_build_cmd",
                           side_effect=lambda *a, **k: ["wine", str(exe)]), \
         mock.patch.object(bench.tempfile, "mkdtemp", side_effect=[str(dirA), str(dirB)]), \
         mock.patch.object(bench.time, "sleep"), \
         mock.patch.object(bench.subprocess, "Popen", return_value=FakeProc()), \
         redirect_stdout(buf):
        res = bench.run_bench(exe, 30)
    return res, buf.getvalue(), before


print("== 3. полный поток: профиль помогает ==")
dA = tmp / "runA"
dA.mkdir()
make_csv(dA / "m.csv", [60] * 200)
dB = tmp / "runB"
dB.mkdir()
make_csv(dB / "m.csv", [100] * 200)
res, out, before = full_flow(dA, dB)
check("числа выведены", "Средний FPS" in out and "100" in out)
check("рекомендация: помогает", "помогает" in out)
check("настройки не менялись", load_settings() == before)
check("MAXFPS_MODE возвращён", state.MAXFPS_MODE == "")
check("результаты", res == {"без профиля": (60.0, 60.0), "с maxfps": (100.0, 100.0)})

print("== 4. профиль ухудшает -> не рекомендовать ==")
dC = tmp / "runC"
dC.mkdir()
make_csv(dC / "m.csv", [100] * 200)
dD = tmp / "runD"
dD.mkdir()
make_csv(dD / "m.csv", [60] * 200)
res2, out2, before2 = full_flow(dC, dD)
check("явное предупреждение", "УХУДШАЕТ" in out2)
check("настройки не менялись", load_settings() == before2)

print("== 5. маршрутизация maxfps bench ==")
with mock.patch.object(ce, "find_exe", return_value=[exe]), \
     mock.patch("modules.bench.run_bench") as rb:
    ce.cmd_maxfps("bench game.exe 30")
check("bench -> run_bench(exe, 30)", rb.called and rb.call_args.args == (exe, 30))
buf = io.StringIO()
with mock.patch("modules.bench.run_bench") as rb, redirect_stdout(buf):
    ce.cmd_maxfps("bench")
check("без имени — подсказка, без замера", not rb.called and "Использование" in buf.getvalue())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ BENCH ПРОЙДЕНЫ")
