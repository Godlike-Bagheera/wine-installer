"""Самопочинка qBittorrent перед каждым стартом + вежливое завершение.

Зачем: после жёсткого закрытия клиента загрузки могут встать навсегда —
(1) в конфиге осталась привязка к исчезнувшему интерфейсу/IP или мёртвому
прокси; (2) снимки возобновления (fastresume, bencode) несут флаг паузы.
Лечим и то и другое ДО старта, идемпотентно, без root и без блокировки
запуска. Пути — от HOME лаунчера (уважаем WI_FAKE_HOME тестов).
"""
import os
import shutil
import signal
import time
from pathlib import Path

from modules import debug
from modules.colors import ok, info, hint
from modules.config import HOME

CONFIG = HOME / ".config" / "qBittorrent" / "qBittorrent.conf"
DATA = HOME / ".local" / "share" / "qBittorrent"

# Ключи [Preferences], которые приводим к «свободным» (любой интерфейс, без прокси).
# Остальные ключи/секции (порт, UPnP, [BitTorrent] и т.д.) НЕ трогаем.
_FREE_KEYS = {
    "Connection\\Interface": "",
    "Connection\\InterfaceName": "",
    "Connection\\InterfaceAddress": "",
    "Network\\Proxy\\Type": "0",
    "Network\\Proxy\\IP": "",
    "Network\\Proxy\\Port": "0",
    "Network\\Proxy\\PeerConnections": "false",
    "Network\\Proxy\\HostnameLookup": "false",
}

# Байтовые замены bencode ОДИНАКОВОЙ длины (файл не пересериализуется):
# 6:pausedi1e -> 6:pausedi0e (снять паузу), 12:auto_managedi0e -> ...i1e.
_PATCHES = (
    (b"6:pausedi1e", b"6:pausedi0e"),
    (b"12:auto_managedi0e", b"12:auto_managedi1e"),
)


# Байтовые версии free-ключей: правка идёт на байтах, чтобы НЕ-UTF-8 байты
# в чужих строках (путь в cp1251/latin-1, бинарный мусор) не заменялись на
# U+FFFD при перезаписи. Ключи и целевые значения — чистый ASCII.
_FREE_KEYS_B = {k.encode("ascii"): v.encode("ascii") for k, v in _FREE_KEYS.items()}


def sanitize_config(path=None):
    """Байтовый INI-редактор: свободные ключи [Preferences], прочее не трогаем.

    Идемпотентно; пишет файл ТОЛЬКО при изменениях; возвращает список
    изменённых ключей. Отсутствующий конфиг — не ошибка (дефолты и так свободны).
    Правка побайтовая: чужие строки сохраняются байт-в-байт даже если конфиг не
    в UTF-8 (раньше decode("utf-8","replace") портил их на U+FFFD при перезаписи).
    """
    p = Path(path) if path is not None else CONFIG
    changed = []
    try:
        if not p.is_file():
            return changed
        lines = p.read_bytes().splitlines(keepends=True)
        section = None
        out = []
        for ln in lines:
            stripped = ln.strip()
            if stripped.startswith(b"[") and stripped.endswith(b"]"):
                section = stripped[1:-1]
                out.append(ln)
                continue
            if section == b"Preferences" and b"=" in ln:
                key, _, val = ln.partition(b"=")
                k = key.strip()
                if k in _FREE_KEYS_B:
                    eol = ln[len(ln.rstrip(b"\r\n")):]
                    if val.rstrip(b"\r\n") != _FREE_KEYS_B[k]:
                        ln = key + b"=" + _FREE_KEYS_B[k] + eol
                        changed.append(k.decode("ascii"))
            out.append(ln)
        if changed:
            p.write_bytes(b"".join(out))
    except Exception as e:
        debug.dbg_exc(e, "torrent_fix/sanitize")
    return changed


def _rotate_backup(d, bak):
    """Резервная копия каталога снимков; ротация одной копии (старая удаляется)."""
    try:
        if bak.exists():
            shutil.rmtree(bak)
        shutil.copytree(d, bak)
    except Exception as e:
        debug.dbg_exc(e, "torrent_fix/backup")


