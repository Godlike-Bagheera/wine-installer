#!/usr/bin/env python3
"""Батч 1: DXVK-legacy (Vulkan<1.3), MITM-PEM для Python, JDK 21, атомарные json.

Без сети: vulkaninfo/загрузки/keytool мокаются. Стиль — как в test_fixes.py.
"""
import json
import os
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_")
os.environ["WI_FAKE_HOME"] = "1"

import modules.config as cfg          # noqa: E402
from modules import state             # noqa: E402
from modules import prefix            # noqa: E402
from modules import wine              # noqa: E402
from modules import java              # noqa: E402
from modules import net               # noqa: E402
from modules import settings          # noqa: E402
from modules import autofix           # noqa: E402
from modules import download          # noqa: E402
from modules import mcdoctor          # noqa: E402
import modules.minecraft as mc        # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="batch1_"))

print("== 1. Атомарная запись json ==")
f = tmp / "atomic.json"
state.atomic_write_text(f, '{"a": 1}')
check("файл записан", f.exists() and json.loads(f.read_text())["a"] == 1)
state.atomic_write_text(f, '{"a": 2}')
check("перезапись атомарна", json.loads(f.read_text())["a"] == 2)
check("tmp-файлов не осталось", not list(tmp.glob("atomic.json.*.tmp")))
with mock.patch.object(state.os, "replace", side_effect=OSError("power loss")):
    try:
        state.atomic_write_text(f, '{"a": 3}')
    except OSError:
        pass
check("сбой replace: старый файл цел", json.loads(f.read_text())["a"] == 2)
check("сбой replace: tmp убран", not list(tmp.glob("atomic.json.*.tmp")))

sf = tmp / "settings.json"
with mock.patch.object(settings, "SETTINGS_FILE", sf):
    settings.save_settings({"quiet_mode": True})
check("save_settings пишет валидный json", sf.exists() and json.loads(sf.read_text())["quiet_mode"] is True)
hf = tmp / "history.json"
with mock.patch.object(settings, "HISTORY_FILE", hf):
    settings.save_history({"games": [], "last_game": None})
check("save_history пишет валидный json", hf.exists() and json.loads(hf.read_text())["games"] == [])
gf = tmp / "gamefixes.json"
with mock.patch.object(autofix, "GAMEFIXES_FILE", gf):
    autofix._save_all({"/x/game.exe": {"dxvk_off": True}})
    check("autofix._save_all -> get_fixes roundtrip", autofix.get_fixes("/x/game.exe").get("dxvk_off") is True)
cf = tmp / "mirrors.json"
with mock.patch.object(download, "CACHE_FILE", cf):
    download.save_mirror_cache({"ghfast.top": 123})
    check("save_mirror_cache -> load roundtrip", download.load_mirror_cache().get("ghfast.top") == 123)

print("== 2. Vulkan apiVersion и DXVK 1.10.3 ==")


def reset_vulkan():
    for attr in ("_cache", "_summary"):
        if hasattr(prefix.vulkan_ok, attr):
            delattr(prefix.vulkan_ok, attr)


def fake_summary(api):
    return (
        "Vulkan Instance Version: 1.3.289\n"
        "GPU0:\n"
        f"\tapiVersion         = {api}\n"
        "\tdeviceName         = Intel(R) UHD Graphics (CML GT2)\n"
    )


reset_vulkan()
with mock.patch.object(prefix.shutil, "which", return_value="/usr/bin/vulkaninfo"), \
     mock.patch.object(prefix.subprocess, "run",
                       return_value=subprocess.CompletedProcess([], 0, stdout=fake_summary("1.2.195"), stderr="")):
    check("vulkan_ok при Vulkan 1.2 = True", prefix.vulkan_ok() is True)
    check("apiVersion распознан (1,2)", prefix.vulkan_api_version() == (1, 2))
    check("legacy нужен при 1.2", prefix.dxvk_legacy_needed() is True)
