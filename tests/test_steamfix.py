#!/usr/bin/env python3
"""steamfix / Goldberg: авто-скачивание и установка steam_api.dll без ручных действий.

Self-contained (как test_fixes.py): fake HOME, фиктивные PE-DLL, собственный
7z-райтер (LZMA2) для проверки modules/sevenz.py, моки сети. Реальные источники
(GitHub gbe_fork / GitLab Goldberg) не трогаем — всё мокается.
"""
import inspect
import io
import json
import lzma
import os
import shutil
import struct
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_")
os.environ["WI_FAKE_HOME"] = "1"

import modules.goldberg as gb                 # noqa: E402
import modules.commands as commands           # noqa: E402
import modules.sevenz as sevenz               # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


# ── минимальный 7z-райтер (LZMA2, один folder) — для проверки sevenz.py ──
def _wnum(v):
    if v < 0x80:
        return bytes([v])
    k = 1
    while k < 8 and v >= (1 << (7 * (k + 1))):
        k += 1
    mask = 0x80 >> k
    first = ((0xFF << (8 - k)) & 0xFF) | ((v >> (8 * k)) & (mask - 1))
    return bytes([first]) + bytes((v >> (8 * i)) & 0xFF for i in range(k))


def make_7z(files):
    names = list(files)
    blobs = [files[n] for n in names]
    raw = b"".join(blobs)
    comp = lzma.compress(raw, format=lzma.FORMAT_RAW,
                         filters=[{"id": lzma.FILTER_LZMA2, "dict_size": 1 << 20}])
    folder = _wnum(1) + bytes([0x21, 0x21]) + _wnum(1) + bytes([16])
    packinfo = bytes([0x06]) + _wnum(0) + _wnum(1) + bytes([0x09]) + _wnum(len(comp)) + bytes([0x00])
    unpackinfo = (bytes([0x07, 0x0B]) + _wnum(1) + bytes([0x00]) + folder
                  + bytes([0x0C]) + _wnum(len(raw))
                  + bytes([0x0A, 0x01]) + struct.pack("<I", zlib.crc32(raw)) + bytes([0x00]))
    n = len(names)
    sub = bytes([0x08, 0x0D]) + _wnum(n)
    if n > 1:
        sub += bytes([0x09]) + b"".join(_wnum(len(b)) for b in blobs[:-1])
    sub += (bytes([0x0A, 0x01])
            + b"".join(struct.pack("<I", zlib.crc32(b)) for b in blobs) + bytes([0x00]))
    streams = bytes([0x04]) + packinfo + unpackinfo + sub + bytes([0x00])
    namestr = ("\x00".join(names) + "\x00").encode("utf-16-le")
    filesinfo = (bytes([0x05]) + _wnum(n)
                 + _wnum(0x11) + _wnum(1 + len(namestr)) + bytes([0x00]) + namestr + bytes([0x00]))
    header = bytes([0x01]) + streams + filesinfo + bytes([0x00])
    start = struct.pack("<QQI", len(comp), len(header), zlib.crc32(header))
    sig = b"7z\xbc\xaf\x27\x1c" + bytes([0, 4]) + struct.pack("<I", zlib.crc32(start)) + start
    return sig + comp + header


def fake_pe(want64, tag=b""):
    buf = bytearray(0x200)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3c, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, 0x8664 if want64 else 0x14c)
    buf[0x100:0x100 + len(tag)] = tag
    return bytes(buf)


EXP32 = fake_pe(False, b"EXPERIMENTAL32")
EXP64 = fake_pe(True, b"EXPERIMENTAL64")
REG32 = fake_pe(False, b"REGULAR32")
REG64 = fake_pe(True, b"REGULAR64")
SC32 = fake_pe(False, b"STEAMCLIENT32")
SC64 = fake_pe(True, b"STEAMCLIENT64")

