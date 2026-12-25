#!/usr/bin/env python3
"""Фиксы репаков: winetricks+wine.AppImage (wineserver not found), SREP-hint
(R.G. Mechanics), Goldberg в подкаталогах с steam_api (USNA/UE Binaries/Win64).

Self-contained: fake HOME, моки Popen/сети. Реальные wine/winetricks/GitHub
не трогаем."""
import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_repack_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import winetricks, autofix, installer_preflight, goldberg  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="wi_repack_roots_"))

print("== 1. ensure_wine_tools: симлинки bin/<tool> -> wine.AppImage ==")
wine_dir = tmp / "wine-portable"
wine_dir.mkdir()
fake_wine = wine_dir / "wine.AppImage"
fake_wine.write_bytes(b"#!/bin/sh\n")
fake_wine.chmod(0o755)
bin_dir = wine_dir / "bin"
with mock.patch.object(winetricks, "WINE_BIN", fake_wine), \
     mock.patch.object(winetricks, "BIN_DIR", bin_dir):
    winetricks.ensure_wine_tools()
    check("симлинки созданы для всех инструментов",
          all((bin_dir / t).is_symlink() for t in winetricks._WINE_TOOLS))
    check("симлинки ведут на AppImage",
          all((bin_dir / t).resolve() == fake_wine.resolve() for t in winetricks._WINE_TOOLS))
    (bin_dir / "wine").unlink()
    (bin_dir / "wine").write_text("чужой файл")
    winetricks.ensure_wine_tools()
    check("существующий файл не перезатирается", (bin_dir / "wine").read_text() == "чужой файл")
    check("повторный вызов идемпотентен", (bin_dir / "wineserver").is_symlink())
missing_dir = tmp / "no-wine" / "bin"
with mock.patch.object(winetricks, "WINE_BIN", tmp / "no-wine" / "wine.AppImage"), \
     mock.patch.object(winetricks, "BIN_DIR", missing_dir):
    winetricks.ensure_wine_tools()
check("нет AppImage -> ничего не создаём", not missing_dir.exists())

print("== 2. run_winetricks: WINE/WINESERVER/PATH в ОБЕИХ ветках Popen ==")
bin_dir2 = tmp / "wt-bin"
wt = bin_dir2 / "winetricks"
bin_dir2.mkdir(parents=True)
wt.write_text("#!/bin/sh\n# winetricks\n")
wt.chmod(0o755)
captured = {}


def fake_popen(cmd, **kw):
    captured["cmd"] = cmd
    captured["env"] = kw.get("env", {})
    return mock.MagicMock()


with mock.patch.object(winetricks, "WINE_BIN", fake_wine), \
     mock.patch.object(winetricks, "BIN_DIR", bin_dir2), \
     mock.patch.object(winetricks, "WINETRICKS_BIN", wt), \
     mock.patch.object(winetricks, "get_wine_env", return_value={"PATH": "/usr/bin"}), \
     mock.patch.object(winetricks.subprocess, "Popen", side_effect=fake_popen):
    winetricks.run_winetricks(["-q", "mfc42"])
env = captured["env"]
check("ветка host-sh: WINE = bin/wine", env.get("WINE") == str(bin_dir2 / "wine"))
check("ветка host-sh: WINESERVER = bin/wineserver",
      env.get("WINESERVER") == str(bin_dir2 / "wineserver"))
check("ветка host-sh: BIN_DIR первым в PATH",
      env.get("PATH", "").startswith(str(bin_dir2) + os.pathsep))
check("ветка host-sh: командa — сам winetricks", captured["cmd"][0] == str(wt))
with mock.patch.object(winetricks, "WINE_BIN", fake_wine), \
     mock.patch.object(winetricks, "BIN_DIR", bin_dir2), \
     mock.patch.object(winetricks, "WINETRICKS_BIN", tmp / "нет-winetricks"), \
     mock.patch.object(winetricks, "get_wine_env", return_value={"PATH": "/usr/bin"}), \
     mock.patch.object(winetricks.subprocess, "Popen", side_effect=fake_popen):
    winetricks.run_winetricks(["-q", "mfc42"])
env2 = captured["env"]
check("ветка AppImage: WINE/WINESERVER/PATH тоже выставлены",
      env2.get("WINE") == str(bin_dir2 / "wine")
      and env2.get("WINESERVER") == str(bin_dir2 / "wineserver")
      and env2.get("PATH", "").startswith(str(bin_dir2) + os.pathsep))
check("ветка AppImage: wine.AppImage winetricks",
      captured["cmd"][:2] == [str(fake_wine), "winetricks"])

print("== 3. srep_repack: детект по пути и по логу ==")
check("папка [R.G. Mechanics] -> True",
      autofix.srep_repack(exe_path=tmp / "Skyrim [R.G. Mechanics]" / "setup.exe"))
check("лог srep.inside -> True",
      autofix.srep_repack(text="srep.inside: broken compressed data"))
check("обычный хатаб-репак -> False",
      not autofix.srep_repack(exe_path=tmp / "Mortal Kombat by xatab" / "setup.exe",
                              text="err:module:import_dll isskin.dll"))
