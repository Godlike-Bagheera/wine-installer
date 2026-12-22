"""Prism, Legacy, сборки на оптимизацию (modpacks), OptiFine, Fabric/Forge-профили."""
import os
import re
import json
import shutil
import zipfile
import subprocess
import time
import urllib.request
import urllib.error
import urllib.parse
from pathlib import Path
from modules import debug, state
from modules.colors import ok, info, warn, err, hint, CYAN, YELLOW, MAGENTA, BOLD, RESET
from modules.config import (
    WINE_DIR, LOG_DIR, PRISM_DIR, PRISM_URL, WINE_PREFIX, HOME,
    OPTIFINE_PAGE, FABRIC_META, FABRIC_MAVEN,
    MOJANG_VERSION_MANIFEST, MOJANG_RESOURCES, make_github_mirrors,
    LEGACY_JAR_MIRRORS, LEGACY_JAR_MIN_SIZE,
    SYSTEM_TRUSTSTORE_PATHS, SYSTEM_TRUSTSTORE_PASSWORD,
    FABRIC_META_API, MAVEN_FABRIC, MAVEN_CENTRAL, CF_EDGE_BASES,
)
from modules import net
from modules.download import download_file
from modules.hash_utils import verify_sha512, verify_sha1, verify_sha256, copy_to_clipboard
from modules.java import find_java, install_portable_java, cmd_install_java
from modules.prefix import choose_minecraft_dir


# Единый SSL-контекст проекта — в modules/net.py (раньше копировался 6 раз).


def _http_get(url, timeout=30, headers=None):
    """GET с фолбеком строгой проверки сертификатов (см. net.ssl_ctx)."""
    from modules.download import open_checked
    req = urllib.request.Request(url, headers=headers or {})
    return open_checked(req, timeout)


def _http_get_json(url, timeout=30):
    """GET url -> распарсенный JSON (SSL-контекст как в остальном проекте)."""
    with _http_get(url, timeout=timeout,
                   headers={"User-Agent": "wine-installer/2.5"}) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _github_get_json(url, timeout=30):
    """JSON c api.github.com + кэш по ETag (лимит API 60 запросов/час без токена).

    Школа: несколько установок подряд могли упереться в лимит и получить
    403 — теперь свежие ответы переиспользуются из кэша WINE_DIR.
    """
    from modules.config import CACHE_FILE
    cache_path = Path(str(CACHE_FILE) + ".github.json")
    cache = {}
    try:
        if cache_path.exists():
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    entry = cache.get(url, {})
    headers = {"User-Agent": "wine-installer/2.5", "Accept": "application/vnd.github+json"}
    if entry.get("etag"):
        headers["If-None-Match"] = entry["etag"]
    try:
        with _http_get(url, timeout=timeout, headers=headers) as r:
            data = json.loads(r.read().decode("utf-8", errors="replace"))
        etag = r.headers.get("ETag", "")
        if etag:
            cache[url] = {"etag": etag, "data": data}
            try:
                state.atomic_write_text(cache_path, json.dumps(cache))
            except Exception as e:
                debug.dbg_exc(e, "minecraft")
        return data
    except urllib.error.HTTPError as e:
        if e.code == 304 and "data" in entry:      # не изменилось — отдаём кэш
            debug.dbg(f"github cache 304: {url}")
            return entry["data"]
        if e.code == 403 and "data" in entry:      # лимит API — спасаемся кэшем
            warn("GitHub API лимит исчерпан — использую кэшированный список релизов")
            return entry["data"]
        raise
    except Exception:
        if "data" in entry:                        # сеть лежит — берём кэш
            warn("GitHub API недоступен — использую кэш")
            return entry["data"]
        raise


def _sha1(path):
    ok_hash, actual = verify_sha1(path, "")
    return actual or ""


# ═══════════════════════════════════════════════════════════════════
#  АВТОФИКС — единая точка восстановления после сбоев
#  (битый кэш, обрыв сети, полураспакованные файлы).
# ═══════════════════════════════════════════════════════════════════

def _autofix_remove(path):
    """Удаляет файл/папку; при PermissionError ретраит и предлагает sudo."""
    p = Path(path)
    if not p.exists():
        return True
    for _ in range(3):
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            debug.dbg(f"autofix: удалено {p}")
            return True
        except FileNotFoundError:
            return True
        except PermissionError:
            info(f"Нет прав на удаление {p} — пытаемся через sudo…")
            try:
                subprocess.run(["sudo", "-n", "rm", "-rf", str(p)], check=False, timeout=60)
                if not p.exists():
                    ok("Удалено через sudo")
                    return True
            except Exception as e:
                debug.dbg_exc(e, "autofix/sudo rm")
            err(f"Не удалить {p}")
            hint(f"Удали вручную:  rm -rf '{p}'")
            return False
        except Exception as e:
            debug.dbg_exc(e, f"autofix/remove {p}")
    return not p.exists()


def _autofix_clean_file(path, min_bytes=0):
    """Если файл битый/нулевой/недокачанный — удаляем (чтобы скачался заново)."""
    p = Path(path)
    try:
        if p.exists() and p.stat().st_size < max(min_bytes, 1):
            warn(f"Битый/пустой файл в кэше: {p.name} — автофикс: удаляю и скачаю заново")
            _autofix_remove(p)
            return True
    except Exception as e:
        debug.dbg_exc(e, "autofix/clean_file")
    return False


def _autofix_is_html_jar(path):
    """JAR, который на деле HTML-заглушка (частый случай у optifine.net/GitHub-прокси)."""
    p = Path(path)
    try:
        if not p.exists():
            return False
        with open(p, "rb") as f:
            head = f.read(16)
        return head.startswith(b"<") or head.startswith(b"<!D") or head.startswith(b"\xef\xbb\xbf<")
    except Exception:
        return False


def _ask_retry(label):
    """Вежливый вопрос «повторить?» — Enter/y/д = да. Возвращает bool."""
    try:
        ans = input(f"{YELLOW}Автофикс: повторить «{label}»? [Y/n]: {RESET}").strip().lower()
    except (KeyboardInterrupt, EOFError):
        print()
        return False
    return ans in ("", "y", "yes", "д", "да")


# ═══════════════════════════════════════════════════════════════════
#  JAVA TRUSTSTORE — русские CA (Минцифры) не в cacerts OpenJDK
# ═══════════════════════════════════════════════════════════════════

def _find_system_truststore():
    """Ищет системный Java-truststore с русскими CA."""
    for path_str in SYSTEM_TRUSTSTORE_PATHS:
        p = Path(path_str)
        try:
            if p.exists() and p.stat().st_size > 10_000:
                return str(p)
        except Exception:
            continue
    return None


def _truststore_ok(path):
    """Проверяет truststore через keytool -list (битый store ломает весь TLS)."""
    try:
        p = Path(path)
        if not p.exists():
            return False
        keytool = shutil.which("keytool")
        if not keytool:
            _jb, jh, _st = find_java()
            if jh:
                kt = Path(jh) / "bin" / "keytool"
                if kt.exists():
                    keytool = str(kt)
        if not keytool:
            return False
        r = subprocess.run(
            [keytool, "-list", "-keystore", str(p),
             "-storepass", SYSTEM_TRUSTSTORE_PASSWORD],
            capture_output=True, text=True, timeout=30,
        )
        return r.returncode == 0
    except Exception as e:
        debug.dbg_exc(e, "_truststore_ok")
        return False


def _java_env_with_truststore():
    """Копирует env и добавляет JAVA_TOOL_OPTIONS с системным truststore.

    JAVA_TOOL_OPTIONS подхватывается ВСЕМИ JVM, включая второй процесс,
    который Legacy Launcher запускает сам через BootstrapRestarter.
    Просто добавить -D... в командную строку недостаточно — внутренний
    процесс его не унаследует.

    Также задаём trustStorePassword: системный cacerts, который
    генерирует update-ca-trust, защищён паролем 'changeit'.
    """
    env = os.environ.copy()
    truststore = _find_system_truststore()
    if truststore and _truststore_ok(truststore):
        opts = [
            f"-Djavax.net.ssl.trustStore={truststore}",
            f"-Djavax.net.ssl.trustStorePassword={SYSTEM_TRUSTSTORE_PASSWORD}",
            "-Djavax.net.ssl.trustStoreType=JKS",
        ]
        existing = env.get("JAVA_TOOL_OPTIONS", "").strip()
        new_opts = " ".join(opts)
        if "javax.net.ssl.trustStore" not in existing:
            env["JAVA_TOOL_OPTIONS"] = (existing + " " + new_opts).strip()
        debug.dbg(f"JAVA_TOOL_OPTIONS={env['JAVA_TOOL_OPTIONS']}")
    elif truststore:
        warn(f"Системный truststore не прошёл проверку keytool: {truststore}")
        hint("Битый store ломает весь TLS — использую cacerts JDK.")
        hint("Диагностика и починка сети: mc-doctor")
    else:
        warn("Системный Java-truststore не найден — SSL может падать")
        hint("Проверь /etc/pki/ca-trust/extracted/java/cacerts")
        hint("Если файла нет: sudo update-ca-trust")
    return env


# ═══════════════════════════════════════════════════════════════════
#  PRISM LAUNCHER
# ═══════════════════════════════════════════════════════════════════

def _is_executable_candidate(name):
    """Имена исполняемых файлов portable-сборки Prism (без расширения).

    Prism 11+ собирается через sharun: бинарник называется строчным
    prismlauncher, обёртка лежит в bin/, настоящий ELF — в shared/bin/.
    Старые имена (PrismLauncher, AppRun) оставлены для старых сборок.
    """
    low = name.lower()
    return low in ("prismlauncher", "apprun") or \
        re.fullmatch(r"prismlauncher(\.linux)?(-x86_64)?", low) is not None


def _prism_exe_rank(p):
    """Приоритет: обёртка bin/prismlauncher > корневой бинарник старых
    сборок > голый ELF shared/bin/prismlauncher (напрямую не запускается —
    без обёртки не видит библиотеки, PrismLauncher#4518)."""
    parts = [x.lower() for x in p.parts]
    if "shared" in parts:
        return 2
    if "bin" in parts:
        return 0
    return 1


def _find_prism_exe():
    """Ищет ПРАВИЛЬНЫЙ исполняемый файл Prism (файл, не папку).

    В sharun-сборках (Prism 11+) запускать нужно обёртку bin/prismlauncher:
    голый shared/bin/prismlauncher падает с 'libtomlplusplus.so.3: cannot
    open shared object file' — библиотеки подключает именно обёртка.
    """
    candidates = []
    for root, dirs, files in os.walk(PRISM_DIR):
        for f in files:
            if not _is_executable_candidate(f):
                continue
            p = Path(root) / f
            try:
                if not p.is_file():
                    continue
                size = p.stat().st_size
            except OSError:
                continue
            candidates.append((_prism_exe_rank(p), -size, p))
    if not candidates:
        return None
    candidates.sort(key=lambda t: (t[0], t[1]))
    return candidates[0][2]


