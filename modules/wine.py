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
    VKD3D_DIR, VKD3D_VERSION, make_vkd3d_mirrors,
)
from modules import net
from modules.download import download_file


def download_wine():
    from modules.config import sha256_for
    from modules.download import github_asset_sha256
    url = WINE_MIRRORS[0][1]
    sha = sha256_for(url) or github_asset_sha256(url)
    success = download_file(WINE_MIRRORS, WINE_BIN, "Wine (AppImage)", min_size_mb=50, sha256=sha)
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


def download_dxvk(silent=False, legacy=None):
    """legacy=True — per-game ветка 1.10.3 в отдельный кэш DXVK_LEGACY_DIR.

    Глобальную ветку (DXVK_DIR + настройку dxvk_legacy) не трогает: DLL
    ставятся в префикс конкретной игры, остальные игры живут как жили.
    """
    from modules.config import DXVK_LEGACY_DIR
    target = DXVK_LEGACY_DIR if legacy is True else DXVK_DIR
    if target.exists() and (target / "x64").exists():
        return True
    if not silent:
        info("Скачиваю DXVK...\n")
    # Отдельный архив: недокачанный архив ДРУГОЙ ветки нельзя «докачивать»
    # по Range — получился бы битый гибрид (та же ловушка, что и с версиями).
    dxvk_archive = WINE_DIR / ("dxvk-legacy.tar.gz" if legacy is True else "dxvk.tar.gz")
    success = False
    versions = [DXVK_LEGACY_VERSION] if legacy is True else list(DXVK_VERSIONS)
    # Vulkan < 1.3 (старый Mesa): DXVK 2.x упадёт на vkCreateInstance —
    # сначала пробуем совместимую ветку 1.10.3 (Vulkan 1.1).
    from modules import prefix
    # Vulkan берём из кэша (preflight/bootstrap прогревает заранее): не
    # запускаем vulkaninfo прямо перед стартом игры — детерминизм запуска.
    api = prefix.cached_vulkan_api()
    if api is not None and api < (1, 1):
        if not silent:
            warn(f"Vulkan {api[0]}.{api[1]} слишком стар для DXVK (нужен ≥ 1.1) — "
                 "пропускаю DXVK, игра пойдёт через wined3d/OpenGL")
        return False
    if legacy is True:
        if not silent:
            info(f"DXVK {DXVK_LEGACY_VERSION} (legacy) — ветка для этой игры, глобальную не меняю")
    elif prefix.dxvk_legacy_needed(api=api):
        versions.insert(0, DXVK_LEGACY_VERSION)
        if not silent and api is not None:
            info(f"Vulkan {api[0]}.{api[1]} — пробую DXVK {DXVK_LEGACY_VERSION} (совместим со старым Mesa)")
    for version in versions:
        if not silent:
            info(f"{CYAN}Пробую {version}{RESET}")
        mirrors = make_dxvk_mirrors(version)
        from modules.download import github_asset_sha256
        from modules.config import sha256_for
        sha = sha256_for(mirrors[0][1]) or github_asset_sha256(mirrors[0][1])
        # use_aria2=False: горячий путь запуска игры без subprocess (детерминизм
        # и независимость от наличия aria2c); докачка по Range + SHA-256 в urllib.
        if download_file(mirrors, dxvk_archive, f"DXVK {version}", min_size_mb=5, silent=silent, sha256=sha, use_aria2=False):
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
                if d.is_dir() and d.name.startswith("dxvk-")
                and d.name not in ("dxvk", "dxvk-legacy")]
        # Сначала точное совпадение с версией архива: leftover от прошлой
        # неудачной попытки не должен перетереть свежую распаковку.
        dirs.sort(key=lambda d: (d.name != want, d.name))
        for d in dirs:
            if target.exists():
                shutil.rmtree(target)
            d.rename(target)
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


def _dxvk_branch_tag(directory=None):
    """Метка ветки DXVK-кэша: legacy (есть setup_dxvk.sh) / modern."""
    d = Path(directory) if directory is not None else DXVK_DIR
    return "legacy" if (d / "setup_dxvk.sh").exists() else "modern"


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


