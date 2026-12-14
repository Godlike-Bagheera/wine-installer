"""Универсальная плавность для ВСЕХ Wine-игр (не только Minecraft/MK).

Причины тормозов у любой Windows-игры под Wine одни и те же:
DXVK не активен (D3D -> OpenGL/wined3d), софтверный Vulkan (llvmpipe),
нет esync/fsync, низкий лимит файлов, композитор рабочего стола,
холодный кэш шейдеров. Модуль чинит их одинаково для всех игр.

База — prefix.get_wine_env (DXVK overrides/HUD/MangoHud), сверху —
оптимизации, которые раньше не применялись вообще.
"""
import atexit
import hashlib
import os
import re
import shutil
import subprocess
import resource
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from modules import debug
from modules import state
from modules import vulkan_probe
from modules.colors import ok, info, warn, err, hint, BOLD, RESET
from modules.config import HOME, LOG_DIR, DXVK_DIR, WINE_BIN
from modules.prefix import get_wine_env, vulkan_ok, vulkan_api_version

CACHE_DIR = HOME / ".cache" / "wine-smooth"


def _run(cmd, timeout=8):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        debug.dbg_exc(e, "smooth/_run")
        return 1, ""


def detect_gpus():
    """[(driver, description)] — lspci -k, затем sysfs."""
    gpus = []
    rc, out = _run(["lspci", "-k"])
    if rc == 0:
        desc = ""
        for line in out.splitlines():
            if re.search(r"VGA|3D controller|Display controller", line, re.I):
                desc = line.strip()
            elif desc and "Kernel driver in use:" in line:
                gpus.append((line.split(":", 1)[1].strip(), desc))
                desc = ""
    if not gpus:
        for card in sorted(Path("/sys/class/drm").glob("card[0-9]")):
            try:
                gpus.append(((card / "device" / "driver").resolve().name, card.name))
            except Exception:
                continue
    return gpus


def software_vulkan():
    """llvmpipe/lavapipe — рендер на CPU, главная причина лагов."""
    vulkan_ok()
    out = getattr(vulkan_ok, "_summary", None) or ""
    if re.search(r"llvmpipe|lavapipe|softpipe|swrast", out, re.I):
        return True
    try:
        if vulkan_probe.software_vulkan_names(vulkan_probe.vulkan_probe()):
            return True
    except Exception as e:
        debug.dbg_exc(e, "smooth/software_vulkan")
    if not out:
        for d in ("/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d"):
            try:
                names = [p.name.lower() for p in Path(d).glob("*.json")]
            except Exception:
                continue
            if names and all("lvp" in n or "swrast" in n for n in names):
                return True
    return False


def detect_compositor():
    if shutil.which("gsettings"):
        rc, out = _run(["gsettings", "get", "org.mate.Marco.general", "compositing-manager"])
        if rc == 0 and "true" in out:
            return "mate"
    if shutil.which("xfconf-query"):
        rc, out = _run(["xfconf-query", "-c", "xfwm4", "-p", "/general/use_compositing"])
        if rc == 0 and "true" in out:
            return "xfce"
    if shutil.which("qdbus") and "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper():
        rc, out = _run(["qdbus", "org.kde.KWin", "/Compositor", "org.kde.kwin.Compositing.active"])
        if rc == 0 and "true" in out:
            return "kde"
    return ""


def _comp_cmd(kind, on):
    if kind == "mate":
        return ["gsettings", "set", "org.mate.Marco.general", "compositing-manager",
                "true" if on else "false"]
    if kind == "xfce":
        return ["xfconf-query", "-c", "xfwm4", "-p", "/general/use_compositing",
                "-s", "true" if on else "false"]
    # KDE: глобальное отключение композитинга БОЛЬШЕ НЕ ИСПОЛЬЗУЕТСЯ — оно
    # вызывает попап «Графические эффекты были отключены другим приложением».
    # Для KWin работает compositor_prepare() + точечная блокировка окном.
    return []