reset_vulkan()
with mock.patch.object(prefix.shutil, "which", return_value="/usr/bin/vulkaninfo"), \
     mock.patch.object(prefix.subprocess, "run",
                       return_value=subprocess.CompletedProcess([], 0, stdout=fake_summary("1.3.289"), stderr="")):
    check("legacy НЕ нужен при 1.3", prefix.dxvk_legacy_needed() is False)
reset_vulkan()
with mock.patch.object(prefix.shutil, "which", return_value=None):
    check("нет vulkaninfo -> версия None", prefix.vulkan_api_version() is None)
    check("нет vulkaninfo -> legacy не форсируется", prefix.dxvk_legacy_needed() is False)
reset_vulkan()

mirrors = cfg.make_dxvk_mirrors(cfg.DXVK_LEGACY_VERSION)
check("зеркала legacy содержат dxvk-1.10.3.tar.gz", all("dxvk-1.10.3.tar.gz" in u for _, u in mirrors))
check("зеркала legacy покрыты gh-прокси", any("ghfast.top" in u for _, u in mirrors))

tried = []


def fake_dl(mirrors_list, dest, label, **kw):
    tried.append((label, mirrors_list))
    return False


no_dxvk = tmp / "no_dxvk_dir"
with mock.patch.object(wine, "DXVK_DIR", no_dxvk), \
     mock.patch.object(wine, "download_file", side_effect=fake_dl), \
     mock.patch.object(prefix, "dxvk_legacy_needed", return_value=True):
    tried.clear()
    wine.download_dxvk(silent=True)
    check("Vulkan 1.2: первым качается DXVK v1.10.3", tried and tried[0][0] == f"DXVK {cfg.DXVK_LEGACY_VERSION}")
    check("после legacy остаются обычные версии (фоллбэк)", len(tried) == 1 + len(cfg.DXVK_VERSIONS))
with mock.patch.object(wine, "DXVK_DIR", no_dxvk), \
     mock.patch.object(wine, "download_file", side_effect=fake_dl), \
     mock.patch.object(prefix, "dxvk_legacy_needed", return_value=False):
    tried.clear()
    wine.download_dxvk(silent=True)
    check("Vulkan 1.3: порядок не изменился", tried and tried[0][0] == f"DXVK {cfg.DXVK_VERSIONS[0]}")

print("== 3. JDK 21 для MC 1.20.5+ ==")
for ver, want in [("1.21.1", 21), ("1.20.5", 21), ("1.20.6", 21), ("1.20.4", 17),
                  ("1.20.1", 17), ("1.17", 17), ("1.16.5", 8), ("1.12.2", 8),
                  ("24w14a", None), ("", None), (None, None)]:
    check(f"mc_java_major({ver!r}) = {want}", java.mc_java_major(ver) == want)

jdir = tmp / "java"
got = []


def fake_jdk_dl(mirrors_list, dest, label, **kw):
    got.append((label, dest.name, mirrors_list))
    return False


with mock.patch.object(java, "JAVA_DIR", jdir), mock.patch.object(java, "download_file", side_effect=fake_jdk_dl):
    java.install_portable_java(21)
    check("JDK 21: label/архив/зеркала", got and got[-1][0] == "JDK 21" and got[-1][1] == "jdk21.tar.gz"
          and got[-1][2] is cfg.JDK21_MIRRORS)
    java.install_portable_java()
    check("default = JDK 17 (обратная совместимость)", got[-1][0] == "JDK 17" and got[-1][1] == "jdk17.tar.gz"
          and got[-1][2] is cfg.JDK_MIRRORS)
check("JDK21-зеркала ведут на temurin21", all("temurin21-binaries" in u for _, u in cfg.JDK21_MIRRORS))

with mock.patch.object(java, "install_portable_java", side_effect=AssertionError("не должна ставиться")):
    check("ensure_java_for_mc(1.20.1) — no-op", java.ensure_java_for_mc("1.20.1") is None)
with mock.patch.object(java, "find_java_for", return_value=(None, None, "не найдена")), \
     mock.patch.object(java, "install_portable_java", return_value=False):
    check("ensure_java_for_mc(1.21.1): сбой закачки не роняет установку", java.ensure_java_for_mc("1.21.1") is None)