print("== 1. sevenz: реальный LZMA2-архив, извлечение байт-в-байт ==")
arc_files = {
    "regular/x32/steam_api.dll": REG32,
    "regular/x64/steam_api64.dll": REG64,
    "experimental/x32/steam_api.dll": EXP32,
    "experimental/x64/steam_api64.dll": EXP64,
    "experimental/x32/steamclient.dll": SC32,
    "experimental/x64/steamclient64.dll": SC64,
}
ARC = make_7z(arc_files)
lst = sevenz.list_files(ARC)
check("sevenz.list_files: 6 файлов", len(lst) == 6)
found = sevenz.extract(ARC, {"steam_api.dll", "steam_api64.dll"}, path_filter="experimental")
check("sevenz: experimental извлечён байт-в-байт",
      found.get("experimental/x32/steam_api.dll") == EXP32
      and found.get("experimental/x64/steam_api64.dll") == EXP64)

print("== 2. _pick_asset: только Windows-эмулятор .7z ==")
rel = {"assets": [
    {"name": "emu-linux-release.7z", "browser_download_url": "u/linux"},
    {"name": "win_client_release.7z", "browser_download_url": "u/client"},
    {"name": "emu-win-release-debug.7z", "browser_download_url": "u/debug"},
    {"name": "emu-win-release.7z", "browser_download_url": "u/win"},
]}
check("_pick_asset выбирает emu-win-release.7z", gb._pick_asset(rel) == "u/win")
check("_pick_asset: нет подходящего -> None", gb._pick_asset({"assets": []}) is None)

print("== 3. _valid_pe: разрядность машины ==")
check("PE i386 валиден как 32", gb._valid_pe(EXP32, False))
check("PE AMD64 валиден как 64", gb._valid_pe(EXP64, True))
check("PE i386 НЕ валиден как 64", not gb._valid_pe(EXP32, True))
check("мусор НЕ валиден", not gb._valid_pe(b"not a pe at all" * 40, False))

tmp = Path(tempfile.mkdtemp(prefix="steamfix_"))


def fresh_cache():
    d = tmp / ("cache_" + os.urandom(4).hex())
    d.mkdir(parents=True)
    return d


def serve_arc(mirrors, dest, label, **kw):
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(ARC)
    return True


print("== 4. download_goldberg: GitHub .7z -> кэш, experimental приоритет ==")
cache = fresh_cache()
with mock.patch.object(gb, "GOLDBERG_DIR", cache), \
     mock.patch.object(gb, "release_url", return_value="https://github.com/x/emu-win-release.7z"), \
     mock.patch.object(gb, "download_file", side_effect=serve_arc):
    dlls = gb.download_goldberg()
    check("download_goldberg: обязательные DLL получены",
          "steam_api.dll" in dlls and "steam_api64.dll" in dlls)
    check("download_goldberg: experimental приоритетнее regular",
          dlls["steam_api.dll"].read_bytes() == EXP32 and dlls["steam_api64.dll"].read_bytes() == EXP64)
    check("download_goldberg: steamclient бонусом", "steamclient64.dll" in dlls)
    check("кэш: повтор без скачивания", gb._cached().get("steam_api.dll") is not None)

print("== 5. install_for_exe: DLL + бэкап оригинала + appid ==")
game = tmp / "MyGame"
game.mkdir()
exe = game / "game.exe"
exe.write_bytes(b"MZ fake exe")
(game / "steam_api.dll").write_bytes(b"ORIGINAL_VALVE_DLL")
cache = fresh_cache()
with mock.patch.object(gb, "GOLDBERG_DIR", cache), \
     mock.patch.object(gb, "release_url", return_value="https://github.com/x/emu-win-release.7z"), \
     mock.patch.object(gb, "download_file", side_effect=serve_arc), \
     mock.patch.object(gb, "_appid_from_store", return_value=None):
    n = gb.install_for_exe(exe)
check("install_for_exe: скопированы DLL (>=2)", n >= 2)
check("install_for_exe: Goldberg steam_api.dll у игры", (game / "steam_api.dll").read_bytes() == EXP32)
check("install_for_exe: оригинал сохранён в .steam_orig",
      (game / "steam_api.dll.steam_orig").read_bytes() == b"ORIGINAL_VALVE_DLL")
