#!/usr/bin/env python3
"""Самопочинка qBittorrent (modules/torrent_fix.py): санитайзер конфига,
лечение fastresume, вежливое завершение SIGTERM-first / SIGKILL-only-timeout."""
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="wi_tfix_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import torrent_fix  # noqa: E402

fails = []


def check(n, c):
    print(("OK  " if c else "FAIL ") + n)
    if not c:
        fails.append(n)


tmp = Path(tempfile.mkdtemp(prefix="wi_tfix_roots_"))

print("== 1. sanitize_config: свободные ключи, чужие не тронуты ==")
conf = tmp / "qBittorrent.conf"
CONF_TEXT = (
    "[Preferences]\n"
    "Connection\\Interface=eth0\n"
    "Connection\\InterfaceName=eth0\n"
    "Connection\\InterfaceAddress=10.0.0.5\n"
    "Network\\Proxy\\Type=2\n"
    "Network\\Proxy\\IP=127.0.0.1\n"
    "Network\\Proxy\\Port=9050\n"
    "Network\\Proxy\\PeerConnections=true\n"
    "Network\\Proxy\\HostnameLookup=true\n"
    "Session\\Port=6881\n"
    "Connection\\UPnP=true\n"
    "Downloads\\SavePath=/home/stud/Downloads\n"
    "\n"
    "[BitTorrent]\n"
    "Session\\Interface=keep-me\n"
    "\n"
    "[LegalNotice]\n"
    "Accepted=true\n"
)
conf.write_text(CONF_TEXT, encoding="utf-8")
changed = torrent_fix.sanitize_config(conf)
check("изменены все 8 ключей привязки/прокси", len(changed) == 8)
text = conf.read_text(encoding="utf-8")
check("Interface пуст", "Connection\\Interface=\n" in text)
check("InterfaceName пуст", "Connection\\InterfaceName=\n" in text)
check("InterfaceAddress пуст", "Connection\\InterfaceAddress=\n" in text)
check("Proxy Type=0", "Network\\Proxy\\Type=0\n" in text)
check("Proxy IP пуст", "Network\\Proxy\\IP=\n" in text)
check("Proxy Port=0", "Network\\Proxy\\Port=0\n" in text)
check("PeerConnections=false", "Network\\Proxy\\PeerConnections=false\n" in text)
check("HostnameLookup=false", "Network\\Proxy\\HostnameLookup=false\n" in text)
check("порт сессии НЕ тронут", "Session\\Port=6881\n" in text)
check("UPnP НЕ тронут", "Connection\\UPnP=true\n" in text)
check("SavePath НЕ тронут", "Downloads\\SavePath=/home/stud/Downloads\n" in text)
check("чужая секция [BitTorrent] не тронута", "Session\\Interface=keep-me\n" in text)
check("[LegalNotice] не тронута", "Accepted=true\n" in text)

print("== 2. идемпотентность: повтор не пишет файл ==")
mtime = conf.stat().st_mtime_ns
changed2 = torrent_fix.sanitize_config(conf)
check("повторный sanitize -> []", changed2 == [])
check("файл не перезаписан", conf.stat().st_mtime_ns == mtime)
check("несуществующий конфиг -> [] без падения", torrent_fix.sanitize_config(tmp / "nope.conf") == [])

print("== 3. heal_fastresume: paused-патч length-preserving + backup ==")
bt = tmp / "BT_backup"
bt.mkdir()
snap = bt / "a.fastresume"
ORIG = (b"d8:trackersl3:udp14:http://tracker.examplee"
        b"6:pausedi1e12:auto_managedi0e10:save_path17:/home/stud/Videoe")
snap.write_bytes(ORIG)
other = bt / "notes.txt"
other.write_bytes(b"do not touch")
counts = torrent_fix.heal_fastresume(bt)
data = snap.read_bytes()
check("длина снимка НЕ изменилась", len(data) == len(ORIG))
check("paused i1e -> i0e", b"6:pausedi0e" in data and b"6:pausedi1e" not in data)
check("auto_managed i0e -> i1e", b"12:auto_managedi1e" in data and b"12:auto_managedi0e" not in data)
check("прочие байты целы", data.replace(b"6:pausedi0e", b"6:pausedi1e").replace(
    b"12:auto_managedi1e", b"12:auto_managedi0e") == ORIG)