def _prism_root(exe):
    """Корень portable-сборки по пути к исполняемому файлу.

    Для голого ELF из shared/bin корень — папка НАД shared, а не над bin.
    """
    low = [x.lower() for x in exe.parts]
    if "shared" in low:
        i = low.index("shared")
        return Path(*exe.parts[:i])
    if exe.parent.name.lower() == "bin":
        return exe.parent.parent
    return exe.parent


def _prism_libs_ok(exe):
    """sharun-сборка полна? В shared/lib обязан быть libtomlplusplus
    (PrismLauncher#4518: в 10.x portable его не было — сборка битая)."""
    shared_lib = _prism_root(exe) / "shared" / "lib"
    if not shared_lib.is_dir():
        return True                      # старый layout — не проверяем
    return any(shared_lib.glob("libtomlplusplus.so*"))


def _prism_env(exe):
    """Env для запуска. Обёртке sharun ничего не нужно; голому ELF из
    shared/bin скармливаем LD_LIBRARY_PATH из shared/lib (+ lib.path)."""
    env = os.environ.copy()
    if "shared" not in [x.lower() for x in exe.parts]:
        return env
    root = _prism_root(exe)
    lib_dirs = [root / "shared" / "lib", root / "lib"]
    lib_path = root / "shared" / "lib" / "lib.path"
    try:
        if lib_path.is_file():
            for line in lib_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("+"):
                    lib_dirs.append(lib_path.parent / line[1:])
    except OSError:
        pass
    paths = [str(d) for d in lib_dirs if d.is_dir()]
    existing = env.get("LD_LIBRARY_PATH", "")
    if existing:
        paths.append(existing)
    env["LD_LIBRARY_PATH"] = ":".join(paths)
    return env