def install_dxvk_to_wine(exe_path=None, legacy=False):
    """Ставит DXVK DLL в префикс.

    exe_path=None        → дефолтный префикс (WINE_PREFIX).
    exe_path=<Path>      → per-game «бутылка» (при USE_PER_GAME_PREFIX=True).
    legacy=True          → DLL из legacy-кэша (DXVK_LEGACY_DIR, 1.10.3):
                           ветка живёт В ПРЕФИКСЕ игры, другие игры не трогает.
    """
    from modules.prefix import get_prefix_path
    from modules.config import DXVK_LEGACY_DIR
    source = DXVK_LEGACY_DIR if legacy else DXVK_DIR
    prefix = get_prefix_path(exe_path)
    system32 = prefix / "drive_c" / "windows" / "system32"
    syswow64 = prefix / "drive_c" / "windows" / "syswow64"
    if not system32.exists() or not source.exists():
        return False
    marker = prefix / ".dxvk_installed"
    want_marker = f"{source}:{_dxvk_branch_tag(source)}"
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
        x64 = source / "x64"
        x32 = source / "x32"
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


# ─────────────────────────────────────────────────────────────────────
#  VKD3D-Proton (D3D12 → Vulkan): установка + активация в реестре
#  DXVK закрывает D3D9/10/11; D3D12-игры требуют VKD3D-Proton.
# ─────────────────────────────────────────────────────────────────────

def download_vkd3d(silent=False):
    """Качает VKD3D-Proton (.tar.zst новых релизов / .tar.gz старых)."""
    if VKD3D_DIR.exists() and ((VKD3D_DIR / "x64").exists()
                               or (VKD3D_DIR / "x86").exists()):
        return True
    if not silent:
        info("Скачиваю VKD3D-Proton (D3D12→Vulkan)...\n")
    archive = WINE_DIR / "vkd3d.archive"
    mirrors = make_vkd3d_mirrors(VKD3D_VERSION)
    from modules.download import github_asset_sha256
    from modules.config import sha256_for
    sha = sha256_for(mirrors[0][1]) or github_asset_sha256(mirrors[0][1])
    if not download_file(mirrors, archive, f"VKD3D-Proton {VKD3D_VERSION}",
                         min_size_mb=2, silent=silent, sha256=sha, use_aria2=False):
        return False
    try:
        net.extract_archive_auto(archive, WINE_DIR)
        want = f"vkd3d-proton-{VKD3D_VERSION.lstrip('v')}"
        dirs = [d for d in WINE_DIR.iterdir()
                if d.is_dir() and d.name.startswith("vkd3d-proton-")]
        dirs.sort(key=lambda d: (d.name != want, d.name))
        for d in dirs:
            if VKD3D_DIR.exists():
                shutil.rmtree(VKD3D_DIR)
            d.rename(VKD3D_DIR)
            break
        try:
            archive.unlink(missing_ok=True)
        except OSError:
            pass
        return (VKD3D_DIR / "x64").exists() or (VKD3D_DIR / "x86").exists()
    except Exception as e:
        debug.dbg_exc(e, "download_vkd3d/extract")
        try:
            archive.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def vkd3d_registry_active(prefix, wine_bin=None):
    """Факт: в реестре префикса d3d12/d3d12core = native (reg query)."""
    wb = Path(wine_bin) if wine_bin else WINE_BIN
    try:
        if not (wb.exists() and os.access(wb, os.X_OK)):
            return False
        r = subprocess.run([str(wb), "reg", "query",
                            r"HKCU\Software\Wine\DllOverrides"],
                           env=_wine_reg_env(prefix), capture_output=True,
                           text=True, timeout=60)
    except Exception as e:
        debug.dbg_exc(e, "wine/vkd3d_registry_active")
        return False
    if r.returncode != 0:
        return False
    text = ((r.stdout or "") + (r.stderr or "")).replace('"', '')
    return all(re.search(rf"^\s*{dll}\s+REG_SZ\s+(native|n)\b",
                         text, re.M | re.I) for dll in ("d3d12", "d3d12core"))


def _vkd3d_registry_activate(prefix, wine_bin=None):
    """DllOverrides=native для d3d12/d3d12core. Без wine — True (придёт
    через WINEDLLOVERRIDES при запуске). С wine — проверка reg query."""
    wb = Path(wine_bin) if wine_bin else WINE_BIN
    if not (wb.exists() and os.access(wb, os.X_OK)):
        return True
    env = _wine_reg_env(prefix)
    for dll in ("d3d12", "d3d12core"):
        try:
            r = subprocess.run([str(wb), "reg", "add",
                                r"HKCU\Software\Wine\DllOverrides",
                                "/v", dll, "/t", "REG_SZ", "/d", "native", "/f"],
                               env=env, capture_output=True, text=True, timeout=90)
            if r.returncode != 0:
                debug.dbg(f"reg add {dll}: rc={r.returncode} "
                          f"{(r.stderr or r.stdout or '')[:200]}", level="WARN")
        except Exception as e:
            debug.dbg_exc(e, f"wine/vkd3d-reg-add-{dll}")
    return vkd3d_registry_active(prefix, wb)


