#!/usr/bin/env python3
"""Сборки на оптимизацию (modules/modpacks.py): детект скачанных версий,
подбор релиза (GitHub-first + Modrinth-фолбек), офлайн-установка .mrpack,
бэкап чужих модов, интеграция команд/меню. Без сети — всё мокается.
Стиль — test_fixes.py (self-contained, fake HOME)."""
import hashlib
import inspect
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_")
os.environ["WI_FAKE_HOME"] = "1"

import modules.minecraft as mc                    # noqa: E402
import modules.modpacks as mp                     # noqa: E402
import modules.config as cfg                      # noqa: E402
import modules.ui as ui                           # noqa: E402
from modules.config import EXPECTED_COMMANDS      # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="modpacks_"))
FO = mp.OPT_PACKS[0]
AD = next(p for p in mp.OPT_PACKS if p["id"] == "adrenaline")

print("== 1. detect_mc_versions ==")
game = tmp / "game"
vroot = game / "versions"


def mkver(vid, prof):
    d = vroot / vid
    d.mkdir(parents=True)
    (d / f"{vid}.json").write_text(json.dumps(prof), encoding="utf-8")


mkver("fabric-loader-0.18.4-26.2",
      {"inheritsFrom": "26.2", "libraries": [{"name": "net.fabricmc:fabric-loader:0.18.4"}]})
mkver("fabric-loader-0.16.9-1.20.1",
      {"libraries": [{"name": "net.fabricmc:fabric-loader:0.16.9"}]})
mkver("26.2", {"id": "26.2", "type": "release"})
mkver("1.20.1-forge-47.2.0",
      {"inheritsFrom": "1.20.1", "libraries": [{"name": "net.minecraftforge:forge:1.20.1-47.2.0"}]})
mkver("quilt-loader-0.26.0-26.1",
      {"libraries": [{"name": "net.quiltmc:quilt-loader:0.26.0"}]})
mkver("24w14a", {"id": "24w14a", "type": "snapshot"})
bd = vroot / "broken"
bd.mkdir(parents=True)
(bd / "broken.json").write_text("{oops", encoding="utf-8")

vers = mp.detect_mc_versions(game)
check("детект: 5 версий (снапшот и битый json пропущены)", len(vers) == 5)
check("детект: Fabric первыми, свежие MC первыми",
      [(v["loader"], v["mc"]) for v in vers] ==
      [("fabric", "26.2"), ("fabric", "1.20.1"), ("vanilla", "26.2"),
       ("quilt", "26.1"), ("forge", "1.20.1")])
check("детект: mc из id без inheritsFrom + loader_version",
      vers[1]["mc"] == "1.20.1" and vers[1]["loader_version"] == "0.16.9")
check("детект: forge по libraries", vers[4]["loader"] == "forge")
check("детект: поля записи", set(vers[0]) == {"id", "mc", "loader", "loader_version"})
check("детект: пустая папка -> []", mp.detect_mc_versions(tmp / "nope") == [])

print("== 2. detect_prism_versions ==")
prism = tmp / "prism"
inst = prism / "instances" / "MyPack"
inst.mkdir(parents=True)
(inst / "mmc-pack.json").write_text(json.dumps({"components": [
    {"uid": "net.minecraft", "version": "26.2"},
    {"uid": "net.fabricmc.fabric-loader", "version": "0.18.4"}]}), encoding="utf-8")
inst2 = prism / "instances" / "Snap"
inst2.mkdir(parents=True)
(inst2 / "mmc-pack.json").write_text(json.dumps(
    {"components": [{"uid": "net.minecraft", "version": "24w14a"}]}), encoding="utf-8")
with mock.patch.object(mp, "PRISM_DIR", prism):
    pv = mp.detect_prism_versions()
check("prism: одна версия (снапшот пропущен)", len(pv) == 1)
check("prism: fabric + game_dir + пометка prism",
      pv[0]["loader"] == "fabric" and pv[0]["mc"] == "26.2"
      and pv[0]["prism"] is True and pv[0]["game_dir"] == inst / ".minecraft")

