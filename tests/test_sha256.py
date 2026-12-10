#!/usr/bin/env python3
"""Этап 6: SHA-256 сверка ассетов (download_file sha256, github_asset_sha256)."""
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_sha_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import download as dl   # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="sha_"))
content = b"x" * 2048
good = hashlib.sha256(content).hexdigest()
bad = "0" * 64

print("== 1. _sha256_match ==")
f = tmp / "f.bin"; f.write_bytes(content)
check("совпадает -> True", dl._sha256_match(f, good))
check("регистронезависимо", dl._sha256_match(f, good.upper()))
check("не совпадает -> False", not dl._sha256_match(f, bad))
check("пустой expected -> True", dl._sha256_match(f, None))

print("== 2. download_file: верный хэш ==")
dest = tmp / "asset.bin"
mirrors = [("m1", "https://github.com/o/r/releases/download/v1/a.tar.gz"),
           ("m2", "https://github.com/o/r/releases/download/v1/a.tar.gz")]


def _manual(name, url, d, silent=False):
    Path(d).write_bytes(content)
    return True


with mock.patch.object(dl, "get_aria2c_path", return_value=None), \
     mock.patch.object(dl, "sort_mirrors_by_cache", side_effect=lambda m: m), \
     mock.patch.object(dl, "github_api_asset_mirrors", return_value=[]), \
     mock.patch.object(dl, "try_download_manual", side_effect=_manual):
    ok = dl.download_file(mirrors, dest, "asset", min_size_mb=0, silent=True, sha256=good)
check("верный хэш -> True", ok is True)
check("файл на месте", dest.exists())

print("== 3. download_file: неверный хэш -> False и удалён ==")
dest2 = tmp / "bad.bin"
with mock.patch.object(dl, "get_aria2c_path", return_value=None), \
     mock.patch.object(dl, "sort_mirrors_by_cache", side_effect=lambda m: m), \
     mock.patch.object(dl, "github_api_asset_mirrors", return_value=[]), \
     mock.patch.object(dl, "try_download_manual", side_effect=_manual):
    ok2 = dl.download_file(mirrors, dest2, "bad", min_size_mb=0, silent=True, sha256=bad)
check("неверный хэш -> False", ok2 is False)
check("битый файл удалён", not dest2.exists())

print("== 4. ранний выход: кэш с верным/неверным хэш ==")
dest3 = tmp / "cached.bin"; dest3.write_bytes(content)
with mock.patch.object(dl, "try_download_manual", side_effect=_manual) as mm:
    ok3 = dl.download_file(mirrors, dest3, "c", min_size_mb=0, silent=True, sha256=good)
check("кэш верный -> True без закачки", ok3 is True and mm.call_count == 0)
dest4 = tmp / "cachedbad.bin"; dest4.write_bytes(content)
with mock.patch.object(dl, "get_aria2c_path", return_value=None), \
     mock.patch.object(dl, "sort_mirrors_by_cache", side_effect=lambda m: m), \
     mock.patch.object(dl, "github_api_asset_mirrors", return_value=[]), \
     mock.patch.object(dl, "try_download_manual", side_effect=_manual):
    ok4 = dl.download_file(mirrors, dest4, "cb", min_size_mb=0, silent=True, sha256=bad)
check("кэш неверный -> перекачка и False", ok4 is False and not dest4.exists())

print("== 5. github_asset_sha256 из API digest ==")
api_json = json.dumps({"assets": [{"name": "a.tar.gz", "digest": "sha256:" + good}]}).encode()


class _Resp:
    def __init__(self, data): self._d = data
    def read(self, n=-1): return self._d
    def __enter__(self): return self
    def __exit__(self, *a): return False


with mock.patch.object(dl, "open_checked", return_value=_Resp(api_json)), \
     mock.patch.object(dl, "_gh_token", return_value=""):
    h = dl.github_asset_sha256("https://github.com/o/r/releases/download/v1/a.tar.gz")
check("digest sha256 извлечён", h == good)
api_none = json.dumps({"assets": [{"name": "a.tar.gz"}]}).encode()
with mock.patch.object(dl, "open_checked", return_value=_Resp(api_none)), \
     mock.patch.object(dl, "_gh_token", return_value=""):
    check("нет digest -> None", dl.github_asset_sha256("https://github.com/o/r/releases/download/v1/a.tar.gz") is None)
check("не-релизный URL -> None", dl.github_asset_sha256("https://example.com/file") is None)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ SHA-256 ПРОЙДЕНЫ")