check("install_for_exe: steam_appid.txt создан", (game / "steam_appid.txt").exists())
check("install_for_exe: steam_settings/configs.main.ini offline",
      "offline=1" in (game / "steam_settings" / "configs.main.ini").read_text())

print("== 6. detect_appid: файлы игры -> appmanifest -> 480 ==")
g2 = tmp / "Game2"
g2.mkdir()
(g2 / "steam_appid.txt").write_text("123456\n")
check("detect_appid: из steam_appid.txt", gb.detect_appid(g2) == "123456")
g3 = tmp / "Game3"
g3.mkdir()
with mock.patch.object(gb, "_appid_from_manifest", return_value="777"), \
     mock.patch.object(gb, "_appid_from_store", return_value=None):
    check("detect_appid: из appmanifest", gb.detect_appid(g3) == "777")
g4 = tmp / "Game4"
g4.mkdir()
with mock.patch.object(gb, "_appid_from_manifest", return_value=None), \
     mock.patch.object(gb, "_appid_from_store", return_value=None):
    check("detect_appid: фолбек 480", gb.detect_appid(g4) == "480")

print("== 6b. detect_appid: репаки/переименованные exe — авто-AppID без сети ==")
# Portal: exe переименован (Hdbfi.exe), AppID только в portal/gameinfo.txt
portal = tmp / "Portal"
(portal / "portal").mkdir(parents=True)
pexe = portal / "Hdbfi.exe"
pexe.write_bytes(b"MZ fake portal exe")
(portal / "portal" / "gameinfo.txt").write_text(
    '"GameInfo"\n{\n\tgame\t\t"Portal"\n\ttitle\t\t"Portal"\n'
    '\tFileSystem\n\t{\n\t\tSteamAppId\t400\n\t}\n}\n', encoding="utf-8")
with mock.patch.object(gb, "_appid_from_manifest", return_value=None), \
     mock.patch.object(gb, "_appid_from_store", return_value=None):
    check("Portal/Hdbfi.exe: SteamAppId 400 из gameinfo.txt, без сети",
          gb.detect_appid(portal, pexe) == "400")
    cache = fresh_cache()
    with mock.patch.object(gb, "GOLDBERG_DIR", cache), \
         mock.patch.object(gb, "release_url", return_value="https://github.com/x/emu-win-release.7z"), \
         mock.patch.object(gb, "download_file", side_effect=serve_arc):
        n = gb.install_for_exe(pexe)
    check("Portal: install_for_exe сам записал 400 (ноль ручных действий)",
          n >= 2 and (portal / "steam_appid.txt").read_text().strip() == "400")
    check("Portal: configs.main.ini appid=400 + offline=1",
          "appid=400" in (portal / "steam_settings" / "configs.main.ini").read_text()
          and "offline=1" in (portal / "steam_settings" / "configs.main.ini").read_text())

# репак: AppId в steam_emu.ini
repack = tmp / "SomeRepack"
repack.mkdir()
(repack / "steam_emu.ini").write_text("[Steam]\nAppId=400\nLanguage=russian\n", encoding="utf-8")
with mock.patch.object(gb, "_appid_from_manifest", return_value=None), \
     mock.patch.object(gb, "_appid_from_store", return_value=None):
    check("репак: AppId=400 из steam_emu.ini", gb.detect_appid(repack, repack / "game.exe") == "400")

# steam_appid.txt в подкаталоге (не рядом с exe)
sub = tmp / "SubDirGame"
(sub / "bin").mkdir(parents=True)
(sub / "bin" / "steam_appid.txt").write_text("620\n", encoding="utf-8")
with mock.patch.object(gb, "_appid_from_manifest", return_value=None), \
     mock.patch.object(gb, "_appid_from_store", return_value=None):
    check("steam_appid.txt в подкаталоге найден", gb.detect_appid(sub) == "620")

# поиск по имени ПАПКИ: конфигов нет, exe переименован
byname = tmp / "byname" / "Portal"
byname.mkdir(parents=True)
bexe = byname / "Hdbfi.exe"
bexe.write_bytes(b"MZ fake exe")


