"""Wine AppImage, DXVK, runexe."""
import os
import re
import shutil
import subprocess
from pathlib import Path
from modules import debug
from modules.colors import ok, info, warn, CYAN, RESET
from modules.config import (
    WINE_DIR, WINE_BIN, RUNEXE, DXVK_DIR, DXVK_VERSIONS, DXVK_OVERRIDES,
    WINE_MIRRORS, WINE_PREFIX, make_dxvk_mirrors, DXVK_LEGACY_VERSION,
)
from modules import net
from modules.download import download_file


def download_wine():
    success = download_file(WINE_MIRRORS, WINE_BIN, "Wine (AppImage)", min_size_mb=50)
    if success:
        WINE_BIN.chmod(0o755)
        ok("Wine скачан")
    return success


def create_runexe():
    content = (
        f'#!/bin/bash\n'
        f'export WINEPREFIX="{WINE_PREFIX}"\n'
        f'export WINEDLLOVERRIDES="{DXVK_OVERRIDES}"\n'
        f'exec "{WINE_BIN}" "$@"\n'
    )
    RUNEXE.write_text(content, encoding="utf-8")
    RUNEXE.chmod(0o755)
    ok("Создан runexe")


def download_dxvk(silent=False):
    if DXVK_DIR.exists() and (DXVK_DIR / "x64").exists():
        return True
    if not silent:
        info("Скачиваю DXVK...\n")
    dxvk_archive = WINE_DIR / "dxvk.tar.gz"
    success = False
    versions = list(DXVK_VERSIONS)
    # Vulkan < 1.3 (старый Mesa): DXVK 2.x упадёт на vkCreateInstance —
    # сначала пробуем совместимую ветку 1.10.3 (Vulkan 1.1).
    from modules import prefix
    api = prefix.vulkan_api_version()
    if api is not None and api < (1, 1):
        if not silent:
            warn(f"Vulkan {api[0]}.{api[1]} слишком стар для DXVK (нужен ≥ 1.1) — "
                 "пропускаю DXVK, игра пойдёт через wined3d/OpenGL")
        return False
    if prefix.dxvk_legacy_needed():
        versions.insert(0, DXVK_LEGACY_VERSION)
        if not silent:
            v = prefix.vulkan_api_version()
            info(f"Vulkan {v[0]}.{v[1]} — пробую DXVK {DXVK_LEGACY_VERSION} (совместим со старым Mesa)")
    for version in versions:
        if not silent:
            info(f"{CYAN}Пробую {version}{RESET}")
        mirrors = make_dxvk_mirrors(version)
        if download_file(mirrors, dxvk_archive, f"DXVK {version}", min_size_mb=5, silent=silent):
            success = True
            break
        # Недокачанный архив одной версии нельзя «докачивать» по Range из
        # ДРУГОЙ версии (файл dxvk.tar.gz общий) — получился бы битый гибрид.
        try:
            dxvk_archive.unlink(missing_ok=True)
        except OSError:
            pass
    if not success:
        return False
    try:
        net.safe_extract_tar(dxvk_archive, WINE_DIR)
        want = f"dxvk-{version.lstrip('v')}"
        dirs = [d for d in WINE_DIR.iterdir()
                if d.is_dir() and d.name.startswith("dxvk-") and d.name != "dxvk"]
        # Сначала точное совпадение с версией архива: leftover от прошлой
        # неудачной попытки не должен перетереть свежую распаковку.
        dirs.sort(key=lambda d: (d.name != want, d.name))
        for d in dirs:
            if DXVK_DIR.exists():
                shutil.rmtree(DXVK_DIR)
            d.rename(DXVK_DIR)
            break
        try:
            dxvk_archive.unlink()
        except Exception as e:
            debug.dbg_exc(e, "wine")
        return True
    except Exception as e:
        debug.dbg_exc(e, "download_dxvk/extract")
        # Битый архив не оставляем: иначе следующий запуск сочтёт его
        # «уже скачанным» (gzip-магия на месте) и снова упадёт на распаковке.
        try:
            dxvk_archive.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _dxvk_branch_tag():
    """Метка ветки установленного DXVK: legacy (есть setup_dxvk.sh) / modern."""
    return "legacy" if (DXVK_DIR / "setup_dxvk.sh").exists() else "modern"


