#!/usr/bin/env python3
# Хэши критичных закачек: таблица, приоритет пина, отказ битого aria2c.
import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["WI_FAKE_HOME"] = "1"
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_hash_")

from modules import config  # noqa: E402
from modules import wine as wine_mod  # noqa: E402
from modules import ui  # noqa: E402
import modules.download as dl_mod  # noqa: E402
import modules.prefix as prefix_mod  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="hs_"))

print("== 1. таблица и sha256_for ==")
check("все хэши — 64 hex", all(len(v) == 64 and all(ch in "0123456789abcdef" for ch in v)
                               for v in config.FILE_SHA256.values()))
u = "https://ghfast.top/https://github.com/doitsujin/dxvk/releases/download/v2.4.1/dxvk-2.4.1.tar.gz"
check("пин по имени ассета (через зеркало)", config.sha256_for(u) == config.FILE_SHA256["dxvk-2.4.1.tar.gz"])
check("неизвестный URL -> None", config.sha256_for("https://x/unknown.bin") is None)

print("== 2. download_wine передаёт sha256 ==")
cap = {}


def fake_dl(mirrors, dest, label, **kw):
    cap.update(kw)
    return False


with mock.patch.object(wine_mod, "download_file", side_effect=fake_dl), \
     mock.patch.object(dl_mod, "github_asset_sha256", return_value="a" * 64):
    wine_mod.download_wine()
check("wine: динамический digest передан", cap.get("sha256") == "a" * 64)

print("== 3. download_dxvk: пин важнее API ==")
calls = []


def dl2(mirrors, dest, label, **kw):
    calls.append((label, kw.get("sha256")))
    return False


with mock.patch.object(wine_mod, "DXVK_DIR", tmp / "nodxvk"), \
     mock.patch.object(wine_mod, "WINE_DIR", tmp), \
     mock.patch.object(prefix_mod, "vulkan_api_version", return_value=(1, 3)), \
     mock.patch.object(prefix_mod, "dxvk_legacy_needed", return_value=False), \
     mock.patch.object(dl_mod, "github_asset_sha256",
                       side_effect=AssertionError("пин есть — API не нужен")), \
     mock.patch.object(wine_mod, "download_file", side_effect=dl2):
    wine_mod.download_dxvk(silent=True)
ok_all = bool(calls)
for label, sha in calls:
    ver = label.replace("DXVK v", "")
    want = config.FILE_SHA256.get(f"dxvk-{ver}.tar.gz")
    if sha != want:
        ok_all = False
check("dxvk: каждая версия со своим пином", ok_all)

print("== 4. aria2c: битый архив отклоняется ==")
bin_dir = tmp / "bin"
bin_dir.mkdir()


def bad_dl(name, url, dest, silent=False, headers=None):
    dest.write_bytes(b"\x1f\x8b" + b"0" * (600 * 1024))
    return True


buf = io.StringIO()
with mock.patch.object(ui, "BIN_DIR", bin_dir), \
     mock.patch.object(ui, "ARIA2C_BIN", bin_dir / "aria2c"), \
     mock.patch.object(ui, "try_download_manual", side_effect=bad_dl), \
     redirect_stdout(buf):
    r = ui.download_aria2c()
check("битый aria2c -> False", r is False)
check("предупреждение о SHA-256", "SHA-256 не совпал" in buf.getvalue())
check("битый архив удалён", not (bin_dir / "aria2.tar.gz").exists())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ ХЭШЕЙ ПРОЙДЕНЫ")