def _kwin_running():
    if not shutil.which("pgrep"):
        return False
    rc, _ = _run(["pgrep", "-x", "kwin_x11"], timeout=5)
    return rc == 0


def compositor_prepare():
    """KWin без попапа: НЕ гасим композитор глобально.

    1) если он был погашен (старой версией лаунчера) — возвращаем resume;
    2) WindowsBlockCompositing=true — разрешаем окнам точечно блокировать
       композитинг БЕЗ уведомлений; 3) reconfigure. Fullscreen и так
       unredirectится; оконной игре ставим свойство окна (см. ниже).
    """
    if os.environ.get("XDG_SESSION_TYPE", "x11") == "wayland":
        return False
    if not shutil.which("qdbus") or not _kwin_running():
        return False
    rc, out = _run(["qdbus", "org.kde.KWin", "/Compositor",
                    "org.kde.kwin.Compositing.active"])
    if rc == 0 and out.strip() == "false":
        _run(["qdbus", "org.kde.KWin", "/Compositor",
              "org.kde.kwin.Compositing.resume"])
    kw = shutil.which("kwriteconfig5") or shutil.which("kwriteconfig6")
    if kw:
        _run([kw, "--file", "kwinrc", "--group", "Compositing",
              "--key", "WindowsBlockCompositing", "true"])
    _run(["qdbus", "org.kde.KWin", "/KWin", "reconfigure"])
    return True


def _pid_tree(pid, depth=3):
    """PID + потомки (wine → wineserver → game.exe), без зацикливания."""
    seen, stack = {pid}, [(pid, 0)]
    while stack:
        p, d = stack.pop()
        if d >= depth or not shutil.which("pgrep"):
            continue
        rc, out = _run(["pgrep", "-P", str(p)], timeout=5)
        if rc != 0:
            continue
        for tok in out.split():
            try:
                c = int(tok)
            except ValueError:
                continue
            if c not in seen:
                seen.add(c)
                stack.append((c, d + 1))
    return sorted(seen)


def compositor_block_window(pid):
    """Точечная блокировка композитинга для окон PID-дерева (без попапа)."""
    if not (shutil.which("xprop") and shutil.which("xdotool")):
        return 0
    n = 0
    for p in _pid_tree(pid):
        rc, out = _run(["xdotool", "search", "--pid", str(p)], timeout=8)
        if rc != 0:
            continue
        for wid in out.split():
            if not wid.isdigit():
                continue
            rc2, _ = _run(["xprop", "-id", wid, "-f",
                           "_KDE_NET_WM_BLOCK_COMPOSITING", "32c", "-set",
                           "_KDE_NET_WM_BLOCK_COMPOSITING", "1"], timeout=8)
            if rc2 == 0:
                n += 1
    return n


def start_compositor_blocker(proc, seconds=30):
    """Фоновый цикл до 30 с: окно игры появляется не сразу после старта."""
    if os.environ.get("XDG_SESSION_TYPE", "x11") == "wayland":
        return None
    if not _kwin_running():
        return None

    def _loop():
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                if proc.poll() is not None:
                    return
                if compositor_block_window(proc.pid) > 0:
                    return
            except Exception as e:
                debug.dbg_exc(e, "smooth/blocker")
                return
            time.sleep(1.0)

    t = threading.Thread(target=_loop, daemon=True, name="kwin-block")
    t.start()
    return t


_comp_state = {"kind": "", "depth": 0}


def pre_launch():
    """Готовит композитор к игре; счётчик — чтобы несколько игр не мешали.

    KDE: БЕЗ глобального отключения (попап KWin) — compositor_prepare +
    точечная блокировка окном. MATE/XFCE: обратимое отключение, как раньше.
    """
    try:
        if _comp_state["depth"] == 0:
            kind = detect_compositor()
            if kind == "kde" or (not kind and _kwin_running()):
                compositor_prepare()
                _comp_state["kind"] = "kde"
                debug.dbg("KWin: композитор не гасится глобально — блокировка окном игры")
            elif kind:
                _run(_comp_cmd(kind, False))
                _comp_state["kind"] = kind
                info(f"Композитор ({kind}) отключён на время игры")
        _comp_state["depth"] += 1
    except Exception as e:
        debug.dbg_exc(e, "smooth/pre_launch")


