# =====================================================================
# ⚠️  ПРАВИЛО БЕЗОПАСНОСТИ — ЧИТАЙ ПЕРЕД ПРАВКАМИ (для людей и ИИ):
# ЗАПРЕЩЕНО добавлять в код токены, пароли, ключи и любые секреты,
# а также код, который ищет / читает / создаёт файлы с токенами на диске.
# Такая логика удалена из проекта НАМЕРЕННО — не возвращай её и аналоги.
# Авторизация — только через настройки пользователя (заполняет он сам).
# Полные правила для ИИ: AGENTS.md в корне. Гард: tests/test_wiboot.py.
# =====================================================================

"""Скачивание с мультизеркал, докачкой, slow-mode, aria2c, HEAD-проверкой."""
import contextlib
import hashlib
import json
import os
import re
import ssl
import time
import shutil
import subprocess
import urllib.request
import urllib.error       # <-- добавляем для HTTPError
from pathlib import Path
from modules import state, debug, net
from modules.colors import ok, info, warn, err, hint, CYAN, RESET
from modules.config import (
    MIN_SPEED_KB, SPEED_TEST_SECONDS, CONNECT_TIMEOUT,
    SPEED_CHECK_MIN_MB, SLOW_MODE_AFTER,
    WINE_DIR, CACHE_FILE, ARIA2C_BIN,
)


def load_mirror_cache():
    if not CACHE_FILE.exists():
        return {}
    try:
        import json
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_mirror_cache(cache):
    try:
        import json
        state.atomic_write_text(CACHE_FILE, json.dumps(cache, ensure_ascii=False, indent=2))
    except Exception as e:
        debug.dbg_exc(e, "download")
def sort_mirrors_by_cache(mirrors):
    cache = load_mirror_cache()
    return sorted(mirrors, key=lambda item: -cache.get(item[0], {}).get("speed", 0))


def remember_mirror_speed(name, speed_kb):
    cache = load_mirror_cache()
    cache[name] = {"speed": speed_kb, "ts": time.time()}
    save_mirror_cache(cache)


def get_aria2c_path():
    if ARIA2C_BIN.exists() and os.access(ARIA2C_BIN, os.X_OK):
        return str(ARIA2C_BIN)
    import shutil
    return shutil.which("aria2c")


_BINARY_MAGICS = {
    b"PK\x03\x04": (".jar", ".zip", ".mrpack"),   # zip-контейнеры
    b"\x7fELF":    (),                              # бинарники (aria2c и т.п.)
    b"\x1f\x8b":   (".gz", ".tgz"),                 # gzip / tar.gz
    b"\x28\xb5\x2f\xfd": (".zst",),                # zstandard / tar.zst
}


def _looks_binary(path):
    """True, если файл для бинарного расширения начинается с корректной
    сигнатуры (PK/ELF/gzip). Текстовые (.sh/.bat/.txt), .msi (OLE) и файлы
    неизвестных расширений пропускаем — проверка только против HTML-заглушек."""
    p = Path(path)
    suffix = p.suffix.lower()
    expected = None
    for magic, exts in _BINARY_MAGICS.items():
        if suffix in exts:
            expected = magic
            break
    if expected is None:
        return True
    try:
        with open(p, "rb") as f:
            head = f.read(len(expected))
        return head == expected
    except Exception:
        return False


def _looks_html(path):
    """HTML-заглушка провайдера/прокси вместо ожидаемого файла.

    Проверяем сигнатуру начала текста (DOCTYPE/<html>/<head>/<title>).
    Для .html/.htm это ожидаемое содержимое — проверка не применяется.
    """
    p = Path(path)
    if p.suffix.lower() in (".html", ".htm"):
        return False
    try:
        with open(p, "rb") as f:
            head = f.read(512).lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    except OSError:
        return False
    return head.startswith((b"<!doctype html", b"<html", b"<head", b"<title"))


def _gh_token():
    """GitHub-токен ТОЛЬКО из settings.json (chmod 600), не из кода/env-логов."""
    try:
        from modules import config
        tok = (config._user_settings().get("gh_token") or "").strip()
        return tok or None
    except Exception:
        return None


def _github_release_parts(url):
    """(owner/repo, tag, filename) из URL releases/download или None."""
    m = re.search(r"github\.com(?::\d+)?/([^/]+/[^/]+)/releases/download/"
                  r"([^/]+)/([^/?#]+)", url or "")
    return m.groups() if m else None


