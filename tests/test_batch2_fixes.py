#!/usr/bin/env python3
"""Батч 2: место на диске, SHA-256 JDK, SHA-1/префетч библиотек MC, autofix/mcdoctor.

Без сети: disk_usage/загрузки/javac мокаются. Стиль — как в test_fixes.py.
"""
import hashlib
import os
import ssl
import subprocess
import sys
import tempfile
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import state             # noqa: E402
from modules import download          # noqa: E402
from modules import hash_utils        # noqa: E402
from modules import java              # noqa: E402
from modules import autofix           # noqa: E402
from modules import mcdoctor          # noqa: E402
import modules.minecraft as mc        # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="batch2_"))

print("== 1. SHA-256: parse + verify ==")
h = hashlib.sha256(b"data").hexdigest()
check("parse: '<hash>  name'", download.parse_sha256(f"{h}  OpenJDK17U.tar.gz", "OpenJDK17U.tar.gz") == h)
check("parse: '<hash> *name'", download.parse_sha256(f"{h} *OpenJDK17U.tar.gz", "OpenJDK17U.tar.gz") == h)
check("parse: голый хеш", download.parse_sha256(h, "whatever.tar.gz") == h)
check("parse: чужое имя -> None", download.parse_sha256(f"{h}  other.tar.gz", "OpenJDK17U.tar.gz") is None)
check("parse: мусор -> None", download.parse_sha256("not a hash", "x") is None)
check("parse: None -> None", download.parse_sha256(None, "x") is None)
f = tmp / "sha.bin"
f.write_bytes(b"data")
check("verify_sha256 совпал", hash_utils.verify_sha256(f, h)[0] is True)
check("verify_sha256 не совпал", hash_utils.verify_sha256(f, "0" * 64)[0] is False)
check("verify_sha256 пустой expected -> True", hash_utils.verify_sha256(f, "")[0] is True)

print("== 2. Проверка места на диске ==")
dest = tmp / "dl" / "x.tar.gz"
dest.parent.mkdir(parents=True, exist_ok=True)


def fake_manual(name, url, d, silent=False):
    d.write_bytes(b"\x1f\x8b" + b"\x00" * 2000)
    return True


with mock.patch.object(download.shutil, "disk_usage", return_value=SimpleNamespace(free=1024 * 1024)):
    check("мало места -> False", download.download_file([("m", "https://x/x.tar.gz")], dest, "X", min_size_mb=0, silent=True) is False)
with mock.patch.object(download.shutil, "disk_usage", return_value=SimpleNamespace(free=10 * 1024 ** 3)), \
     mock.patch.object(download, "get_aria2c_path", return_value=None), \
     mock.patch.object(download, "try_download_manual", side_effect=fake_manual):
    check("места хватает -> качает", download.download_file([("m", "https://x/x.tar.gz")], dest, "X", min_size_mb=0, silent=True) is True)
with mock.patch.object(download.shutil, "disk_usage", side_effect=OSError("no stat")), \
     mock.patch.object(download, "get_aria2c_path", return_value=None), \
     mock.patch.object(download, "try_download_manual", side_effect=fake_manual):
    check("disk_usage сбой -> не блокирует (best-effort)", download.download_file([("m", "https://x/x.tar.gz")], dest, "X", min_size_mb=0, silent=True) is True)

print("== 3. download_sha256_text ==")
resp = mock.MagicMock()
resp.read.return_value = (h + "  x.tar.gz").encode()
with mock.patch.object(download, "open_checked", return_value=resp):
    check("manifest скачан", download.download_sha256_text([("m", "https://x/x.sha256.txt")]).strip().startswith(h))
with mock.patch.object(download, "open_checked", side_effect=OSError("net down")):
    check("сбой сети -> None", download.download_sha256_text([("m", "https://x/x.sha256.txt")]) is None)

print("== 4. JDK SHA-256 wiring ==")
jdir = tmp / "java"
jdir.mkdir()
archive = jdir / "jdk17.tar.gz"


def jdk_dl(mirrors, d, label, **kw):
    d.write_bytes(b"fakejdk")
    return True


import modules.download as dlmod
import modules.hash_utils as humod
with mock.patch.object(java, "JAVA_DIR", jdir), \
     mock.patch.object(java, "download_file", side_effect=jdk_dl), \
     mock.patch.object(dlmod, "download_sha256_text", return_value="0" * 64 + "  OpenJDK17U-jdk_x64_linux_hotspot_17.0.13_11.tar.gz"), \
     mock.patch.object(humod, "verify_sha256", return_value=(False, "bad")):
    rc = java.install_portable_java(17)
    check("SHA-256 не совпал -> install False", rc is False)
    check("битый архив удалён", not archive.exists())

