#!/usr/bin/env python3
"""Закачки: CA-бандл для aria2c (РЕД ОС), честный DNS-вердикт, маркер .part."""
import io
import os
import socket
import sys
import tempfile
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_dlfix_")

from modules import download, net  # noqa: E402

fails = []


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="dlfix_"))

print("== 1. aria2c: --ca-certificate из net._CA_BUNDLE_PATHS ==")
ca = tmp / "ca-bundle.crt"
ca.write_text("FAKE")
dest = tmp / "f.zip"
calls = {}


def cap(cmd, **kw):
    calls["cmd"] = cmd
    dest.write_bytes(b"PK\x03\x04" + b"0" * (2 * 1024 * 1024))
    return type("R", (), {"returncode": 0})()


with mock.patch.object(download, "get_aria2c_path", return_value="/x/aria2c"), \
     mock.patch.object(net, "_CA_BUNDLE_PATHS", (str(tmp / "nope.crt"), str(ca))), \
     mock.patch.object(download.subprocess, "run", side_effect=cap):
    r = download.download_with_aria2("http://x/f.zip", dest, silent=True)
check("бандл найден -> --ca-certificate передан",
      r is True and f"--ca-certificate={ca}" in calls["cmd"])

with mock.patch.object(download, "get_aria2c_path", return_value="/x/aria2c"), \
     mock.patch.object(net, "_CA_BUNDLE_PATHS", (str(tmp / "n1"), str(tmp / "n2"))), \
     mock.patch.object(download.subprocess, "run",
                       side_effect=AssertionError("aria2 не должен зваться")):
    r = download.download_with_aria2("http://x/f.zip", dest, silent=True)
check("бандла нет -> None (Python-загрузчик), aria2 не запущен", r is None)

os.environ["WI_INSECURE_SSL"] = "1"
try:
    with mock.patch.object(download, "get_aria2c_path", return_value="/x/aria2c"), \
         mock.patch.object(net, "_CA_BUNDLE_PATHS", (str(tmp / "nope"),)), \
         mock.patch.object(download.subprocess, "run", side_effect=cap):
        r = download.download_with_aria2("http://x/f.zip", dest, silent=True)
    check("WI_INSECURE_SSL=1 работает без бандла",
          r is True and not any(a.startswith("--ca-certificate") for a in calls["cmd"]))
finally:
    del os.environ["WI_INSECURE_SSL"]

print("== 2. head_check: мёртвый DNS -> отказ ==")
dns_err = urllib.error.URLError(socket.gaierror(-2, "Name or service not known"))
with mock.patch.object(download, "open_checked", side_effect=dns_err):
    check("gaierror -> (False, 0)", download.head_check("http://dead.invalid/x") == (False, 0))
with mock.patch.object(download, "open_checked", side_effect=OSError("tcp reset")):
    check("прочая сетевая ошибка -> (True, 0)", download.head_check("http://x/y") == (True, 0))

print("== 3. download_file: один DNS-вердикт вместо перебора ==")
calls2 = []


def manual_spy(name, url, d, silent=False, headers=None):
    calls2.append(name)
    download._note_dns_error(dns_err)
    return False


mirrors = [("m1", "http://dead1.invalid/a.zip"), ("m2", "http://dead2.invalid/a.zip")]
buf = io.StringIO()
with mock.patch.object(download, "get_aria2c_path", return_value=None), \
     mock.patch.object(download, "try_download_manual", side_effect=manual_spy), \
     mock.patch("socket.getaddrinfo", side_effect=socket.gaierror(-2, "nx")), \
     redirect_stdout(buf):
    r = download.download_file(mirrors, tmp / "a.zip", "Тест", min_size_mb=1)
out = buf.getvalue()
check("отказ после первой попытки, без перебора", r is False and len(calls2) == 1)
check("одна понятная строка с подсказкой netcheck", "netcheck" in out)

print("== 4. маркер .part: обрубок не считается готовым ==")
d2 = tmp / "part.zip"
d2.write_bytes(b"PK\x03\x04" + b"0" * 4096)
marker = Path(str(d2) + ".part")
marker.write_text("1000000")
with mock.patch.object(download, "get_aria2c_path", return_value=None), \
     mock.patch.object(download, "try_download_manual", return_value=False) as m:
    r = download.download_file([("m", "http://x/part.zip")], d2, "Т", min_size_mb=0, silent=True)
check("обрубок отклонён, пошла докачка", m.called and r is False)
d2.write_bytes(b"PK\x03\x04" + b"0" * 1000000)
with mock.patch.object(download, "try_download_manual",
                       side_effect=AssertionError("не должен качать")):
    r = download.download_file([("m", "http://x/part.zip")], d2, "Т", min_size_mb=0, silent=True)
check("полный файл принят, маркер снят", r is True and not marker.exists())


class FakeResp:
    def __init__(self, body, total):
        self._body = body
        self.headers = {"Content-Length": str(total)}
        self.status = 200

    def read(self, n=-1):
        chunk = self._body[:n]
        self._body = self._body[n:]
        return chunk

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


print("== 5. реальный обрыв: .part остаётся, полный ответ снимает ==")
d3 = tmp / "trunc.zip"
with mock.patch.object(download, "open_checked",
                       return_value=FakeResp(b"PK\x03\x04" + b"0" * 2048, 100000)):
    r = download.try_download_manual("m", "http://x/trunc.zip", d3, silent=True)
check("обрыв: False и .part с ожидаемым размером",
      r is False and Path(str(d3) + ".part").read_text() == "100000")
full = b"PK\x03\x04" + b"0" * (4096 - 4)
with mock.patch.object(download, "open_checked", return_value=FakeResp(full, 4096)):
    r = download.try_download_manual("m", "http://x/trunc.zip", d3, silent=True)
check("полный ответ: True и .part снят", r is True and not Path(str(d3) + ".part").exists())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ЗАКАЧЕК ПРОЙДЕНЫ")