srep_log = tmp / "srep.log"
srep_log.write_text("srep.inside\nbroken compressed data\n", encoding="utf-8")
pl = autofix.plan_from_log(srep_log)
check("plan_from_log: SREP-hint есть", any("SREP" in h for h in pl["hints"]))
check("plan_from_log: SREP-hint не советует innoextract как решение",
      any("innoextract не помогут" in h for h in pl["hints"]))
isskin_log = tmp / "isskin.log"
isskin_log.write_text('err:module:import_dll Library MFC42.DLL (which is needed by '
                      'L"isskin.dll") not found\n', encoding="utf-8")
pl2 = autofix.plan_from_log(isskin_log)
check("контракт ISSkin сохранён: hint innoextract",
      any("innoextract" in h for h in pl2["hints"]) and "mfc42" in pl2["verbs"])

print("== 4. preflight: SREP-репак -> честный hint, без winetricks ==")
rg = tmp / "Skyrim [R.G. Mechanics]"
rg.mkdir()
rg_exe = rg / "setup.exe"
rg_exe.write_bytes(b"MZ")
buf = io.StringIO()
with mock.patch.object(autofix, "_mfc42_installed", return_value=False), \
     mock.patch.object(winetricks, "download_winetricks",
                       side_effect=AssertionError("не должен качать")), \
     redirect_stdout(buf):
    r = installer_preflight.maybe_preflight(rg_exe)
out = buf.getvalue()
check("maybe_preflight True", r is True)
check("hint про SREP, а не innoextract-решение", "SREP" in out and "распакуй репак innoextract" not in out)
check("повторно не срабатывает (один раз на exe)",
      installer_preflight.maybe_preflight(rg_exe) is False)
xatab = tmp / "Game by xatab"
xatab.mkdir()
x_exe = xatab / "setup.exe"
x_exe.write_bytes(b"MZ")
buf2 = io.StringIO()
with mock.patch.object(autofix, "_mfc42_installed", return_value=False), \
     mock.patch.object(winetricks, "download_winetricks", return_value=True), \
     mock.patch.object(winetricks, "install_via_winetricks", return_value=False), \
     redirect_stdout(buf2):
    r2 = installer_preflight.maybe_preflight(x_exe)
out2 = buf2.getvalue()
check("хатаб: preflight идёт через winetricks как раньше", r2 is True and "MFC42" in out2)
check("хатаб: hint innoextract сохранён", "распакуй репак innoextract" in out2)

print("== 5. Goldberg: замена steam_api в подкаталогах (USNA/UE) ==")
game = tmp / "Threshold"
nested = game / "Backrooms_V0" / "Binaries" / "Win64"
nested.mkdir(parents=True)
stub = game / "Backrooms_V0.exe"
stub.write_bytes(b"MZ stub")
(nested / "steam_api64.dll").write_bytes(b"USNA_ORIGINAL_DLL")
(nested / "steam_appid.txt").write_text("480\n", encoding="utf-8")
src_dir = tmp / "gb-src"
src_dir.mkdir()
(src_dir / "steam_api.dll").write_bytes(b"GOLDBERG32")
(src_dir / "steam_api64.dll").write_bytes(b"GOLDBERG64")
dlls = {"steam_api.dll": src_dir / "steam_api.dll",
        "steam_api64.dll": src_dir / "steam_api64.dll"}
check("_steam_dll_dirs находит Binaries/Win64, не корень",
      goldberg._steam_dll_dirs(game) == [nested])
with mock.patch.object(goldberg, "download_goldberg", return_value=dlls), \
     redirect_stdout(io.StringIO()):
    n = goldberg.install_for_exe(stub)
check("DLL скопированы и в корень, и в подкаталог (>=4)", n >= 4)
check("USNA dll заменён на Goldberg", (nested / "steam_api64.dll").read_bytes() == b"GOLDBERG64")
check("оригинал USNA сохранён в .steam_orig",
      (nested / "steam_api64.dll.steam_orig").read_bytes() == b"USNA_ORIGINAL_DLL")
check("steam_appid.txt рядом с реальной DLL", (nested / "steam_appid.txt").exists())
check("configs.main.ini offline=1 рядом с реальной DLL",
      "offline=1" in (nested / "steam_settings" / "configs.main.ini").read_text())
check("корень тоже получил Goldberg", (game / "steam_api64.dll").read_bytes() == b"GOLDBERG64")
with mock.patch.object(goldberg, "download_goldberg", return_value=dlls), \
     redirect_stdout(io.StringIO()):
    n2 = goldberg.install_for_exe(stub)
check("повтор идемпотентен: бэкап USNA не перезатёрт",
      n2 >= 4 and (nested / "steam_api64.dll.steam_orig").read_bytes() == b"USNA_ORIGINAL_DLL")
plain = tmp / "PlainGame"
plain.mkdir()
pexe = plain / "game.exe"
pexe.write_bytes(b"MZ")
with mock.patch.object(goldberg, "download_goldberg", return_value=dlls), \
     mock.patch.object(goldberg, "detect_appid", return_value="12345"), \
     redirect_stdout(io.StringIO()):
    n3 = goldberg.install_for_exe(pexe)
check("игра без подкаталогов: поведение как раньше (2 DLL)", n3 == 2)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ РЕПАК-ФИКСОВ ПРОЙДЕНЫ")
