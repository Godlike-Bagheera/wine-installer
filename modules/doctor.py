# doctor — единая проверка здоровья: драйвер, Vulkan, диск, сеть, файлы + план.
# Вывод компактный: GPU / Vulkan / Диск+Сеть / Файлы одной строкой / план.
import shutil
import socket
from modules import debug
from modules.colors import ok, info, warn, BOLD, RESET


def run_doctor():
    from modules.config import (WINE_DIR, WINE_BIN, DXVK_DIR, VKD3D_DIR,
                                ARIA2C_BIN, HOME, WINE_MIRRORS, sha256_for)
    from modules import smooth, prefix, vulkan_probe, netcheck
    problems = []
    print(f"{BOLD}=== DOCTOR ==={RESET}")
    try:
        gpus = smooth.detect_gpus()
    except Exception as e:
        debug.dbg_exc(e, "doctor/gpus")
        gpus = []
    drv = prefix.nvidia_driver_version()
    if gpus:
        info("GPU: " + ", ".join(d + " — " + n for d, n in gpus)
             + (f" (драйвер {drv})" if drv else ""))
    else:
        warn("GPU: не удалось определить")
    if any(d == "nouveau" for d, _ in gpus):
        problems.append(("nouveau вместо nvidia — Vulkan/DXVK под вопросом",
                         "администратор ставит драйвер NVIDIA"))
    api, soft = None, False
    try:
        vk_env, _f = vulkan_probe.vulkan_env_prepare()
        probe = vulkan_probe.vulkan_probe(vk_env)
        api = vulkan_probe.probe_best_api(probe)
        soft = bool(vulkan_probe.software_vulkan_names(probe))
    except Exception as e:
        debug.dbg_exc(e, "doctor/vulkan")
    if api:
        tail = " → DXVK ветка 1.10.3" if api < (1, 3) else ""
        info(f"Vulkan: API {api[0]}.{api[1]}{tail}"
             + (" (llvmpipe — рендер на CPU!)" if soft else ""))
    else:
        warn("Vulkan: рабочий ICD не найден")
        problems.append(("нет Vulkan — игры пойдут через wined3d (медленнее)", "vulkan"))
    if soft:
        problems.append(("софтверный Vulkan — рендер на CPU, главная причина лагов", "vulkan"))
    disk_str = "?"
    try:
        base = WINE_DIR if WINE_DIR.exists() else HOME
        gb = shutil.disk_usage(str(base)).free / 1024 ** 3
        if gb < 2:
            disk_str = f"{gb:.1f} ГБ (мало!)"
            problems.append(("мало свободного места (< 2 ГБ)", "cleanup"))
        else:
            disk_str = f"{gb:.1f} ГБ"
    except OSError:
        pass
    net_ok = False
    try:
        socket.getaddrinfo("github.com", 443, proto=socket.IPPROTO_TCP)
        net_ok = True
    except Exception:
        pass
    if not net_ok:
        net_str = "DNS✗"
        problems.append(("мёртвый DNS / нет сети", "netcheck"))
    else:
        net_str = "OK"
        try:
            name, url, accept = netcheck._endpoints()[0]
            p_ok, dt, detail = netcheck._probe(url, timeout=8, accept=accept)
            if p_ok:
                net_str = f"OK ({dt:.1f} с)"
            else:
                net_str = "зеркала✗"
                problems.append(("зеркала недоступны (прокси?)", "netcheck"))
        except Exception as e:
            debug.dbg_exc(e, "doctor/net")
    info(f"Диск: {disk_str} | Сеть: {net_str}")
    wine_mark = "✗"
    if WINE_BIN.exists():
        bad, verified = False, False
        try:
            if WINE_BIN.stat().st_size < 50 * 1024 * 1024:
                bad = True
            elif net_ok:
                from modules.download import github_asset_sha256
                url = WINE_MIRRORS[0][1]
                want = sha256_for(url) or github_asset_sha256(url)
                if want:
                    import hashlib
                    h = hashlib.sha256()
                    with open(WINE_BIN, "rb") as f:
                        for chunk in iter(lambda: f.read(1024 * 1024), b""):
                            h.update(chunk)
                    bad = h.hexdigest() != want
                    verified = not bad
        except OSError:
            bad = True
        if bad:
            problems.append(("Wine битый — перекачать", "update"))
        else:
            wine_mark = "✓(sha)" if verified else "✓"
    else:
        problems.append(("Wine нет", "bootstrap"))
    from modules.config import DXVK_LEGACY_DIR
    dxvk_ok = ((DXVK_DIR.exists() and (DXVK_DIR / "x64").exists())
               or (DXVK_LEGACY_DIR.exists() and (DXVK_LEGACY_DIR / "x64").exists()))
    if not dxvk_ok:
        problems.append(("DXVK нет — D3D пойдёт через OpenGL", "fix dxvk"))
    vkd3d_mark = "✓" if VKD3D_DIR.exists() else "—"
    aria_mark = "✓" if ARIA2C_BIN.exists() else "—"
    info(f"Файлы: Wine {wine_mark}  DXVK {'✓' if dxvk_ok else '✗'}  VKD3D {vkd3d_mark}  aria2c {aria_mark}")
    if problems:
        print(f"{BOLD}План:{RESET}")
        for p, cmd in problems:
            print(f"  • {p} → {cmd}")
    else:
        ok("Всё здорово — можно играть")
    return problems