def post_launch():
    """Возвращает композитор, когда закрылась последняя игра.

    KDE: возвращать нечего — глобально ничего не гасили. MATE/XFCE: обратно.
    """
    try:
        if _comp_state["depth"] > 0:
            _comp_state["depth"] -= 1
        if _comp_state["depth"] == 0 and _comp_state["kind"]:
            if _comp_state["kind"] != "kde":
                _run(_comp_cmd(_comp_state["kind"], True))
            _comp_state["kind"] = ""
    except Exception as e:
        debug.dbg_exc(e, "smooth/post_launch")


def _restore_compositor_atexit():
    """trap EXIT: возвращаем композитор даже при аварийном выходе лаунчера."""
    try:
        while _comp_state["depth"] > 0:
            post_launch()
    except Exception:
        pass


atexit.register(_restore_compositor_atexit)


@contextmanager
def compositor_off():
    pre_launch()
    try:
        yield _comp_state["kind"]
    finally:
        post_launch()


def raise_fd_limit():
    """esync упирается в лимит открытых файлов — поднимаем soft до hard."""
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        target = 1048576 if hard == resource.RLIM_INFINITY else min(hard, 1048576)
        if soft < target:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
        return resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    except Exception as e:
        debug.dbg_exc(e, "smooth/fd")
        return 0


def _sudo_nopasswd():
    """sudo доступен БЕЗ пароля? (не требуем root молча, без prompt)."""
    if not shutil.which("sudo"):
        return False
    rc, _ = _run(["sudo", "-n", "true"], timeout=10)
    return rc == 0


def _apply_limits_conf():
    """Однократно закрепляет лимиты через sudo без пароля (если доступен)."""
    try:
        r = subprocess.run(["sudo", "-n", "tee",
                            "/etc/security/limits.d/99-wine.conf"],
                           input="* soft nofile 1048576\n* hard nofile 1048576\n",
                           text=True, capture_output=True, timeout=30)
        return r.returncode == 0
    except Exception as e:
        debug.dbg_exc(e, "smooth/limits-conf")
        return False


def kernel_fsync():
    """futex_waitv (fsync) есть с ядра 5.16."""
    m = re.match(r"(\d+)\.(\d+)", os.uname().release)
    return bool(m) and (int(m.group(1)), int(m.group(2))) >= (5, 16)


def _is_dxvk_dll(p):
    try:
        if not p.is_file() or p.stat().st_size < 200000:
            return False
        with open(p, "rb") as f:
            return b"DXVK" in f.read(4000000)
    except Exception:
        return False


def dxvk_active(prefix, wine_bin=None):
    """DXVK реально активен: DLL на месте И (если wine доступен) реестр
    DllOverrides=native подтверждён reg query. Без wine — только файлы."""
    s32 = Path(prefix) / "drive_c" / "windows" / "system32"
    files_ok = _is_dxvk_dll(s32 / "d3d11.dll") and _is_dxvk_dll(s32 / "dxgi.dll")
    if not files_ok:
        return False
    wb = Path(wine_bin) if wine_bin else WINE_BIN
    try:
        if wb.exists() and os.access(wb, os.X_OK):
            from modules.wine import dxvk_registry_active
            return dxvk_registry_active(prefix, wb)
    except Exception as e:
        debug.dbg_exc(e, "smooth/dxvk_active")
    return files_ok


DXVK_CONF_MARKER = "# wine-installer:"
GPL_LINE = "dxvk.enableGraphicsPipelineLibrary = True\n"
# maxfps: принудительный vsync-off. 0 = не ждать развёртку монитора
# (максимум FPS, возможны разрывы кадра). syncInterval — DXGI/D3D11,
# presentInterval — D3D9. Дефолт DXVK (-1) отдаёт выбор самой игре.
VSYNC_OFF_LINES = "dxgi.syncInterval = 0\nd3d9.presentInterval = 0\n"