def _prism_prepare_launch(exe):
    """chmod +x обёрток, подсказка правильного запуска и предложение запуска."""
    try:
        exe.chmod(0o755)
    except OSError as e:
        debug.dbg_exc(e, "setup_prism/chmod")
    root = _prism_root(exe)
    extra = [root / "sharun"]
    bin_dir = root / "bin"
    if bin_dir.is_dir():
        extra += list(bin_dir.iterdir())
    for p in extra:
        try:
            if p.is_file():
                p.chmod(0o755)
        except OSError as e:
            debug.dbg_exc(e, "setup_prism/chmod")
    ok(f"Prism: {exe}")
    hint(f"Запусти: {exe}")
    if _prism_exe_rank(exe) >= 2:
        hint("Это голый ELF — запускай обёртку bin/prismlauncher, если она есть")
    try:
        answer = input(f"{YELLOW}Запустить Prism сейчас? [Y/n]: {RESET}").strip().lower()
    except (KeyboardInterrupt, EOFError):
        print()
        return
    if answer in ("", "y", "yes", "д", "да"):
        try:
            subprocess.Popen([str(exe)], env=_prism_env(exe), cwd=str(root),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            ok("Prism запущен")
        except Exception as e:
            debug.dbg_exc(e, "setup_prism/run")
            err(f"Не запустить: {e}")


def setup_prism():
    info(f"{BOLD}Установка Prism Launcher{RESET}")
    # Уже установлено и сборка полная — не качаем 64 МБ заново.
    existing = _find_prism_exe()
    if existing and _prism_libs_ok(existing) and os.environ.get("WI_FORCE_PRISM") != "1":
        ok("Prism уже установлен")
        _prism_prepare_launch(existing)
        return True
    archive = WINE_DIR / "prism.tar.gz"
    # Зеркала: раньше качали ТОЛЬКО напрямую с github.com — в медленных/
    # блокирующих сетях Prism не скачивался вообще. Добавлены прокси-зеркала
    # (ghfast.top / ghproxy.net / ...), как для всех остальных загрузок.
    mirrors = make_github_mirrors(PRISM_URL) + [("GitHub (прямой)", PRISM_URL)]
    from modules.download import github_asset_sha256
    _prism_sha = github_asset_sha256(PRISM_URL)
    if not download_file(mirrors, archive, "Prism Launcher", min_size_mb=3,
                         sha256=_prism_sha):
        err("Не удалось скачать Prism")
        return False
    PRISM_DIR.mkdir(parents=True, exist_ok=True)
    try:
        net.safe_extract_tar(archive, PRISM_DIR)
    except Exception as e:
        debug.dbg_exc(e, "setup_prism/extract")
        err(f"Распаковка: {e}")
        return False
    exe = _find_prism_exe()
    if exe:
        _prism_prepare_launch(exe)
        return True
    err("PrismLauncher не найден")
    return False


# ═══════════════════════════════════════════════════════════════════
#  LEGACY LAUNCHER
# ═══════════════════════════════════════════════════════════════════

def _find_legacy_installed():
    candidates = [
        WINE_PREFIX / "drive_c" / "users" / "stud" / "AppData" / "Local" / "Programs",
        WINE_PREFIX / "drive_c" / "users" / "stud" / "AppData" / "Roaming",
        WINE_PREFIX / "drive_c" / "Program Files",
        WINE_PREFIX / "drive_c" / "Program Files (x86)",
    ]
    for base in candidates:
        if not base.exists():
            continue
        try:
            for root, dirs, files in os.walk(base):
                for f in files:
                    if f.lower() == "legacylauncher.exe":
                        return Path(root) / f
        except Exception as e:
            debug.dbg_exc(e, "minecraft")
    return None


def _find_local_legacy_jar():
    """Ищет уже скачанный .jar в стандартных местах."""
    candidates = [
        WINE_DIR / "legacy-portable" / "LegacyLauncher.jar",
        WINE_DIR / "LegacyLauncher.jar",
        WINE_DIR / "legacy-portable" / "bootstrap.jar",
        WINE_DIR / "bootstrap.jar",
    ]
    for p in candidates:
        if p.exists() and p.stat().st_size > LEGACY_JAR_MIN_SIZE:
            return p
    return None


def _diagnose_legacy_log(p):
    """По логу Legacy Launcher печатает точную причину сбоя и совет mc-doctor."""
    try:
        p = Path(p)
        if not p.exists():
            return
        text = p.read_text(encoding="utf-8", errors="replace").lower()
    except Exception as e:
        debug.dbg_exc(e, "_diagnose_legacy_log")
        return
    found = False
    if "pkix path building failed" in text or "unable to find valid certification path" in text:
        warn("Причина: TLS — Java не доверяет сертификату сети (PKIX).")
        hint("Сеть техникума подменяет TLS (MITM). Запусти: mc-doctor")
        found = True
    if "invalid keystore" in text or "keystore was tampered" in text or "password verification failed" in text:
        warn("Причина: битый Java-truststore (invalid keystore).")
        hint("Не форсируй системный store. Запусти: mc-doctor")
        found = True
    if "unknownhost" in text or "unknown host" in text:
        warn("Причина: DNS — хост не резолвится (UnknownHost).")
        hint("Возможно, хост заблокирован школьной сетью. Запусти: mc-doctor")
        found = True
    if "connectexception" in text or "connection refused" in text or "connect timed out" in text or "connection timed out" in text:
        warn("Причина: соединение не установлено (ConnectException).")
        hint("Хост/порт блокируется прокси. Запусти: mc-doctor")
        found = True
    if 'this.http" is null' in text or "g_uri_get_scheme" in text or "couldn't fetch updatemeta" in text:
        warn("Причина: системный прокси Java сломан (GLib/GIO) — NPE в HttpURLConnection.")
        hint("Обнови installer (selfupdate): прокси передаётся явно через tl.bootargs")
        hint("Проверь: env | grep -i proxy; gsettings get org.gnome.system.proxy mode")
        found = True
    if "launchernotfoundexception" in text:
        warn("Причина: bootstrap не получил ядро лаунчера (legacy.jar).")
        hint("Перезапусти legacy: installer кладёт ~/.tlauncher/bin/legacy.jar через Python")
        found = True
    if not found:
        hint("Причина не распознана автоматически. Запусти: mc-doctor")


def _detect_proxy():
    """Прокси, который реально использует Python (env), затем gsettings.

    Java с -Djava.net.useSystemProxies=true на школьных RED OS ломается:
    GIO-резолвер возвращает битый прокси (GLib-CRITICAL g_uri_get_scheme),
    HttpURLConnection падает с NPE 'this.http is null'. Поэтому прокси
    передаём в Java явно, а системный резолвер отключаем.
    """
    for var in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY",
                "all_proxy", "ALL_PROXY"):
        val = os.environ.get(var, "").strip()
        if not val:
            continue
        if "://" not in val:
            val = "http://" + val
        try:
            u = urllib.parse.urlparse(val)
            if u.hostname:
                return u.hostname, u.port or 80
        except ValueError:
            continue
    try:
        r = subprocess.run(["gsettings", "get", "org.gnome.system.proxy", "mode"],
                           capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and "manual" in r.stdout:
            h = subprocess.run(["gsettings", "get", "org.gnome.system.proxy.http", "host"],
                               capture_output=True, text=True, timeout=5)
            pt = subprocess.run(["gsettings", "get", "org.gnome.system.proxy.http", "port"],
                                capture_output=True, text=True, timeout=5)
            host = h.stdout.strip().strip("'\"")
            port = pt.stdout.strip()
            if host and port.isdigit() and int(port) > 0:
                return host, int(port)
    except Exception as e:
        debug.dbg_exc(e, "_detect_proxy/gsettings")
    return None


def _write_legacy_bootargs(boot_dir, truststore=None):
    """tl.bootargs — JVM-аргументы для ДОЧЕРНЕГО процесса Legacy Launcher.

    BootstrapStarter добавляет их в конец командной строки (после своего
    -Djava.net.useSystemProxies=true — наш false перебивает), а
    BoostrapRestarter.cleanupEnvironment вырезает JAVA_TOOL_OPTIONS /
    _JAVA_OPTIONS / JDK_JAVA_OPTIONS — поэтому truststore и прокси,
    переданные через env, до дочернего JVM НЕ доходят. Файл читается из
    рабочей папки (tlauncher.bootstrap.dir, по умолчанию '.') — запускаем
    java с cwd=boot_dir.
    """
    lines = [
        "# wine-installer: аргументы дочернего JVM Legacy Launcher",
        "-Djava.net.useSystemProxies=false",
    ]
    proxy = _detect_proxy()
    if proxy:
        host, port = proxy
        lines += [
            f"-Dhttp.proxyHost={host}",
            f"-Dhttp.proxyPort={port}",
            f"-Dhttps.proxyHost={host}",
            f"-Dhttps.proxyPort={port}",
            "-Dhttp.nonProxyHosts=localhost|127.*|[::1]",
        ]
        info(f"Прокси для Java: {host}:{port}")
    if truststore:
        lines += [
            f"-Djavax.net.ssl.trustStore={truststore}",
            f"-Djavax.net.ssl.trustStorePassword={SYSTEM_TRUSTSTORE_PASSWORD}",
            "-Djavax.net.ssl.trustStoreType=JKS",
        ]
    for name in ("tl.bootargs", "tlauncher.bootargs"):
        try:
            state.atomic_write_text(boot_dir / name, "\n".join(lines) + "\n")
        except Exception as e:
            debug.dbg_exc(e, "_write_legacy_bootargs")


def _prefetch_legacy_launcher_jar():
    """Страховка: кладёт ядро лаунчера (legacy.jar) в ~/.tlauncher/bin
    силами Python. Если Java-bootstrap не достучится до bootstrap.llaun.ch
    (прокси/блокировка), LocalLauncher подхватит готовый jar и лаунчер
    запустится. Формат meta: 256 байт RSA-подписи + 'gzip:' + gzip JSON.
    """
    dest_dir = HOME / ".tlauncher" / "bin"
    dest = dest_dir / "legacy.jar"
    if dest.exists() and dest.stat().st_size > LEGACY_JAR_MIN_SIZE:
        return True
    meta = None
    for host in ("bootstrap.llaun.ch", "bootstrap.legacylauncher.ru"):
        url = f"https://{host}/legacy/bootstrap.json.mgz.signed"
        try:
            with _http_get(url, timeout=20) as r:
                blob = r.read()
            body = blob[256:]
            if body[:5] == b"gzip:":
                import gzip
                body = gzip.decompress(body[5:])
            elif body[:5] == b"bzip:":
                import bz2
                body = bz2.decompress(body[5:])
            meta = json.loads(body)
            break
        except Exception as e:
            debug.dbg_exc(e, f"_prefetch_legacy/meta/{host}")
    if not meta:
        return False
    entry = meta.get("launcher") or {}
    urls = [u for u in (entry.get("url") or []) if u.startswith("https://")]
    checksum = (entry.get("checksum") or "").lower()
    if not urls:
        return False
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp = dest_dir / "legacy.jar.part"
    mirrors = [(urllib.parse.urlparse(u).hostname or u, u) for u in urls]
    if not download_file(mirrors, tmp, "Legacy Launcher (ядро)", min_size_mb=1, silent=True):
        return False
    if checksum:
        ok_hash, _actual = verify_sha256(tmp, checksum)
        if not ok_hash:
            warn("SHA-256 ядра Legacy Launcher не совпал — удаляю битый файл")
            try:
                tmp.unlink()
            except OSError:
                pass
            return False
    tmp.replace(dest)
    ok(f"Ядро Legacy Launcher подготовлено: {dest}")
    return True


def setup_legacy_portable():
    """Скачивает Legacy Launcher Portable .jar (если нужно) и запускает через Java.

    .exe-установщик Legacy Launcher падает в Wine 11 WOW64 с page fault
    (баг Wine, не наш). Portable .jar работает на чистой Java.

    ВАЖНО: на Red OS / RHEL русские CA (Минцифры) лежат в системном
    truststore, но не в cacerts OpenJDK. Передаём JAVA_TOOL_OPTIONS,
    чтобы внутренний JVM-процесс LL тоже доверял этим сертификатам.
    """
    info(f"{BOLD}Legacy Launcher Portable (.jar){RESET}")

    jar_dir = WINE_DIR / "legacy-portable"
    jar_dir.mkdir(parents=True, exist_ok=True)
    jar_path = jar_dir / "LegacyLauncher.jar"

    # 1. Уже скачан?
    existing = _find_local_legacy_jar()
    if existing:
        jar_path = existing
        ok(f"Portable .jar уже есть: {jar_path}")
    else:
        # 2. Скачиваем
        info("Скачиваю Legacy Launcher Portable...")
        if download_file(
            LEGACY_JAR_MIRRORS, jar_path,
            "Legacy Launcher Portable",
            min_size_mb=1, silent=False,
        ):
            ok(f"Скачано: {jar_path}")
        else:
            # 3. Фоллбэк — ручной путь
            err("Не удалось скачать Portable .jar автоматически")
            hint("Скачай вручную: https://dl.legacylauncher.ru/legacy/installer")
            hint(f"И положи в: {jar_dir}  (имя: LegacyLauncher.jar)")
            print()
            try:
                manual = input(f"{YELLOW}Путь к .jar (Enter — отмена): {RESET}").strip()
            except (KeyboardInterrupt, EOFError):
                print()
                return False
            if not manual:
                return False
            jar_path = Path(manual).expanduser()
            if not jar_path.exists():
                err(f"Файл не найден: {jar_path}")
                return False
            if jar_path.suffix.lower() != ".jar":
                warn(f"Это не .jar файл: {jar_path.suffix}")
                return False

    # 4. Java
    java_bin, java_home, java_status = find_java()
    if not java_bin:
        err("Java не найдена. Portable .jar требует Java.")
        hint("Установи: install-java")
        return False
    if java_home:
        ok(f"Java: {java_home}")
    else:
        warn(f"Java: {java_status}")

    # 5. Окружение с системным truststore (только если он валиден)
    env = _java_env_with_truststore()
    truststore = _find_system_truststore()
    if truststore and _truststore_ok(truststore):
        ok(f"SSL truststore: {truststore}")
    # Починенный mc-doctor truststore имеет приоритет над системным.
    fixed_ts = WINE_DIR / "mcdoctor" / "mc-truststore.jks"
    if fixed_ts.exists():
        env["JAVA_TOOL_OPTIONS"] = (
            f"-Djavax.net.ssl.trustStore={fixed_ts} "
            f"-Djavax.net.ssl.trustStorePassword={SYSTEM_TRUSTSTORE_PASSWORD} "
            f"-Djavax.net.ssl.trustStoreType=JKS"
        )
        ok(f"SSL truststore (mc-doctor): {fixed_ts}")
    # 5.5. Аргументы дочернему JVM (restarter вырезает JAVA_TOOL_OPTIONS):
    # отключаем битый системный прокси, передаём явный прокси и truststore.
    boot_dir = jar_path.parent
    ts_for_child = None
    if fixed_ts.exists():
        ts_for_child = str(fixed_ts)
    elif truststore and _truststore_ok(truststore):
        ts_for_child = str(truststore)
    _write_legacy_bootargs(boot_dir, ts_for_child)
    # 5.6. Страховка: ядро лаунчера качаем Python'ом (Java-сеть может быть сломана)
    try:
        _prefetch_legacy_launcher_jar()
    except Exception as e:
        debug.dbg_exc(e, "setup_legacy_portable/prefetch")
    print()

    # 6. Запуск с логированием вывода в LOG_DIR/legacy_<stamp>.log
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    MAX_LAUNCH_ATTEMPTS = 2
    rc = None
    log_path = None
    for attempt in range(1, MAX_LAUNCH_ATTEMPTS + 1):
        stamp = time.strftime("%Y%m%d_%H%M%S")
        log_path = LOG_DIR / f"legacy_{stamp}.log"
        info(f"Запускаю Legacy Launcher Portable... (попытка {attempt})")
        hint("Закрой окно лаунчера КРЕСТИКОМ когда закончишь")
        hint(f"Лог: {log_path}")
        print()
        try:
            with open(log_path, "w", encoding="utf-8", errors="replace") as logf:
                r = subprocess.run(
                    [java_bin, "-jar", str(jar_path)],
                    env=env, cwd=str(boot_dir), check=False,
                    stdout=logf, stderr=subprocess.STDOUT,
                )
            rc = r.returncode
        except FileNotFoundError:
            debug.dbg(f"java_bin не найден: {java_bin}", "ERR")
            err(f"Путь к Java больше не существует: {java_bin}")
            hint("Проверь install-java или удали ~/java и поставь заново")
            return False
        except Exception as e:
            debug.dbg_exc(e, "setup_legacy_portable/run")
            err(f"Не запустить: {e}")
            return False

        if rc == 0:
            ok("Legacy Launcher завершён")
            hint(f"Лог: {log_path}")
            hint("Для игры с друзьями по локалке: бесплатный аккаунт Ely.by")
            hint("В LL: Тип аккаунта -> Ely.by; свой сервер для LAN: mc-server")
            return True

        warn(f"Java завершилась с кодом {rc}")
        hint(f"Лог: {log_path}")
        _diagnose_legacy_log(log_path)
        if attempt < MAX_LAUNCH_ATTEMPTS:
            try:
                again = input(f"{YELLOW}Попробовать ещё раз? [Y/n]: {RESET}").strip().lower()
            except (KeyboardInterrupt, EOFError):
                print()
                break
            if again not in ("", "y", "yes", "д", "да"):
                break

    print()
    info("Если в логе 'PKIX path building failed' / 'invalid keystore':")
    hint("Сертификаты Минцифры не попали в Java-truststore (или store битый).")
    hint("Диагностика сети техникума и починка truststore: mc-doctor")
    hint("Проверь: ls -la /etc/pki/ca-trust/extracted/java/cacerts")
    hint("Если файла нет: sudo update-ca-trust")
    hint("Альтернатива: используй Prism Launcher (команда `prism`)")
    print()
    return False


def setup_legacy():
    """Legacy Launcher.

    .exe-установщик на Wine 11 стабильно падает с page fault в WOW64
    (баг Wine, не наш). Если .exe-версии в префиксе нет — сразу идём в
    Portable .jar, не тратя время на скачивание и запуск установщика.

    Перед скачиванием проверяем окружение: без Java portable-вариант
    физически не запустится, поэтому предупреждаем сразу и предлагаем
    установить JDK — а не роняем скрипт ошибкой в момент запуска.
    """
    info(f"{BOLD}Legacy Launcher{RESET}")

    # 0. Окружение: Legacy Portable = чистая Java. Без неё дальше идти смысла нет.
    java_bin, java_home, java_status = find_java()
    if not java_bin:
        warn(f"Java: {java_status}. Legacy Launcher Portable работает на Java.")
        try:
            answer = input(f"{MAGENTA}Скачать портативную JDK 17 сейчас? [Y/n]: {RESET}").strip().lower()
        except (KeyboardInterrupt, EOFError):
            print()
            return False
        if answer in ("", "y", "yes", "д", "да"):
            if not install_portable_java():
                err("JDK установить не удалось — Legacy Launcher без Java не запустить.")
                hint("Попробуй позже: install-java, затем снова legacy")
                return False
            java_bin, java_home, java_status = find_java()
        else:
            hint("Отменено. Установи Java командой install-java, затем повтори legacy")
            return False

    # 1. Уже установлен через .exe-установщик?
    found = _find_legacy_installed()
    if found:
        ok(f"Legacy Launcher уже установлен: {found}")
        return True

    warn("Wine-установщик Legacy Launcher известен крашем на Wine 11 (WOW64)")
    info("Использую Portable (.jar) — работает без Wine")
    print()
    return setup_legacy_portable()


# ═══════════════════════════════════════════════════════════════════
#  FABRIC / FABULOUSLY OPTIMIZED
# ═══════════════════════════════════════════════════════════════════

def download_fabric_installer():
    installers_dir = WINE_DIR / "fabric"
    installers_dir.mkdir(parents=True, exist_ok=True)
    dest = installers_dir / "fabric-installer.jar"
    # автофикс: битый/HTML-заглушка в кэше -> удалить и качнуть заново
    _autofix_clean_file(dest, min_bytes=100 * 1024)
    if _autofix_is_html_jar(dest):
        warn("Кэш fabric-installer.jar — HTML-заглушка, автофикс: перекачиваю")
        _autofix_remove(dest)
    if dest.exists() and dest.stat().st_size > 100 * 1024:
        return dest
    try:
        data = _http_get_json(FABRIC_META, timeout=30)
        latest = data[0].get("version", "1.0.1")
    except Exception:
        latest = "1.0.1"
    url = f"{FABRIC_MAVEN}/{latest}/fabric-installer-{latest}.jar"
    info(f"Скачиваю Fabric installer {latest}...")
    if download_file([("direct", url)], dest, "Fabric installer", min_size_mb=0):
        if _autofix_is_html_jar(dest):
            warn("Скачался HTML вместо JAR — автофикс: удаляю битый файл")
            _autofix_remove(dest)
            return None
        return dest
    return None


def _maven_path(coord):
    """'net.fabricmc:fabric-loader:0.19.5' -> 'net/fabricmc/fabric-loader/0.19.5/fabric-loader-0.19.5.jar'"""
    g, a, v = coord.split(":")
    return f"{g.replace('.', '/')}/{a}/{v}/{a}-{v}.jar"


MAVEN_FORGE = "https://maven.minecraftforge.net/"


def _download_lib(lib_entry, game_dir, extra_mirrors=None):
    """Скачивает одну библиотеку профиля (Fabric/Forge) в libraries/.

    extra_mirrors — доп. maven-базы (например maven.minecraftforge.net для
    библиотек Forge, которых нет на fabric-maven/Central).
    Возвращает True/False.
    """
    dl = lib_entry.get("downloads", {}) or {}
    art = dl.get("artifact") or {}
    rel = art.get("path")
    if not rel:
        name = lib_entry.get("name", "")
        if ":" not in name:
            return True   # native-rule без артефакта — не критично
        rel = _maven_path(name)
    dest = game_dir / "libraries" / rel
    if dest.exists() and dest.stat().st_size > 0:
        return True
    urls = []
    if art.get("url"):
        urls.append(("direct", art["url"]))
    for base in (extra_mirrors or []):
        urls.append((base.rstrip("/").split("//")[-1], base + rel))
    urls.append(("maven.fabricmc.net", MAVEN_FABRIC + rel))
    urls.append(("Maven Central", MAVEN_CENTRAL + rel))
    dest.parent.mkdir(parents=True, exist_ok=True)
    return bool(download_file(urls, dest, Path(rel).name, min_size_mb=0, silent=True))


def _register_launcher_profile(game_dir, version_id, name=None):
    """Регистрирует версию в launcher_profiles.json (Legacy/TLauncher/shaders
    читают отсюда выбранную версию). Чужие профили не трогаем; selectedProfile
    ставим только если его ещё нет."""
    game_dir = Path(game_dir)
    lp = game_dir / "launcher_profiles.json"
    data = {"profiles": {}, "clientToken": ""}
    if lp.exists():
        try:
            loaded = json.loads(lp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception as e:
            debug.dbg_exc(e, "register_profile/read")
    profiles = data.get("profiles")
    if not isinstance(profiles, dict):
        profiles = {}
        data["profiles"] = profiles
    entry = profiles.get(version_id) or {}
    entry["name"] = name or version_id
    entry["type"] = "custom"
    entry["lastVersionId"] = version_id
    profiles[version_id] = entry
    if not data.get("selectedProfile"):
        data["selectedProfile"] = version_id
    try:
        state.atomic_write_text(lp, json.dumps(data, ensure_ascii=False, indent=2))
    except Exception as e:
        debug.dbg_exc(e, "register_profile/write")


def install_fabric_profile(game_dir, mc_version, loader_version):
    """Устанавливает Fabric БЕЗ Java: берёт готовый профиль с meta.fabricmc.net,
    кладёт его в versions/<id>/ и скачивает библиотеки (loader+intermediary+mixin).

    Это автофикс-путь: когда нет Java или installer упал, лаунчер всё равно
    увидит рабочую версию Fabric после докачки vanilla jar (finish_version_install).
    """
    game_dir = Path(game_dir)
    version_id = f"fabric-loader-{loader_version}-{mc_version}"
    vdir = game_dir / "versions" / version_id
    prof_path = vdir / f"{version_id}.json"
    try:
        profile = _http_get_json(
            f"{FABRIC_META_API}/versions/loader/{mc_version}/{loader_version}/profile/json",
            timeout=60)
    except Exception as e:
        debug.dbg_exc(e, "install_fabric_profile/meta")
        warn(f"meta.fabricmc.net недоступен: {e}")
        return False
    if profile.get("id") != version_id:
        profile["id"] = version_id
    vdir.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    ok(f"Профиль Fabric создан: versions/{version_id}/")
    libs = profile.get("libraries", [])
    info(f"Скачиваю библиотеки Fabric ({len(libs)} шт.)...")
    done = failed = 0
    for l in libs:
        if _download_lib(l, game_dir):
            done += 1
        else:
            failed += 1
    ok(f"Библиотек: {done}, ошибок: {failed}")
    _register_launcher_profile(game_dir, version_id, name=f"Fabric {mc_version}")
    return failed == 0


def install_fabric_loader(game_dir, mc_version, loader_version, java_bin="java"):
    installer = download_fabric_installer()
    if not installer:
        err("Fabric installer не скачан")
        return False
    game_dir = Path(game_dir)
    # Fabric installer refuse работать, если launcher directory не существует —
    # раньше это давало "Launcher directory not found" и установка молча падала.
    try:
        (game_dir / "versions").mkdir(parents=True, exist_ok=True)
    except Exception as e:
        debug.dbg_exc(e, "install_fabric_loader/mkdir")
        err(f"Не создать каталог игры {game_dir}: {e}")
        return False
    expected_json = game_dir / "versions" / f"fabric-loader-{loader_version}-{mc_version}" / f"fabric-loader-{loader_version}-{mc_version}.json"
    info(f"Устанавливаю Fabric {loader_version} для MC {mc_version} в {game_dir}...")
    try:
        r = subprocess.run(
            [java_bin, "-jar", str(installer), "client",
             "-dir", str(game_dir),
             "-mcversion", mc_version,
             "-loader", loader_version,
             "-noprofile"],
            check=False, timeout=600, capture_output=True, text=True,
        )
        if r.returncode != 0:
            err(f"Fabric installer код {r.returncode}")
            out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
            if out:
                print(out[-800:])
            return False
        if not expected_json.exists():
            err(f"Профиль версии не создан: {expected_json}")
            return False
        ok(f"Fabric {loader_version} установлен")
        return True
    except FileNotFoundError:
        err("Java не найдена (путь битый). Установи: install-java")
        return False
    except Exception as e:
        debug.dbg_exc(e, "install_fabric_loader")
        err(f"Fabric: {e}")
        return False


# ═══════════════════════════════════════════════════════════════════
#  ДОБОРКА ВЕРСИИ: vanilla jar + merged profile + assets index
#  Без этого лаунчер видит профиль, но игра не стартует
#  ("сборки не знают куда встать / появляются ошибки").
# ═══════════════════════════════════════════════════════════════════

def prefetch_asset_objects(game_dir, mc_version):
    """Префетч asset-объектов Mojang из assets/indexes/<id>.json.

    Без объектов лаунчер пишет «не удалось подключиться» при первом запуске.
    Качаем каждый object с MOJANG_RESOURCES+<hh>/<hash>; существующие с
    совпадающим размером пропускаем. Флаг state.MC_PREFETCH_ASSETS.
    """
    if not getattr(state, "MC_PREFETCH_ASSETS", True):
        return 0
    game_dir = Path(game_dir)
    idx_dir = game_dir / "assets" / "indexes"
    if not idx_dir.is_dir():
        return 0
    idx_path = idx_dir / f"{mc_version}.json"
    if not idx_path.exists():
        idxs = sorted(idx_dir.glob("*.json"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        if not idxs:
            return 0
        idx_path = idxs[0]
    try:
        index = json.loads(idx_path.read_text(encoding="utf-8"))
    except Exception as e:
        debug.dbg_exc(e, "prefetch_assets/read_index")
        return 0
    objects = index.get("objects", {})
    if not objects:
        return 0
    obj_root = game_dir / "assets" / "objects"
    info(f"Префетч ресурсов Minecraft ({len(objects)} объектов)...")

    def _fetch_one(item):
        name, meta = item
        h = (meta or {}).get("hash")
        size = (meta or {}).get("size", 0)
        if not h or len(h) < 2:
            return 0
        hh = h[:2]
        dest = obj_root / hh / h
        if dest.exists() and (size == 0 or dest.stat().st_size == size):
            return 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        url = MOJANG_RESOURCES + hh + "/" + h
        try:
            download_file([("Mojang", url)], dest, name, min_size_mb=0, silent=True)
            if dest.exists() and (size == 0 or dest.stat().st_size == size):
                return 1
        except Exception as e:
            debug.dbg_exc(e, f"prefetch_assets/{name}")
        return 0

    # Дедуп по хешу: одинаковые объекты под разными именами не качаются
    # дважды (и не пишутся параллельно в один файл).
    uniq = {}
    for name, meta in objects.items():
        h = (meta or {}).get("hash")
        if h and h not in uniq:
            uniq[h] = (name, meta)
    # Тысячи мелких объектов последовательно = десятки минут блокировки
    # меню; 8 потоков сокращают время в разы (файлы независимы, silent=True).
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as pool:
        got = sum(pool.map(_fetch_one, uniq.values()))
    if got:
        ok(f"Ресурсы: скачано {got} объектов")
    return got


def _lib_for_linux(lib):
    """Применима ли библиотека к Linux (правила Mojang rules/os)."""
    rules = lib.get("rules")
    if not rules:
        return True
    allowed = False
    for r in rules:
        # Правила с features (is_demo_user и т.п.) действуют только при
        # включённых фичах лаунчера; обычный запуск их не задаёт — такое
        # правило не должно ни разрешать, ни запрещать библиотеку.
        if r.get("features"):
            continue
        os_req = r.get("os") or {}
        name = os_req.get("name")
        if name and name != "linux":
            continue
        allowed = (r.get("action") == "allow")
    return allowed


def _prefetch_lib_artifact(game_dir, art):
    """Качает один артефакт библиотеки в libraries/ с SHA-1 проверкой.

    True — скачан и проверен; False — уже на месте/пропущен/сбой."""
    rel = art.get("path")
    url = art.get("url")
    if not rel or not url:
        return False
    dest = game_dir / "libraries" / rel
    size = art.get("size", 0)
    sha1 = art.get("sha1")
    if dest.exists():
        if (size == 0 or dest.stat().st_size == size) and \
                (not sha1 or verify_sha1(dest, sha1)[0]):
            return False
        # Размер/хеш не совпали — битый кэш удаляем СРАЗУ: иначе
        # download_file сочтёт файл «уже скачанным» (магия на месте)
        # и огрызок останется навсегда.
        try:
            dest.unlink()
        except OSError:
            pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        download_file([("Mojang", url)], dest, Path(rel).name, min_size_mb=0, silent=True)
    except Exception as e:
        debug.dbg_exc(e, "prefetch_libs/download")
        return False
    if not dest.exists():
        return False
    if size and dest.stat().st_size != size:
        debug.dbg(f"prefetch_libs: размер не совпал {rel}")
        try:
            dest.unlink()
        except OSError:
            pass
        return False
    if sha1 and not verify_sha1(dest, sha1)[0]:
        debug.dbg(f"prefetch_libs: SHA-1 не совпал {rel}")
        try:
            dest.unlink()
        except OSError:
            pass
        return False
    return True


def prefetch_libraries(game_dir, vm):
    """Префетч библиотек Minecraft (libraries/) из version JSON.

    Без них лаунчер тянет их сам при первом запуске — и если хост заблокирован,
    снова «не удалось подключиться». Качаем artifact + natives-linux, SHA-1
    из манифеста. Флаг state.MC_PREFETCH_LIBS. Best-effort."""
    if not getattr(state, "MC_PREFETCH_LIBS", True):
        return 0
    game_dir = Path(game_dir)
    libs = vm.get("libraries", []) or []
    if not libs:
        return 0
    info(f"Префетч библиотек Minecraft ({len(libs)})...")
    arts = []
    seen_paths = set()
    for lib in libs:
        if not _lib_for_linux(lib):
            continue
        dl = lib.get("downloads", {}) or {}
        art = dl.get("artifact")
        if art and art.get("path") and art["path"] not in seen_paths:
            seen_paths.add(art["path"])
            arts.append(art)
        for key, nat in (dl.get("classifiers") or {}).items():
            if key == "natives-linux" and nat and nat.get("path") \
                    and nat["path"] not in seen_paths:
                seen_paths.add(nat["path"])
                arts.append(nat)
    if not arts:
        return 0
    # Параллельно (как assets): артефакты независимы, SHA-1 считается
    # после закачки в своём потоке.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=8) as pool:
        got = sum(1 for r in pool.map(
            lambda a: _prefetch_lib_artifact(game_dir, a), arts) if r)
    if got:
        ok(f"Библиотеки: скачано {got}")
    return got


def cmd_mc_server():
    """Портативный Paper-сервер для LAN: качает paperclip в mc-server/,
    кладёт eula.txt (false) и start.sh. EULA не принимает и сервер не запускает."""
    srv = WINE_DIR / "mc-server"
    srv.mkdir(parents=True, exist_ok=True)
    try:
        ver = input("Версия MC для сервера [1.20.1]: ").strip() or "1.20.1"
    except (KeyboardInterrupt, EOFError):
        print()
        return False
    api = f"https://api.papermc.io/v2/projects/paper/versions/{ver}/builds"
    try:
        data = _http_get_json(api)
    except Exception as e:
        debug.dbg_exc(e, "mc_server/api")
        err(f"Paper API недоступен: {e}")
        hint("Скачай paperclip вручную: https://papermc.io/downloads")
        return False
    builds = data.get("builds", [])
    if not builds:
        err("Нет сборок Paper для этой версии")
        return False
    b = builds[-1]
    dl = b.get("downloads", {}).get("application", {})
    name, sha256 = dl.get("name"), dl.get("sha256")
    if not name:
        err("Нет файла сборки")
        return False
    url = (f"https://api.papermc.io/v2/projects/paper/versions/{ver}"
           f"/builds/{b['build']}/downloads/{name}")
    dest = srv / "paperclip.jar"
    info(f"Качаю Paper {ver} build {b['build']}...")
    if not download_file([("PaperMC", url)], dest, "Paper server", min_size_mb=10):
        err("Не удалось скачать Paper")
        return False
    if sha256:
        from modules.hash_utils import verify_sha256
        if not verify_sha256(dest, sha256)[0]:
            err("SHA-256 Paper не совпал — удаляю битый файл")
            try:
                dest.unlink()
            except OSError:
                pass
            return False
    (srv / "eula.txt").write_text("eula=false\n", encoding="utf-8")
    start = srv / "start.sh"
    start.write_text(
        "#!/bin/sh\n# Прими EULA (eula.txt -> eula=true) перед запуском\n"
        'cd "$(dirname "$0")"\njava -Xmx2G -jar paperclip.jar nogui\n',
        encoding="utf-8")
    start.chmod(0o755)
    ok(f"Сервер готов: {srv}")
    hint("1) Прими EULA: в eula.txt поставь eula=true")
    hint("2) Запусти: ./start.sh (или java -jar paperclip.jar)")
    hint("Для LAN с друзьями: server.properties -> online-mode=false")
    return True


def finish_version_install(game_dir, mc_version, version_id):
    """Доводит установку до конца: скачивает client.jar Mojang,
    объединяет профиль загрузчика с манифестом Minecraft и кладёт
    assets-index. Всё — строго в <game_dir>/versions/."""
    game_dir = Path(game_dir)
    vdir = game_dir / "versions" / version_id
    prof_path = vdir / f"{version_id}.json"
    if not prof_path.exists():
        err(f"Профиль не найден: {prof_path}")
        return False
    try:
        manifest = _http_get_json(MOJANG_VERSION_MANIFEST)
        entry = next(v for v in manifest["versions"] if v["id"] == mc_version)
        vm = _http_get_json(entry["url"], timeout=60)
    except Exception as e:
        debug.dbg_exc(e, "finish_version/mojang")
        warn(f"Mojang meta недоступна: {e}")
        hint("Версия уже лежит в versions/ — лаунчер может докачать сам при запуске.")
        return True

    try:
        profile = json.loads(prof_path.read_text(encoding="utf-8"))
    except Exception as e:
        debug.dbg_exc(e, "finish_version/read_profile")
        return False

    # Уже доведено ранее?
    if profile.get("inheritsFrom") == mc_version and profile.get("mainClass"):
        ok("Версия уже доведена (merged-профиль)")
    else:
        merged = dict(vm)
        merged["id"] = version_id
        merged["inheritsFrom"] = mc_version
        merged["jar"] = mc_version
        merged["mainClass"] = profile.get("mainClass", vm.get("mainClass"))
        merged["type"] = profile.get("type", "release")
        libs = []
        for l in profile.get("libraries", []) + vm.get("libraries", []):
            l = dict(l)
            l.pop("downloaders", None)
            libs.append(l)
        merged["libraries"] = libs
        state.atomic_write_text(prof_path, json.dumps(merged, indent=2))
        ok("Профиль объединён с манифестом Minecraft")

    # vanilla client.jar -> versions/<mc>/<mc>.jar
    jar_path = game_dir / "versions" / mc_version / f"{mc_version}.jar"
    dl = vm.get("downloads", {}).get("client", {})
    url = dl.get("url") or dl.get("raw", {}).get("url")   # старые версии имеют raw/server
    sha1 = dl.get("sha1") or dl.get("raw", {}).get("sha1")
    if url:
        jar_path.parent.mkdir(parents=True, exist_ok=True)
        if jar_path.exists() and sha1 and _sha1(jar_path) == sha1:
            ok("client.jar уже на месте")
        else:
            info(f"Скачиваю Minecraft {mc_version} client.jar (~40 МБ)...")
            if download_file([("Mojang", url)], jar_path, "Minecraft client", min_size_mb=5):
                if sha1 and _sha1(jar_path) != sha1:
                    warn("SHA-1 client.jar не совпал — удаляю битый файл")
                    try:
                        jar_path.unlink()
                    except Exception as e:
                        debug.dbg_exc(e, "minecraft")
                else:
                    ok("client.jar скачан и проверен")
            else:
                warn("client.jar не скачан — лаунчер докачает сам")
    # assets index -> assets/indexes/<id>.json
    assets = vm.get("assetIndex", {})
    a_url, a_id = assets.get("url"), assets.get("id")
    if a_url and a_id:
        a_path = game_dir / "assets" / "indexes" / f"{a_id}.json"
        a_path.parent.mkdir(parents=True, exist_ok=True)
        if not a_path.exists():
            info("Скачиваю индекс ресурсов (assets)...")
            if download_file([("Mojang", a_url)], a_path, "Assets index", min_size_mb=0):
                ok("Assets index скачан")
            else:
                warn("Assets index не скачан — не критично")
    # launcher_profiles.json — без него Legacy/TLauncher считают папку «не игрой»
    _register_launcher_profile(game_dir, version_id, name=version_id)
    ok("Профиль зарегистрирован в launcher_profiles.json")
    # Префетч asset-объектов Mojang (иначе «не удалось подключиться»)
    try:
        prefetch_asset_objects(game_dir, mc_version)
    except Exception as e:
        debug.dbg_exc(e, "finish_version/prefetch_assets")
    # Префетч библиотек (artifact + natives-linux) с SHA-1 из манифеста
    try:
        prefetch_libraries(game_dir, vm)
    except Exception as e:
        debug.dbg_exc(e, "finish_version/prefetch_libs")
    # MC 1.20.5+ требует Java 21 (на 17 игра крашится при старте)
    try:
        from modules.java import ensure_java_for_mc
        ensure_java_for_mc(mc_version)
    except Exception as e:
        debug.dbg_exc(e, "finish_version/java21")
    return True


def unpack_mod_files(manifest, game_dir):
    """Доборка недостающих модов из манифеста .mrpack. Возвращает число успешных."""
    fixed = 0
    for entry in manifest.get("files", []):
        path = entry.get("path", "")
        env = entry.get("env", {})
        if env.get("client") == "unsupported":
            continue
        safe = net._safe_target(game_dir, path)
        if safe is None:
            continue
        dest = Path(safe)
        hashes = entry.get("hashes", {})
        sha512 = hashes.get("sha512")
        if dest.exists() and sha512 and verify_sha512(dest, sha512)[0]:
            continue
        urls = entry.get("downloads", [])
        if not urls:
            continue
        mirrors = [("direct", u) for u in urls]
        dest.parent.mkdir(parents=True, exist_ok=True)
        _autofix_remove(dest) if dest.exists() else None
        if download_file(mirrors, dest, path.split("/")[-1], min_size_mb=0, silent=True):
            if not sha512 or verify_sha512(dest, sha512)[0]:
                fixed += 1
    return fixed


def unpack_mrpack_to_game(mrpack_path, game_dir, java_bin="java"):
    # game_dir может прийти строкой (например, из кэша state.json) — без
    # нормализации дальше падало `game_dir / path` (TypeError).
    game_dir = Path(game_dir)
    info(f"{BOLD}Распаковка .mrpack{RESET}")
    try:
        with zipfile.ZipFile(mrpack_path, "r") as z:
            names = z.namelist()
            index_name = "modrinth.index.json"
            if index_name not in names:
                err("modrinth.index.json не найден")
                return False
            manifest = json.loads(z.read(index_name).decode("utf-8"))
    except Exception as e:
        debug.dbg_exc(e, "unpack_mrpack/open")
        err(f"Открыть .mrpack: {e}")
        return False
    deps = manifest.get("dependencies", {})
    mc_version = deps.get("minecraft")
    loader_version = deps.get("fabric-loader") or deps.get("quilt-loader")
    if not mc_version:
        err("Не найдена версия Minecraft")
        return False
    info(f"MC {mc_version}, Fabric {loader_version or 'не указан'}")
    version_id = None
    if loader_version:
        version_id = f"fabric-loader-{loader_version}-{mc_version}"
        if not install_fabric_loader(game_dir, mc_version, loader_version, java_bin):
            warn("Fabric installer не сработал — автофикс: ставлю профиль через meta.fabricmc.net (без Java)")
            if install_fabric_profile(game_dir, mc_version, loader_version):
                ok("Fabric установлен без Java (готовый профиль + библиотеки)")
            else:
                prof = game_dir / "versions" / version_id / f"{version_id}.json"
                if prof.exists():
                    warn("Часть библиотек не докачалась, но профиль создан — доводку версии выполняю")
                else:
                    warn("И этот путь не сработал — mods/config всё равно лягут, лаунчер докачает сам")
                    version_id = None
    files = manifest.get("files", [])
    info(f"Скачиваю {len(files)} файлов модов...")
    downloaded = 0
    failed = 0
    for entry in files:
        path = entry.get("path", "")
        env = entry.get("env", {})
        if env.get("client") == "unsupported":
            continue
        safe = net._safe_target(game_dir, path)
        if safe is None:
            warn(f"  Пропускаю опасный путь в модпаке: {path}")
            failed += 1
            continue
        dest = Path(safe)
        dest.parent.mkdir(parents=True, exist_ok=True)
        hashes = entry.get("hashes", {})
        sha512 = hashes.get("sha512")
        if dest.exists() and sha512:
            ok_hash, _ = verify_sha512(dest, sha512)
            if ok_hash:
                downloaded += 1
                continue
        urls = entry.get("downloads", [])
        if not urls:
            failed += 1
            continue
        mirrors = [("direct", u) for u in urls]
        if download_file(mirrors, dest, path.split("/")[-1], min_size_mb=0, silent=True):
            if sha512:
                ok_hash, actual = verify_sha512(dest, sha512)
                if not ok_hash:
                    # автофикс: битый файл удалён + вторая попытка по всем зеркалам
                    warn(f"  Хеш не совпал: {path} — автофикс: перекачиваю")
                    _autofix_remove(dest)
                    if download_file(mirrors, dest, path.split("/")[-1], min_size_mb=0, silent=True) \
                            and verify_sha512(dest, sha512)[0]:
                        downloaded += 1
                        continue
                    failed += 1
                    continue
            downloaded += 1
        else:
            failed += 1
    ok(f"Модов: {downloaded}, ошибок: {failed}")
    if failed and _ask_retry("скачать недостающие моды"):
        again = unpack_mod_files(manifest, game_dir)
        downloaded += again
        failed -= again
        ok(f"После автофикса: модов {downloaded}, ошибок {max(failed, 0)}")
    try:
        with zipfile.ZipFile(mrpack_path, "r") as z:
            for prefix in ["overrides/", "client-overrides/"]:
                for name in z.namelist():
                    if name.startswith(prefix) and not name.endswith("/"):
                        rel = name[len(prefix):]
                        if not rel:
                            continue
                        safe = net._safe_target(game_dir, rel)
                        if safe is None:
                            continue
                        target = Path(safe)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with z.open(name) as src, open(target, "wb") as dst:
                            shutil.copyfileobj(src, dst)
        ok("Overrides распакованы")
    except Exception as e:
        debug.dbg_exc(e, "unpack_mrpack/overrides")
        warn(f"Overrides: {e}")
    if version_id:
        info("Доводим установку версии до конца (vanilla jar + профиль)...")
        finish_version_install(game_dir, mc_version, version_id)
    return True


def _fo_is_release(tag, name=""):
    """True, если тег/имя — чистый релиз (не alpha/beta/rc/dev/nightly)."""
    s = f"{tag} {name}".lower()
    return not re.search(r"alpha|beta|rc\d|[_\-.]rc|dev|nightly|snapshot|pre", s)


def _mrpack_version_from_manifest(path):
    """Версия MC из modrinth.index.json локального .mrpack (или None)."""
    try:
        with zipfile.ZipFile(path, "r") as z:
            m = json.loads(z.read("modrinth.index.json").decode("utf-8"))
        return m.get("dependencies", {}).get("minecraft")
    except Exception as e:
        debug.dbg_exc(e, "fo/local_mrpack_meta")
        return None


def _validate_mrpack(path):
    """True, если файл — валидный .mrpack с modrinth.index.json и версией MC."""
    try:
        with zipfile.ZipFile(path, "r") as z:
            m = json.loads(z.read("modrinth.index.json").decode("utf-8"))
        return bool(m.get("dependencies", {}).get("minecraft"))
    except Exception:
        return False


def unpack_fo_zip_to_game(zip_path, game_dir, rel_version):
    """Запасной путь установки FO: официальный .zip с GitHub Releases.

    Внутри него modlist.html (ссылки на файлы CurseForge) + overrides/.
    Скачиваем перечисленные моды по ссылкам в mods/, кладём overrides.
    Профиль Fabric создаётся без Java через meta.fabricmc.net.
    Возвращает True/False.
    """
    game_dir = Path(game_dir)
    info(f"{BOLD}Установка из ZIP (запасной вариант){RESET}")
    try:
        with zipfile.ZipFile(zip_path, "r") as z:
            modlist_html = ""
            manifest_json = None
            for name in z.namelist():
                base = name.rsplit("/", 1)[-1]
                if base == "modlist.html":
                    modlist_html = z.read(name).decode("utf-8", errors="replace")
                elif base == "manifest.json":
                    try:
                        manifest_json = json.loads(z.read(name))
                    except Exception as e:
                        debug.dbg_exc(e, "minecraft")
            if not modlist_html:
                err("В zip нет modlist.html")
                return False
            urls = re.findall(
                r'href="(https://[^"]+/(?:download|files)/[^"]+\.jar)"', modlist_html)
            mc_version = None
            loader_version = None
            if manifest_json:
                mc_version = (manifest_json.get("minecraftVersion")
                              or manifest_json.get("version"))
                parts = str(manifest_json.get("manifestVersion", ""))
                debug.dbg(f"manifest.json keys: {list(manifest_json.keys())}, mc={mc_version}, mf={parts}")
            for name in z.namelist():
                if "overrides/" not in name or name.endswith("/"):
                    continue
                rel = name.split("overrides/", 1)[1]
                if not rel:
                    continue
                safe = net._safe_target(game_dir, rel)
                if safe is None:
                    continue
                target = Path(safe)
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(name) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
            ok("Overrides из zip распакованы")
    except Exception as e:
        debug.dbg_exc(e, "unpack_fo_zip")
        err(f"Распаковка zip: {e}")
        return False

    if not urls:
        err("В modlist.html не нашлось ссылок на моды")
        return False
    # уникальные ссылки, сохраняя порядок
    seen_u = set()
    uniq_urls = [u for u in urls if not (u in seen_u or seen_u.add(u))]
    info(f"Скачиваю {len(uniq_urls)} модов с CurseForge...")
    mods_dir = game_dir / "mods"
    mods_dir.mkdir(parents=True, exist_ok=True)
    done = failed = 0
    for u in uniq_urls:
        fname = u.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
        dest = mods_dir / fname
        if dest.exists() and dest.stat().st_size > 10_000:
            done += 1
            continue
        if download_file([("direct", u)], dest, fname, min_size_mb=0, silent=True):
            done += 1
        else:
            failed += 1
    ok(f"Модов: {done}, ошибок: {failed}")

    # профиль Fabric: пробуем определить версию загрузчика из первого конфига
    dep = game_dir / "config" / "fabric_loader_dependencies.json"
    if dep.exists():
        try:
            d = json.loads(dep.read_text(encoding="utf-8"))
            loader_version = (d.get("overrides", {}) or {}).get("java", {}).get("net.fabricmc.fabric-loader") \
                or d.get("v")
        except Exception as e:
            debug.dbg_exc(e, "minecraft")
    if not mc_version:
        warn("Не удалось определить версию Minecraft из zip — лаунчер сам подскажет.")
        hint(f"Профиль можно создать вручную: Fabric {loader_version or '?'} для нужной MC")
        return True
    if loader_version:
        install_fabric_profile(game_dir, mc_version, loader_version)
        finish_version_install(game_dir, mc_version, f"fabric-loader-{loader_version}-{mc_version}")
    hint(f"FO v{rel_version} установлен из zip-варианта")
    return True


def setup_fabulously_optimized():
    from modules.modpacks import cmd_optpacks
    return cmd_optpacks(pack_id="fabulously-optimized")


# ═══════════════════════════════════════════════════════════════════
#  FORGE — профиль без Java (installer jar / maven.minecraftforge.net)
# ═══════════════════════════════════════════════════════════════════

# promotions_slim.json — исторический адрес; на свежем maven Forge он
# может отсутствовать (404), поэтому фолбек — список версий из
# стандартного maven-metadata.xml (всегда доступен на Reposilite).
FORGE_PROMOTIONS_API = "https://maven.minecraftforge.net/net/minecraftforge/forge/promotions_slim.json"


def _forge_build_from_metadata(mc_version):
    """Свежая доступная сборка Forge для MC по maven-metadata.xml."""
    import xml.etree.ElementTree as ET
    prefix = f"{mc_version}-"
    try:
        with _http_get(MAVEN_FORGE + "net/minecraftforge/forge/maven-metadata.xml",
                       timeout=60, headers={"User-Agent": "wine-installer/2.5"}) as r:
            root = ET.fromstring(r.read().decode("utf-8", errors="replace"))
    except Exception as e:
        debug.dbg_exc(e, "forge_maven_metadata")
        return None
    builds = [v.text for v in root.iter("version")
              if v.text and v.text.startswith(prefix)]
    if not builds:
        return None

    def key(b):
        return tuple(int(x) if x.isdigit() else 0
                     for x in b[len(prefix):].replace("-", ".").split("."))
    return max(builds, key=key)[len(prefix):]


def _forge_build_for(mc_version):
    """Последний recommended build Forge для MC (fallback: latest/metadata)."""
    try:
        data = _http_get_json(FORGE_PROMOTIONS_API, timeout=30)
    except Exception as e:
        debug.dbg_exc(e, "forge_promotions")
        data = None
    promos = data.get("promos", {}) if isinstance(data, dict) else {}
    build = promos.get(f"{mc_version}-recommended") or promos.get(f"{mc_version}-latest")
    if not build:
        build = _forge_build_from_metadata(mc_version)
    return build


def forge_universal_urls(mc_version, forge_build):
    """Ссылки на universal jar (maven официальный + зеркала CurseForge CDN)."""
    long_id = f"{mc_version}-{forge_build}"
    urls = [("Maven Forge",
             f"{MAVEN_FORGE}net/minecraftforge/forge/{long_id}/forge-{long_id}-universal.jar")]
    for base in CF_EDGE_BASES:
        urls.append((base.split("//")[-1].split(".")[0],
                     f"{base}/files/2576/948/forge-{long_id}-universal.jar"))
    return urls


def _forge_profile_from_installer(mc_version, forge_build):
    """Извлекает готовый профиль Forge из installer.jar (без запуска Java).

    На maven.minecraftforge.net нет profile.json как отдельного артефакта —
    профиль лежит внутри installer'а в `version.json`. Берём его оттуда:
    так лаунчер получает корректные arguments/mainClass/logging вместо
    заглушки с пустым списком библиотек.
    """
    urls = [(f"{MAVEN_FORGE}net/minecraftforge/forge/{mc_version}-{forge_build}/"
             f"forge-{mc_version}-{forge_build}-installer.jar")] + \
           [f"{base}/files/2576/948/forge-{mc_version}-{forge_build}-installer.jar"
            for base in CF_EDGE_BASES]
    tmp = WINE_DIR / f"forge-{mc_version}-{forge_build}-installer.jar.tmp"
    # Первый URL — официальный maven Forge; зеркала CurseForge CDN добавлены
    # на случай его недоступности (в РФ он не блокируется, но лишний фолбек
    # не помешает). download_file сам проверит «бинарность» закачки.
    mirrors = [("Maven Forge", urls[0])] + \
              [("CF-зеркало", u) for u in urls[1:]]
    if not download_file(mirrors, tmp,
                         "Forge installer (для профиля)", min_size_mb=1, silent=True):
        return None
    try:
        with zipfile.ZipFile(tmp, "r") as z:
            raw = z.read("version.json")
        data = json.loads(raw.decode("utf-8"))
        if data.get("libraries"):
            return data
    except Exception as e:
        debug.dbg_exc(e, "forge_profile_from_installer")
    finally:
        # installer.jar.tmp не нужен ни при успехе, ни при сбое — раньше
        # успешный путь оставлял ~10 МБ мусора в WINE_DIR навсегда.
        try:
            tmp.unlink()
        except OSError:
            pass
    return None


def install_forge_profile(game_dir, mc_version, forge_build):
    """Ставит Forge БЕЗ Java installer'а: profile-v2 + libraries + universal jar.

    Лаунчер увидит версию `<mc>-forge-<build>` после finish_version_install.
    Возвращает version_id или None.
    """
    game_dir = Path(game_dir)
    version_id = f"{mc_version}-forge-{forge_build}"
    vdir = game_dir / "versions" / version_id
    prof_path = vdir / f"{version_id}.json"
    long_id = f"{mc_version}-{forge_build}"

    # 1. Профиль: installer.jar -> version.json (основной путь), затем
    #    исторические URL profile.json с maven — на случай если вернутся.
    profile = _forge_profile_from_installer(mc_version, forge_build)
    if profile is None:
        for url in (f"{MAVEN_FORGE}net/minecraftforge/forge/{long_id}/win/server/profile.json",
                    f"{MAVEN_FORGE}net/minecraftforge/forge/{long_id}/profile.json"):
            try:
                p = _http_get_json(url, timeout=60)
                if p.get("libraries"):
                    profile = p
                    break
            except Exception as e:
                debug.dbg_exc(e, "install_forge_profile/fetch")
    if profile is None:
        warn("profile.json Forge недоступен — минимальный профиль (лаунчер докачает сам)")
        profile = {"id": version_id, "inheritsFrom": mc_version, "jar": mc_version,
                   "mainClass": "net.minecraftforge.userdev.LaunchTesting",
                   "type": "release", "libraries": []}
    profile["id"] = version_id
    profile["inheritsFrom"] = mc_version
    profile["jar"] = mc_version
    if not profile.get("mainClass"):
        profile["mainClass"] = "cpw.mods.bootstraplauncher.BootstrapLauncher"
    vdir.mkdir(parents=True, exist_ok=True)
    prof_path.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    ok(f"Профиль Forge создан: versions/{version_id}/")

    # 2. Библиотеки профиля (Forge-артефакты — с maven.minecraftforge.net).
    #    В profile Forge у библиотек обычно нет downloads: путь считаем из
    #    координат group:artifact:version и качаем с maven-зеркал.
    libs = profile.get("libraries", [])
    info(f"Скачиваю библиотеки Forge ({len(libs)} шт.)...")
    done = failed = 0
    for l in libs:
        if _download_lib(l, game_dir, extra_mirrors=[MAVEN_FORGE]):
            done += 1
        else:
            failed += 1
    ok(f"Библиотек: {done}, ошибок: {failed}")

    # 2b. Maven-main jar: в arguments профиля это "<fmlonly-client-id>-sha..."
    #     (не maven-координаты), поэтому его не скачивает цикл библиотек.
    #     Извлекаем имя из profile и качаем с maven Forge по тому же пути,
    #     что кладёт официальный installer.
    args = profile.get("arguments", {})
    jvm_args = args.get("jvm", []) if isinstance(args, dict) else []
    main_id = None
    for a in jvm_args:
        if isinstance(a, str) and a.startswith("${") and "client.jar" not in a:
            continue
        if isinstance(a, str) and re.match(r"fmlonly-client-", a):
            main_id = a
            break
    if main_id is None:   # аргументы могут быть {"rules":..., "value":...}
        for a in jvm_args:
            val = a.get("value") if isinstance(a, dict) else a
            vals = val if isinstance(val, list) else [val]
            for x in vals:
                if isinstance(x, str) and x.startswith("fmlonly-client-"):
                    main_id = x
    if main_id:
        rel = f"net/minecraftforge/forge/{main_id}/{main_id}.jar"
        dest = game_dir / "libraries" / rel
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            if download_file([("Maven Forge", MAVEN_FORGE + rel)],
                             dest, "Forge maven-main jar", min_size_mb=0, silent=True):
                ok("maven-main jar скачан")
            else:
                _autofix_remove(dest)

    # 3. Universal jar -> versions/<id>/<id>.jar (launchedVersionJar в profile.json)
    art_path = None
    for l in libs:
        nm = l.get("name", "")
        if nm.startswith("net.minecraftforge:forge:") and nm.endswith(":" + long_id):
            art_path = l.get("downloads", {}).get("artifact", {}).get("path")
            break
    dest_jar = vdir / f"{version_id}.jar"
    if not dest_jar.exists():
        rel = art_path or f"net/minecraftforge/forge/{long_id}/forge-{long_id}-universal.jar"
        got = download_file([("Maven Forge", MAVEN_FORGE + rel)] + forge_universal_urls(mc_version, forge_build),
                           dest_jar, "Forge universal", min_size_mb=1)
        ok("Forge universal jar скачан") if got else warn("Universal jar не скачан — лаунчер докачает сам")
    lp = game_dir / "launcher_profiles.json"
    if not lp.exists():
        lp.write_text(json.dumps({"profiles": {}, "clientToken": ""}, indent=2), encoding="utf-8")
    return version_id


# ═══════════════════════════════════════════════════════════════════
#  OPTIFINE
# ═══════════════════════════════════════════════════════════════════

def _optifine_versions_from_html(html):
    """[(mc_ver, opti_ver), ...] в порядке страницы (свежие сверху)."""
    out = []
    seen = set()
    for m in re.finditer(r'OptiFine_(\d+\.\d+(?:\.\d+)?)_HD_U_([A-Z]\w+)\.jar', html):
        key = (m.group(1), m.group(2))
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def setup_optifine():
    info(f"{BOLD}Скачивание OptiFine{RESET}")
    try:
        with _http_get(OPTIFINE_PAGE, timeout=30,
                       headers={"User-Agent": "Mozilla/5.0"}) as r:
            html = r.read().decode("utf-8", errors="replace")
    except Exception as e:
        debug.dbg_exc(e, "setup_optifine/page")
        err(f"Страница: {e}")
        return False
    versions = _optifine_versions_from_html(html)
    if not versions:
        err("На странице OptiFine не найдено ни одной версии")
        hint("Возможно, сайт отдал заглушку/антибот. Попробуй позже.")
        return False

    # ── Куда ставить: ищем реальные .minecraft / game на системе ──
    found = choose_minecraft_dir(auto=True)
    if found is None:
        warn("Папка .minecraft (или game у Legacy) не найдена на системе.")
        try:
            manual = input(f"{YELLOW}Путь к .minecraft (Enter — отказаться): {RESET}").strip()
        except (KeyboardInterrupt, EOFError):
            manual = ""
        if manual and Path(manual).expanduser().is_dir():
            found = Path(manual).expanduser()
        else:
            if manual:
                err("Такой папки нет")
            hint("Запусти сначала любой лаунчер — он создаст папку игры.")
            return False
    game_dir = Path(found)
    ok(f"Директория игры: {game_dir}")

    # ── Подбор версии под уже установленные в games/versions ──
    installed = []
    vdir = game_dir / "versions"
    if vdir.is_dir():
        installed = sorted((d.name for d in vdir.iterdir() if d.is_dir()), reverse=True)
    mc_in_installed = []
    for name in installed:
        for m in re.finditer(r"(\d+\.\d+(?:\.\d+)?)", name):
            if m.group(1) not in mc_in_installed:
                mc_in_installed.append(m.group(1))
    pick = None
    for mc_ver, opti_ver in versions:              # свежие релизы OptiFine сверху
        if mc_ver in mc_in_installed:
            pick = (mc_ver, opti_ver)
            break
    if pick:
        info(f"Подобрал версию под установленную в игре: MC {pick[0]}")
    else:
        pick = versions[0]
        if installed:
            warn("Точного совпадения с версиями в games/versions нет — беру свежий OptiFine")
        info(f"MC {pick[0]}, OptiFine HD U {pick[1]}")
        try:
            ans = input(f"{YELLOW}Сменить версию? [y/N]: {RESET}").strip().lower()
        except (KeyboardInterrupt, EOFError):
            ans = "n"
        if ans in ("y", "д", "да"):
            print("Доступные (первые 15):")
            shown = versions[:15]
            for i, (mv, ov) in enumerate(shown, 1):
                print(f"  {CYAN}{i}{RESET}) MC {mv}, HD U {ov}")
            try:
                c = int(input("Номер: ").strip()) - 1
                if 0 <= c < len(shown):
                    pick = shown[c]
            except (ValueError, IndexError, KeyboardInterrupt, EOFError):
                pass
    mc_ver, opti_ver = pick
    fname = f"OptiFine_{mc_ver}_HD_U_{opti_ver}.jar"
    url = f"http://optifine.net/adloadx?f={fname}"
    dest = WINE_DIR / fname
    # автофикс: битый кэш OptiFine (HTML вместо JAR) чистим заранее
    if _autofix_is_html_jar(dest):
        warn(f"Кэш {fname} — HTML-заглушка, автофикс: перекачиваю")
        _autofix_remove(dest)
    if not dest.exists():
        if not download_file([("direct", url)], dest, "OptiFine", min_size_mb=0):
            err("Не удалось скачать")
            return False
    # скачанный "jar" с adloadx иногда оказывается HTML-заглушкой
    head = b""
    try:
        with open(dest, "rb") as f:
            head = f.read(4)
    except Exception as e:
        debug.dbg_exc(e, "minecraft")
    if head != b"PK\x03\x04":
        err("Скачался не JAR (похоже на страницу-заглушку optifine.net)")
        hint("Открой браузером https://optifine.net/downloads, скачай вручную,")
        hint(f"положи файл в {WINE_DIR} и повтори команду — файл уже будет там.")
        _autofix_remove(dest)
        return False
    ok(f"Скачано: {dest}")
    java_bin, java_home, java_status = find_java()
    if not java_home:
        warn(f"Java: {java_status}")
        hint("Для OptiFine installer нужна Java с GUI (AWT).")
        try:
            answer = input(f"{MAGENTA}Скачать портативную JDK 17? [Y/n]: {RESET}").strip().lower()
        except (KeyboardInterrupt, EOFError):
            answer = "n"
        if answer in ("", "y", "yes", "д", "да"):
            if not install_portable_java():
                return False
            java_bin, java_home, java_status = find_java()
        if not java_home:
            err("Java с GUI так и не найдена")
            return False
    if java_bin is None:
        err("Java не найдена")
        return False
    ok(f"Java: {java_home or java_bin} ({java_status})")
    game_path = str(game_dir)
    clipboard_ok = copy_to_clipboard(game_path)
    info("Запускаю установщик OptiFine...")
    print()
    print(f"{BOLD}В поле 'Folder' вставь путь:{RESET}")
    print(f"  {CYAN}{game_path}{RESET}")
    if clipboard_ok:
        ok("Путь уже в буфере обмена (Ctrl+V в поле Folder)")
    else:
        hint("Выдели и скопируй вручную")
    print()
    try:
        subprocess.run([java_bin, "-jar", str(dest)], check=False)
    except FileNotFoundError:
        err("Не запустить: битый путь к Java. Установи заново: install-java")
        return False
    except Exception as e:
        debug.dbg_exc(e, "setup_optifine/run")
        err(f"Не запустить: {e}")
        return False

    # ── Проверяем результат и добираем недостающее ──
    of_vdir = game_dir / "versions" / f"OptiFine_{mc_ver}"
    of_json = game_dir / "versions" / f"OptiFine_{mc_ver}_HD_U_{opti_ver}" / \
        f"OptiFine_{mc_ver}_HD_U_{opti_ver}.json"
    created = [p for p in (of_vdir, of_json) if p.exists()]
    # установщик мог создать профиль с другим именем — ищем любой новый OptiFine json
    if not created:
        cand = list((game_dir / "versions").glob("OptiFine*/*.json")) if (game_dir / "versions").is_dir() else []
        if cand:
            created = cand
    if created:
        prof_path = Path(created[-1]) if isinstance(created[-1], Path) else None
        ok(f"OptiFine установлен: {prof_path.parent.name if prof_path else 'профиль создан'}")
        version_id = prof_path.stem if prof_path else f"OptiFine_{mc_ver}_HD_U_{opti_ver}"
        finish_version_install(game_dir, mc_ver, version_id)
        hint("Готово! Выбери эту версию в лаунчере")
    else:
        warn("Похоже, установка в окне OptiFine не завершилась (профиль не создан).")
        if _ask_retry("запустить установщик OptiFine ещё раз"):
            try:
                subprocess.run([java_bin, "-jar", str(dest)], check=False)
            except Exception as e:
                debug.dbg_exc(e, "setup_optifine/retry")
            cand = list((game_dir / "versions").glob("OptiFine*/*.json")) \
                if (game_dir / "versions").is_dir() else []
            if cand:
                version_id = cand[-1].stem
                ok(f"На этот раз профиль создан: {version_id}")
                finish_version_install(game_dir, mc_ver, version_id)
                hint("Готово! Выбери эту версию в лаунчере")
                return True
        hint("Ручной вариант: запусти установщик сам (java -jar ...) и в поле Folder")
        hint("вставь путь выше; кнопка Install должна сказать 'installed successfully'.")
    return True


# ═══════════════════════════════════════════════════════════════════
#  МЕНЮ
# ═══════════════════════════════════════════════════════════════════

def cmd_fo_autofix():
    """Диагностика и автопочинка установленной игры (.minecraft)."""
    info(f"{BOLD}Автофикс Minecraft: диагностика{RESET}")
    found = choose_minecraft_dir(auto=True)
    if found is None:
        err("Папка .minecraft не найдена")
        hint("Запусти лаунчер или укажи путь вручную (пункт «Показать пути»).")
        return False
    game_dir = Path(found)
    ok(f"Проверяю: {game_dir}")
    problems = 0

    # 1) launcher_profiles.json
    lp = game_dir / "launcher_profiles.json"
    if not lp.exists():
        warn("Нет launcher_profiles.json — создаю")
        lp.write_text(json.dumps({"profiles": {}, "clientToken": ""}, indent=2), encoding="utf-8")
        problems += 1
    else:
        try:
            json.loads(lp.read_text(encoding="utf-8"))
        except Exception:
            warn("launcher_profiles.json повреждён — пересоздаю (автофикс)")
            _autofix_remove(lp)
            lp.write_text(json.dumps({"profiles": {}, "clientToken": ""}, indent=2), encoding="utf-8")
            problems += 1

    # 2) пустые/битые профили версий
    vdir = game_dir / "versions"
    if vdir.is_dir():
        for vd in sorted(vdir.iterdir()):
            if not vd.is_dir():
                continue
            pj = vd / f"{vd.name}.json"
            if not pj.exists():
                warn(f"Профиль {vd.name}: нет .json — удаляю пустую папку (автофикс)")
                _autofix_remove(vd)
                problems += 1
                continue
            try:
                json.loads(pj.read_text(encoding="utf-8"))
            except Exception:
                warn(f"Профиль {vd.name}: .json повреждён — удаляю (лаунчер пересоздаёт)")
                _autofix_remove(vd)
                problems += 1

    # 3) битые JAR-файлы в mods/ (HTML-заглушки вместо мода)
    mods = game_dir / "mods"
    if not mods.is_dir() or not any(mods.glob("*.jar")):
        warn("В mods/ нет модов — оптимизации не будет; поставь сборку: fo")
        problems += 1
    if mods.is_dir():
        for jf in sorted(mods.glob("*.jar")):
            if _autofix_is_html_jar(jf):
                warn(f"Мод {jf.name} — HTML-заглушка, удаляю (перекачается через `fo`)")
                _autofix_remove(jf)
                problems += 1
            elif jf.stat().st_size == 0:
                warn(f"Мод {jf.name} пустой, удаляю")
                _autofix_remove(jf)
                problems += 1

    # 4) версии без client.jar -> доводим через finish_version_install
    if vdir.is_dir():
        for vd in sorted(vdir.iterdir()):
            pj = vd / f"{vd.name}.json" if vd.is_dir() else None
            if not pj or not pj.exists():
                continue
            try:
                prof = json.loads(pj.read_text(encoding="utf-8"))
            except Exception:
                continue
            inherits = prof.get("inheritsFrom")
            if not inherits and vd.name.startswith(("fabric-loader-", "quilt-loader-")):
                m = re.match(r"(?:fabric|quilt)-loader-[^-]+-(.+)$", vd.name)
                if m:
                    inherits = m.group(1)
                    info(f"{vd.name}: нет inheritsFrom — MC {inherits} из имени, довожу (автофикс)")
                    finish_version_install(game_dir, inherits, vd.name)
                    problems += 1
                    continue
            jar = vd / f"{vd.name}.jar"
            vanilla_jar = game_dir / "versions" / inherits / f"{inherits}.jar" if inherits else None
            if inherits and vanilla_jar and not vanilla_jar.exists() and not jar.exists():
                info(f"Версии {vd.name} не хватает vanilla jar — докачиваю (автофикс)")
                finish_version_install(game_dir, inherits, vd.name)
                problems += 1

    if problems:
        ok(f"Автофикс завершён: исправлено проблем: {problems}")
    else:
        ok("Проблем не найдено — игра в порядке")
    return True


def cmd_minecraft():
    while True:
        print(f"\n{BOLD}═══════ MINECRAFT ═══════{RESET}")
        print(f"  {CYAN}1{RESET}) Prism Launcher (Linux)")
        print(f"  {CYAN}2{RESET}) Legacy Launcher (Portable .jar)")
        print(f"  {CYAN}3{RESET}) Сборки на оптимизацию (Fabulously Optimized и др.) — под скачанную версию")
        print(f"  {CYAN}4{RESET}) OptiFine (скачать + установить)")
        print(f"  {CYAN}5{RESET}) Показать пути")
        print(f"  {CYAN}6{RESET}) Установить Java (для OptiFine)")
        print(f"  {CYAN}7{RESET}) Автофикс игры (проверка + починка ошибок)")
        print(f"  {CYAN}8{RESET}) Миры → Диск D / ← Диск D (RED OS)")
        print(f"  {CYAN}9{RESET}) Установить шейдеры (shaderpacks)")
        print(f"  {CYAN}0{RESET}) Назад")
        try:
            choice = input(f"{YELLOW}Выбор: {RESET}").strip()
        except (KeyboardInterrupt, EOFError):
            print()
            return
        if choice == "1":
            setup_prism()
        elif choice == "2":
            setup_legacy()
        elif choice == "3":
            from modules.modpacks import cmd_optpacks
            cmd_optpacks()
        elif choice == "4":
            setup_optifine()
        elif choice == "5":
            from modules.prefix import show_minecraft_paths
            show_minecraft_paths()
        elif choice == "6":
            cmd_install_java()
        elif choice == "7":
            cmd_fo_autofix()
        elif choice == "8":
            from modules.worlds import cmd_worlds_menu
            cmd_worlds_menu()
        elif choice == "9":
            from modules.shaders import cmd_shaders
            cmd_shaders()
        elif choice == "0":
            return
        else:
            warn("Неверный выбор")