def store_by_name(name):
    return "400" if name.strip().lower() == "portal" else None


with mock.patch.object(gb, "_appid_from_manifest", return_value=None), \
     mock.patch.object(gb, "_appid_from_store", side_effect=store_by_name):
    check("поиск по имени ПАПКИ Portal (exe Hdbfi) -> 400", gb.detect_appid(byname, bexe) == "400")

# кандидаты имён: gameinfo game -> папка -> exe; мусор отфильтрован
cands = gb._name_candidates(portal, pexe)
check("_name_candidates: gameinfo game первым", cands and cands[0] == "Portal")
junk = tmp / "games"
junk.mkdir()
check("_name_candidates: мусорная папка games отброшена", "games" not in gb._name_candidates(junk, junk / "Hdbfi.exe"))

print("== 6c. _appid_from_store: точное совпадение имени ==")


class FakeResp:
    def __init__(self, payload):
        self._b = json.dumps(payload).encode("utf-8")

    def read(self, n=-1):
        return self._b

    def close(self):
        pass


items = {"items": [{"name": "Portal 2", "id": 620}, {"name": "Portal", "id": 400}]}
with mock.patch.object(gb, "open_checked", return_value=FakeResp(items)):
    check("exact-match: Portal -> 400, а не Portal 2 (620)", gb._appid_from_store("Portal") == "400")
with mock.patch.object(gb, "open_checked", return_value=FakeResp({"items": []})):
    check("пустая выдача Store -> None", gb._appid_from_store("Hdbfi") is None)

print("== 7. GitLab-фолбек: GitHub недоступен -> zip с GitLab ==")
zbuf = io.BytesIO()
with zipfile.ZipFile(zbuf, "w") as z:
    z.writestr("steam_api.dll", EXP32)
    z.writestr("steam_api64.dll", EXP64)
ZBYTES = zbuf.getvalue()


def dl_gitlab(mirrors, dest, label, **kw):
    if any("gitlab" in u.lower() for _, u in mirrors):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(ZBYTES)
        return True
    return False   # GitHub «недоступен»


cache = fresh_cache()
with mock.patch.object(gb, "GOLDBERG_DIR", cache), \
     mock.patch.object(gb, "release_url", return_value="https://github.com/x/emu-win-release.7z"), \
     mock.patch.object(gb, "_gitlab_zip_url", return_value="https://gitlab.com/x/goldberg.zip"), \
     mock.patch.object(gb, "download_file", side_effect=dl_gitlab):
    dlls = gb.download_goldberg()
check("GitLab-фолбек: DLL получены из zip",
      dlls.get("steam_api.dll") and dlls["steam_api.dll"].read_bytes() == EXP32)

print("== 8. cmd_steamfix: вызывает install_for_exe, без ручных скачиваний ==")
called = {}
with mock.patch.object(commands, "find_exe", return_value=[exe]), \
     mock.patch.object(gb, "install_for_exe", side_effect=lambda e, appid=None: called.update(exe=e) or 2):
    commands.cmd_steamfix("game")
check("cmd_steamfix -> install_for_exe(exe)", called.get("exe") == exe)
src = inspect.getsource(commands.cmd_steamfix)
check("cmd_steamfix: нет ручной подсказки «Скачай Goldberg»", "Скачай Goldberg" not in src)
check("cmd_steamfix: использует goldberg.install_for_exe", "install_for_exe" in src)

print("== 9. find_exe / steamfix / «Игра >»: полный путь к .exe и папке ==")
import modules.launcher as launcher                # noqa: E402
import modules.ui as ui                            # noqa: E402
from urllib.parse import quote                     # noqa: E402

pf = tmp / "PortalFull"
(pf / "portal").mkdir(parents=True)
(pf / "portal" / "gameinfo.txt").write_text(
    '"GameInfo"\n{\n\tgame\t\t"Portal"\n\tSteamAppId\t\t400\n}\n',
    encoding="utf-8")