print("== 5. Префетч библиотек MC ==")
check("_lib_for_linux: без правил -> True", mc._lib_for_linux({}) is True)
check("_lib_for_linux: allow -> True", mc._lib_for_linux({"rules": [{"action": "allow"}]}) is True)
check("_lib_for_linux: disallow linux -> False", mc._lib_for_linux({"rules": [{"action": "disallow", "os": {"name": "linux"}}]}) is False)
check("_lib_for_linux: disallow osx -> True на linux", mc._lib_for_linux({"rules": [{"action": "allow"}, {"action": "disallow", "os": {"name": "osx"}}]}) is True)
gd = tmp / "game"
gd.mkdir()
sha_data = hashlib.sha1(b"data").hexdigest()
vm = {"libraries": [
    {"downloads": {"artifact": {"path": "a/b.jar", "url": "https://x/a/b.jar", "size": 4, "sha1": sha_data}}, "rules": [{"action": "allow"}]},
    {"downloads": {"classifiers": {"natives-linux": {"path": "a/n.jar", "url": "https://x/a/n.jar", "size": 4}}}, "rules": [{"action": "allow"}]},
    {"downloads": {"artifact": {"path": "a/osx.jar", "url": "https://x/a/osx.jar", "size": 4}}, "rules": [{"action": "allow"}, {"action": "disallow", "os": {"name": "osx"}}]},
    {"downloads": {"artifact": {"path": "a/win.jar", "url": "https://x/a/win.jar", "size": 4}}, "rules": [{"action": "disallow", "os": {"name": "linux"}}]},
]}


def lib_dl(mirrors, d, label, **kw):
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_bytes(b"data")
    return True


with mock.patch.object(mc, "download_file", side_effect=lib_dl), \
     mock.patch.object(mc, "verify_sha1", return_value=(True, sha_data)):
    got = mc.prefetch_libraries(gd, vm)
    check("скачано 3 (artifact+natives+osx-allow), win исключён", got == 3)
    check("win.jar не скачан", not (gd / "libraries" / "a" / "win.jar").exists())
    check("natives-linux скачан", (gd / "libraries" / "a" / "n.jar").exists())
gd2 = tmp / "game2"
gd2.mkdir()
vm_bad = {"libraries": [{"downloads": {"artifact": {"path": "a/b.jar", "url": "https://x/a/b.jar", "size": 4, "sha1": "f" * 40}}, "rules": [{"action": "allow"}]}]}
with mock.patch.object(mc, "download_file", side_effect=lib_dl), \
     mock.patch.object(mc, "verify_sha1", return_value=(False, "bad")):
    got = mc.prefetch_libraries(gd2, vm_bad)
    check("SHA-1 не совпал -> не засчитан", got == 0)
    check("битая библиотека удалена", not (gd2 / "libraries" / "a" / "b.jar").exists())
with mock.patch.object(state, "MC_PREFETCH_LIBS", False):
    check("флаг MC_PREFETCH_LIBS=False -> no-op", mc.prefetch_libraries(gd, vm) == 0)
check("хук prefetch_libraries в finish_version_install", "prefetch_libraries" in __import__("inspect").getsource(mc.finish_version_install))

print("== 6. autofix plan_from_log (реальные RULES) ==")
log = tmp / "game.log"
log.write_text("err:d3dx9_43.dll not found\nvkCreateInstance failed\nunhandled page fault on read", encoding="utf-8")
plan = autofix.plan_from_log(log)
check("d3dx9 -> verbs", "d3dx9" in plan["verbs"])
check("vkCreateInstance -> dxvk_off", plan["dxvk_off"] is True)
check("page fault -> wine_alt", plan["wine_alt"] is True)
log2 = tmp / "clean.log"
log2.write_text("all good\n", encoding="utf-8")
p2 = autofix.plan_from_log(log2)
check("чистый лог -> пустой план", p2["verbs"] == [] and not p2["dxvk_off"] and not p2["wine_alt"])
check("несуществующий лог -> пустой план", autofix.plan_from_log(tmp / "nope.log")["verbs"] == [])

print("== 7. mcdoctor классификация ==")
with mock.patch.object(mcdoctor, "open_checked", side_effect=urllib.error.URLError(ssl.SSLError("CERTIFICATE_VERIFY_FAILED"))):
    s, okf = mcdoctor._py_check("https://x")
    check("Python SSL -> TLS не доверен", s == "TLS: не доверен" and okf is False)
with mock.patch.object(mcdoctor, "open_checked", side_effect=urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None)):
    s, okf = mcdoctor._py_check("https://x")
    check("Python HTTP 403 -> OK", okf is True)
jh = tmp / "jdk"
(jh / "bin").mkdir(parents=True)
(jh / "bin" / "javac").write_text("x")
(jh / "bin" / "java").write_text("x")
with mock.patch.object(mcdoctor, "find_java", return_value=(None, str(jh), "OK")), \
     mock.patch.object(mcdoctor.subprocess, "run", side_effect=[
         subprocess.CompletedProcess([], 0, stdout="", stderr=""),
         subprocess.CompletedProcess([], 1, stdout="", stderr="PKIX path building failed")]):
    check("Java PKIX -> TLS не доверен", mcdoctor._java_check("https://x", {}) == "TLS: не доверен (PKIX)")
with mock.patch.object(mcdoctor, "find_java", return_value=(None, str(jh), "OK")), \
     mock.patch.object(mcdoctor.subprocess, "run", side_effect=[
         subprocess.CompletedProcess([], 0, stdout="", stderr=""),
         subprocess.CompletedProcess([], 1, stdout="", stderr="UnknownHostException")]):
    check("Java UnknownHost -> DNS", mcdoctor._java_check("https://x", {}) == "DNS: хост не резолвится")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for name in fails:
        print("  FAIL:", name)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ БАТЧА 2 ПРОЙДЕНЫ")