def github_api_asset_mirrors(url):
    """Фолбэк для релизных ассетов через api.github.com (жив в РФ).

    github.com/release-ассеты редиректят на objects.githubusercontent.com,
    который в РФ часто режется. api.github.com/repos/.../releases/tags/<tag>
    отдаёт JSON с id ассета; сам ассет качается по /releases/assets/<id>
    с Accept: application/octet-stream. Best-effort: при ошибке -> [].
    """
    parts = _github_release_parts(url)
    if not parts:
        return []
    owner_repo, tag, fname = parts
    api = f"https://api.github.com/repos/{owner_repo}/releases/tags/{tag}"
    headers = {"User-Agent": "wine-installer", "Accept": "application/vnd.github+json"}
    tok = _gh_token()
    if tok:
        headers["Authorization"] = f"token {tok}"
    try:
        req = urllib.request.Request(api, headers=headers)
        with open_checked(req, 20) as r:
            data = json.loads(r.read(4 * 1024 * 1024).decode("utf-8", "replace"))
        for asset in data.get("assets", []):
            if asset.get("name") == fname and asset.get("id"):
                return [("api.github.com (ассет)",
                         f"https://api.github.com/repos/{owner_repo}/releases/"
                         f"assets/{asset['id']}")]
    except Exception as e:
        debug.dbg_exc(e, "github_api_asset_mirrors")
    return []


def github_asset_sha256(url):
    """SHA-256 релизного ассета из API (поле digest 'sha256:...'). None если нет.

    Универсально для любой версии: digest публикуется GitHub для каждого
    ассета. Best-effort: ошибка сети/нет digest -> None (проверку пропускаем).
    """
    parts = _github_release_parts(url)
    if not parts:
        return None
    owner_repo, tag, fname = parts
    api = f"https://api.github.com/repos/{owner_repo}/releases/tags/{tag}"
    headers = {"User-Agent": "wine-installer", "Accept": "application/vnd.github+json"}
    tok = _gh_token()
    if tok:
        headers["Authorization"] = f"token {tok}"
    try:
        req = urllib.request.Request(api, headers=headers)
        with open_checked(req, 20) as r:
            data = json.loads(r.read(4 * 1024 * 1024).decode("utf-8", "replace"))
        for asset in data.get("assets", []):
            if asset.get("name") == fname:
                dig = asset.get("digest") or ""
                if dig.startswith("sha256:"):
                    return dig.split(":", 1)[1].strip().lower()
    except Exception as e:
        debug.dbg_exc(e, "github_asset_sha256")
    return None


def _insecure_fallback_allowed():
    """Явно ли пользователь разрешил insecure-фолбек (WI_INSECURE_SSL=1).

    Значение по умолчанию — НЕ разрешать. Молча подменять строгую проверку
    сертификатов CERT_NONE нельзя: это превращает любую ошибку TLS (или
    MITM-атаку с неподписанным сертификатом) в тихий downgrade. Если
    школьный MITM-прокси реально мешает, решение осознанно принимает
    пользователь: WI_INSECURE_SSL=1 (см. README).
    """
    return os.environ.get("WI_INSECURE_SSL") == "1"


def open_checked(req, timeout):
    """urlopen с единым (строгим) SSL-контекстом net.ssl_ctx().

    Проверка сертификатов строгая всегда: стандартные CA + системные
    бандлы RED OS (корни Минцифры/школьного MITM-прокси, если они
    установлены в доверие системы). Автоматический фолбек на CERT_NONE
    убран как дыра в безопасности; вместо него при SSL ошибках печатается
    понятная подсказка. Insecure-режим включается ТОЛЬКО явно:
    WI_INSECURE_SSL=1 (тогда net.ssl_ctx сам строит CERT_NONE-контекст).
    """
    try:
        return urllib.request.urlopen(req, context=net.ssl_ctx(),
                                      timeout=timeout)
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", None)
        cert_bad = isinstance(reason, ssl.SSLCertVerificationError) or \
            "CERTIFICATE_VERIFY_FAILED" in str(reason)
        if cert_bad and not _insecure_fallback_allowed():
            warn(f"SSL: сертификат не прошёл проверку ({getattr(reason, 'verify_message', reason)}). "
                 "Фолбек без проверки сертификатов ОТКЛЮЧён по соображениям безопасности. "
                 "Если сеть использует MITM-прокси с корнем Минцифры — установите его корневой "
                 "сертификат в доверие системы; крайний вариант: WI_INSECURE_SSL=1 (небезопасно).")
            debug.dbg(f"open-checked-cert-error (no fallback): {req.full_url}", level="WARN")
        raise