def reset_dxvk_markers():
    """Сбрасывает маркеры .dxvk_installed во всех префиксах (смена ветки)."""
    from modules.config import PREFIXES_DIR, DEFAULT_PREFIX
    try:
        prefs = [DEFAULT_PREFIX, *PREFIXES_DIR.glob("*")]
    except OSError:
        prefs = [DEFAULT_PREFIX]
    for pref in prefs:
        try:
            (pref / ".dxvk_installed").unlink(missing_ok=True)
        except OSError:
            pass


# ─────────────────────────────────────────────────────────────────────
#  Активация DXVK в реестре ЛЮБОГО префикса + честная проверка
#  (одних файлов DLL недостаточно: без DllOverrides игра грузит builtin)
# ─────────────────────────────────────────────────────────────────────

def _wine_reg_env(prefix):
    env = os.environ.copy()
    env["WINEPREFIX"] = str(prefix)
    env["WINEDEBUG"] = "-all"
    env.pop("WINEDLLOVERRIDES", None)
    return env


def dxvk_registry_active(prefix, wine_bin=None):
    """Факт: в реестре префикса d3d11/dxgi = native (reg query, не файлы)."""
    wb = Path(wine_bin) if wine_bin else WINE_BIN
    try:
        if not (wb.exists() and os.access(wb, os.X_OK)):
            return False
        r = subprocess.run([str(wb), "reg", "query",
                            r"HKCU\Software\Wine\DllOverrides"],
                           env=_wine_reg_env(prefix), capture_output=True,
                           text=True, timeout=60)
    except Exception as e:
        debug.dbg_exc(e, "wine/dxvk_registry_active")
        return False
    if r.returncode != 0:
        return False
    text = ((r.stdout or "") + (r.stderr or "")).replace('"', '')
    return all(re.search(rf"^\s*{dll}\s+REG_SZ\s+(native|n)\b",
                         text, re.M | re.I) for dll in ("d3d11", "dxgi"))


def _dxvk_registry_activate(prefix, wine_bin=None):
    """Прописывает DllOverrides=native для d3d11/dxgi/d3d10core/d3d9.

    Без wine-бинаря (ещё не скачан) — True: оверрайды придут через
    WINEDLLOVERRIDES при запуске. С wine — проверяет результат reg query.
    """
    wb = Path(wine_bin) if wine_bin else WINE_BIN
    if not (wb.exists() and os.access(wb, os.X_OK)):
        return True
    env = _wine_reg_env(prefix)
    for dll in ("d3d11", "dxgi", "d3d10core", "d3d9"):
        try:
            r = subprocess.run([str(wb), "reg", "add",
                                r"HKCU\Software\Wine\DllOverrides",
                                "/v", dll, "/t", "REG_SZ", "/d", "native", "/f"],
                               env=env, capture_output=True, text=True, timeout=90)
            if r.returncode != 0:
                debug.dbg(f"reg add {dll}: rc={r.returncode} "
                          f"{(r.stderr or r.stdout or '')[:200]}", level="WARN")
        except Exception as e:
            debug.dbg_exc(e, f"wine/reg-add-{dll}")
    return dxvk_registry_active(prefix, wb)


def _dxvk_ensure_registry(prefix):
    """Идемпотентно: реестр уже активен -> True; иначе дописываем."""
    wb = WINE_BIN
    if not (wb.exists() and os.access(wb, os.X_OK)):
        return True
    if dxvk_registry_active(prefix, wb):
        return True
    return _dxvk_registry_activate(prefix, wb)


