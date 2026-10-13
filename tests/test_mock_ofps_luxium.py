#!/usr/bin/env python3
"""Mock-тесты установки Optimized fps (Forge) и Luxium — без сети.

Подменяются только сетевые точки входа modules.minecraft
(_http_get_json / download_file) — проверяется ЛОГИКА выбора релиза,
извлечения профиля Forge из installer.jar, фильтра Oculus и порядка
источников Luxium (локальный JAR из репозитория важнее интернета).

Запуск: python tests/test_mock_ofps_luxium.py
"""
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_ofps_")
os.environ["WI_FAKE_HOME"] = "1"
# Без ключа CurseForge API — тест фиксирует поведение «ключа нет»
os.environ.pop("WI_CF_API_KEY", None)

from modules import minecraft as mc  # noqa: E402
from modules.hash_utils import verify_sha1  # noqa: E402


fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


TMP = Path(tempfile.mkdtemp(prefix="mock_ofps_"))

# В тестовом HOME нет Luxium-файлов; в реальном репозитории они есть —
# изолируем поиск локальных jar, перенаправляя REPO_ROOT/WINE_DIR в TMP.
LUX_HOME = TMP / "luxhome"
LUX_HOME.mkdir()
mc.REPO_ROOT = LUX_HOME
mc.WINE_DIR = LUX_HOME

FORGE_DEP = {"project_id": "nUc7rf2x", "version_id": None}
NEO_FORGE_DEP = {"project_id": "gc8mA4Gz", "version_id": None}


def mrpack_bytes():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("modrinth.index.json", "{}")
    return buf.getvalue()


def v_file(url="https://example.com/pack.mrpack"):
    return [{"filename": "optimized-fps.mrpack", "url": url,
             "hashes": {}, "filesize": 123456}]


def make_release(ver, gvs, deps, files=None):
    return {"version_number": ver, "version_type": "release",
            "game_versions": gvs, "dependencies": deps,
            "files": files if files is not None else v_file()}


# ═══════════ 1. _pick_ofps_release: пин и forge-фильтр ═══════════
print("== 1. Выбор релиза Optimized fps ==")

pinned_forge = make_release("2.4.10", ["1.20.1"], [FORGE_DEP])
fresh_neoforge = make_release("4.4.0", ["26.1"], [NEO_FORGE_DEP])
older_forge = make_release("2.4.9", ["1.20.1"], [FORGE_DEP])
no_mrpack = make_release("2.4.8", ["1.20.1"], [FORGE_DEP], files=[])

# 1a. Pinned-версия доступна -> берётся она, список версий не трогаем
with mock.patch.object(mc, "_http_get_json", return_value=pinned_forge) as gj:
    rel = mc._pick_ofps_release()
check("pinned bf2aWUzR (Forge 1.20.1) выбран", rel and rel["version"] == "2.4.10")
check("запрошен именно /v2/version/<id>",
      gj.call_args[0][0].endswith("/v2/version/" + mc.OFPS_FORGE_VERSION_ID))

# 1b. Пин недоступен -> фолбек: первый release с forge + 1.20.x,
#     свежие NeoForge-релизы и версии без .mrpack пропускаются
def fake_json_fallback(url, timeout=30):
    if "/v2/version/" in url:
        raise RuntimeError("404 pinned")
    return [fresh_neoforge, no_mrpack, older_forge]

with mock.patch.object(mc, "_http_get_json", side_effect=fake_json_fallback):
    rel = mc._pick_ofps_release()
check("фолбек: NeoForge 4.4.0 и версия без .mrpack пропущены, "
      "взят Forge 2.4.9", rel and rel["version"] == "2.4.9")

# 1c. Подходящих Forge-релизов нет -> понятная ошибка
def fake_json_none(url, timeout=30):
    if "/v2/version/" in url:
        raise RuntimeError("404 pinned")
    return [fresh_neoforge]

with mock.patch.object(mc, "_http_get_json", side_effect=fake_json_none):
    try:
        mc._pick_ofps_release()
        raised = False
    except RuntimeError:
        raised = True
check("нет Forge 1.20.x релизов -> RuntimeError", raised)


# ═══════════ 2. _forge_build_from_metadata ═══════════
print("== 2. Сборка Forge из maven-metadata.xml ==")