def _is_dns_error(e):
    """Отказ DNS (gaierror), в т.ч. завёрнутый в URLError.reason."""
    import socket
    reason = getattr(e, "reason", None)
    return isinstance(e, socket.gaierror) or isinstance(reason, socket.gaierror)


_dns_failure_seen = False


def _note_dns_error(e):
    """Отмечает реальный отказ DNS: download_file выдаст один понятный
    вердикт вместо перебора всех зеркал с одинаковыми ошибками."""
    global _dns_failure_seen
    if _is_dns_error(e):
        _dns_failure_seen = True
        return True
    return False


def _any_mirror_resolves(mirrors):
    """Резолвится ли хоть один хост зеркал (быстрая проба getaddrinfo)."""
    import socket
    from urllib.parse import urlparse
    hosts = []
    for _n, u in mirrors:
        h = urlparse(u).hostname
        if h and h not in hosts:
            hosts.append(h)
    for h in hosts[:5]:
        try:
            socket.getaddrinfo(h, 443, proto=socket.IPPROTO_TCP)
            return True
        except socket.gaierror:
            continue
        except Exception:
            return True
    return False


def head_check(url, timeout=15):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
        with open_checked(req, timeout) as r:
            size = int(r.headers.get("Content-Length", 0))
            return True, size
    except urllib.error.HTTPError as e:
        if e.code in (405, 501):
            return True, 0
        return False, 0
    except urllib.error.URLError as e:
        # Мёртвый DNS — честный отказ, а не маскировка под «успех».
        if _note_dns_error(e):
            return False, 0
        return True, 0
    except Exception:
        return True, 0


def _aria2_ca_args():
    """--ca-certificate для portable aria2c: он собран под Debian и ищет
    /etc/ssl/certs/ca-certificates.crt, которого на РЕД ОС 8 нет — без
    явного бандла закачка срывается («Failed to load trusted CA»).
    None = системного бандла нет вовсе (aria2 звать нельзя)."""
    if os.environ.get("WI_INSECURE_SSL") == "1":
        return []
    for p in net._CA_BUNDLE_PATHS:
        if os.path.isfile(p):
            return ["--ca-certificate=" + p]
    return None


# Горячий путь запуска игры: без внешних проб и aria2-subprocess перед
# Popen игры (детерминизм запуска). Пробы/aria2 работают в bootstrap и
# прямых командах закачки; здесь — только кэш и Python-загрузчик.
_HOT_PATH = False


@contextlib.contextmanager
def hot_path():
    global _HOT_PATH
    prev = _HOT_PATH
    _HOT_PATH = True
    try:
        yield
    finally:
        _HOT_PATH = prev


def download_with_aria2(url, dest, silent=False):
    if _HOT_PATH:
        return None
    aria2c = get_aria2c_path()
    if not aria2c:
        return None
    ca_args = _aria2_ca_args()
    if ca_args is None:
        debug.dbg("aria2c: системного CA-бандла нет — иду в Python-загрузчик")
        return None
    debug.dbg(f"aria2c: {url}")
    try:
        cmd = [
            aria2c, "-x", "16", "-s", "16", "-k", "1M",
            "--summary-interval=5",
            "--console-log-level=warn" if not silent else "--console-log-level=error",
            "--allow-overwrite=true", "--continue=true",
            "--check-certificate=true" if os.environ.get("WI_INSECURE_SSL") != "1" else "--check-certificate=false",
            *ca_args,
            "-d", str(dest.parent), "-o", dest.name, url,
        ]
        r = subprocess.run(cmd, check=False)
        if r.returncode == 0 and dest.exists() and dest.stat().st_size > 1 * 1024 * 1024:
            if not silent:
                ok(f"Скачано {dest.stat().st_size / 1024 / 1024:.1f} МБ (aria2c)")
            return True
        return False
    except Exception as e:
        debug.dbg_exc(e, "download_with_aria2")
        if not silent:
            warn(f"aria2c: {e}")
        return None


