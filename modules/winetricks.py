"""winetricks + авто-фиксы DLL."""
import os
import re
import subprocess
import urllib.request
from modules import debug
from modules.colors import ok, info, warn, err, fix, DIM, RESET
from modules.config import (
    BIN_DIR, WINETRICKS_BIN, MIN_WINETRICKS_SIZE,
    WINETRICKS_MIRRORS, CONNECT_TIMEOUT, WINE_BIN,
)
from modules.prefix import ensure_prefix, get_wine_env


DLL_FIXES = [
    (re.compile(r"OpenAL32\.dll", re.I),               ["openal"]),
    (re.compile(r"d3dx9_\d+\.dll", re.I),              ["d3dx9"]),
    (re.compile(r"d3dx10_\d+\.dll", re.I),             ["d3dx10"]),
    (re.compile(r"d3dx11_\d+\.dll", re.I),             ["d3dx11"]),
    (re.compile(r"d3dcompiler_\d+\.dll", re.I),        ["d3dcompiler_43", "d3dcompiler_47"]),
    (re.compile(r"xaudio2_\d+\.dll", re.I),            ["xact"]),
    (re.compile(r"msvcp140(_\d+)?\.dll", re.I),        ["vcrun2019"]),
    (re.compile(r"vcruntime140(_\d+)?\.dll", re.I),    ["vcrun2019"]),
    (re.compile(r"msvcp120\.dll|msvcr120\.dll", re.I), ["vcrun2013"]),
    (re.compile(r"msvcp110\.dll|msvcr110\.dll", re.I), ["vcrun2012"]),
    (re.compile(r"msvcp100\.dll|msvcr100\.dll", re.I), ["vcrun2010"]),
    (re.compile(r"msvcp90\.dll|msvcr90\.dll", re.I),   ["vcrun2008"]),
    (re.compile(r"msvcp80\.dll|msvcr80\.dll", re.I),   ["vcrun2005"]),
    (re.compile(r"mfc42\.dll", re.I),                  ["mfc42"]),
    (re.compile(r"riched20\.dll", re.I),               ["riched20"]),
    (re.compile(r"wmp\.dll", re.I),                    ["wmp9"]),
    (re.compile(r"quartz\.dll", re.I),                 ["quartz"]),
    (re.compile(r"dsound\.dll", re.I),                 ["dsound"]),
    (re.compile(r"dinput8\.dll", re.I),                ["dinput"]),
    (re.compile(r"gdiplus\.dll", re.I),                ["gdiplus"]),
    (re.compile(r"msxml3\.dll", re.I),                 ["msxml3"]),
    (re.compile(r"msxml4\.dll", re.I),                 ["msxml4"]),
    (re.compile(r"msxml6\.dll", re.I),                 ["msxml6"]),
    (re.compile(r"windowscodecs\.dll", re.I),          ["windowscodecs"]),
    (re.compile(r"api-ms-win-crt", re.I),              ["vcrun2019"]),
]

NOISY_PATTERNS = (
    "fixme:", "wine: Read", "wine: Write",
    "err:ole:StdMarshalImpl_MarshalInterface",
    "err:ole:CoMarshalInterface",
    "err:ole:apartment_get_local_server_stream",
    "err:ole:start_rpcss",
    "err:setupapi:do_file_copyW",
)


_CRITICAL_RE = re.compile(
    r"Unhandled exception|page fault|Backtrace|failed to create|"
    r"vkCreateInstance|cannot find|fatal error|not found", re.I)


def filter_line(line):
    from modules import state
    if not state.QUIET_MODE:
        return line
    # Важные строки о падении не прячем даже в тихом режиме.
    if _CRITICAL_RE.search(line):
        return line
    for p in NOISY_PATTERNS:
        if p in line:
            return None
    return line


def detect_missing_libs(line):
    pkgs = []
    low = line.lower()
    # Ловим и "err:", и "error:", и "not found", и "failed"
    if not re.search(r"\berr(or)?\b|not found|failed", low):
        return pkgs
    for pattern, packages in DLL_FIXES:
        if pattern.search(line):
            pkgs.extend(packages)
    return pkgs


