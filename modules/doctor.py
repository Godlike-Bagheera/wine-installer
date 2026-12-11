# doctor — единая проверка здоровья: драйвер, Vulkan, диск, сеть, файлы + план.
import shutil
import socket
from modules import debug
from modules.colors import ok, info, warn, BOLD, RESET


def run_doctor():
    from modules.config import (WINE_DIR, WINE_BIN, DXVK_DIR, VKD3D_DIR,
                                ARIA2C_BIN, HOME, WINE_MIRRORS, sha256_for)
    from modules import smooth, prefix, vulkan_probe, netcheck
    problems = []
    print(f"{BOLD}=== DOCTOR: проверка здоровья лаунчера ==={RESET}")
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
        info(f"Vulkan: API {api[0]}.{api[1]}" + (" — софтверный (llvmpipe)!" if soft else ""))
        if api < (1, 3):
            info("Vulkan < 1.3 — DXVK выберет ветку 1.10.3, это нормально")
    else:
        warn("Vulkan: рабочий ICD не найден")
        problems.append(("нет Vulkan — игры пойдут через wined3d (медленнее)", "vulkan"))
    if soft:
        problems.append(("софтверный Vulkan — рендер на CPU, главная причина лагов", "vulkan"))
    try:
        base = WINE_DIR if WINE_DIR.exists() else HOME
        gb = shutil.disk_usage(str(base)).free / 1024 ** 3
        if gb < 2:
            warn(f"Диск: свободно {gb:.1f} ГБ — мало для закачек")
            problems.append(("мало свободного места (< 2 ГБ)", "cleanup"))
        else:
            ok(f"Диск: свободно {gb:.1f} ГБ")
    except OSError:
        pass
    net_ok = False
    try:
        socket.getaddrinfo("github.com", 443, proto=socket.IPPROTO_TCP)
        net_ok = True
    except Exception:
        pass
    if not net_ok:
        warn("Сеть: DNS не резолвит github.com — закачки недоступны")
        problems.append(("мёртвый DNS / нет сети", "netcheck"))
    else:
        try:
            name, url, accept = netcheck._endpoints()[0]
            p_ok, dt, detail = netcheck._probe(url, timeout=8, accept=accept)
            if p_ok:
                ok(f"Сеть: {name} — OK ({dt:.1f} с)")
            else:
                warn(f"Сеть: {name} — {detail}")
                problems.append(("зеркала недоступны (прокси?)", "netcheck"))
        except Exception as e:
            debug.dbg_exc(e, "doctor/net")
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
            warn("Wine: файл битый/обрезанный")
            problems.append(("Wine битый — перекачать", "update"))
        else:
            ok("Wine: на месте" + (", SHA-256 совпал" if verified else ""))
    else:
        warn("Wine: не скачан")
        problems.append(("Wine нет", "bootstrap"))
    if DXVK_DIR.exists() and (DXVK_DIR / "x64").exists():
        ok("DXVK: на месте")
    else:
        warn("DXVK: не установлен")
        problems.append(("DXVK нет — D3D пойдёт через OpenGL", "fix dxvk"))
    if VKD3D_DIR.exists():
        ok("VKD3D: на месте")
    else:
        info("VKD3D: нет (нужен только D3D12-играм)")
    if ARIA2C_BIN.exists():
        ok("aria2c: на месте")
    else:
        info("aria2c: нет — закачки пойдут Python-загрузчиком")
    print()
    if problems:
        print(f"{BOLD}План:{RESET}")
        for p, cmd in problems:
            print(f"  • {p} → {cmd}")
    else:
        ok("Всё выглядит здоровым — можно играть")
    return problems