def maxfps_active():
    """Активен ли профиль maxfps/maxfps fsr (state.MAXFPS_MODE из settings.json)."""
    return bool(getattr(state, "MAXFPS_MODE", ""))


def dxvk_conf_text(allow_maxfps=True):
    """Содержимое нашего dxvk.conf: GPL всегда + vsync-off только в maxfps."""
    text = DXVK_CONF_MARKER + " Graphics Pipeline Library (DXVK 2.x)\n" + GPL_LINE
    if maxfps_active() and allow_maxfps:
        text += (DXVK_CONF_MARKER + " maxfps: vsync off (возможны разрывы кадра)\n"
                 + VSYNC_OFF_LINES)
    return text


def dxvk_conf_inline(allow_maxfps=True):
    """То же строкой для DXVK_CONFIG (формат «opt = val; opt = val»)."""
    opts = ["dxvk.enableGraphicsPipelineLibrary = True"]
    if maxfps_active() and allow_maxfps:
        opts += ["dxgi.syncInterval = 0", "d3d9.presentInterval = 0"]
    return "; ".join(opts)


def _ensure_dxvk_conf(allow_maxfps=True):
    """dxvk.conf: GPL (DXVK 2.x) + vsync-off в профиле maxfps. Идемпотентно.

    GPL уменьшает фризы при компиляции шейдеров. Опция игнорируется
    DXVK 1.x — дефолт не ломается. Общий файл через DXVK_CONFIG_FILE.
    Чужой (пользовательский) dxvk.conf сохраняем в dxvk.conf.bak — его
    вернёт reset_dxvk_conf() при выключении maxfps.
    """
    conf = CACHE_DIR / ("dxvk.conf" if allow_maxfps else "dxvk.safe.conf")
    text = dxvk_conf_text(allow_maxfps)
    try:
        if conf.exists():
            old = conf.read_text(encoding="utf-8")
            if old == text:
                return conf
            if not old.startswith(DXVK_CONF_MARKER):
                bak = conf.parent / (conf.name + ".bak")
                if not bak.exists():
                    shutil.copyfile(conf, bak)
        conf.parent.mkdir(parents=True, exist_ok=True)
        conf.write_text(text, encoding="utf-8")
    except Exception as e:
        debug.dbg_exc(e, "smooth/dxvk-conf-write")
    return conf


def reset_dxvk_conf():
    """maxfps выключен: dxvk.conf без vsync-off (или пользовательский из .bak)."""
    conf = CACHE_DIR / "dxvk.conf"
    bak = conf.parent / (conf.name + ".bak")
    try:
        if bak.exists():
            shutil.copyfile(bak, conf)
            bak.unlink()
            return conf
    except Exception as e:
        debug.dbg_exc(e, "smooth/dxvk-conf-restore")
    return _ensure_dxvk_conf()


_gplasync_warned = False


def _warn_gplasync_once():
    global _gplasync_warned
    if not _gplasync_warned:
        _gplasync_warned = True
        warn("DXVK async (gplasync): возможны графические артефакты/поп-ин "
             "шейдеров; работает только на async-форках DXVK")