check("counts: paused=1 auto_managed=1", counts.get("paused") == 1 and counts.get("auto_managed") == 1)
bak = tmp / "BT_backup.wi-bak"
check("backup-каталог создан", bak.is_dir())
check("backup хранит ОРИГИНАЛ", (bak / "a.fastresume").read_bytes() == ORIG)
check("чужой файл не тронут", other.read_bytes() == b"do not touch")

print("== 4. пустой снимок -> карантин; повторный heal = 0 ==")
empty = bt / "b.fastresume"
empty.write_bytes(b"")
counts2 = torrent_fix.heal_fastresume(bt)
check("повторный heal: paused/auto_managed = 0",
      counts2.get("paused") == 0 and counts2.get("auto_managed") == 0)
check("пустой снимок убран из BT_backup", not empty.exists())
quar = tmp / "BT_backup.wi-corrupt"
check("пустой снимок в карантине", (quar / "b.fastresume").is_file())
check("counts: corrupt=1", counts2.get("corrupt") == 1)
counts3 = torrent_fix.heal_fastresume(bt)
check("третий heal: всё по нулям",
      counts3.get("paused") == 0 and counts3.get("auto_managed") == 0 and counts3.get("corrupt") == 0)
check("несуществующий каталог -> нули без падения",
      torrent_fix.heal_fastresume(tmp / "nope") == {"paused": 0, "auto_managed": 0, "corrupt": 0})

print("== 5. graceful_stop_pid: SIGTERM-first, SIGKILL только по таймауту (моки) ==")


class Clock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def sleep(self, dt):
        self.t += dt


def run_stop(dead_on_term):
    calls = []
    st = {"dead": False}
    clock = Clock()

    def fake_kill(pid, sig):
        calls.append(sig)
        if sig == 0:
            if st["dead"]:
                raise ProcessLookupError()
            return
        if sig == signal.SIGTERM and dead_on_term:
            st["dead"] = True
        if sig == signal.SIGKILL:
            st["dead"] = True

    with mock.patch.object(torrent_fix.os, "kill", side_effect=fake_kill), \
         mock.patch.object(torrent_fix.time, "monotonic", side_effect=clock.monotonic), \
         mock.patch.object(torrent_fix.time, "sleep", side_effect=clock.sleep):
        res = torrent_fix.graceful_stop_pid(424242, timeout=8.0)
    return res, calls


res, calls = run_stop(dead_on_term=True)
check("умер на TERM -> 'term'", res == "term")
check("SIGTERM послан", signal.SIGTERM in calls)
check("SIGKILL НЕ посылался", signal.SIGKILL not in calls)
res, calls = run_stop(dead_on_term=False)
check("игнорит TERM -> 'kill'", res == "kill")
check("TERM раньше KILL", calls.index(signal.SIGTERM) < calls.index(signal.SIGKILL))
with mock.patch.object(torrent_fix.os, "kill", side_effect=ProcessLookupError()):
    check("уже мёртв -> 'gone'", torrent_fix.graceful_stop_pid(424242) == "gone")

print("== 6. graceful_stop_pid на РЕАЛЬНЫХ процессах ==")
p = subprocess.Popen(["sleep", "30"])
t0 = time.monotonic()
res = torrent_fix.graceful_stop_pid(p.pid, timeout=5.0)
p.wait()
check("реальный sleep завершился на TERM ('term')", res == "term")
check("завершение быстрое (<5с)", time.monotonic() - t0 < 5.0)
ign = subprocess.Popen([sys.executable, "-c",
                        "import signal,time,sys;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                        "sys.stdout.write('ready\\n');sys.stdout.flush();time.sleep(30)"],
                       stdout=subprocess.PIPE, text=True)
ign.stdout.readline()  # ждём, пока обработчик SIGTERM точно установлен (без гонки)
res = torrent_fix.graceful_stop_pid(ign.pid, timeout=1.0)
ign.wait()
ign.stdout.close()
check("игнорящий TERM убит по таймауту ('kill')", res == "kill")

print("== 7. graceful_stop_tracked: свой pid исключён ==")
seen = []
with mock.patch.object(torrent_fix, "_qbit_pids", return_value=[os.getpid(), 424242]), \
     mock.patch.object(torrent_fix, "graceful_stop_pid",
                       side_effect=lambda pid, timeout=8.0: seen.append(pid) or "term"):
    out = torrent_fix.graceful_stop_tracked()
check("остановлен только чужой pid", seen == [424242])
check("результат по pid", out == {424242: "term"})

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ TORRENT_FIX ПРОЙДЕНЫ")