METADATA_XML = """<metadata><versioning><versions>
<version>1.20.1-47.1.0</version>
<version>1.20.1-47.4.3</version>
<version>1.20.1-47.4.26</version>
<version>1.20.1-47.2.0</version>
<version>1.20.2-48.1.0</version>
</versions></versioning></metadata>"""


class FakeRespCtx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return METADATA_XML.encode()


with mock.patch.object(mc, "_http_get", return_value=FakeRespCtx()):
    build = mc._forge_build_from_metadata("1.20.1")
check("максимум 47.4.26 (не лексикографически 47.4.3/47.2.0)", build == "47.4.26")

with mock.patch.object(mc, "_http_get", return_value=FakeRespCtx()):
    check("для 1.20.2 своя ветка", mc._forge_build_from_metadata("1.20.2") == "48.1.0")
    check("несуществующая MC -> None", mc._forge_build_from_metadata("1.19.9") is None)

# promotions_slim мёртв (404) -> фолбек на metadata
with mock.patch.object(mc, "_http_get_json", side_effect=RuntimeError("404")), \
     mock.patch.object(mc, "_http_get", return_value=FakeRespCtx()):
    check("_forge_build_for падает на maven-metadata",
          mc._forge_build_for("1.20.1") == "47.4.26")


# ═══════════ 3. _forge_profile_from_installer ═══════════
print("== 3. Профиль Forge из installer.jar ==")

PROFILE = {"id": "1.20.1-forge-47.4.3", "inheritsFrom": "1.20.1",
           "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher",
           "libraries": [{"name": "net.minecraftforge:forge:1.20.1-47.4.3"}]}


def installer_zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def fake_download_ok(mirrors, dest, label, **kw):
    Path(dest).write_bytes(installer_zip({"version.json": json.dumps(PROFILE)}))
    return True


def fake_download_fail(mirrors, dest, label, **kw):
    return False


orig_wine_dir = mc.WINE_DIR
mc.WINE_DIR = TMP
try:
    with mock.patch.object(mc, "download_file", side_effect=fake_download_ok):
        prof = mc._forge_profile_from_installer("1.20.1", "47.4.3")
    check("profile извлечён из installer.jar",
          prof and prof.get("mainClass", "").startswith("cpw.mods"))
    check("библиотеки сохранены", bool(prof and prof.get("libraries")))

    with mock.patch.object(mc, "download_file", side_effect=fake_download_fail):
        check("installer недоступен -> None (дальше фолбеки URL/заглушка)",
              mc._forge_profile_from_installer("1.20.1", "47.4.3") is None)

    def fake_download_broken(mirrors, dest, label, **kw):
        Path(dest).write_bytes(b"not a zip")
        return True

    with mock.patch.object(mc, "download_file", side_effect=fake_download_broken):
        check("битый installer -> None без исключения",
              mc._forge_profile_from_installer("1.20.1", "47.4.3") is None)
finally:
    mc.WINE_DIR = orig_wine_dir


# ═══════════ 4. Фильтр файлов .mrpack (Oculus / серверное) ═══════════
print("== 4. Пропуск Oculus и серверных файлов ==")
sk = mc._ofps_skip_entry
check("oculus-мод пропускается", sk({"path": "mods/oculus-mc1.20.1-1.6.9.jar",
                                     "env": {}}))
check("мод с -oculus в имени пропускается",
      sk({"path": "mods/some-dep-oculus.jar", "env": {}}))
check("Embeddium остаётся", not sk({"path": "mods/embeddium-0.3.1.jar", "env": {}}))
check("серверный файл пропускается",
      sk({"path": "mods/server-only.jar", "env": {"client": "unsupported"}}))
check("res/ файлы не режем", not sk({"path": "resources/whatever", "env": {}}))

game = TMP / "game"
(game / "mods").mkdir(parents=True, exist_ok=True)
(game / "mods" / "oculus-mc1.20.1-1.6.9.jar").write_bytes(b"x")
(game / "mods" / "embeddium.jar").write_bytes(b"y")
removed = mc._remove_oculus_from_mods(game)
check("_remove_oculus_from_mods удалил oculus и не тронул embeddium",
      removed == 1 and (game / "mods" / "embeddium.jar").exists()
      and not (game / "mods" / "oculus-mc1.20.1-1.6.9.jar").exists())


# ═══════════ 5. install_luxium_mod: порядок источников ═══════════
print("== 5. Luxium: локальный файл важнее сети ==")