def smooth_env(use_dxvk=True, exe_path=None, hud="", allow_maxfps=True):
    """Единый набор оптимизаций для ЛЮБОЙ Wine-игры."""
    env = get_wine_env(use_dxvk=use_dxvk, exe_path=exe_path)
    raise_fd_limit()
    try:
        vk_env, _facts = vulkan_probe.vulkan_env_prepare()
        for k, v in vk_env.items():
            if k in ("LD_LIBRARY_PATH", "PATH"):
                env[k] = v
            else:
                env.setdefault(k, v)
    except Exception as e:
        debug.dbg_exc(e, "smooth/vulkan-env")
    env.setdefault("WINEDEBUG", "-all")
    if maxfps_active() and allow_maxfps:
        # fixme-спам Wine реально ест FPS: в maxfps глушим принудительно,
        # даже если WINEDEBUG задан в окружении пользователя.
        env["WINEDEBUG"] = "-all"
        # OpenGL-путь (wined3d/нативный OpenGL): тоже не ждать развёртку.
        env["vblank_mode"] = "0"            # Mesa
        env["__GL_SYNC_TO_VBLANK"] = "0"    # NVIDIA
    env["WINEESYNC"] = "1"
    if kernel_fsync():
        env["WINEFSYNC"] = "1"
    drivers = {d for d, _ in detect_gpus()}
    if "nvidia" in drivers:
        env["__GL_THREADED_OPTIMIZATIONS"] = "1"
        env["__GL_SHADER_DISK_CACHE"] = "1"
        env["__GL_SHADER_DISK_CACHE_PATH"] = str(CACHE_DIR / "nvidia")
        env.setdefault("__GL_MaxFramesAllowed", "1")
    if drivers & {"amdgpu", "radeon", "i915", "xe"}:
        env.setdefault("mesa_glthread", "true")
    # Постоянный per-game кэш шейдеров DXVK: второй запуск той же игры читает
    # свой кэш (без фризов), разные игры не перетирают кэш друг друга.
    if exe_path is not None:
        _stem = re.sub(r"[^\w\-]", "_", Path(exe_path).stem)[:40]
        _digest = hashlib.sha1(str(Path(exe_path).resolve()).encode("utf-8")).hexdigest()[:8]
        _dxvk_cache = CACHE_DIR / "dxvk" / f"{_stem}-{_digest}"
    else:
        _dxvk_cache = CACHE_DIR / "dxvk"
    env["DXVK_STATE_CACHE_PATH"] = str(_dxvk_cache)
    env.setdefault("DXVK_LOG_LEVEL", "warn")
    if hud:
        env["DXVK_HUD"] = hud
    for sub in ("nvidia", "dxvk"):
        try:
            (CACHE_DIR / sub).mkdir(parents=True, exist_ok=True)
        except Exception as e:
            debug.dbg_exc(e, "smooth/cache")
    try:
        _dxvk_cache.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        debug.dbg_exc(e, "smooth/cache-pergame")
    # --- Антифриз: GPL + кэш шейдеров + LAA (этап 3) ---
    if use_dxvk:
        env["DXVK_STATE_CACHE"] = "1"
        try:
            conf = _ensure_dxvk_conf(allow_maxfps)
            env["DXVK_CONFIG_FILE"] = str(conf)
            env.setdefault("DXVK_CONFIG", dxvk_conf_inline(allow_maxfps))
        except Exception as e:
            debug.dbg_exc(e, "smooth/dxvk-conf")
        if getattr(state, "USE_DXVK_GPLASYNC", False) and allow_maxfps:
            env["DXVK_ASYNC"] = "1"
            _warn_gplasync_once()
    # LAA для 32-битных exe: старые игры упираются в 2 ГБ адресного пространства.
    if exe_path is not None:
        try:
            from modules import d3d_detect
            if d3d_detect.detect(exe_path).get("bits") == 32:
                env["WINE_LARGE_ADDRESS_AWARE"] = "1"
        except Exception as e:
            debug.dbg_exc(e, "smooth/laa")
    return env


