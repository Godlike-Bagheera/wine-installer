#!/usr/bin/env python3
"""Этап 7: автофиксы по логу — d3dcompiler_47/msvcp140/mfplat/xaudio2_7/d3dx9_43."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_af_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import autofix   # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="af_"))


def plan_for(text):
    p = tmp / "crash.log"
    p.write_text(text, encoding="utf-8")
    return autofix.plan_from_log(p)


print("== DLL -> winetricks verbs ==")
cases = [
    ("err:module:import_dll Library d3dcompiler_47.dll not found", "d3dcompiler_47"),
    ("err:module:import_dll Library msvcp140.dll not found", "vcrun2019"),
    ("err:module:import_dll Library vcruntime140.dll not found", "vcrun2019"),
    ("err:mfplat:mfplat.dll failed to initialize Media Foundation", "mf"),
    ("err:module:import_dll Library mfreadwrite.dll not found", "mf"),
    ("err:module:import_dll Library xaudio2_7.dll not found", "xact"),
    ("err:module:import_dll Library d3dx9_43.dll not found", "d3dx9"),
]
for text, verb in cases:
    pl = plan_for(text)
    check(f"{verb} из «{text[:40]}…»", verb in pl["verbs"])
    check(f"_has_fixes True ({verb})", autofix._has_fixes(pl))

print("== mfplat: краш на видео ==")
pl = plan_for("Unhandled exception in mfplat.dll (Media Foundation video playback)")
check("mf verb для media foundation", "mf" in pl["verbs"])

print("== чистый лог -> без фиксов ==")
pl0 = plan_for("Game started successfully\nEverything is fine\n")
check("чистый лог -> _has_fixes False", not autofix._has_fixes(pl0))
check("чистый лог -> verbs пуст", not pl0["verbs"])

print("== несколько DLL в одном логе ==")
pl = plan_for("d3dcompiler_47.dll missing\nmsvcp140.dll missing\nmfplat.dll error\n")
check("все verbs собраны", all(v in pl["verbs"] for v in ("d3dcompiler_47", "vcrun2019", "mf")))
check("без дублей", len(pl["verbs"]) == len(set(pl["verbs"])))

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ АВТОФИКС-DLL ПРОЙДЕНЫ")
