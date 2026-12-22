#!/usr/bin/env python3
"""Резюмируемые закачки (пункт 6): данные в <dest>.dlpart, Range-докачка,
200/416-рестарт, обрыв сохраняет .dlpart, dest появляется только атомарным
rename целого файла. <dest>.part остаётся ТЕКСТОВЫМ маркером ожидаемого
размера (контракт test_download_fixes). Сеть замокана."""
import hashlib
import io
import os
import sys
import tempfile
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_resume_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import download as dl  # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="resume_"))
MAGIC = b"PK\x03\x04"
HEAD = MAGIC + b"a" * 2048
TAIL = b"b" * 4096
FULL = HEAD + TAIL


class Resp:
    def __init__(self, body, status=200, cl=None):
        self.status = status
        self._buf = io.BytesIO(body)
        self.headers = {} if cl is None else {"Content-Length": str(cl)}

    def read(self, n=-1):
        return self._buf.read(n)

    def close(self):
        pass


print("== 1. 206: докачка из .dlpart с места обрыва ==")
d1 = tmp / "f1.zip"
p1 = Path(str(d1) + ".dlpart")
p1.write_bytes(HEAD)
seen1 = []


def opener_206(req, timeout):
    seen1.append(dict(req.headers))
    return Resp(TAIL, status=206, cl=len(TAIL))


with mock.patch.object(dl, "open_checked", side_effect=opener_206), \
     redirect_stdout(io.StringIO()):
    r = dl.try_download_manual("m", "https://x/f1.zip", d1, silent=True)
check("206: докачка завершена байт-в-байт", r is True and d1.read_bytes() == FULL)
check("206: Range от размера .dlpart", seen1 and seen1[0].get("Range") == f"bytes={len(HEAD)}-")
check("206: .dlpart исчез после атомарного rename", not p1.exists())
check("206: маркер .part снят", not Path(str(d1) + ".part").exists())

print("== 2. 200 вместо 206: рестарт с нуля, без хвоста-двойника ==")
d2 = tmp / "f2.zip"
p2 = Path(str(d2) + ".dlpart")
p2.write_bytes(HEAD)
with mock.patch.object(dl, "open_checked", return_value=Resp(FULL, cl=len(FULL))), \
     redirect_stdout(io.StringIO()):
    r = dl.try_download_manual("m", "https://x/f2.zip", d2, silent=True)
check("200: файл записан целиком с нуля", r is True and d2.read_bytes() == FULL)
check("200: .dlpart исчез", not p2.exists())

print("== 3. 416: .dlpart удалён, закачка с нуля без Range ==")
d3 = tmp / "f3.zip"
p3 = Path(str(d3) + ".dlpart")
p3.write_bytes(b"stale" * 512)
reqs3 = []


def opener_416(req, timeout):
    reqs3.append(req)
    if req.get_header("Range"):
        raise urllib.error.HTTPError("u", 416, "range", {}, None)
    return Resp(FULL, cl=len(FULL))


with mock.patch.object(dl, "open_checked", side_effect=opener_416), \
     redirect_stdout(io.StringIO()):
    r = dl.try_download_manual("m", "https://x/f3.zip", d3, silent=True)
check("416: рестарт завершён", r is True and d3.read_bytes() == FULL)
check("416: первый запрос с Range, ретрай без Range",
      len(reqs3) == 2 and reqs3[0].get_header("Range") is not None
      and reqs3[1].get_header("Range") is None)
check("416: .dlpart исчез", not p3.exists())

print("== 4. обрыв (исключение при read): .dlpart остаётся, dest не создан ==")
d4 = tmp / "f4.zip"
p4 = Path(str(d4) + ".dlpart")


class BoomResp(Resp):
    def __init__(self):
        super().__init__(HEAD, cl=len(FULL))
        self._n = 0

    def read(self, n=-1):
        if self._n >= 1:
            raise OSError("connection reset")
        self._n += 1
        return self._buf.read(n)


with mock.patch.object(dl, "open_checked", return_value=BoomResp()), \
     redirect_stdout(io.StringIO()):
    r = dl.try_download_manual("m", "https://x/f4.zip", d4, silent=True)
check("обрыв: False", r is False)
check("обрыв: .dlpart сохранён с полученными байтами", p4.exists() and p4.read_bytes() == HEAD)
check("обрыв: dest НЕ создан (обрубок не выдаётся за готовый)", not d4.exists())
check("обрыв: маркер .part с ожидаемым размером",
      Path(str(d4) + ".part").read_text() == str(len(FULL)))

seen4 = []


def opener_206b(req, timeout):
    seen4.append(dict(req.headers))
    return Resp(TAIL, status=206, cl=len(TAIL))