def download_winetricks():
    if WINETRICKS_BIN.exists() and WINETRICKS_BIN.stat().st_size > MIN_WINETRICKS_SIZE:
        return True
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    info("Скачиваю winetricks...")
    for name, url in WINETRICKS_MIRRORS:
        debug.dbg(f"winetricks: {name}")
        # Rolling-скрипт: хеш плавает, пиннинг невозможен. Защита от MITM:
        # строгий HTTPS + это shell-скрипт, а не HTML-заглушка прокси.
        if not url.startswith("https://"):
            debug.dbg(f"winetricks: {name} не HTTPS — пропускаю")
            continue
        try:
            from modules.download import open_checked
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            r = open_checked(req, CONNECT_TIMEOUT)
            data = r.read()
            r.close()
            head = data[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
            is_html = head.startswith((b"<!doctype html", b"<html", b"<head", b"<title"))
            is_shell = data.lstrip()[:2] == b"#!" and b"winetricks" in data.lower()
            if len(data) > MIN_WINETRICKS_SIZE and is_shell and not is_html:
                tmp = WINETRICKS_BIN.with_name(WINETRICKS_BIN.name + ".tmp")
                tmp.write_bytes(data)
                tmp.chmod(0o755)
                os.replace(tmp, WINETRICKS_BIN)
                ok(f"winetricks ({len(data)//1024} КБ)")
                return True
            if len(data) > MIN_WINETRICKS_SIZE:
                warn(f"winetricks: {name} отдало не shell-скрипт (HTML-заглушка?) — пропускаю")
        except Exception as e:
            debug.dbg_exc(e, f"download_winetricks/{name}")
    err("winetricks не скачался")
    return False


_WINE_TOOLS = ("wine", "wineserver", "wineboot", "msiexec", "reg", "cabextract")


def ensure_wine_tools():
    """AppImage не кладёт wine/wineserver в PATH хоста: winetricks (host sh)
    ищет wineserver рядом с $WINE или в PATH -> "wineserver not found!".
    wrapper mmtrt диспетчеризует по имени симлинка (ARGV0), поэтому
    BIN_DIR/<tool> -> wine.AppImage вызывает нужный бинарь без распаковки."""
    if not (WINE_BIN.exists() and os.access(WINE_BIN, os.X_OK)):
        return
    try:
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        for tool in _WINE_TOOLS:
            link = BIN_DIR / tool
            if link.is_symlink() or link.exists():
                continue
            link.symlink_to(WINE_BIN)
    except OSError as e:
        debug.dbg_exc(e, "winetricks/wine-tools")


def run_winetricks(args, exe_path=None):
    env = get_wine_env(use_dxvk=False, exe_path=exe_path)
    ensure_wine_tools()
    wine_link = BIN_DIR / "wine"
    env["WINE"] = str(wine_link) if wine_link.exists() else str(WINE_BIN)
    wineserver_link = BIN_DIR / "wineserver"
    if wineserver_link.exists():
        env["WINESERVER"] = str(wineserver_link)
    env["PATH"] = str(BIN_DIR) + os.pathsep + env.get("PATH", "")
    if WINETRICKS_BIN.exists() and os.access(WINETRICKS_BIN, os.X_OK):
        return subprocess.Popen(
            [str(WINETRICKS_BIN)] + args, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=1,
            encoding="utf-8", errors="replace",
        )
    return subprocess.Popen(
        [str(WINE_BIN), "winetricks"] + args, env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, bufsize=1,
        encoding="utf-8", errors="replace",
    )


def install_via_winetricks(pkgs, already_installed, exe_path=None):
    to_install = [p for p in pkgs if p not in already_installed]
    if not to_install:
        return False
    if not ensure_prefix(exe_path=exe_path):
        err("Префикс не готов")
        return False
    fix(f"Доустанавливаю: {', '.join(to_install)}")
    proc = None
    try:
        proc = run_winetricks(["-q"] + to_install, exe_path=exe_path)
    except Exception as e:
        debug.dbg_exc(e, "install_via_winetricks/run")
        err(f"Не запустить: {e}")
        return False
    if proc.stdout is None:
        proc.wait()
        return False
    KEYWORDS = ("Executing", "Downloading", "Installing", "warning", "Extracting", "Running")
    import sys
    try:
        for line in proc.stdout:
            stripped = line.strip()
            if not stripped:
                continue
            if any(k in line for k in KEYWORDS):
                sys.stdout.write(f"  {DIM}{stripped[:120]}{RESET}\n")
                sys.stdout.flush()
            else:
                sys.stdout.write(f"{DIM}.{RESET}")
                sys.stdout.flush()
        proc.wait()
        print()
    except KeyboardInterrupt:
        warn("Установка прервана")
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception as e:
                debug.dbg_exc(e, "winetricks")
        raise
    if proc.returncode == 0:
        ok(f"Установлено: {', '.join(to_install)}")
        already_installed.update(to_install)
        return True
    warn(f"winetricks код {proc.returncode}")
    # Неудача НЕ запоминается как успех (иначе фикс не повторится).
    return False


def cmd_fonts():
    if not WINETRICKS_BIN.exists():
        warn("winetricks не скачан")
        if not download_winetricks():
            return
    info("Устанавливаю corefonts...")
    install_via_winetricks(["corefonts"], set())
