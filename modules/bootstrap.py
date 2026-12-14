# Единый бутстрап: докачка Wine/DXVK/VKD3D при первом старте, без блокировки.
import os
import socket
from modules.colors import ok, warn, hint


def _network_ok():
    for host in ("github.com", "ghfast.top"):
        try:
            socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
            return True
        except socket.gaierror:
            continue
        except Exception:
            return True
    return False


def run_bootstrap(force=False):
    from modules.config import WINE_BIN, DXVK_DIR, VKD3D_DIR
    from modules.wine import download_wine, download_dxvk, download_vkd3d
    ready, failed = [], []
    net_ok = _network_ok()
    # Прогреваем кэш Vulkan один раз (выбор ветки DXVK 1.10.3 vs 2.x).
    # Дальше launch()/download_dxvk берут API из кэша без новых проб.
    try:
        from modules import prefix
        prefix.vulkan_api_version()
    except Exception:
        pass
    if not net_ok:
        warn("Сеть недоступна (DNS не резолвит зеркала) — закачки пропущены")
        hint("Проверь сеть/VPN: netcheck. Лаунчер и установленные игры работают.")
    if force or not (WINE_BIN.exists() and os.access(WINE_BIN, os.X_OK)):
        if net_ok and download_wine():
            ready.append("Wine")
        else:
            failed.append("Wine")
    else:
        ready.append("Wine")
    if force or not (DXVK_DIR.exists() and (DXVK_DIR / "x64").exists()):
        if net_ok and download_dxvk():
            ready.append("DXVK")
        else:
            failed.append("DXVK")
    else:
        ready.append("DXVK")
    if force or not VKD3D_DIR.exists():
        if net_ok and download_vkd3d():
            ready.append("VKD3D")
        else:
            failed.append("VKD3D")
    else:
        ready.append("VKD3D")
    if ready:
        ok("Готово: " + ", ".join(ready))
    if failed:
        warn("Не получилось: " + ", ".join(failed) + (" (сеть)" if not net_ok else ""))
        hint("Повторить: bootstrap. Диагностика сети: netcheck")
    return {"ready": ready, "failed": failed, "net": net_ok}