main_exe = pf / "Hdbfi.exe"
main_exe.write_bytes(b"MZ" + b"\x00" * 4096)
# мусор КРУПНЕЕ главного exe — фильтр обязан его отбросить
(pf / "unins000.exe").write_bytes(b"MZ" + b"\x00" * (8 * 1024 * 1024))
(pf / "vcredist_x64.exe").write_bytes(b"MZ" + b"\x00" * (9 * 1024 * 1024))
(pf / "bin").mkdir()
(pf / "bin" / "tool.exe").write_bytes(b"MZ" + b"\x00" * 1024)

check("find_exe: полный путь к .exe", launcher.find_exe(str(main_exe)) == [main_exe])
check("find_exe: путь к ПАПКЕ -> главный exe (мусор отброшен)",
      launcher.find_exe(str(pf)) == [main_exe])
check("find_exe: кавычки вокруг пути",
      launcher.find_exe('"' + str(main_exe) + '"') == [main_exe])
sp = tmp / "My Game"
sp.mkdir()
sp_exe = sp / "Hdbfi.exe"
sp_exe.write_bytes(b"MZ" + b"\x00" * 2048)
check("find_exe: путь с пробелами без кавычек",
      launcher.find_exe(str(sp_exe)) == [sp_exe])
check("find_exe: file:// URI с пробелами (%20)",
      launcher.find_exe("file://" + quote(str(sp_exe), safe="/")) == [sp_exe])

old_cwd = Path.cwd()
os.chdir(tmp)
try:
    check("find_exe: относительный путь от CWD",
          launcher.find_exe("PortalFull/Hdbfi.exe") == [main_exe])
finally:
    os.chdir(old_cwd)

hg = Path(os.environ["HOME"]) / "games" / "Portal"
hg.mkdir(parents=True)
h_exe = hg / "Hdbfi.exe"
h_exe.write_bytes(b"MZ" + b"\x00" * 2048)
check("find_exe: ~/games/... разворачивается",
      launcher.find_exe("~/games/Portal/Hdbfi.exe") == [h_exe])

two = tmp / "TwoExes"
two.mkdir()
(two / "small.exe").write_bytes(b"MZ" + b"\x00" * 1024)
(two / "big.exe").write_bytes(b"MZ" + b"\x00" * 8192)
check("find_exe: папка с 2 exe -> крупнейший",
      launcher.find_exe(str(two)) == [two / "big.exe"])
empty = tmp / "EmptyFolder"
empty.mkdir()
check("find_exe: папка без .exe -> []", launcher.find_exe(str(empty)) == [])
check("find_exe: несуществующий путь -> []",
      launcher.find_exe(str(tmp / "nope.exe")) == [])
check("find_exe: пустая строка -> []", launcher.find_exe("") == [])

called_pf = {}
with mock.patch.object(gb, "install_for_exe",
                       side_effect=lambda e, appid=None: called_pf.update(exe=e) or 2):
    commands.cmd_steamfix(str(main_exe))
check("steamfix <полный путь к .exe> -> install_for_exe(exe)",
      called_pf.get("exe") == main_exe)
called_pd = {}
with mock.patch.object(gb, "install_for_exe",
                       side_effect=lambda e, appid=None: called_pd.update(exe=e) or 2):
    commands.cmd_steamfix(str(pf))
check("steamfix <папка> -> install_for_exe(главный exe)",
      called_pd.get("exe") == main_exe)

launched = {}
with mock.patch.object(ui, "launch",
                       side_effect=lambda p, engine=None: launched.update(path=p)):
    last, cont = ui.process_input(str(main_exe), None)
check("«Игра >» полный путь к .exe -> launch(exe)",
      cont and launched.get("path") == main_exe and last == str(main_exe))
launched2 = {}
with mock.patch.object(ui, "launch",
                       side_effect=lambda p, engine=None: launched2.update(path=p)):
    last2, cont2 = ui.process_input(str(pf), None)
check("«Игра >» путь к папке -> launch(главный exe)",
      cont2 and launched2.get("path") == main_exe)

print()
if fails:
    print(f"ПРОВАЛОВ: {len(fails)} -> {fails}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ STEAMFIX ПРОЙДЕНЫ")
shutil.rmtree(tmp, ignore_errors=True)
