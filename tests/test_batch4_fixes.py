#!/usr/bin/env python3
"""Батч 4: аудит — запас диска, битые библиотеки, Vulkan 1.0, selfupdate/cleanup,
zip-slip модпаков, параллельный префетч, атомарность миров, mc-doctor compile-once.

Без сети: загрузки/vulkaninfo/javac/disk_usage мокаются. Стиль — test_batch1_fixes.
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import download, state, prefix, wine, commands  # noqa: E402
from modules import settings, worlds, net, shaders, mcdoctor, gamemode  # noqa: E402
import modules.minecraft as mc  # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="batch4_"))

print("== 1. Пропорциональный запас места на диске ==")
dest = tmp / "dl" / "x.jar"
dest.parent.mkdir(parents=True, exist_ok=True)


def fake_manual(name, url, d, silent=False):
    d.write_bytes(b"PK\x03\x04" + b"\x00" * 2000)
    return True


with mock.patch.object(download.shutil, "disk_usage", return_value=SimpleNamespace(free=2 * 1024 * 1024)), \
     mock.patch.object(download, "get_aria2c_path", return_value=None), \
     mock.patch.object(download, "try_download_manual", side_effect=fake_manual):
    check("2 МБ свободно: крошечная закачка не блокируется",
          download.download_file([("m", "https://x/x.jar")], dest, "X", min_size_mb=0, silent=True) is True)
dest.unlink()
with mock.patch.object(download.shutil, "disk_usage", return_value=SimpleNamespace(free=512 * 1024)):
    check("512 КБ свободно: крошечная закачка блокируется",
          download.download_file([("m", "https://x/x.jar")], dest, "X", min_size_mb=0, silent=True) is False)
attempted = []


def fake_manual_fail(name, url, d, silent=False):
    attempted.append(1)
    return False


with mock.patch.object(download.shutil, "disk_usage", return_value=SimpleNamespace(free=100 * 1024 * 1024)), \
     mock.patch.object(download, "get_aria2c_path", return_value=None), \
     mock.patch.object(download, "try_download_manual", side_effect=fake_manual_fail):
    download.download_file([("m", "https://x/big.tar.gz")], tmp / "dl" / "big.tar.gz", "B",
                           min_size_mb=50, silent=True)
check("100 МБ свободно: 50-МБ закачка не блокируется запасом (раньше +200 МБ)", bool(attempted))

print("== 2. Битая библиотека: несовпадение размера ==")
gd = tmp / "game"
gd.mkdir()
sha_data = hashlib.sha1(b"data").hexdigest()
art = {"path": "a/b.jar", "url": "https://x/a/b.jar", "size": 4, "sha1": sha_data}
bad = gd / "libraries" / "a" / "b.jar"
bad.parent.mkdir(parents=True)
bad.write_bytes(b"PK\x03\x04" + b"junk" * 100)


def lib_dl(mirrors, d, label, **kw):
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_bytes(b"data")
    return True


with mock.patch.object(mc, "download_file", side_effect=lib_dl):
    got = mc._prefetch_lib_artifact(gd, art)
check("битый размер в кэше -> перекачан в том же проходе", got is True and bad.read_bytes() == b"data")
art_bad = {"path": "a/c.jar", "url": "https://x/a/c.jar", "size": 999}
with mock.patch.object(mc, "download_file", side_effect=lib_dl):
    got2 = mc._prefetch_lib_artifact(gd, art_bad)
check("размер не совпал после закачки -> False", got2 is False)
check("битый файл удалён (как при SHA-1)", not (gd / "libraries" / "a" / "c.jar").exists())

print("== 3. _lib_for_linux: rules с features ==")
check("features-only allow (демо) -> False",
      mc._lib_for_linux({"rules": [{"action": "allow", "features": {"is_demo_user": True}}]}) is False)
check("allow + features-disallow -> True на обычном запуске",
      mc._lib_for_linux({"rules": [{"action": "allow"},
                                   {"action": "disallow", "features": {"is_demo_user": True}}]}) is True)

print("== 4. Vulkan 1.0 не считается legacy ==")


def reset_vulkan():
    for attr in ("_cache", "_summary"):
        if hasattr(prefix.vulkan_ok, attr):
            delattr(prefix.vulkan_ok, attr)


def fake_summary(api):
    return f"GPU0:\n\tapiVersion = {api}\n\tdeviceName = Intel(R) UHD Graphics\n"


for api, want in [("1.0.175", False), ("1.1.130", True), ("1.2.195", True), ("1.3.289", False)]:
    reset_vulkan()
    with mock.patch.object(prefix.shutil, "which", return_value="/usr/bin/vulkaninfo"), \
         mock.patch.object(prefix.subprocess, "run",
                           return_value=subprocess.CompletedProcess([], 0, stdout=fake_summary(api), stderr="")):
        check(f"dxvk_legacy_needed(Vulkan {api}) = {want}", prefix.dxvk_legacy_needed() is want)
reset_vulkan()

print("== 5. download_dxvk: Vulkan 1.0 и частичный архив ==")
wt = tmp / "winemod"
wt.mkdir()
no_dxvk = wt / "dxvk"
with mock.patch.object(wine, "DXVK_DIR", no_dxvk), \
     mock.patch.object(wine, "WINE_DIR", wt), \
     mock.patch.object(prefix, "vulkan_api_version", return_value=(1, 0)), \
     mock.patch.object(wine, "download_file", side_effect=AssertionError("не должна качать")):
    check("Vulkan 1.0: DXVK пропускается entirely", wine.download_dxvk(silent=True) is False)


def dl_partial(mirrors, dest, label, **kw):
    dest.write_bytes(b"\x1f\x8bpartial")
    return False


with mock.patch.object(wine, "DXVK_DIR", no_dxvk), \
     mock.patch.object(wine, "WINE_DIR", wt), \
     mock.patch.object(prefix, "vulkan_api_version", return_value=None), \
     mock.patch.object(prefix, "dxvk_legacy_needed", return_value=False), \
     mock.patch.object(wine, "download_file", side_effect=dl_partial):
    check("все версии упали -> False", wine.download_dxvk(silent=True) is False)
check("частичный dxvk.tar.gz удалён (нет Range-склейки версий)", not (wt / "dxvk.tar.gz").exists())

print("== 6. selfupdate: stale-модули удаляются ==")
root = tmp / "new"
(root / "modules").mkdir(parents=True)
(root / "modules" / "a.py").write_text("x = 1\n", encoding="utf-8")
(root / "wine.py").write_text("y = 2\n", encoding="utf-8")
app = tmp / "app"
(app / "modules").mkdir(parents=True)
(app / "modules" / "a.py").write_text("old\n", encoding="utf-8")
(app / "modules" / "stale.py").write_text("stale = 1\n", encoding="utf-8")
(app / "wine.py").write_text("old\n", encoding="utf-8")
bak = tmp / "bak"
check("selfupdate -> True", commands._apply_update(root, app, bak) is True)
check("stale-модуль удалён", not (app / "modules" / "stale.py").exists())
check("stale-модуль сохранён в бэкапе", (bak / "modules" / "stale.py").read_text(encoding="utf-8") == "stale = 1\n")

print("== 7. cleanup: JDK-архивы в ~/java ==")
wd = tmp / "wineport"
jd = tmp / "java"
wd.mkdir()
jd.mkdir()
(jd / "jdk21.tar.gz").write_bytes(b"j" * 100)
(wd / "dxvk.tar.gz").write_bytes(b"d" * 100)
with mock.patch.object(commands, "WINE_DIR", wd), mock.patch.object(commands, "JAVA_DIR", jd):
    names = sorted(p.name for p in commands._cleanup_candidates())
check("cleanup видит jdk21.tar.gz в JAVA_DIR", names == ["dxvk.tar.gz", "jdk21.tar.gz"])

print("== 8. Forge installer: tmp не остаётся ==")
fwd = tmp / "forgewd"
fwd.mkdir()
prof = {"libraries": [{"name": "x:y:1"}], "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher"}


def inst_dl(mirrors, dest, label, **kw):
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr("version.json", json.dumps(prof))
    return True


with mock.patch.object(mc, "WINE_DIR", fwd), mock.patch.object(mc, "download_file", side_effect=inst_dl):
    gotp = mc._forge_profile_from_installer("1.20.1", "47.4.3")
check("профиль извлечён", bool(gotp and gotp.get("libraries")))
check("installer.jar.tmp удалён после успеха", not list(fwd.glob("*.tmp")))

print("== 9. zip-slip в модпаках ==")
game = tmp / "mc_game"
game.mkdir()
mp = tmp / "evil.mrpack"
with zipfile.ZipFile(mp, "w") as z:
    z.writestr("modrinth.index.json", json.dumps({"dependencies": {"minecraft": "1.20.1"}, "files": []}))
    z.writestr("overrides/../evil.txt", "pwned")
    z.writestr("overrides/config/ok.json", "{}")
with mock.patch.object(mc, "download_file", side_effect=AssertionError("сеть не нужна")):
    rc = mc.unpack_mrpack_to_game(mp, game)
check("mrpack распакован", rc is True)
check("zip-slip: evil.txt вне игры не создан", not (tmp / "evil.txt").exists())
check("обычный override распакован", (game / "config" / "ok.json").exists())
manifest = {"files": [{"path": "../evil2.jar", "downloads": ["https://x/evil2.jar"], "hashes": {}}]}
with mock.patch.object(mc, "download_file", side_effect=AssertionError("опасный путь должен быть пропущен")):
    n = mc.unpack_mod_files(manifest, game)
check("unpack_mod_files: ../ путь пропущен", n == 0 and not (tmp / "evil2.jar").exists())

print("== 10. Атомарная запись: параллельные потоки ==")
af = tmp / "atomic.json"
errors = []


def writer(i):
    try:
        for k in range(10):
            state.atomic_write_text(af, json.dumps({"i": i, "k": k}))
    except Exception as e:
        errors.append(e)


threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("параллельная запись: без ошибок", not errors)
check("параллельная запись: валидный json", isinstance(json.loads(af.read_text(encoding="utf-8")), dict))
check("параллельная запись: tmp-файлов не осталось", not list(tmp.glob("atomic.json.*.tmp")))

print("== 11. Битые history/settings не роняют ==")
hf = tmp / "history.json"
hf.write_text(json.dumps({"games": ["junk", {"nopath": 1}, {"path": "/g/a.exe", "count": 2}],
                          "last_game": "/g/a.exe"}), encoding="utf-8")
with mock.patch.object(settings, "HISTORY_FILE", hf):
    data = settings.load_history()
check("битые записи истории отфильтрованы", data["games"] == [{"path": "/g/a.exe", "count": 2}])
sf = tmp / "settings.json"
sf.write_text("[1, 2, 3]", encoding="utf-8")
with mock.patch.object(settings, "SETTINGS_FILE", sf):
    s = settings.load_settings()
check("settings-не-dict -> дефолты", s.get("log_keep_days") == 30)

print("== 12. _weak_gpu: все устройства ==")


def reset_weak():
    if hasattr(shaders._weak_gpu, "_cache"):
        delattr(shaders._weak_gpu, "_cache")


reset_weak()
with mock.patch.object(shaders.shutil, "which", return_value="/usr/bin/vulkaninfo"), \
     mock.patch.object(shaders.subprocess, "run",
                       return_value=subprocess.CompletedProcess(
                           [], 0, stdout="deviceName = llvmpipe (LLVM 15)\ndeviceName = Intel(R) UHD Graphics 620", stderr="")):
    check("llvmpipe первый + Intel iGPU -> weak True", shaders._weak_gpu() is True)
reset_weak()
with mock.patch.object(shaders.shutil, "which", return_value="/usr/bin/vulkaninfo"), \
     mock.patch.object(shaders.subprocess, "run",
                       return_value=subprocess.CompletedProcess(
                           [], 0, stdout="deviceName = Intel(R) UHD Graphics 620\ndeviceName = NVIDIA GeForce GTX 1660", stderr="")):
    check("гибрид Intel+NVIDIA -> weak False", shaders._weak_gpu() is False)
reset_weak()

print("== 13. Выбор папки Minecraft: номер 0 ==")
orig_find = prefix.find_minecraft_dirs
prefix.find_minecraft_dirs = lambda limit=12: [tmp / "a", tmp / "b", tmp / "c"]
with mock.patch("builtins.input", return_value="0"):
    check("ввод '0' -> первая папка (не последняя)", prefix.choose_minecraft_dir(auto=False) == tmp / "a")
prefix.find_minecraft_dirs = orig_find

print("== 14. Миры: атомарная копия ==")
srcw = tmp / "world_src"
(srcw / "region").mkdir(parents=True)
(srcw / "level.dat").write_bytes(b"\x0a")
(srcw / "region" / "r.0.0.mca").write_bytes(b"chunk")
dstw = tmp / "saves" / "New World"
dstw.parent.mkdir()
n = worlds._copy_world(srcw, dstw)
check("_copy_world: мир скопирован", n == 2 and (dstw / "level.dat").exists())
check("_copy_world: tmp не остался", not list(dstw.parent.glob(".*.tmp-*")))
with mock.patch.object(worlds, "_copy_tree", side_effect=OSError("disk full")):
    try:
        worlds._copy_world(srcw, tmp / "saves" / "Broken")
        raised = False
    except OSError:
        raised = True
check("_copy_world: сбой пробрасывается", raised)
check("_copy_world: неполного мира нет", not (tmp / "saves" / "Broken").exists())

print("== 15. mc-doctor: одна компиляция на все хосты ==")
jh = tmp / "jdk"
(jh / "bin").mkdir(parents=True)
(jh / "bin" / "javac").write_text("x")
(jh / "bin" / "java").write_text("x")
javac_calls = []
java_calls = []


def fake_run(cmd, **kw):
    if str(cmd[0]).endswith("javac"):
        javac_calls.append(cmd)
    else:
        java_calls.append(cmd)
    return subprocess.CompletedProcess([], 0, stdout="OK 200", stderr="")


with mock.patch.object(mcdoctor, "find_java", return_value=(None, str(jh), "OK")), \
     mock.patch.object(mcdoctor, "_py_check", return_value=("OK (200)", True)), \
     mock.patch.object(mc, "_find_system_truststore", return_value=None), \
     mock.patch.object(mc, "_java_env_with_truststore", return_value={}), \
     mock.patch.object(mcdoctor.subprocess, "run", side_effect=fake_run):
    mcdoctor.cmd_mc_doctor()
check("mc-doctor: javac один раз на все хосты", len(javac_calls) == 1)
check("mc-doctor: java-прогон на каждый хост", len(java_calls) == len(mcdoctor.HOSTS))

print("== 16. tar: symlink наружу отфильтрован ==")
tarp = tmp / "sym.tar.gz"
with tarfile.open(tarp, "w:gz") as t:
    info = tarfile.TarInfo("pkg/real.txt")
    payload = b"hello"
    info.size = len(payload)
    t.addfile(info, io.BytesIO(payload))
    sl = tarfile.TarInfo("pkg/evil")
    sl.type = tarfile.SYMTYPE
    sl.linkname = "../../outside.txt"
    t.addfile(sl)
    sl2 = tarfile.TarInfo("pkg/oklink")
    sl2.type = tarfile.SYMTYPE
    sl2.linkname = "real.txt"
    t.addfile(sl2)
out = tmp / "untar"
net.safe_extract_tar(tarp, out)
check("tar: обычный файл распакован", (out / "pkg" / "real.txt").exists())
check("tar: symlink наружу отфильтрован", not (out / "pkg" / "evil").exists())
check("tar: symlink внутрь сохранён", (out / "pkg" / "oklink").is_symlink())

print("== 17. sha256-манифест: close при сбое ==")


class Resp:
    def __init__(self):
        self.closed = False

    def read(self, n=-1):
        raise OSError("reset")

    def close(self):
        self.closed = True


r = Resp()
with mock.patch.object(download, "open_checked", return_value=r):
    check("sha256-текст: сбой -> None", download.download_sha256_text([("m", "https://x/s.sha256")]) is None)
check("sha256-текст: ответ закрыт при сбое", r.closed)

print("== 18. Префетч assets: дедуп + параллель ==")
gd2 = tmp / "game_assets"
idx = gd2 / "assets" / "indexes"
idx.mkdir(parents=True)
h1 = "ab" + "0" * 38
h2 = "cd" + "0" * 38
objects = {"sounds/a.ogg": {"hash": h1, "size": 4},
           "sounds/b.ogg": {"hash": h1, "size": 4},
           "lang/en.json": {"hash": h2, "size": 4}}
(idx / "1.20.1.json").write_text(json.dumps({"objects": objects}), encoding="utf-8")
calls = []


def asset_dl(mirrors, d, label, **kw):
    calls.append(label)
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_bytes(b"data")
    return True


with mock.patch.object(mc, "download_file", side_effect=asset_dl):
    gota = mc.prefetch_asset_objects(gd2, "1.20.1")
check("assets: дубль по хешу скачан один раз", len(calls) == 2)
check("assets: счётчик верен", gota == 2)

print("== 19. gamemode: кэш на сессию ==")
if hasattr(gamemode.gamemode_available, "_cache"):
    delattr(gamemode.gamemode_available, "_cache")
with mock.patch.object(gamemode.shutil, "which", return_value=None):
    check("gamemode: нет gamemoderun -> False", gamemode.gamemode_available() is False)
with mock.patch.object(gamemode.shutil, "which", return_value="/usr/bin/gamemoderun"), \
     mock.patch.object(gamemode.subprocess, "run", side_effect=AssertionError("кэш должен сработать")):
    check("gamemode: результат закэширован", gamemode.gamemode_available() is False)
if hasattr(gamemode.gamemode_available, "_cache"):
    delattr(gamemode.gamemode_available, "_cache")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for name in fails:
        print("  FAIL:", name)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ БАТЧА 4 ПРОЙДЕНЫ")