def make_fake_lux(path):
    """Корректный zip-«мод» >5 МБ (append-блобом, чтобы EOCD читался)."""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mods/luxium.accesswidener", "dummy")
        z.writestr("assets/blob.bin", os.urandom(6 * 1024 * 1024))
    return path


game2 = TMP / "game2"
game2.mkdir()
lux_jar = make_fake_lux(TMP / "Luxium-2.8.0.jar")

orig_repo_root = mc.REPO_ROOT
mc.REPO_ROOT = TMP           # «клон репозитория» для теста
try:
    with mock.patch.object(mc, "_http_get_json",
                           side_effect=AssertionError("сеть не нужна")):
        ok_flag = mc.install_luxium_mod(game2)
    check("JAR из корня репозитория скопирован в mods/ без сети",
          ok_flag and (game2 / "mods" / "Luxium-2.8.0.jar").exists())

    # уже установлен -> повторный вызов не копирует заново и не лезет в сеть
    with mock.patch.object(mc, "_http_get_json",
                           side_effect=AssertionError("сеть не нужна")):
        check("повторная установка = no-op (уже стоит)",
              mc.install_luxium_mod(game2))

    # ни локального файла, ни кэша, ни Modrinth, ни CF-ключа -> False + warn
    shutil.rmtree(TMP / "game3", ignore_errors=True)
    game3 = TMP / "game3"
    game3.mkdir()
    lux_jar.unlink()
    cache3 = TMP / "cache3"
    cache3.mkdir()
    with mock.patch.object(mc, "WINE_DIR", cache3), \
         mock.patch.object(mc, "_http_get_json", side_effect=RuntimeError("404")), \
         mock.patch.object(mc, "download_file", return_value=False):
        check("без локального файла и сети -> честный False",
              mc.install_luxium_mod(game3) is False)

    # CurseForge API c ключом: JSON {data: url} подхватывается
    cf_calls = []

    def fake_cf(mirrors, dest, label, **kw):
        cf_calls.append(mirrors[0])
        make_fake_lux(Path(dest))
        return True

    game4 = TMP / "game4"
    game4.mkdir()
    cache4 = TMP / "cache4"
    cache4.mkdir()
    with mock.patch.object(mc, "WINE_DIR", cache4), \
         mock.patch.dict(os.environ, {"WI_CF_API_KEY": "testkey"}), \
         mock.patch.object(mc, "_http_get_json",
                           return_value={"data": "https://edge.forgecdn.net/x.jar"}), \
         mock.patch.object(mc, "download_file", side_effect=fake_cf):
        check("WI_CF_API_KEY: Luxium ставится через CurseForge API",
              mc.install_luxium_mod(game4)
              and cf_calls and cf_calls[0][0] == "CurseForge API")

    # битый (<5 МБ / не zip) локальный jar игнорируется — код идёт в сеть
    bad = TMP / "Luxium-broken.jar"
    bad.write_bytes(b"not a zip at all")
    game5 = TMP / "game5"
    game5.mkdir()
    cache5 = TMP / "cache5"
    cache5.mkdir()
    with mock.patch.object(mc, "WINE_DIR", cache5), \
         mock.patch.object(mc, "_http_get_json", side_effect=RuntimeError("404")), \
         mock.patch.object(mc, "download_file", return_value=False):
        check("битый локальный jar не принимается за мод",
              mc.install_luxium_mod(game5) is False)
finally:
    mc.REPO_ROOT = orig_repo_root


# ═══════════ 6. install_embeddium_mod: офлайн-подхват и зеркала CDN ═══════════
print("== 6. Embeddium: локальный jar, no-op, зеркала Modrinth CDN ==")


def make_fake_embed(path):
    """Корректный zip-«мод» >200 КБ (порог _local_mod_jars)."""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/mods.toml", 'modId="embeddium"\n')
        z.writestr("assets/blob.bin", os.urandom(300 * 1024))
    return path