print("== 3. pick_mc_version ==")
one = [{"id": "x", "mc": "26.2", "loader": "fabric", "loader_version": None}]
check("pick: одна версия — авто", mp.pick_mc_version(one) is one[0])
check("pick: пусто — None", mp.pick_mc_version([]) is None)
with mock.patch("builtins.input", return_value="2"):
    check("pick: меню — выбор 2", mp.pick_mc_version(vers) is vers[1])
with mock.patch("builtins.input", return_value="0"):
    check("pick: 0 — отмена", mp.pick_mc_version(vers) is None)


def asset(name, tag):
    return {"name": name, "size": 1000,
            "browser_download_url":
                f"https://github.com/Fabulously-Optimized/fabulously-optimized/releases/download/{tag}/{name}"}


rel_1412 = {"tag_name": "v14.1.2", "name": "14.1.2 for 26.2", "draft": False, "prerelease": False,
            "assets": [asset("Fabulously.Optimized.MC.26.2.auto-update.zip", "v14.1.2"),
                       asset("Fabulously.Optimized-14.1.2.zip", "v14.1.2"),
                       asset("Fabulously.Optimized-v14.1.2.mrpack", "v14.1.2")]}
rel_1400 = {"tag_name": "v14.0.0", "name": "14.0.0 for 26.2", "draft": False, "prerelease": False,
            "assets": [asset("Fabulously.Optimized-v14.0.0.mrpack", "v14.0.0")]}
rel_alpha = {"tag_name": "v15.0.0-alpha.1", "name": "15.0.0-alpha.1 for 26.3",
             "draft": False, "prerelease": True,
             "assets": [asset("Fabulously.Optimized-v15.0.0-alpha.1.mrpack", "v15.0.0-alpha.1")]}
rel_beta = {"tag_name": "v15.0.0-beta.2", "name": "15.0.0-beta.2 for 26.2",
            "draft": False, "prerelease": False,
            "assets": [asset("Fabulously.Optimized-v15.0.0-beta.2.mrpack", "v15.0.0-beta.2")]}
rel_draft = {"tag_name": "v14.2.0", "name": "14.2.0 for 26.2", "draft": True, "prerelease": False,
             "assets": [asset("Fabulously.Optimized-v14.2.0.mrpack", "v14.2.0")]}
rel_1350 = {"tag_name": "v13.5.0", "name": "13.5.0 for 26.1.2", "draft": False, "prerelease": False,
            "assets": [asset("Fabulously.Optimized-v13.5.0.mrpack", "v13.5.0")]}
rel_old = {"tag_name": "v5.2.8", "name": "5.2.8", "draft": False, "prerelease": False,
           "assets": [asset("Fabulously.Optimized-5.2.8.mrpack", "v5.2.8")]}
pages = [[rel_alpha, rel_beta, rel_draft, rel_1412, rel_1400, rel_1350, rel_old], [], []]
gh_urls = []


def fake_gh(url, timeout=30):
    gh_urls.append(url)
    if "/releases/tags/" in url:
        return rel_old if url.endswith("/v5.2.8") else {}
    m = re.search(r"[?&]page=(\d+)", url)
    return pages[int(m.group(1)) - 1]


print("== 4. gh_release_for_mc ==")
with mock.patch.object(mc, "_github_get_json", side_effect=fake_gh):
    rel = mp.gh_release_for_mc(FO, "26.2")
check("gh: подобран 14.1.2 for 26.2 (alpha/beta/draft отброшены)",
      bool(rel) and rel["version"] == "14.1.2" and rel["tag"] == "v14.1.2")
check("gh: .mrpack приоритетнее .zip", bool(rel) and rel["mrpack_url"].endswith(".mrpack"))
check("gh: auto-update.zip исключён (не сборка)",
      bool(rel) and rel["zip_name"] == "Fabulously.Optimized-14.1.2.zip")
