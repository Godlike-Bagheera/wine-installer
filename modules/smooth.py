"""Универсальная плавность для ВСЕХ Wine-игр (не только Minecraft/MK).

Причины тормозов у любой Windows-игры под Wine одни и те же:
DXVK не активен (D3D -> OpenGL/wined3d), софтверный Vulkan (llvmpipe),
нет esync/fsync, низкий лимит файлов, композитор рабочего стола,
холодный кэш шейдеров. Модуль чинит их одинаково для всех игр.

База — prefix.get_wine_env (DXVK overrides/HUD/MangoHud), сверху —
оптимизации, которые раньше не применялись вообще.
"""
import os
import re
import shutil
import subprocess
import resource
from contextlib import contextmanager
from pathlib import Path

from modules import debug
from modules.colors import ok, info, warn, err, hint, BOLD, RESET
from modules.config import HOME, LOG_DIR, DXVK_DIR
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
    if kind == "kde":
        return ["qdbus", "org.kde.KWin", "/Compositor",
                "org.kde.kwin.Compositing.resume" if on else "org.kde.kwin.Compositing.suspend"]
    return []


_comp_state = {"kind": "", "depth": 0}


def pre_launch():
    """Гасит композитор на время игры; счётчик — чтобы несколько игр не мешали."""
    try:
        if _comp_state["depth"] == 0:
            kind = detect_compositor()
            if kind:
                _run(_comp_cmd(kind, False))
                _comp_state["kind"] = kind
                info(f"Композитор ({kind}) отключён на время игры")
        _comp_state["depth"] += 1
    except Exception as e:
        debug.dbg_exc(e, "smooth/pre_launch")


def post_launch():
    """Возвращает композитор, когда закрылась последняя игра."""
    try:
        if _comp_state["depth"] > 0:
            _comp_state["depth"] -= 1
        if _comp_state["depth"] == 0 and _comp_state["kind"]:
            _run(_comp_cmd(_comp_state["kind"], True))
            _comp_state["kind"] = ""
    except Exception as e:
        debug.dbg_exc(e, "smooth/post_launch")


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


def dxvk_active(prefix):
    s32 = Path(prefix) / "drive_c" / "windows" / "system32"
    return _is_dxvk_dll(s32 / "d3d11.dll") and _is_dxvk_dll(s32 / "dxgi.dll")


def smooth_env(use_dxvk=True, exe_path=None, hud=""):
    """Единый набор оптимизаций для ЛЮБОЙ Wine-игры."""
    env = get_wine_env(use_dxvk=use_dxvk, exe_path=exe_path)
    raise_fd_limit()
    env.setdefault("WINEDEBUG", "-all")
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
    env["DXVK_STATE_CACHE_PATH"] = str(CACHE_DIR / "dxvk")
    env.setdefault("DXVK_LOG_LEVEL", "warn")
    if hud:
        env["DXVK_HUD"] = hud
    for sub in ("nvidia", "dxvk"):
        try:
            (CACHE_DIR / sub).mkdir(parents=True, exist_ok=True)
        except Exception as e:
            debug.dbg_exc(e, "smooth/cache")
    return env


def collect(exe_path=None):
    prefix = Path(get_wine_env(exe_path=exe_path)["WINEPREFIX"])
    return {
        "prefix": prefix, "gpus": detect_gpus(), "vulkan": vulkan_ok(),
        "vk_ver": vulkan_api_version(), "soft_vk": software_vulkan(),
        "dxvk_dir": DXVK_DIR.exists(), "dxvk_active": dxvk_active(prefix),
        "fsync": kernel_fsync(), "kernel": os.uname().release,
        "comp": detect_compositor(), "fd": raise_fd_limit(),
    }


def print_report(st):
    print(f"{BOLD}=== ПЛАВНОСТЬ: ДИАГНОСТИКА (для всех игр) ==={RESET}")
    info(f"Ядро:        {st['kernel']} | esync: да | fsync: {'да' if st['fsync'] else 'нет'}")
    info(f"GPU:         {', '.join(d + ' — ' + n for d, n in st['gpus']) or 'не определён'}")
    vv = ".".join(map(str, st["vk_ver"])) if st["vk_ver"] else "неизвестна"
    info(f"Vulkan:      {'есть' if st['vulkan'] else 'нет'} (API {vv})")
    info(f"DXVK:        файлы {st['dxvk_dir']}, в префиксе "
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
        report.write_text("\n".join(f"{k}: {v}" for k, v in st.items()), encoding="utf-8")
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