emb_home = TMP / "embhome"
emb_home.mkdir()
orig_repo, orig_wine = mc.REPO_ROOT, mc.WINE_DIR
mc.REPO_ROOT = emb_home
mc.WINE_DIR = emb_home
try:
    # jar ЛЮБОГО имени в «корне репо» подхватывается без сети
    game_e1 = TMP / "gameE1"
    game_e1.mkdir()
    fake_emb = emb_home / "My Custom Embeddium.jar"
    make_fake_embed(fake_emb)
    # pin-валидация распространяется только на закоммиченный в репо файл;
    # для мока считаем этот jar ожидаемым (сверку с реальным пином проверяем ниже)
    with mock.patch.object(mc, "EMBEDDIUM_SHA1_PIN",
                           verify_sha1(fake_emb, mc.EMBEDDIUM_SHA1_PIN)[1]), \
         mock.patch.object(mc, "_http_get_json",
                           side_effect=AssertionError("сеть не нужна")):
        check("Embeddium: локальный jar любого имени скопирован офлайн",
              mc.install_embeddium_mod(game_e1)
              and (game_e1 / "mods" / "My Custom Embeddium.jar").exists())

    # уже стоит -> no-op, сеть не трогаем
    with mock.patch.object(mc, "_http_get_json",
                           side_effect=AssertionError("сеть не нужна")):
        check("Embeddium: повторная установка = no-op",
              mc.install_embeddium_mod(game_e1))

    # ни файла, ни сети -> честный False
    game_e2 = TMP / "gameE2"
    game_e2.mkdir()
    (emb_home / "My Custom Embeddium.jar").unlink()
    with mock.patch.object(mc, "_http_get_json", side_effect=RuntimeError("404")), \
         mock.patch.object(mc, "download_file", return_value=False):
        check("Embeddium: без файла и сети -> False",
              mc.install_embeddium_mod(game_e2) is False)

    # Modrinth API: фильтр по версии из mods.toml ([0.3.31,0.4)) + MC 1.20.1,
    # скачивание по прямому URL cdn.modrinth.com (рабочих зеркал не существует)
    def emb_files(url, timeout=30):
        assert url.startswith(mc.EMBEDDIUM_VERSIONS_API), url

        def ver(vn, loaders, fname=None):
            return {
                "version_number": vn, "game_versions": ["1.20.1"],
                "loaders": loaders, "status": "listed", "env": {},
                "files": [{"filename": fname or f"embeddium-{vn}.jar",
                           "url": "https://cdn.modrinth.com/data/sk9rgfiA/"
                                  + vn.replace(".", "_") + ".jar",
                           "hashes": {}}],
            }
        return [
            ver("0.5.4", ["forge"]),                       # вне диапазона
            ver("0.3.30", ["forge"]),                      # ниже минимума
            ver("0.3.31", ["fabric"]),                     # не forge
            {"version_number": "0.4.0", "game_versions": ["1.20.1"],
             "loaders": ["forge"], "status": "alpha", "env": {},
             "files": [{"filename": "embeddium-0.4.0-beta.jar",
                        "url": "https://cdn.modrinth.com/data/sk9rgfiA/beta.jar",
                        "hashes": {}}]},                  # не release
            {"version_number": "0.3.31+mc1.20.1",
             "game_versions": ["1.20.1"], "loaders": ["forge"],
             "status": "listed", "env": {},
             "files": [{"filename": "embeddium-0.3.31+mc1.20.1.pack",
                        "url": "https://cdn.modrinth.com/data/sk9rgfiA/no.jar",
                        "hashes": {}},                     # не .jar — пропускаем
                       {"filename": "embeddium-0.3.31+mc1.20.1.jar",
                        "url": "https://cdn.modrinth.com/data/sk9rgfiA/emb.jar",
                        "hashes": {}}]},                   # подходит
        ]

    emb_dl = []

    def fake_emb_download(mirrors, dest, label, **kw):
        emb_dl.append([m[1] for m in mirrors])
        make_fake_embed(Path(dest))
        return True

    game_e3 = TMP / "gameE3"
    game_e3.mkdir()
    with mock.patch.object(mc, "_http_get_json", side_effect=emb_files), \
         mock.patch.object(mc, "download_file", side_effect=fake_emb_download):
        ok_e3 = mc.install_embeddium_mod(game_e3)
    check("Embeddium: взята версия из диапазона mods.toml (0.3.31, не 0.5.4)",
          ok_e3 and (game_e3 / "mods" / "embeddium-0.3.31+mc1.20.1.jar").exists())
    urls = emb_dl[0] if emb_dl else []
    check("Embeddium: alpha/beta-версии отсеиваются фильтром status",
          all("beta" not in u for u in emb_dl[0]))
    check("Embeddium: качаем по прямому cdn-URL (рабочих зеркал нет, см. MRCDN_PROXIES)",
          len(urls) == 1 and urls[0] == "https://cdn.modrinth.com/data/sk9rgfiA/emb.jar")