def try_download_manual(name, url, dest, silent=False, headers=None):
    debug.dbg(f"manual: {name}")
    if not silent:
        info(f"Пробую зеркало: {CYAN}{name}{RESET}")
    # Резюмируемая закачка: данные пишутся в <dest>.dlpart, а dest появляется
    # только атомарным rename ЦЕЛОГО файла — оборванный запрос никогда не
    # оставляет «готовый» на вид dest. <dest>.part остаётся текстовым
    # маркером ожидаемого размера (контракт test_download_fixes).
    part_data = Path(str(dest) + ".dlpart")
    try:
        if dest.exists() and not part_data.exists():
            # Данные в самом dest (обрыв aria2c или старая схема закачки) —
            # подхватываем их для Range-докачки: Range идёт от размера dest.
            os.replace(dest, part_data)
    except OSError as e:
        debug.dbg_exc(e, "download/seed-dlpart")
    existing = part_data.stat().st_size if part_data.exists() else 0
    hdr = {"User-Agent": "Mozilla/5.0"}
    # Ассет через api.github.com требует явный Accept (иначе вернётся JSON).
    if "/releases/assets/" in url and "api.github.com" in url:
        hdr["Accept"] = "application/octet-stream"
        tok = _gh_token()
        if tok:
            hdr["Authorization"] = f"token {tok}"
    if headers:
        hdr.update(headers)
    headers = hdr
    if existing > 0:
        headers["Range"] = f"bytes={existing}-"

    # --- Запрос с Range; при 416 — удаляем неполный/полный файл, качаем с нуля ---
    try:
        req = urllib.request.Request(url, headers=headers)
        r = open_checked(req, CONNECT_TIMEOUT)
    except urllib.error.HTTPError as e:
        if e.code == 416 and existing > 0:
            # 416 = Range за пределами файла. Значит докачиваемый кусок уже
            # не нужен (файл полный/битый/другой версии). Удаляем .dlpart
            # и пробуем с нуля без Range.
            debug.dbg(f"416 на {name}, удаляю .dlpart и начинаю с нуля")
            try:
                part_data.unlink()
            except Exception as e:
                debug.dbg_exc(e, "download")
            existing = 0
            try:
                # Сохраняем Accept/Authorization (api.github.com-ассет без
                # Accept: application/octet-stream отдаёт JSON-метаданные
                # вместо файла) — убираем только Range.
                retry_headers = {k: v for k, v in headers.items() if k != "Range"}
                req = urllib.request.Request(url, headers=retry_headers)
                r = open_checked(req, CONNECT_TIMEOUT)
            except Exception as e2:
                debug.dbg_exc(e2, f"connect-no-range/{name}")
                _note_dns_error(e2)
                if not silent:
                    err(f"  Не подключиться: {e2}")
                return False
        else:
            debug.dbg_exc(e, f"connect/{name}")
            _note_dns_error(e)
            if not silent:
                err(f"  Не подключиться: {e}")
            return False
    except Exception as e:
        debug.dbg_exc(e, f"connect/{name}")
        _note_dns_error(e)
        if not silent:
            err(f"  Не подключиться: {e}")
        return False

    status = getattr(r, "status", 200)
    if status == 200 and existing > 0:
        existing = 0
        mode = "wb"
    else:
        mode = "ab" if existing > 0 else "wb"

    total_header = r.headers.get("Content-Length", 0)
    total = int(total_header) + existing if total_header else 0
    downloaded = existing
    chunk = 1024 * 128
    start_time = time.time()
    speed_checked = False
    do_speed_check = (total > SPEED_CHECK_MIN_MB * 1024 * 1024) and not state.slow_mode_active

    # Сколько байт зеркало ОБЕЩАЕТ отдать в этом ответе (Content-Length при
    # Range-докачке — это остаток, не весь файл).
    expected_bytes = int(total_header) if total_header else 0

    # Маркер незавершённой закачки: .part не даёт раннему выходу
    # download_file принять обрубок за «уже скачано».
    part_marker = Path(str(dest) + ".part")
    try:
        if expected_bytes:
            part_marker.write_text(str(existing + expected_bytes), encoding="utf-8")
        elif part_marker.exists():
            part_marker.unlink()
    except OSError:
        pass

    try:
        with open(part_data, mode) as f:
            while True:
                try:
                    data = r.read(chunk)
                except Exception as e:
                    debug.dbg_exc(e, f"read/{name}")
                    if not silent:
                        print()
                        warn(f"  Обрыв на {downloaded/1024/1024:.1f} МБ")
                    return False
                if not data:
                    break
                f.write(data)
                downloaded += len(data)
                elapsed = time.time() - start_time
                speed_kb = ((downloaded - existing) / 1024) / elapsed if elapsed > 0 else 0
                if not silent and total > 0:
                    pct = downloaded * 100 // total
                    mb_done = downloaded / 1024 / 1024
                    mb_all = total / 1024 / 1024
                    bar = "█" * (pct // 2) + "░" * (50 - pct // 2)
                    eta_sec = int(((total - downloaded) / 1024) / speed_kb) if speed_kb > 0 else 0
                    eta = f"{eta_sec//60}:{eta_sec%60:02d}"
                    import sys
                    sys.stdout.write(
                        f"\r  {bar} {pct:3d}%  {mb_done:6.1f}/{mb_all:.1f} МБ  "
                        f"({speed_kb:6.0f} КБ/с, ETA {eta})"
                    )
                    sys.stdout.flush()
                if not speed_checked and elapsed >= SPEED_TEST_SECONDS and do_speed_check:
                    speed_checked = True
                    if speed_kb < MIN_SPEED_KB:
                        state.slow_mirror_count += 1
                        if not silent:
                            print()
                            warn(f"  Медленно ({speed_kb:.0f} КБ/с)")
                        r.close()
                        if state.slow_mirror_count >= SLOW_MODE_AFTER:
                            state.slow_mode_active = True
                        return False
        if not silent:
            print()
        # Обрыв без исключения: сервер закрыл соединение раньше, чем отдал
        # обещанные Content-Length байты. Раньше такой «успешный» конец
        # цикла молча считался завершённой закачкой — обрезанный файл
        # оставался на диске и в лучшем случае отсекался только проверкой
        # сигнатуры (а корректно начатый, но урезанный с хвоста jar/zip
        # проходил её). Возвращаем False: докачка продолжится по Range
        # при следующем запуске.
        if expected_bytes and downloaded < existing + expected_bytes:
            debug.dbg(f"truncated {name}: получено {downloaded} из "
                      f"{existing + expected_bytes} байт", level="WARN")
            if not silent:
                warn(f"  Ответ оборвался: {downloaded/1024/1024:.1f} МБ из "
                     f"{(existing + expected_bytes)/1024/1024:.1f} МБ — пробую другое зеркало")
            return False
        if not part_data.exists() or part_data.stat().st_size < 1024:
            return False
        if _looks_html(part_data):
            debug.dbg(f"manual: {name} отдало HTML-заглушку, отбраковываю", level="WARN")
            if not silent:
                warn("  Зеркало отдало HTML-заглушку вместо файла — пробую другое")
            try:
                part_data.unlink()
            except OSError:
                pass
            return False
        size = part_data.stat().st_size
        # Сверка размера по stat (не только по счётчику цикла): обещанных
        # Content-Length байт должно быть не меньше (сервер может прислать
        # и больше — контракт test_mock_download_wine_prefix: CL приблизительный).
        if expected_bytes and size < existing + expected_bytes:
            debug.dbg(f"size-mismatch {name}: {size} < {existing + expected_bytes}",
                      level="WARN")
            return False
        try:
            os.replace(part_data, dest)   # атомарная публикация целого файла
        except OSError as e:
            debug.dbg_exc(e, f"rename/{name}")
            if not silent:
                err(f"  Не опубликовать файл: {e}")
            return False
        try:
            if part_marker.exists():
                part_marker.unlink()
        except OSError:
            pass
        if not silent:
            ok(f"  Готово: {size/1024/1024:.1f} МБ")
        total_time = time.time() - start_time
        final_speed = ((size - existing) / 1024) / total_time if total_time > 0 else 0
        remember_mirror_speed(name, final_speed)
        return True
    except Exception as e:
        debug.dbg_exc(e, f"write/{name}")
        if not silent:
            print()
            err(f"  Обрыв: {e}")
        return False
    finally:
        try:
            r.close()
        except Exception as e:
            debug.dbg_exc(e, "download")
def _sha256_match(dest, expected):
    """SHA-256 файла == expected (регистронезависимо). Пустой expected -> True."""
    if not expected:
        return True
    try:
        h = hashlib.sha256()
        with open(dest, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest().lower() == expected.strip().lower()
    except Exception as e:
        debug.dbg_exc(e, "download/sha256_match")
        return False


def download_file(mirrors, dest, label, min_size_mb=10, silent=False, sha256=None,
                  require_sha256=False):
    # Критичный бинарник без суммы — безопасный отказ: MITM-прокси не должен
    # подсунуть исполняемый payload, который нечем сверить.
    if require_sha256 and not sha256:
        debug.dbg(f"download_file: {label} без sha256 (require) — отказ")
        if not silent:
            err(f"{label}: нет SHA-256 суммы — не качаю непроверенный файл")
            hint("Обнови сумму/зеркало или повтори при живой сети.")
        return False
    WINE_DIR.mkdir(parents=True, exist_ok=True)
    # Проверка свободного места заранее: понятная ошибка, а не срыв посреди
    # закачки/распаковки. best-effort: disk_usage недоступен — не блокируем.
    try:
        anchor = dest.parent
        while not anchor.exists() and anchor != anchor.parent:
            anchor = anchor.parent
        free = shutil.disk_usage(anchor).free
        base = max(min_size_mb * 1024 * 1024, 1024)
        # Запас пропорционален ожидаемому размеру (раньше всегда +200 МБ —
        # крошечные asset/library-загрузки блокировались на почти полном
        # диске). Минимум 1 МБ, максимум 200 МБ.
        margin = min(200 * 1024 * 1024, max(base // 2, 1024 * 1024))
        need = base + margin
        if free < need:
            if not silent:
                err(f"Мало места на диске: свободно {free // (1024 * 1024)} МБ, "
                    f"нужно ≥ {need // (1024 * 1024)} МБ для «{label}»")
            return False
    except Exception as e:
        debug.dbg_exc(e, "download/disk_space")
    # min_size_mb=0 раньше пропускал любую закачку, включая пустые/обрубки:
    # `st_size >= 0` истинно для любого файла. Ставим нижний порог 1 КБ —
    # реальные артефакты (jar, mrpack, tar.gz) всё равно больше.
    min_size = max(min_size_mb * 1024 * 1024, 1024)

    def _ok_file(check_html=True):
        """Файл валиден: размер + магия + (HTML) + (SHA-256). При несовпадении
        sha256 — удаляем, чтобы следующее зеркало перекачало (этап 6)."""
        part = Path(str(dest) + ".part")
        if part.exists():
            try:
                need_total = int(part.read_text(encoding="utf-8").strip() or "0")
            except Exception:
                need_total = 0
            if dest.exists() and need_total and dest.stat().st_size >= need_total:
                try:
                    part.unlink()
                except OSError:
                    pass
            else:
                return False
        if not (dest.exists() and dest.stat().st_size >= min_size
                and _looks_binary(dest)):
            return False
        if check_html and _looks_html(dest):
            return False
        if sha256 and not _sha256_match(dest, sha256):
            debug.dbg(f"download_file: {dest.name} sha256 не совпал — удаляю")
            try:
                dest.unlink()
            except Exception as e:
                debug.dbg_exc(e, "download/sha256-unlink")
            return False
        return True

    # Ранний выход: файл уже скачан полностью. Для бинарных архивов
    # (jar/zip/tar.gz/mrpack) проверяем «магические» байты — иначе
    # HTML-заглушка от прокси, лежащая в кэше, считалась бы успешной
    # закачкой и ломала установку на этапе распаковки.
    if _ok_file():
        # Протухший .dlpart рядом с валидным dest — мусор прерванной попытки.
        try:
            stale = Path(str(dest) + ".dlpart")
            if stale.exists():
                stale.unlink()
        except OSError:
            pass
        if not silent:
            info(f"{label}: уже скачан ({dest.stat().st_size / 1024 / 1024:.1f} МБ)")
        return True
    if dest.exists() and not _looks_binary(dest):
        debug.dbg(f"download_file: {dest.name} — не бинарник (HTML?), перекачиваю")

    if not silent:
        info(f"Скачиваю {label}...\n")
    global _dns_failure_seen
    _dns_failure_seen = False
    mirrors_sorted = sort_mirrors_by_cache(mirrors)

    def _dns_verdict():
        if _dns_failure_seen and not _any_mirror_resolves(mirrors_sorted):
            if not silent:
                err("DNS не резолвит адреса закачки — сеть/прокси недоступны.")
                hint("Диагностика: netcheck. Проверь сеть или VPN и повтори.")
            return True
        return False
    if (get_aria2c_path() and min_size_mb >= 5
            and (not dest.exists() or dest.stat().st_size == 0)
            and not Path(str(dest) + ".dlpart").exists()):
        name, url = mirrors_sorted[0]
        ok_head, size = head_check(url)
        if not ok_head:
            if not silent:
                warn(f"HEAD-проверка {name} не удалась, пропускаю зеркало")
        elif size and size < min_size:
            if not silent:
                warn(f"HEAD сообщает размер {size/1024/1024:.1f} МБ < ожидаемого, пропускаю")
        else:
            start_time = time.time()
            result = download_with_aria2(url, dest, silent=silent)
            if result is True and _ok_file(check_html=False):
                elapsed = time.time() - start_time
                if elapsed > 0:
                    remember_mirror_speed(name, (dest.stat().st_size / 1024) / elapsed)
                return True
    if _dns_verdict():
        return False
    for name, url in mirrors_sorted:
        if try_download_manual(name, url, dest, silent=silent):
            if _ok_file():
                return True
            if dest.exists() and (not _looks_binary(dest) or _looks_html(dest)):
                # зеркало отдало HTML вместо бинарника — чистим и идём дальше
                debug.dbg(f"download_file: зеркало {name} отдало HTML, удаляю {dest.name}")
                try:
                    dest.unlink()
                except Exception as e:
                    debug.dbg_exc(e, "download")
        if _dns_verdict():
            return False
    # Единый фолбэк для релизных ассетов GitHub: api.github.com (жив в РФ,
    # когда objects.githubusercontent.com режется). Работает для ЛЮБОЙ
    # качалки проекта (Wine/DXVK/JDK/aria2c/Goldberg) — один общий путь.
    for _name, url in mirrors_sorted:
        api_mirrors = github_api_asset_mirrors(url)
        if not api_mirrors:
            continue
        for aname, aurl in api_mirrors:
            debug.dbg(f"download_file: API-фолбэк ассета {aname}")
            if try_download_manual(aname, aurl, dest, silent=silent):
                if _ok_file():
                    return True
        break
    if not silent:
        err(f"Не удалось скачать {label}.")
    return False


def download_sha256_text(mirrors, silent=False):
    """Качает sha256-manifest с первого доступного зеркала -> текст или None.

    Best-effort: любой сбой сети/чтения -> None (проверку пропускаем)."""
    for name, url in sort_mirrors_by_cache(mirrors):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            r = open_checked(req, 15)
            try:
                data = r.read(64 * 1024).decode("utf-8", "replace")
            finally:
                try:
                    r.close()
                except Exception:
                    pass
            if data.strip():
                return data
        except Exception as e:
            debug.dbg_exc(e, "download_sha256_text")
    return None


def parse_sha256(text, filename):
    """Достаёт sha256 для filename из manifest-текста (или голый хеш).

    Поддерживает '<hash>  <name>', '<hash> <name>' и одинокий '<hash>'."""
    if not text:
        return None
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        h = parts[0].strip().lower()
        if len(h) != 64 or any(c not in "0123456789abcdef" for c in h):
            continue
        if len(parts) == 1:
            return h
        name = parts[-1].lstrip("*")
        if name == filename or name.endswith("/" + filename):
            return h
    return None


# ---------- ПАРАЛЛЕЛЬНЫЙ СТАТУС ----------
_parallel_lines = {}


def parallel_status(name, pct, mb_done=0, mb_all=0, speed_kb=0):
    if mb_all > 0:
        bar = "█" * (pct // 2) + "░" * (50 - pct // 2)
        line = f"  [{CYAN}{name:5}{RESET}] {bar} {pct:3d}%  {mb_done:5.1f}/{mb_all:.1f} МБ  ({speed_kb:5.0f} КБ/с)"
    else:
        line = f"  [{CYAN}{name:5}{RESET}] скачиваю..."
    _parallel_lines[name] = line
    _redraw_parallel()


def _redraw_parallel():
    import sys
    if _parallel_lines:
        sys.stdout.write("\r" + "\n".join(_parallel_lines.values()) + "\n")
        for _ in range(len(_parallel_lines)):
            sys.stdout.write("\033[F")
        sys.stdout.write("\r")
    sys.stdout.flush()