check("gh: source=github", bool(rel) and rel["source"] == "github")
with mock.patch.object(mc, "_github_get_json", side_effect=fake_gh):
    rel2 = mp.gh_release_for_mc(FO, "26.1.2")
check("gh: точный матч 26.1.2 -> 13.5.0", bool(rel2) and rel2["version"] == "13.5.0")
with mock.patch.object(mc, "_github_get_json", side_effect=fake_gh):
    check("gh: старое имя «5.2.8» без «for MC» не матчится",
          mp.gh_release_for_mc(FO, "1.20.1") is None)
with mock.patch.object(mc, "_github_get_json", side_effect=fake_gh):
    lat = mp.latest_pack_release(FO)
check("latest: самый свежий стабильный 14.1.2 (mc из имени)",
      bool(lat) and lat["version"] == "14.1.2" and lat["mc"] == "26.2")

print("== 5. Modrinth-фолбек + точечный тег для старых версий ==")
mr_versions = [{"version_number": "5.2.8", "version_type": "release",
                "game_versions": ["1.20.1"], "loaders": ["fabric"],
                "files": [{"filename": "Fabulously.Optimized-v5.2.8.mrpack",
                           "url": "https://cdn.modrinth.com/data/x/versions/5.2.8/Fabulously.Optimized-v5.2.8.mrpack",
                           "size": 500}]}]
http_urls = []


def fake_http(url, timeout=30):
    http_urls.append(url)
    return mr_versions


gh_urls.clear()
with mock.patch.object(mc, "_github_get_json", side_effect=fake_gh), \
     mock.patch.object(mc, "_http_get_json", side_effect=fake_http):
    rel_old_found = mp.find_pack_release(FO, "1.20.1")
check("fallback: старый релиз найден через Modrinth -> точечный тег",
      bool(rel_old_found) and rel_old_found["source"] == "github" and rel_old_found["tag"] == "v5.2.8")
check("fallback: скачивание всё равно через GitHub-ассет",
      bool(rel_old_found) and rel_old_found["mrpack_url"].startswith("https://github.com/"))
check("fallback: запрошен /releases/tags/v5.2.8",
      any("/releases/tags/v5.2.8" in u for u in gh_urls))
check("fallback: Modrinth-запрос фильтрует по game_versions",
      any("game_versions=" in u for u in http_urls))
mr_ad = [{"version_number": "9.9.9", "version_type": "beta", "game_versions": ["26.2"],
          "loaders": ["fabric"],
          "files": [{"filename": "Adrenaline-9.9.9.mrpack",
                     "url": "https://cdn.modrinth.com/data/ad/Adrenaline-9.9.9.mrpack", "size": 1}]},
         {"version_number": "1.2.3", "version_type": "release", "game_versions": ["26.2"],
          "loaders": ["fabric"],
          "files": [{"filename": "Adrenaline-1.2.3.mrpack",
                     "url": "https://cdn.modrinth.com/data/ad/Adrenaline-1.2.3.mrpack", "size": 10}]}]
with mock.patch.object(mc, "_http_get_json", return_value=mr_ad):
    rel_ad = mp.find_pack_release(AD, "26.2")
check("modrinth-only: beta отброшена, взят release с CDN",
      bool(rel_ad) and rel_ad["source"] == "modrinth" and rel_ad["version"] == "1.2.3"
      and rel_ad["mrpack_url"].startswith("https://cdn.modrinth.com/"))

print("== 6. Установка .mrpack (офлайн + онлайн, бэкап чужих модов) ==")
mod_data = b"PK\x03\x04sodium-mod-data"
sha = hashlib.sha512(mod_data).hexdigest()
manifest = {"formatVersion": 1, "game": "minecraft", "versionId": "14.1.2",
            "name": "Fabulously Optimized",
            "dependencies": {"minecraft": "26.2", "fabric-loader": "0.18.4"},
            "files": [{"path": "mods/sodium-fabric-0.7.jar", "hashes": {"sha512": sha},
                       "downloads": ["https://cdn.modrinth.com/data/sodium/sodium-fabric-0.7.jar"],
                       "env": {"client": "required"}}]}
