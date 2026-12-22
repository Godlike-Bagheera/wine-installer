#!/usr/bin/env python3
"""Хуки самопочинки торрента: старт qBittorrent лечит конфиг/снимки и вежливо
гасит старый клиент; exit-guard гасит торрент до убийства игр; wi-boot
save/restore сохраняет конфиг и fastresume на Диске D (guarded, идемпотентно)."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_thooks_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import torrent, torrent_fix, launcher, gamestate  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


print("== 1. старт qBittorrent: stop -> selfheal -> launch ==")
seq = []
with mock.patch.object(torrent.shutil, "which",
                       side_effect=lambda n: "/usr/bin/qbittorrent" if n == "qbittorrent" else None), \
     mock.patch.object(torrent_fix, "graceful_stop_tracked",
                       side_effect=lambda *a, **k: seq.append("stop") or {}), \
     mock.patch.object(torrent_fix, "selfheal",
                       side_effect=lambda *a, **k: seq.append("heal") or {}), \
     mock.patch.object(launcher, "launch",
                       side_effect=lambda p, engine=None: seq.append("launch")):
    ret = torrent.cmd_torrent("")
check("cmd_torrent вернул True", ret is True)
check("порядок: stop -> heal -> launch", seq == ["stop", "heal", "launch"])

print("== 2. launcher.launch_native: хук только для qbittorrent-имён ==")
seq2 = []
with mock.patch.object(torrent_fix, "graceful_stop_tracked",
                       side_effect=lambda *a, **k: seq2.append("stop") or {}), \
     mock.patch.object(torrent_fix, "selfheal",
                       side_effect=lambda *a, **k: seq2.append("heal") or {}), \
     mock.patch.object(launcher, "launch", side_effect=lambda p, engine=None: None):
    launcher.launch_native(Path("/opt/qBittorrent-5.3.1.AppImage"))
check("qbittorrent-имя лечится", seq2 == ["stop", "heal"])
seq2.clear()
with mock.patch.object(torrent_fix, "selfheal",
                       side_effect=lambda *a, **k: seq2.append("heal") or {}), \
     mock.patch.object(torrent_fix, "graceful_stop_tracked",
                       side_effect=lambda *a, **k: seq2.append("stop") or {}), \
     mock.patch.object(launcher, "launch", side_effect=lambda p, engine=None: None):
    launcher.launch_native(Path("/home/stud/prism/PrismLauncher"))
check("чужое native-имя НЕ лечится", seq2 == [])

print("== 3. stop_all_games: торрент гасится ДО убийства игр ==")
seq3 = []
with mock.patch.object(torrent_fix, "graceful_stop_tracked",
                       side_effect=lambda *a, **k: seq3.append("torrent") or {}), \
     mock.patch.object(gamestate, "stop_all",
                       side_effect=lambda kill_after=5: seq3.append("games") or 2):
    n = launcher.stop_all_games()
check("порядок: torrent -> games", seq3 == ["torrent", "games"])
check("логика убийства игр не изменена (n=2)", n == 2)

print("== 4. selfheal не роняет лаунчер при ошибке ==")
with mock.patch.object(torrent_fix, "sanitize_config", side_effect=OSError("boom")):
    try:
        torrent_fix.selfheal("start")
        check("selfheal пережил OSError", True)
    except Exception:
        check("selfheal пережил OSError", False)

print("== 5. bash: save -> wipe -> restore сохраняет конфиг и снимки ==")
SCRIPT = ROOT / "scripts" / "wi-boot.sh"
tmp = Path(tempfile.mkdtemp(prefix="wi_thooks_boot_"))
HOME = tmp / "home"
HOME.mkdir()
D = tmp / "D"
D.mkdir()
REPO = tmp / "repo"
REPO.mkdir()
(REPO / "wine.py").write_text("# stub\n")
cfg_dir = HOME / ".config" / "qBittorrent"
cfg_dir.mkdir(parents=True)
CONF = "[Preferences]\nConnection\\Interface=\nSession\\Port=6881\n"
(cfg_dir / "qBittorrent.conf").write_text(CONF, encoding="utf-8")
data_dir = HOME / ".local" / "share" / "qBittorrent" / "BT_backup"
data_dir.mkdir(parents=True)
SNAP = b"d6:pausedi0e12:auto_managedi1ee"
(data_dir / "x.fastresume").write_bytes(SNAP)
STORE = D / "WI-STORE"


def run(sub):
    env = os.environ.copy()
    env.update({"HOME": str(HOME), "WI_D_ROOT": str(D), "WI_REPO": str(REPO),
                "USER": "tester", "WI_PYTHON": sys.executable})
    return subprocess.run(["bash", str(SCRIPT), sub], capture_output=True,
                          text=True, env=env, timeout=120)


r = run("save")
check("save rc=0", r.returncode == 0)
check("конфиг сохранён на D", (STORE / "qbit" / "config" / "qBittorrent.conf").is_file())
check("снимки сохранены на D", (STORE / "qbit" / "data" / "BT_backup" / "x.fastresume").is_file())
shutil.rmtree(HOME / ".config" / "qBittorrent")
shutil.rmtree(HOME / ".local" / "share" / "qBittorrent")
r = run("restore")
check("restore rc=0", r.returncode == 0)
check("конфиг вернулся", (cfg_dir / "qBittorrent.conf").read_text(encoding="utf-8") == CONF)
check("снимок вернулся байт-в-байт", (data_dir / "x.fastresume").read_bytes() == SNAP)
r = run("restore")
check("повторный restore rc=0 (идемпотентен)", r.returncode == 0)
check("повторный restore не испортил конфиг",
      (cfg_dir / "qBittorrent.conf").read_text(encoding="utf-8") == CONF)

print("== 6. пустой fake-HOME (нет qBittorrent) — save/restore не меняют поведение ==")
shutil.rmtree(HOME / ".config" / "qBittorrent")
shutil.rmtree(HOME / ".local" / "share" / "qBittorrent")
shutil.rmtree(STORE / "qbit")
r = run("save")
check("save без qBittorrent rc=0", r.returncode == 0)
check("qbit-блок не создан на пустом HOME", not (STORE / "qbit").exists())
r = run("restore")
check("restore без qbit-блока rc=0", r.returncode == 0)

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ TORRENT_HOOKS ПРОЙДЕНЫ")