finally:
    mc.REPO_ROOT, mc.WINE_DIR = orig_repo, orig_wine


    # SHA-pin: битая/подменённая копия из КОРНЯ РЕПО отвергается офлайн,
    # сеть не трогается вовсе -> честный False с подсказкой
    game_e5 = TMP / "gameE5"
    game_e5.mkdir()
    make_fake_embed(emb_home / "embeddium-tampered.jar")   # sha1 != PIN
    with mock.patch.object(mc, "_http_get_json",
                           side_effect=AssertionError("сеть не нужна")), \
         mock.patch.object(mc, "download_file", return_value=False):
        check("Embeddium: jar из repo_root с неверным SHA-1 отвергнут (False)",
              mc.install_embeddium_mod(game_e5) is False
              and not (game_e5 / "mods" / "embeddium-tampered.jar").exists())

    # jar из КЭША (WINE_DIR, не REPO_ROOT) принимается без сверки pin —
    # это осознанный выбор пользователя
    game_e6 = TMP / "gameE6"
    game_e6.mkdir()
    cache_jar = emb_home / "embeddium-from-cache.jar"
    make_fake_embed(cache_jar)
    cache_dir = TMP / "embcache"
    cache_dir.mkdir()
    shutil.copy2(cache_jar, cache_dir / cache_jar.name)
    empty_repo = TMP / "emproot"
    empty_repo.mkdir()
    mc.REPO_ROOT = empty_repo             # REPO_ROOT пуст -> jar только в кэше
    mc.WINE_DIR = cache_dir
    with mock.patch.object(mc, "_http_get_json",
                           side_effect=AssertionError("сеть не нужна")):
        check("Embeddium: jar из кэша принимается без сверки pin",
              mc.install_embeddium_mod(game_e6)
              and (game_e6 / "mods" / "embeddium-from-cache.jar").exists())
    mc.REPO_ROOT = emb_home
    cache_jar.unlink()
    (emb_home / "embeddium-tampered.jar").unlink()

# ═══════════ 7. Парсер mods.toml Luxium (реальный формат [[dependencies.*]]) ═══════════
print("== 7. embeddium_version_range: чтение mods.toml ==")

MODS_TOML = '''modLoader="javafml"
loaderVersion="[47,)"
[[mods]]
modId="luxium"
[[dependencies.luxium]]
modId="forge"
mandatory=true
versionRange="[47.1.3,)"
[[dependencies.luxium]]
modId="embeddium"
mandatory=true
versionRange="[0.3.31,0.4)"
[[dependencies.luxium]]
modId="optionalthing"
mandatory=false
versionRange="[9.9,)"
'''

emb_home2 = TMP / "embhome2"
emb_home2.mkdir()
with zipfile.ZipFile(emb_home2 / "Luxium-test.jar", "w") as z:
    z.writestr("META-INF/mods.toml", MODS_TOML)
import modules.config as cfg  # noqa: E402
orig_cfg_repo = cfg.REPO_ROOT
cfg.REPO_ROOT = emb_home2
try:
    deps = cfg.luxium_required_deps()
    check("парсер читает секции [[dependencies.luxium]]",
          deps.get("embeddium") == ("0.3.31", "0.4"))
    check("forge-зависимость тоже распарсена",
          deps.get("forge") == ("47.1.3", None))
    check("mandatory=false игнорируется", "optionalthing" not in deps)
    check("embeddium_version_range() согласована с парсером",
          cfg.embeddium_version_range() == ("0.3.31", "0.4"))
finally:
    cfg.REPO_ROOT = orig_cfg_repo

check("embeddium_version_range доступна из minecraft (импортирована)",
      callable(mc.embeddium_version_range))
check("_ver_tuple сравнивает числа, а не строки",
      mc._ver_tuple("0.3.31") < mc._ver_tuple("0.4")
      and mc._ver_tuple("0.10.0") > mc._ver_tuple("0.9.9"))


print()
if fails:
    print(f"ПРОВАЛОВ: {len(fails)} -> {fails}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ")
shutil.rmtree(TMP, ignore_errors=True)