local = tmp / "local.mrpack"
with zipfile.ZipFile(local, "w") as z:
    z.writestr("modrinth.index.json", json.dumps(manifest))
    z.writestr("overrides/config/sodium-options.json", '{"quality":1}')
    z.writestr("overrides/options.txt", "gamma:1.0")
wine_dir = Path(cfg.WINE_DIR)
wine_dir.mkdir(parents=True, exist_ok=True)
shutil.copy(local, wine_dir / "local.mrpack")   # офлайн-переопределение через find_local_mrpack

g2 = tmp / "game2"
(g2 / "mods").mkdir(parents=True)
(g2 / "mods" / "old-foreign-mod.jar").write_bytes(b"old")


def fake_mod_dl(mirrors, dest, label, **kw):
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(mod_data)
    return True


with mock.patch.object(mc, "download_file", side_effect=fake_mod_dl), \
     mock.patch.object(mc, "install_fabric_loader", return_value=True), \
     mock.patch.object(mc, "finish_version_install", return_value=True), \
     mock.patch.object(mp, "find_java", return_value=(None, None, "нет")):
    res2 = mp.install_pack(FO, g2, mc="26.2")
check("офлайн: локальный .mrpack установлен", res2 is True)
check("офлайн: мод из манифеста в mods/ (sha512 совпал)",
      (g2 / "mods" / "sodium-fabric-0.7.jar").read_bytes() == mod_data)
check("офлайн: overrides распакованы",
      (g2 / "config" / "sodium-options.json").exists() and (g2 / "options.txt").exists())
backups = list(g2.glob("mods_backup_*"))
check("офлайн: чужой мод ПЕРЕНЕСЁН в mods_backup_* (не удалён)",
      len(backups) == 1 and (backups[0] / "old-foreign-mod.jar").exists()
      and not (g2 / "mods" / "old-foreign-mod.jar").exists())

# онлайн: релиз задан явно, .mrpack качается через github-зеркала; битый кэш — автофикс
(wine_dir / "local.mrpack").unlink()
rel_online = {"tag": "v14.1.2", "version": "14.1.2", "mc": "26.2",
              "mrpack_url": "https://github.com/Fabulously-Optimized/fabulously-optimized/releases/download/v14.1.2/Fabulously.Optimized-v14.1.2.mrpack",
              "mrpack_name": "Fabulously.Optimized-v14.1.2.mrpack",
              "zip_url": None, "zip_name": None, "size": 100, "source": "github"}
cached = wine_dir / rel_online["mrpack_name"]
cached.write_bytes(b"not a zip at all")   # битый кэш
dl_calls = []


def fake_pack_dl(mirrors, dest, label, **kw):
    dl_calls.append((mirrors, dest))
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(local, dest)
    return True


g3 = tmp / "game3"
g3.mkdir()
with mock.patch.object(mp, "download_file", side_effect=fake_pack_dl), \
     mock.patch.object(mc, "download_file", side_effect=fake_mod_dl), \
     mock.patch.object(mc, "install_fabric_loader", return_value=True), \
     mock.patch.object(mc, "finish_version_install", return_value=True), \
     mock.patch.object(mp, "find_java", return_value=(None, None, "нет")):
    res3 = mp.install_pack(FO, g3, mc="26.2", rel=rel_online)
check("онлайн: битый кэш перекачан, сборка установлена",
      res3 is True and (g3 / "mods" / "sodium-fabric-0.7.jar").exists())
check("онлайн: качали через github-зеркала",
      bool(dl_calls) and any("github.com" in u for _, u in dl_calls[0][0]))