with mock.patch.object(java, "find_java_for", side_effect=[(None, None, "x"), ("/j/bin/java", "/j", "OK")]), \
     mock.patch.object(java, "install_portable_java", return_value=True):
    check("ensure_java_for_mc(1.21.1): успешная установка -> home", java.ensure_java_for_mc("1.21.1") == "/j")
check("хук Java21 в finish_version_install", "ensure_java_for_mc" in __import__("inspect").getsource(mc.finish_version_install))

print("== 4. MITM-корень в Python-доверии ==")
wine_dir = tmp / "wine-portable"
pem = wine_dir / "mcdoctor" / "mitm-root.pem"
pem.parent.mkdir(parents=True, exist_ok=True)
pem.write_text("-----BEGIN CERTIFICATE-----\nFAKE\n-----END CERTIFICATE-----\n", encoding="utf-8")

loaded = []


def rec_load(self, cafile=None, capath=None):
    loaded.append(str(cafile) if cafile else str(capath))


net._ctx_cache.clear()
with mock.patch.object(cfg, "WINE_DIR", wine_dir), \
     mock.patch.object(ssl.SSLContext, "load_verify_locations", rec_load):
    ctx = net.ssl_ctx()
    check("strict-ctx грузит mitm-root.pem", any("mitm-root.pem" in p for p in loaded))
    check("ctx остался строгим", ctx.verify_mode == ssl.CERT_REQUIRED)


def rec_load_bad(self, cafile=None, capath=None):
    if cafile and "mitm-root.pem" in str(cafile):
        raise OSError("битый PEM")


net._ctx_cache.clear()
with mock.patch.object(cfg, "WINE_DIR", wine_dir), \
     mock.patch.object(ssl.SSLContext, "load_verify_locations", rec_load_bad):
    ctx2 = net.ssl_ctx()
    check("битый PEM не роняет strict-ctx", ctx2.verify_mode == ssl.CERT_REQUIRED)
net._ctx_cache.clear()
net._ctx_cache["strict"] = "old"
net.invalidate_ctx_cache()
check("invalidate_ctx_cache сбрасывает strict", "strict" not in net._ctx_cache)
net._ctx_cache.clear()

print("== 5. mcdoctor build_fixed_truststore (моки) ==")
jh = tmp / "jdk-fake"
(jh / "lib" / "security").mkdir(parents=True)
(jh / "bin").mkdir(parents=True)
(jh / "lib" / "security" / "cacerts").write_bytes(b"FAKE_CACERTS")
(jh / "bin" / "keytool").write_text("#!/bin/sh\n")
wd2 = tmp / "wd2"
invalidated = []
with mock.patch.object(mcdoctor, "find_java", return_value=(None, str(jh), "OK")), \
     mock.patch.object(mcdoctor, "WINE_DIR", wd2), \
     mock.patch.object(mcdoctor.socket, "create_connection", return_value=mock.MagicMock()), \
     mock.patch.object(mcdoctor.ssl, "create_default_context") as mk_ctx, \
     mock.patch.object(mcdoctor.ssl, "DER_cert_to_PEM_cert", return_value="PEM-CONTENT"), \
     mock.patch.object(mcdoctor.net, "invalidate_ctx_cache", side_effect=lambda: invalidated.append(1)), \
     mock.patch.object(mcdoctor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")):
    ss = mock.MagicMock()
    ss.getpeercert.return_value = b"DER"
    mk_ctx.return_value.wrap_socket.return_value.__enter__.return_value = ss
    dest = mcdoctor.build_fixed_truststore("example.org")
    check("truststore собран", dest is not None and Path(dest).exists())
    pem2 = wd2 / "mcdoctor" / "mitm-root.pem"
    check("PEM сохранён", pem2.exists() and pem2.read_text() == "PEM-CONTENT")
    check("кэш strict-ctx сброшен", bool(invalidated))
    check("tmp-файлов нет", not list((wd2 / "mcdoctor").glob("*.tmp")))

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for name in fails:
        print("  FAIL:", name)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ БАТЧА 1 ПРОЙДЕНЫ")