def install_dxvk_to_wine(exe_path=None):
    """Ставит DXVK DLL в префикс.

    exe_path=None        → дефолтный префикс (WINE_PREFIX).
    exe_path=<Path>      → per-game «бутылка» (при USE_PER_GAME_PREFIX=True).
    """
    from modules.prefix import get_prefix_path
    prefix = get_prefix_path(exe_path)
    system32 = prefix / "drive_c" / "windows" / "system32"
    syswow64 = prefix / "drive_c" / "windows" / "syswow64"
    if not system32.exists() or not DXVK_DIR.exists():
        return False
    marker = prefix / ".dxvk_installed"
    want_marker = f"{DXVK_DIR}:{_dxvk_branch_tag()}"
    if marker.exists():
        try:
            if marker.read_text(encoding="utf-8").strip() == want_marker:
                # Маркер есть, но реестр мог быть сброшен (reset/новая бутылка):
                # честная проверка + идемпотентная доактивация.
                if _dxvk_ensure_registry(prefix):
                    return True
        except Exception as e:
            debug.dbg_exc(e, "wine")
    try:
        is_64bit = syswow64.exists()
        x64 = DXVK_DIR / "x64"
        x32 = DXVK_DIR / "x32"
        if is_64bit:
            if x64.exists():
                for dll in x64.glob("*.dll"):
                    shutil.copy2(dll, system32 / dll.name)
            if x32.exists():
                for dll in x32.glob("*.dll"):
                    shutil.copy2(dll, syswow64 / dll.name)
        else:
            if x32.exists():
                for dll in x32.glob("*.dll"):
                    shutil.copy2(dll, system32 / dll.name)
    except Exception as e:
        debug.dbg_exc(e, "install_dxvk_to_wine")
        return False
    # Файлы скопированы — активируем в реестре и ПРОВЕРЯЕМ (честный отчёт).
    if not _dxvk_ensure_registry(prefix):
        debug.dbg("install_dxvk_to_wine: DLL на месте, но DllOverrides не "
                  "подтверждены reg query", level="WARN")
        return False
    try:
        marker.write_text(want_marker, encoding="utf-8")
    except Exception as e:
        debug.dbg_exc(e, "wine")
    return True


def cmd_dxvk(arg=""):
    """dxvk — переустановка; dxvk legacy|modern|auto — выбор ветки под Vulkan."""
    from modules.colors import MAGENTA
    from modules.prefix import ensure_prefix
    from modules.settings import load_settings, save_settings
    arg = (arg or "").strip().lower()
    if arg in ("legacy", "легаси", "modern", "модерн", "auto", "авто"):
        val = {"legacy": True, "легаси": True, "modern": False, "модерн": False}.get(arg, "auto")
        s = load_settings()
        s["dxvk_legacy"] = val
        save_settings(s)
        label = "legacy 1.10.3" if val is True else ("modern 2.x" if val is False else "авто (по Vulkan)")
        ok(f"Ветка DXVK: {label}")
        shutil.rmtree(DXVK_DIR, ignore_errors=True)
        reset_dxvk_markers()
        if download_dxvk():
            if ensure_prefix():
                install_dxvk_to_wine()
                ok("DXVK переустановлен — перезапусти игру")
        else:
            warn("DXVK не скачался (сеть) — повтори позже")
        return
    if DXVK_DIR.exists():
        try:
            answer = input(f"{MAGENTA}Переустановить DXVK? [y/N]: {RESET}").strip().lower()
        except (KeyboardInterrupt, EOFError):
            return
        if answer not in ("y", "yes", "д", "да"):
            return
        shutil.rmtree(DXVK_DIR, ignore_errors=True)
        reset_dxvk_markers()
    if download_dxvk():
        if ensure_prefix():
            install_dxvk_to_wine()


def cmd_update():
    from modules.colors import MAGENTA
    info("Обновление Wine/DXVK")
    try:
        answer = input(f"{MAGENTA}Перекачать? [y/N]: {RESET}").strip().lower()
    except (KeyboardInterrupt, EOFError):
        return
    if answer not in ("y", "yes", "д", "да"):
        return
    if WINE_BIN.exists():
        try:
            WINE_BIN.unlink()
        except Exception as e:
            debug.dbg_exc(e, "wine")
    if download_wine():
        ok("Wine обновлён")
    if DXVK_DIR.exists():
        shutil.rmtree(DXVK_DIR, ignore_errors=True)
    if download_dxvk():
        marker = WINE_PREFIX / ".dxvk_installed"
        if marker.exists():
            marker.unlink()
        install_dxvk_to_wine()
        ok("DXVK обновлён")
    create_runexe()