with mock.patch.object(dl, "open_checked", side_effect=opener_206b), \
     redirect_stdout(io.StringIO()):
    r = dl.try_download_manual("m", "https://x/f4.zip", d4, silent=True)
check("после обрыва: докачка 206 с места обрыва", r is True and d4.read_bytes() == FULL
      and seen4 and seen4[0].get("Range") == f"bytes={len(HEAD)}-")

print("== 5. обрыв без исключения (сервер закрыл раньше Content-Length) ==")
d5 = tmp / "f5.zip"
p5 = Path(str(d5) + ".dlpart")
with mock.patch.object(dl, "open_checked", return_value=Resp(FULL[:1000], cl=len(FULL))), \
     redirect_stdout(io.StringIO()):
    r = dl.try_download_manual("m", "https://x/f5.zip", d5, silent=True)
check("усечённый ответ: False", r is False)
check("усечённый ответ: .dlpart с полученным", p5.exists() and p5.read_bytes() == FULL[:1000])
check("усечённый ответ: dest не создан", not d5.exists())

print("== 6. финальный sha256 mismatch: файл не принимается ==")
d6 = tmp / "f6.zip"


def manual_ok(name, url, d, silent=False):
    Path(d).write_bytes(FULL)
    return True


with mock.patch.object(dl, "get_aria2c_path", return_value=None), \
     mock.patch.object(dl, "sort_mirrors_by_cache", side_effect=lambda m: m), \
     mock.patch.object(dl, "github_api_asset_mirrors", return_value=[]), \
     mock.patch.object(dl, "try_download_manual", side_effect=manual_ok), \
     redirect_stdout(io.StringIO()):
    r = dl.download_file([("m", "https://x/f6.zip")], d6, "t", min_size_mb=0,
                         silent=True, sha256="0" * 64)
check("sha mismatch: False", r is False)
check("sha mismatch: подменённый файл удалён", not d6.exists())

print("== 7. обрубок .dlpart не принимается за готовый файл ==")
d7 = tmp / "f7.zip"
Path(str(d7) + ".dlpart").write_bytes(HEAD)
with mock.patch.object(dl, "get_aria2c_path", return_value=None), \
     mock.patch.object(dl, "try_download_manual", return_value=False) as m7, \
     redirect_stdout(io.StringIO()):
    r = dl.download_file([("m", "https://x/f7.zip")], d7, "t", min_size_mb=0, silent=True)
check("обрубок: ранний выход запрещён, пошла докачка", r is False and m7.called)

print("== 8. legacy: данные в dest (обрыв aria2c/старая схема) -> Range ==")
d8 = tmp / "f8.zip"
d8.write_bytes(HEAD)
seen8 = []


def opener_206c(req, timeout):
    seen8.append(dict(req.headers))
    return Resp(TAIL, status=206, cl=len(TAIL))


with mock.patch.object(dl, "open_checked", side_effect=opener_206c), \
     redirect_stdout(io.StringIO()):
    r = dl.try_download_manual("m", "https://x/f8.zip", d8, silent=True)
check("legacy: Range от размера dest", seen8 and seen8[0].get("Range") == f"bytes={len(HEAD)}-")
check("legacy: докачка байт-в-байт", r is True and d8.read_bytes() == FULL)
check("legacy: .dlpart не остался", not Path(str(d8) + ".dlpart").exists())

print("== 9. ротация зеркал с докачкой: m1 оборвался, m2 доканал (206) ==")
d9 = tmp / "f9.zip"
calls9 = []


def opener_rotate(req, timeout):
    calls9.append(dict(req.headers))
    if len(calls9) == 1:
        return Resp(FULL[:1000], cl=len(FULL))
    return Resp(FULL[1000:], status=206, cl=len(FULL) - 1000)


good_sha = hashlib.sha256(FULL).hexdigest()
with mock.patch.object(dl, "get_aria2c_path", return_value=None), \
     mock.patch.object(dl, "sort_mirrors_by_cache", side_effect=lambda m: m), \
     mock.patch.object(dl, "github_api_asset_mirrors", return_value=[]), \
     mock.patch.object(dl, "open_checked", side_effect=opener_rotate), \
     redirect_stdout(io.StringIO()):
    r = dl.download_file([("r1", "https://x/f9.zip"), ("r2", "https://y/f9.zip")],
                         d9, "t", min_size_mb=0, silent=True, sha256=good_sha)
check("ротация: второе зеркало докачало по Range", r is True and d9.read_bytes() == FULL)
check("ротация: второй запрос с Range от обрубка",
      len(calls9) == 2 and calls9[1].get("Range") == "bytes=1000-")
check("ротация: временные файлы убраны",
      not Path(str(d9) + ".dlpart").exists() and not Path(str(d9) + ".part").exists())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ РЕЗЮМИРУЕМЫХ ЗАКАЧЕК ПРОЙДЕНЫ")
