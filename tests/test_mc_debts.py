#!/usr/bin/env python3
'''Долги Minecraft: санитизация имён, регистрация профиля, доводка, автофикс.'''
import inspect
import io
import json
import os
import sys
import tempfile
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_mc_")

from modules import minecraft as mc, modpacks as mp, shaders  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="mc_"))
vid = "fabric-loader-0.16.9-1.20.1"

print("== 1. санитизация имён из сети ==")
check("../../evil -> evil.mrpack", mp._safe_cache_name("../../evil.mrpack", "f") == "evil.mrpack")
check(".. -> fallback", mp._safe_cache_name("..", "f.mrpack") == "f.mrpack")
check("a/b/c.zip -> c.zip", mp._safe_cache_name("a/b/c.zip", "f") == "c.zip")
check("обычное имя", mp._safe_cache_name("Pack.mrpack", "f") == "Pack.mrpack")
check("backslash", mp._safe_cache_name("..\\..\\evil.mrpack", "f") == "evil.mrpack")

print("== 2. _download_mrpack: dest не уходит за кэш ==")
recorded = {}


def dl(mirrors, dest, label, **kw):
    recorded["dest"] = dest
    return False


rel = {"mrpack_name": "../../evil.mrpack", "mrpack_url": "https://x/e.mrpack",
       "version": "1", "source": "github"}
with mock.patch.object(mp, "download_file", side_effect=dl), \
     mock.patch.object(mp, "fo_mrpack_mirrors", return_value=[("m", "https://x/e.mrpack")]):
    mp._download_mrpack(rel)
check("dest внутри WINE_DIR", recorded["dest"].parent == Path(mp.WINE_DIR))

print("== 3. регистрация профиля ==")
g = tmp / "g"
g.mkdir()
mc._register_launcher_profile(g, vid, name="Fabric 1.20.1")
data = json.loads((g / "launcher_profiles.json").read_text())
check("профиль есть", vid in data["profiles"])
check("lastVersionId", data["profiles"][vid]["lastVersionId"] == vid)
check("selectedProfile", data["selectedProfile"] == vid)
data["profiles"]["foreign"] = {"name": "Foreign", "lastVersionId": "1.19.2"}
data["selectedProfile"] = "foreign"
(g / "launcher_profiles.json").write_text(json.dumps(data))
mc._register_launcher_profile(g, "1.20.4", name="Vanilla 1.20.4")
data2 = json.loads((g / "launcher_profiles.json").read_text())
check("чужой профиль сохранён", "foreign" in data2["profiles"])
check("selectedProfile не перезаписан", data2["selectedProfile"] == "foreign")
check("новый профиль добавлен", "1.20.4" in data2["profiles"])

print("== 4. install_fabric_profile регистрирует ==")
g2 = tmp / "g2"
g2.mkdir()
prof = {"id": vid, "mainClass": "KnotClient", "libraries": []}
_urls = []


def _cap_json(url, **kw):
    _urls.append(url)
    return prof


with mock.patch.object(mc, "_http_get_json", side_effect=_cap_json), \
     mock.patch.object(mc, "_download_lib", return_value=True):
    r = mc.install_fabric_profile(g2, "1.20.1", "0.16.9")
check("Fabric URL: /profile/json (реальный API отдаёт 404 без /json)",
      _urls and _urls[0].endswith("/profile/json"))
lp2 = json.loads((g2 / "launcher_profiles.json").read_text())
check("установлен", r is True)
check("профиль зарегистрирован", vid in lp2["profiles"])
check("finish_version_install регистрирует",
      "_register_launcher_profile" in inspect.getsource(mc.finish_version_install))

print("== 5. доводка не пропускается при недокачке библиотек ==")
g3 = tmp / "g3"
g3.mkdir()
mp3 = tmp / "p.mrpack"
with zipfile.ZipFile(mp3, "w") as z:
    z.writestr("modrinth.index.json", json.dumps(
        {"dependencies": {"minecraft": "1.20.1", "fabric-loader": "0.16.9"}, "files": []}))


def fake_profile(gd, mcv, lv):
    p = Path(gd) / "versions" / vid / f"{vid}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{}")
    return False


fin = []
with mock.patch.object(mc, "install_fabric_loader", return_value=False), \
     mock.patch.object(mc, "install_fabric_profile", side_effect=fake_profile), \
     mock.patch.object(mc, "finish_version_install",
                       side_effect=lambda gd, mcv, v: fin.append((mcv, v)) or True), \
     mock.patch.object(mc, "download_file", side_effect=AssertionError("модов нет")):
    mc.unpack_mrpack_to_game(mp3, g3)
check("доводка выполнена", fin == [("1.20.1", vid)])

print("== 6. автофикс: пустой mods + fabric без inheritsFrom ==")
g4 = tmp / "g4"
(g4 / "versions" / vid).mkdir(parents=True)
(g4 / "versions" / vid / f"{vid}.json").write_text(
    json.dumps({"id": vid, "mainClass": "KnotClient", "libraries": []}))
(g4 / "mods").mkdir()
fin2 = []
buf = io.StringIO()
with mock.patch.object(mc, "choose_minecraft_dir", return_value=g4), \
     mock.patch.object(mc, "finish_version_install",
                       side_effect=lambda gd, mcv, v: fin2.append((mcv, v)) or True), \
     redirect_stdout(buf):
    mc.cmd_fo_autofix()
out = buf.getvalue()
check("предупреждение о пустом mods", "нет модов" in out)
check("fabric без inheritsFrom доведён", ("1.20.1", vid) in fin2)

print("== 7. shaders: MC-версия из fabric id ==")
d_fab = {"selectedProfile": "p1", "profiles": {"p1": {"lastVersionId": vid}}}
check("MC из fabric id", shaders._profile_version(d_fab, "p1") == "1.20.1")
d_van = {"selectedProfile": "p1", "profiles": {"p1": {"lastVersionId": "1.20.1"}}}
check("vanilla не тронут", shaders._profile_version(d_van, "p1") == "1.20.1")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ДОЛГОВ MINECRAFT ПРОЙДЕНЫ")