def collect(exe_path=None):
    prefix = Path(get_wine_env(exe_path=exe_path)["WINEPREFIX"])
    try:
        vk_env, vk_facts = vulkan_probe.vulkan_env_prepare()
        probe = vulkan_probe.vulkan_probe(vk_env)
    except Exception as e:
        debug.dbg_exc(e, "smooth/collect-vulkan")
        vk_facts, probe = {}, {}
    vk_ver = vulkan_api_version() or vulkan_probe.probe_best_api(probe)
    vk_ok = bool(probe.get("ok")) if probe.get("loader") else False
    soft = software_vulkan() or bool(vulkan_probe.software_vulkan_names(probe))
    try:
        fd_hard = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    except Exception:
        fd_hard = 0
    return {
        "prefix": prefix, "gpus": detect_gpus(), "vulkan": vk_ok,
        "vk_ver": vk_ver, "soft_vk": soft,
        "dxvk_dir": DXVK_DIR.exists(), "dxvk_active": dxvk_active(prefix, WINE_BIN),
        "fsync": kernel_fsync(), "kernel": os.uname().release,
        "comp": detect_compositor(), "fd": raise_fd_limit(),
        "vk_probe": probe, "vk_facts": vk_facts, "fd_hard": fd_hard,
        "esync": True,
    }


def _yn(v):
    """Булево в человекочитаемое да/нет (никаких питоновских True/False)."""
    return "да" if v else "нет"


def print_report(st):
    print(f"{BOLD}=== ПЛАВНОСТЬ: ДИАГНОСТИКА (для всех игр) ==={RESET}")
    info(f"Ядро:        {st['kernel']} | esync: да | fsync: {_yn(st['fsync'])}")
    info(f"GPU:         {', '.join(d + ' — ' + n for d, n in st['gpus']) or 'не определён'}")
    vv = ".".join(map(str, st["vk_ver"])) if st.get("vk_ver") else "неизвестна"
    probe = st.get("vk_probe") or {}
    gpus = probe.get("gpus") or []
    vk_line = f"Vulkan:      {_yn(st['vulkan'])} (API {vv})"
    if gpus:
        vk_line += " — " + ", ".join(g["name"] for g in gpus)
    info(vk_line)
    if probe.get("error") and not probe.get("ok"):
        warn(f"Vulkan probe: {probe['error']}")
    info(f"DXVK:        файлы {_yn(st['dxvk_dir'])}, в префиксе "
         f"{'активен' if st['dxvk_active'] else 'НЕ активен'}")
    info(f"Композитор:  {st['comp'] or 'нет'} | лимит файлов: {st['fd']}")
    info(f"Префикс:     {st['prefix']}")
    if any(d == "nouveau" for d, _ in st["gpus"]):
        warn("nouveau: для NVIDIA нужен проприетарный драйвер (root) — иначе плавности не будет")
    if st["soft_vk"]:
        warn("Софтверный Vulkan (llvmpipe) — рендер на CPU, главная причина лагов")
    if not st["dxvk_active"]:
        warn("DXVK не активен: D3D идёт через OpenGL (wined3d) — медленно в разы")
        hint("Запусти: smooth fix, затем перезапусти игру")
    if st["vk_ver"] and st["vk_ver"] < (1, 1):
        err("Vulkan < 1.1 — DXVK невозможен ни в какой ветке")


def cmd_game_doctor(arg=""):
    st = collect()
    print_report(st)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        report = LOG_DIR / "game-doctor.txt"
        lines = []
        for k, v in st.items():
            if k in ("vk_probe", "vk_facts"):
                continue
            if isinstance(v, bool):
                v = 1 if v else 0      # нормализация булевых в 0/1
            lines.append(f"{k}: {v}")
        lines.append("")
        lines.append("=== ФАКТЫ (вывод команд) ===")
        lines += vulkan_probe.format_probe(st.get("vk_probe") or {})
        vf = st.get("vk_facts") or {}
        for key in ("loader", "icd", "kernel_driver", "admin_cmd"):
            if vf.get(key):
                lines.append(f"{key}: {vf[key]}")
        for note in vf.get("notes", []):
            lines.append(f"note: {note}")
        try:
            if WINE_BIN.exists() and os.access(WINE_BIN, os.X_OK):
                from modules.wine import _wine_reg_env
                r = subprocess.run([str(WINE_BIN), "reg", "query",
                                    r"HKCU\Software\Wine\DllOverrides"],
                                   env=_wine_reg_env(st["prefix"]),
                                   capture_output=True, text=True, timeout=60)
                lines.append(r"$ wine reg query HKCU\Software\Wine\DllOverrides "
                             f"(rc={r.returncode})")
                lines += ((r.stdout or "") + (r.stderr or "")).splitlines()
            else:
                lines.append("wine reg query: wine-бинарь отсутствует")
        except Exception as e:
            lines.append(f"wine reg query: {e}")
        try:
            soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
            lines.append(f"ulimit -n: soft={soft} hard={hard}")
            if hard != resource.RLIM_INFINITY and hard < 524288:
                lines.append("лимит ниже 524288: выше hard — только админ "
                             "(/etc/security/limits.d/99-wine.conf)")
        except Exception as e:
            lines.append(f"ulimit: {e}")
        lines.append(f"esync: WINEESYNC=1 при запуске; fsync: {_yn(st['fsync'])} "
                     f"(ядро {st['kernel']})")
        report.write_text("\n".join(lines), encoding="utf-8")
        hint(f"Отчёт: {report}")
    except Exception as e:
        debug.dbg_exc(e, "smooth/report")
    return True


