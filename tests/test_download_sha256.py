#!/usr/bin/env python3
"""SHA-256 всех закачек (пункт 3): подмена отклоняется, корректное принимается,
HTML-заглушка отклоняется, нет суммы для критичного бинарника -> отказ.
winetricks: HTTPS + shell-скрипт (rolling, без пиннинга). Сеть замокана."""
import hashlib
import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_sha256all_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import download as dl  # noqa: E402
from modules import java, goldberg as gb, winetricks as wt, ui  # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="sha256all_"))
GOOD = b"PK\x03\x04" + b"g" * 4096
BAD = b"PK\x03\x04" + b"e" * 4096
GOOD_SHA = hashlib.sha256(GOOD).hexdigest()


class Resp:
    def __init__(self, body, status=200):
        self.status = status
        self._buf = io.BytesIO(body)
        self.headers = {"Content-Length": str(len(body))}

    def read(self, n=-1):
        return self._buf.read(n)

    def close(self):
        pass


print("== 1. require_sha256: нет суммы для критичного бинарника -> отказ ==")
d1 = tmp / "crit.bin"
with mock.patch.object(dl, "try_download_manual",
                       side_effect=AssertionError("не должен качать без суммы")) as m1, \
     redirect_stdout(io.StringIO()):
    try:
        r = dl.download_file([("m", "https://x/crit.bin")], d1, "Критичный",
                             min_size_mb=0, silent=True, require_sha256=True)
    except TypeError:
        r = "NO_PARAM"
check("без суммы -> безопасный отказ (False)", r is False)
check("закачка даже не начата", not d1.exists())

print("== 2. подменённый payload отклонён, следующее зеркало с верным принят ==")
d2 = tmp / "rot.bin"
calls = []


def manual_rot(name, url, d, silent=False):
    calls.append(name)
    Path(d).write_bytes(BAD if len(calls) == 1 else GOOD)
    return True


with mock.patch.object(dl, "get_aria2c_path", return_value=None), \
     mock.patch.object(dl, "sort_mirrors_by_cache", side_effect=lambda m: m), \
     mock.patch.object(dl, "github_api_asset_mirrors", return_value=[]), \
     mock.patch.object(dl, "try_download_manual", side_effect=manual_rot), \
     redirect_stdout(io.StringIO()):
    r = dl.download_file([("evil", "https://x/a.bin"), ("good", "https://y/a.bin")],
                         d2, "t", min_size_mb=0, silent=True, sha256=GOOD_SHA)
check("подмена -> ротация -> верный файл принят", r is True and d2.read_bytes() == GOOD)
check("оба зеркала опробованы", calls == ["evil", "good"])

print("== 3. HTML-заглушка прокси отклонена ==")
d3 = tmp / "stub.zip"
html = b"<!DOCTYPE html><html>proxy blocked</html>" * 100
with mock.patch.object(dl, "open_checked", return_value=Resp(html)), \
     redirect_stdout(io.StringIO()):
    r = dl.try_download_manual("m", "https://x/stub.zip", d3, silent=True)
check("HTML -> False, dest не создан", r is False and not d3.exists())

print("== 4. JDK: нет суммы -> отказ БЕЗ распаковки ==")
jdir = tmp / "java"
jdir.mkdir()


def jdk_dl(mirrors, d, label, **kw):
    Path(d).write_bytes(b"fakejdk" * 1000)
    return True


with mock.patch.object(java, "JAVA_DIR", jdir), \
     mock.patch.object(java, "download_file", side_effect=jdk_dl), \
     mock.patch.object(dl, "download_sha256_text", return_value=None), \
     mock.patch.object(java.net, "safe_extract_tar",
                       side_effect=AssertionError("нельзя распаковывать непроверенное")) as ex, \
     redirect_stdout(io.StringIO()):
    rc = java.install_portable_java(17)
check("нет суммы -> install False", rc is False)
check("распаковка НЕ выполнялась", not ex.called)

print("== 5. Goldberg: digest GitHub API передаётся в download_file ==")
rel_url = ("https://github.com/Detanup01/gbe_fork/releases/download/"
           "release-2026_09_27/emu-win-release-vs22.7z")
cap = {}


def dl_cap(mirrors, dest, label, **kw):
    cap.update(kw)
    return False


with mock.patch.object(gb, "GOLDBERG_DIR", tmp / "gb"), \
     mock.patch.object(gb, "release_url", return_value=rel_url), \
     mock.patch.object(gb, "github_asset_sha256", return_value="a" * 64, create=True), \
     mock.patch.object(gb, "_gitlab_fallback", return_value={}), \
     mock.patch.object(gb, "download_file", side_effect=dl_cap), \
     redirect_stdout(io.StringIO()):
    gb.download_goldberg()
check("sha256=digest передан", cap.get("sha256") == "a" * 64)

print("== 6. winetricks: HTML-заглушка отклонена, shell-скрипт принят ==")
wbin = tmp / "bin" / "winetricks"
html_big = b"<!DOCTYPE html><html>blocked</html>" * 5000
script = b"#!/bin/sh\n# winetricks shell script\n" + b"# pad line\n" * 12000
with mock.patch.object(wt, "BIN_DIR", wbin.parent), \
     mock.patch.object(wt, "WINETRICKS_BIN", wbin), \
     mock.patch.object(dl, "open_checked", return_value=Resp(html_big)), \
     redirect_stdout(io.StringIO()):
    r = wt.download_winetricks()
check("HTML-заглушка -> False, файл не создан", r is False and not wbin.exists())
with mock.patch.object(wt, "BIN_DIR", wbin.parent), \
     mock.patch.object(wt, "WINETRICKS_BIN", wbin), \
     mock.patch.object(dl, "open_checked", return_value=Resp(script)), \
     redirect_stdout(io.StringIO()):
    r = wt.download_winetricks()
check("валидный shell-скрипт принят", r is True and wbin.read_bytes() == script)
check("права 755", wbin.exists() and wbin.stat().st_mode & 0o777 == 0o755)
wbin.unlink()
with mock.patch.object(wt, "BIN_DIR", wbin.parent), \
     mock.patch.object(wt, "WINETRICKS_BIN", wbin), \
     mock.patch.object(wt, "WINETRICKS_MIRRORS", [("http-mirror", "http://x/winetricks")]), \
     mock.patch.object(dl, "open_checked",
                       side_effect=AssertionError("http не должен зваться")) as mo, \
     redirect_stdout(io.StringIO()):
    r = wt.download_winetricks()
check("не-HTTPS зеркало пропущено", r is False and not mo.called)

print("== 7. aria2c: зеркало без закреплённого SHA-256 пропускается ==")
abin = tmp / "bin2"
abin.mkdir()


def bad_dl(name, url, dest, silent=False, headers=None):
    Path(dest).write_bytes(b"\x1f\x8b" + b"0" * (600 * 1024))
    return True


buf = io.StringIO()
with mock.patch.object(ui, "BIN_DIR", abin), \
     mock.patch.object(ui, "ARIA2C_BIN", abin / "aria2c"), \
     mock.patch.object(ui, "ARIA2C_MIRRORS", [("custom", "https://x/aria2-unknown.tar.gz")]), \
     mock.patch.object(ui, "try_download_manual", side_effect=bad_dl), \
     redirect_stdout(buf):
    r = ui.download_aria2c()
check("без пина -> False", r is False)
check("объяснение про SHA-256", "SHA-256" in buf.getvalue())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ SHA-256 ЗАКАЧЕК ПРОЙДЕНЫ")
