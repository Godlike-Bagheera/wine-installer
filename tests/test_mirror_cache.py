#!/usr/bin/env python3
"""Этап 8: авто-выбор быстрейшего зеркала — кеш применяется в download_file."""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_mc_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import download as dl   # noqa: E402
from modules.config import CACHE_FILE  # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


def clear_cache():
    try:
        CACHE_FILE.unlink()
    except FileNotFoundError:
        pass


mirrors = [("m1", "https://x/1"), ("m2", "https://x/2"), ("m3", "https://x/3")]

print("== 1. Без кеша — дефолтный порядок ==")
clear_cache()
out = dl.sort_mirrors_by_cache(mirrors)
check("без кеша порядок сохранён", [n for n, _ in out] == ["m1", "m2", "m3"])

print("== 2. Кеш меняет порядок (быстрейший первый) ==")
dl.remember_mirror_speed("m3", 5000.0)
dl.remember_mirror_speed("m1", 100.0)
out2 = dl.sort_mirrors_by_cache(mirrors)
check("m3 (быстрый) первый", out2[0][0] == "m3")
check("m1 (медленный) после m3", [n for n, _ in out2].index("m1") > 0)
check("кеш сохранён на диск", CACHE_FILE.exists())

print("== 3. download_file реально применяет кеш ==")
clear_cache()
dl.remember_mirror_speed("m2", 9000.0)
tried = []


def _manual(name, url, dest, silent=False):
    tried.append(name)
    Path(dest).write_bytes(b"x" * 2048)
    return True


tmp = Path(tempfile.mkdtemp(prefix="mc_"))
dest = tmp / "a.bin"
with mock.patch.object(dl, "get_aria2c_path", return_value=None), \
     mock.patch.object(dl, "github_api_asset_mirrors", return_value=[]), \
     mock.patch.object(dl, "try_download_manual", side_effect=_manual):
    ok = dl.download_file(mirrors, dest, "a", min_size_mb=0, silent=True)
check("download_file -> True", ok is True)
check("первым попробовано быстрое зеркало m2", tried and tried[0] == "m2")

print("== 4. Без кеша download_file — дефолт ==")
clear_cache()
tried2 = []


def _manual2(name, url, dest, silent=False):
    tried2.append(name)
    Path(dest).write_bytes(b"x" * 2048)
    return True


dest2 = tmp / "b.bin"
with mock.patch.object(dl, "get_aria2c_path", return_value=None), \
     mock.patch.object(dl, "github_api_asset_mirrors", return_value=[]), \
     mock.patch.object(dl, "try_download_manual", side_effect=_manual2):
    dl.download_file(mirrors, dest2, "b", min_size_mb=0, silent=True)
check("без кеша первым m1 (дефолт)", tried2 and tried2[0] == "m1")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ КЕША ЗЕРКАЛ ПРОЙДЕНЫ")