def cmd_smooth(arg=""):
    """smooth — диагностика; smooth fix — DXVK; smooth <exe> — запуск игры."""
    arg = (arg or "").strip()
    if arg and arg not in ("fix", "doctor"):
        from modules.launcher import launch
        p = Path(arg).expanduser()
        if not p.is_file():
            err(f"Не найден файл: {p}")
            return False
        launch(p)
        return True
    st = collect()
    print_report(st)
    if arg == "fix":
        try:
            from modules.wine import install_dxvk_to_wine
            install_dxvk_to_wine()
            ok("DXVK установлен/обновлён — перезапусти игру")
        except Exception as e:
            debug.dbg_exc(e, "smooth/fix")
            err(f"Не удалось поставить DXVK: {e}")
    else:
        hint("smooth fix — поставить DXVK; smooth <путь к игре> — запуск с оптимизациями")
    return True


def _dxvk_wrong_branch():
    """Стоит ли DXVK «не той» ветки под текущий Vulkan.

    Ветка 1.x (legacy, 1.10.3) поставляется со setup_dxvk.sh; в 2.x этот
    скрипт удалён — по его наличию и отличаем ветки без чтения версий DLL.
    None — DXVK не установлен; True — ветка не подходит; False — подходит.
    """
    if not (DXVK_DIR.exists() and (DXVK_DIR / "x64").exists()):
        return None
    from modules.prefix import dxvk_legacy_needed
    has_script = (DXVK_DIR / "setup_dxvk.sh").exists()
    if dxvk_legacy_needed():
        return not has_script
    api = vulkan_api_version()
    if api is not None and api >= (1, 3):
        return has_script
    return False