def _vkd3d_ensure_registry(prefix):
    """Идемпотентно: реестр активен -> True; иначе дописываем."""
    wb = WINE_BIN
    if not (wb.exists() and os.access(wb, os.X_OK)):
        return True
    if vkd3d_registry_active(prefix, wb):
        return True
    return _vkd3d_registry_activate(prefix, wb)


def install_vkd3d_to_wine(exe_path=None):
    """Ставит d3d12.dll/d3d12core.dll в префикс + реестр native.

    exe_path=None → дефолтный префикс; exe_path=<Path> → per-game бутылка.
    """
    from modules.prefix import get_prefix_path
    prefix = get_prefix_path(exe_path)
    system32 = prefix / "drive_c" / "windows" / "system32"
    syswow64 = prefix / "drive_c" / "windows" / "syswow64"
    if not system32.exists() or not VKD3D_DIR.exists():
        return False
    marker = prefix / ".vkd3d_installed"
    want_marker = str(VKD3D_DIR)
    if marker.exists():
        try:
            if marker.read_text(encoding="utf-8").strip() == want_marker:
                if _vkd3d_ensure_registry(prefix):
                    return True
        except Exception as e:
            debug.dbg_exc(e, "wine/vkd3d-marker")
    try:
        is_64bit = syswow64.exists()
        x64 = VKD3D_DIR / "x64"
        x86 = VKD3D_DIR / "x86"
        dll_names = ("d3d12.dll", "d3d12core.dll")
        if is_64bit:
            if x64.exists():
                for dll in dll_names:
                    src = x64 / dll
                    if src.exists():
                        shutil.copy2(src, system32 / dll)
            if x86.exists():
                for dll in dll_names:
                    src = x86 / dll
                    if src.exists():
                        shutil.copy2(src, syswow64 / dll)
        else:
            if x86.exists():
                for dll in dll_names:
                    src = x86 / dll
                    if src.exists():
                        shutil.copy2(src, system32 / dll)
    except Exception as e:
        debug.dbg_exc(e, "install_vkd3d_to_wine")
        return False
    if not _vkd3d_ensure_registry(prefix):
        debug.dbg("install_vkd3d_to_wine: DLL на месте, но DllOverrides не "
                  "подтверждены reg query", level="WARN")
        return False
    try:
        marker.write_text(want_marker, encoding="utf-8")
    except Exception as e:
        debug.dbg_exc(e, "wine/vkd3d-marker-write")
    return True


def vkd3d_active(prefix, wine_bin=None):
    """VKD3D реально активен: DLL на месте И (с wine) реестр native."""
    s32 = Path(prefix) / "drive_c" / "windows" / "system32"
    files_ok = (s32 / "d3d12.dll").exists() and (s32 / "d3d12core.dll").exists()
    if not files_ok:
        return False
    wb = Path(wine_bin) if wine_bin else WINE_BIN
    try:
        if wb.exists() and os.access(wb, os.X_OK):
            return vkd3d_registry_active(prefix, wb)
    except Exception as e:
        debug.dbg_exc(e, "wine/vkd3d_active")
    return files_ok


def cmd_vkd3d(arg=""):
    """vkd3d — установить/переустановить VKD3D-Proton (D3D12) в префикс."""
    from modules.colors import MAGENTA
    from modules.prefix import ensure_prefix
    if VKD3D_DIR.exists():
        try:
            answer = input(f"{MAGENTA}Переустановить VKD3D-Proton? [y/N]: {RESET}").strip().lower()
        except (KeyboardInterrupt, EOFError):
            return
        if answer not in ("y", "yes", "д", "да"):
            return
        shutil.rmtree(VKD3D_DIR, ignore_errors=True)
    if download_vkd3d():
        if ensure_prefix():
            if install_vkd3d_to_wine():
                ok("VKD3D-Proton установлен — D3D12-игры пойдут через Vulkan")
            else:
                warn("VKD3D скачан, но реестр не подтверждён — проверь wine")
    else:
        warn("VKD3D-Proton не скачался (сеть) — повтори позже")