def heal_fastresume(dir=None):
    """Лечит *.fastresume в DATA/BT_backup: пауза снята, авто-управление включено.

    Пустой (битый) снимок — в карантин <dir>.wi-corrupt. Перед первой правкой
    за прогон — резервная копия каталога в <dir>.wi-bak (ротация одной копии).
    Замены байтовые length-preserving: полный bencode НЕ пересериализуется.
    Возвращает counts: {paused, auto_managed, corrupt}.
    """
    d = Path(dir) if dir is not None else DATA / "BT_backup"
    counts = {"paused": 0, "auto_managed": 0, "corrupt": 0}
    try:
        if not d.is_dir():
            return counts
        bak = d.with_name(d.name + ".wi-bak")
        quarantine = d.with_name(d.name + ".wi-corrupt")
        backed_up = False
        for f in sorted(d.glob("*.fastresume")):
            try:
                data = f.read_bytes()
                if not data:
                    if not backed_up:
                        _rotate_backup(d, bak)
                        backed_up = True
                    quarantine.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(f), str(quarantine / f.name))
                    counts["corrupt"] += 1
                    continue
                n_p = data.count(_PATCHES[0][0])
                n_a = data.count(_PATCHES[1][0])
                if n_p or n_a:
                    if not backed_up:
                        _rotate_backup(d, bak)
                        backed_up = True
                    new = data
                    for old, rep in _PATCHES:
                        new = new.replace(old, rep)
                    f.write_bytes(new)
                    counts["paused"] += n_p
                    counts["auto_managed"] += n_a
            except Exception as e:
                debug.dbg_exc(e, f"torrent_fix/heal/{f.name}")
    except Exception as e:
        debug.dbg_exc(e, "torrent_fix/heal")
    return counts


def selfheal(reason="start"):
    """sanitize + heal перед стартом клиента; никогда не роняет лаунчер."""
    try:
        changed = sanitize_config()
        counts = heal_fastresume()
        if changed or any(counts.values()):
            info(f"qBittorrent: самопочинка ({reason})")
            if changed:
                ok("Сброшены привязка к интерфейсу/прокси: " + ", ".join(changed))
            if counts["paused"] or counts["auto_managed"]:
                ok(f"fastresume: снято пауз {counts['paused']}, "
                   f"возвращено авто-управление {counts['auto_managed']}")
            if counts["corrupt"]:
                ok(f"битых снимков в карантин: {counts['corrupt']} (загрузки перечитаются заново)")
            hint("Если загрузки всё равно стоят: в qBittorrent проверь «Сетевой интерфейс: любой» "
                 "и прокси «Нет» (Инструменты → Настройки → Соединение).")
        return {"config": changed, "fastresume": counts}
    except Exception as e:
        debug.dbg_exc(e, "torrent_fix/selfheal")
        return None


def _alive(pid):
    """Жив ли процесс: os.kill(pid,0) + зомби не считаем живыми (/proc/<pid>/stat)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        if stat.rsplit(")", 1)[-1].split()[0] == "Z":
            return False
    except (OSError, IndexError):
        pass
    return True


def graceful_stop_pid(pid, timeout=8.0):
    """SIGTERM -> опрос живости -> SIGKILL ТОЛЬКО по таймауту.

    Возвращает: "gone" (уже мёртв/не наш), "term" (умер на TERM),
    "kill" (пришлось добить по таймауту).
    """
    if not _alive(pid):
        return "gone"
    try:
        os.kill(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return "gone"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.2)
        if not _alive(pid):
            return "term"
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return "term"
    end = time.monotonic() + 2.0
    while time.monotonic() < end:
        time.sleep(0.1)
        if not _alive(pid):
            break
    return "kill"


def _qbit_pids():
    """PID qBittorrent по /proc/*/cmdline (без root): argv[0] содержит qbittorrent.

    Смотрим именно на имя исполняемого файла, а не на весь cmdline: иначе
    под раздачу попал бы невинный `tail -f .../qbittorrent.log`.
    """
    pids = []
    for cmd in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            pid = int(cmd.parent.name)
            data = cmd.read_bytes()
        except (OSError, ValueError):
            continue
        if not data:
            continue
        argv0 = data.split(b"\0", 1)[0]
        if b"qbittorrent" in os.path.basename(argv0).lower():
            pids.append(pid)
    return pids


def graceful_stop_tracked(timeout=8.0):
    """Вежливо гасит найденные qBittorrent (свой pid и pid родителя исключены)."""
    results = {}
    skip = {os.getpid(), os.getppid()}
    for pid in _qbit_pids():
        if pid in skip:
            continue
        try:
            results[pid] = graceful_stop_pid(pid, timeout=timeout)
        except Exception as e:
            debug.dbg_exc(e, f"torrent_fix/stop/{pid}")
    return results