def cmd_fps(arg=""):
    """Утилита: диагностика + DXVK под Vulkan + GameMode + HUD + лимиты (идемпотентно).

    В UI команда fps — синоним maxfps (toggle-профиль); функция оставлена
    как утилита/API (используется тестами).

    Последовательно: диагностика, DXVK под версию Vulkan (та же логика,
    что smooth fix/запуск игры), GameMode в настройках (если доступен),
    DXVK HUD (fps), подъём лимита файлов. Без падений при отсутствии утилит.
    """
    from modules import gamemode as gm
    from modules import wine as wine_mod
    from modules import prefix as prefix_mod
    from modules.settings import load_settings, save_settings, apply_settings

    st = collect()
    print_report(st)
    done, blockers = ["диагностика"], []

    # 1) DXVK под версию Vulkan — переиспользуем логику проекта, не дублируем.
    try:
        if st["vk_ver"] and st["vk_ver"] < (1, 1):
            blockers.append("Vulkan < 1.1 — DXVK невозможен, обнови драйвер/Mesa")
        else:
            if _dxvk_wrong_branch():
                info("DXVK не той ветки под твой Vulkan — переустанавливаю")
                shutil.rmtree(DXVK_DIR, ignore_errors=True)
                try:
                    (st["prefix"] / ".dxvk_installed").unlink(missing_ok=True)
                except OSError:
                    pass
            if wine_mod.download_dxvk():
                s32 = st["prefix"] / "drive_c" / "windows" / "system32"
                ready = s32.exists()
                if not ready and WINE_BIN.exists():
                    ready = prefix_mod.ensure_prefix()
                if ready and wine_mod.install_dxvk_to_wine():
                    if collect().get("dxvk_active"):
                        done.append("DXVK установлен/обновлён под твой Vulkan")
                    else:
                        blockers.append("DXVK скопирован, но НЕ активирован в реестре "
                                        "префикса — см. game-doctor")
                elif not ready:
                    blockers.append("префикс не готов — DXVK встанет при первом запуске игры")
                else:
                    blockers.append("DXVK не скопировался в префикс")
            else:
                blockers.append("DXVK не скачался (сеть) — повтори fps позже")
    except Exception as e:
        debug.dbg_exc(e, "smooth/fps-dxvk")
        blockers.append("DXVK: ошибка установки (подробности в debug.log)")

    # 2) GameMode — включаем в настройках, если доступен.
    settings = load_settings()
    changed = False
    try:
        if gm.gamemode_available():
            if not settings.get("use_gamemode", False):
                settings["use_gamemode"] = True
                changed = True
            done.append("GameMode включён")
        else:
            hint("GameMode недоступен — пропускаю (пакет gamemode или flatpak com.feralinteractive.GameMode)")
    except Exception as e:
        debug.dbg_exc(e, "smooth/fps-gamemode")

    # 3) DXVK HUD (fps) — счётчик кадров в углу экрана.
    if not settings.get("use_dxvk_hud", False):
        settings["use_dxvk_hud"] = True
        changed = True
    done.append("DXVK HUD (fps) включён")
    if changed:
        save_settings(settings)
    apply_settings()

    # 4) Лимит открытых файлов (esync упирается в него).
    fd = raise_fd_limit()
    if fd:
        done.append(f"лимит файлов поднят до {fd}")
    try:
        _soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if hard != resource.RLIM_INFINITY and hard < 524288:
            if _sudo_nopasswd() and _apply_limits_conf():
                done.append("лимиты закреплены в /etc/security/limits.d/99-wine.conf")
            else:
                blockers.append(f"лимит файлов ограничен hard={hard}; выше — только "
                                "админ: /etc/security/limits.d/99-wine.conf")
    except Exception as e:
        debug.dbg_exc(e, "smooth/fps-limits")

    # Что мешает — по диагностике (драйвер/софтверный Vulkan).
    if any(d == "nouveau" for d, _ in st["gpus"]):
        blockers.append("nouveau — нужен проприетарный драйвер NVIDIA (установка требует root)")
    if st["soft_vk"]:
        blockers.append("llvmpipe — Vulkan считается на CPU, нужен драйвер GPU (mesa-vulkan-drivers/nvidia)")
    if not st["vulkan"]:
        blockers.append("Vulkan не работает — DXVK не активируется")

    print()
    ok("Сделано: " + "; ".join(done) + "; esync/fsync включатся при запуске")
    if blockers:
        warn("Мешает: " + "; ".join(blockers))
    else:
        ok("Мешает: ничего критичного не найдено")
    hint("Запускай игру как обычно — оптимизации применятся сами")
    return True


def governor_hint():
    """Подсказка про CPU governor. Смена требует root — лаунчер сам НЕ меняет,
    только советует админ-команду. None если governor уже performance или
    cpufreq недоступен (виртуалка/нет драйвера)."""
    from pathlib import Path
    try:
        cur = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor").read_text(
            encoding="utf-8").strip()
    except OSError:
        return None
    if cur == "performance":
        return None
    return (f"CPU governor сейчас «{cur}». Для максимума FPS админ может: "
            "sudo cpupower frequency-set -g performance (нужен root — лаунчер сам не меняет)")