print("== 7. cmd_optpacks: нет скачанных версий -> свежий релиз с нуля ==")
g4 = tmp / "game4"
g4.mkdir()
with mock.patch.object(mp, "choose_minecraft_dir", return_value=g4), \
     mock.patch.object(mp, "PRISM_DIR", tmp / "no_prism"), \
     mock.patch.object(mp, "latest_pack_release", return_value=rel_online), \
     mock.patch.object(mp, "download_file", side_effect=fake_pack_dl), \
     mock.patch.object(mc, "download_file", side_effect=fake_mod_dl), \
     mock.patch.object(mc, "install_fabric_loader", return_value=True), \
     mock.patch.object(mc, "finish_version_install", return_value=True), \
     mock.patch.object(mp, "find_java", return_value=(None, None, "нет")):
    res4 = mp.cmd_optpacks(pack_id="fabulously-optimized")
check("cmd_optpacks: свежий релиз поставлен с нуля (Fabric-профиль сам)",
      res4 is True and (g4 / "mods" / "sodium-fabric-0.7.jar").exists())

print("== 8. Команды/меню: optpacks есть, ofps/luxium нет, fo — обёртка ==")
check("optpacks в EXPECTED_COMMANDS", "optpacks" in EXPECTED_COMMANDS)
check("ofps удалён из EXPECTED_COMMANDS", "ofps" not in EXPECTED_COMMANDS)
for k in ("optpacks", "сборки", "майнкрафт сборки", "minecraft optpacks"):
    check(f"реестр UI содержит '{k}'", k in ui.COMMAND_REGISTRY)
check("ofps удалён из реестра UI", "ofps" not in ui.COMMAND_REGISTRY)
for name in ("setup_optimized_fps", "install_luxium_mod", "install_luxium_fabric_mod",
             "install_sodium_for_luxium", "install_embeddium_mod", "unpack_mrpack_forge",
             "_pick_fo_release", "_fo_fixed_release", "_fo_pinned_release",
             "_finish_fo_luxium", "LUXIUM_FILES_API"):
    check(f"minecraft: {name} удалён", not hasattr(mc, name))
check("config: Luxium/ofps-константы удалены",
      not any(hasattr(cfg, n) for n in ("OFPS_MODRINTH_API", "EMBEDDIUM_VERSIONS_API",
                                        "SODIUM_VERSIONS_API", "FO_1201_MRPACK_URL",
                                        "FO_OFFICIAL_MRPACK_URL", "LUXIUM_MC_SIDE")))
called = {}


def fake_cmd_optpacks(pack_id=None):
    called["pack_id"] = pack_id
    return True


with mock.patch.object(mp, "cmd_optpacks", side_effect=fake_cmd_optpacks):
    res_fo = mc.setup_fabulously_optimized()
check("fo — обёртка над cmd_optpacks(pack_id='fabulously-optimized')",
      res_fo is True and called.get("pack_id") == "fabulously-optimized")
called2 = {}
with mock.patch.object(ui, "cmd_optpacks", side_effect=lambda *a, **k: called2.update(hit=True)):
    last, cont = ui.process_input("сборки", None)
check("маршрутизация «сборки» -> cmd_optpacks", bool(cont and called2.get("hit")))
menu_src = inspect.getsource(mc.cmd_minecraft)
check("меню: пункт 3 — «Сборки на оптимизацию» + cmd_optpacks",
      "Сборки на оптимизацию" in menu_src and "cmd_optpacks" in menu_src)
check("меню: пункт 9 (шейдеры) сохранён", "9" in menu_src and "cmd_shaders" in menu_src)
check("меню: пункт 10/ofps удалён",
      "setup_optimized_fps" not in menu_src and 'choice == "10"' not in menu_src)

print()
if fails:
    print(f"ПРОВАЛОВ: {len(fails)} -> {fails}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ MODPACKS ПРОЙДЕНЫ")
shutil.rmtree(tmp, ignore_errors=True)
