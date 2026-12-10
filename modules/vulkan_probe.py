"""Vulkan без root/sudo: загрузчик и ICD в home + честный ctypes-probe.

Зачем: на РЕД ОС (RHEL8-подобной) может не быть пакета vulkan-tools
(vulkaninfo), а парсинг его вывода ломается от локали/формата. Наличие
файлов DXVK НЕ доказывает работоспособность Vulkan. Этот модуль:

1. vulkan_env_prepare() — готовит окружение БЕЗ root:
   * загрузчик libvulkan.so.1: системный, иначе `dnf download` (работает
     без sudo) + rpm2cpio|cpio в ~/wine-portable/vulkan;
   * ICD: если системных json нет, а драйвер NVIDIA стоит — свой
     nvidia_icd.json в home (штатный путь VK_DRIVER_FILES/VK_ICD_FILENAMES);
   * NVIDIA-env (треддинг/кэш шейдеров);
   * если kernel-модуля GPU нет вовсе — честно сообщает, что модуль
     ставится только админом, и даёт точную команду (root НЕ требуется
     для остального).
2. vulkan_probe() — ФАКТ вместо «API неизвестна»: ctypes загружает
   libvulkan.so.1, создаёт VkInstance, перечисляет физические устройства
   и читает их apiVersion/deviceName. Без vulkaninfo, без root,
   glibc-независимо (чистый Python stdlib).

LunarG SDK — только последний фолбэк (WI_VULKAN_SDK=1): бинарники SDK
могут требовать glibc новее системной (2.28 на РЕД ОС 8); основной путь —
rpm своей дистрибуции + ctypes-probe.
"""
import ctypes as C
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from modules import debug
from modules.config import WINE_DIR, HOME

VF_DIR = WINE_DIR / "vulkan"

VK_RESULTS = {
    -1: "VK_ERROR_OUT_OF_HOST_MEMORY",
    -2: "VK_ERROR_OUT_OF_DEVICE_MEMORY",
    -3: "VK_ERROR_INITIALIZATION_FAILED",
    -4: "VK_ERROR_DEVICE_LOST",
    -6: "VK_ERROR_LAYER_NOT_PRESENT",
    -7: "VK_ERROR_EXTENSION_NOT_PRESENT",
    -8: "VK_ERROR_FEATURE_NOT_PRESENT",
    -9: "VK_ERROR_INCOMPATIBLE_DRIVER",
}


def _run(cmd, timeout=60, env=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=timeout, env=env)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        debug.dbg_exc(e, "vulkan_probe/_run")
        return 1, str(e)


def detect_pkg_manager():
    """(менеджер, команда установки) для опциональных зависимостей хоста."""
    for exe, inst in (("dnf", "dnf install"), ("yum", "yum install"),
                      ("apt", "apt install"), ("zypper", "zypper install"),
                      ("pacman", "pacman -S")):
        if shutil.which(exe):
            return exe, inst
    return None, None


def _ldconfig():
    rc, out = _run(["ldconfig", "-p"], timeout=10)
    return out if rc == 0 else ""


def _find_lib(name, extra_dirs=()):
    """Библиотека: home-каталоги, затем ldconfig, затем типовые пути."""
    for d in extra_dirs:
        p = Path(d) / name
        if p.is_file():
            return str(p)
    m = re.search(re.escape(name) + r"[^\n]*=>\s*(\S+)", _ldconfig())
    if m and Path(m.group(1)).is_file():
        return m.group(1)
    for d in ("/usr/lib64", "/usr/lib", "/usr/lib/x86_64-linux-gnu",
              "/lib64", "/lib/x86_64-linux-gnu"):
        p = Path(d) / name
        if p.is_file():
            return str(p)
    return None


def _extract_rpms(rpm_dir, dest):
    """rpm2cpio|cpio без root: распаковка rpm в home-каталог."""
    n = 0
    for r in sorted(Path(rpm_dir).glob("*.rpm")):
        rc, _ = _run(["bash", "-c",
                      f'cd "{dest}" && rpm2cpio "{r}" | cpio -idm --quiet'],
                     timeout=120)
        if rc == 0:
            n += 1
    return n


def _sdk_fallback(env, facts):
    """LunarG SDK — последний фолбэк (WI_VULKAN_SDK=1). glibc-риск честно
    помечается: бинарники SDK могут требовать glibc новее системной."""
    from modules.config import VULKAN_SDK_URL
    from modules.download import download_file
    arc = VF_DIR / "vulkan-sdk.tar.xz"
    facts["notes"].append("LunarG SDK: бинарники могут требовать glibc новее "
                          "системной (РЕД ОС 8 = 2.28) — основной путь rpm+probe")
    if not download_file([("LunarG SDK", VULKAN_SDK_URL)], arc,
                         "Vulkan SDK (loader)", min_size_mb=1, silent=True):
        return
    sdk_dir = VF_DIR / "sdk"
    sdk_dir.mkdir(parents=True, exist_ok=True)
    rc, _ = _run(["tar", "-xJf", str(arc), "-C", str(sdk_dir),
                  "--wildcards", "--strip-components=2",
                  "*/x86_64/lib/libvulkan.so*", "*/x86_64/bin/vulkaninfo"],
                 timeout=300)
    if rc == 0:
        libdir = sdk_dir / "lib"
        if (libdir / "libvulkan.so.1").is_file():
            env["LD_LIBRARY_PATH"] = str(libdir) + (
                ":" + os.environ["LD_LIBRARY_PATH"]
                if os.environ.get("LD_LIBRARY_PATH") else "")


def vulkan_env_prepare(verbose=False):
    """Готовит Vulkan-окружение без root. Возвращает (env_add, facts).

    env_add — переменные для запуска игры/утилит (LD_LIBRARY_PATH, PATH,
    VK_DRIVER_FILES, VK_ICD_FILENAMES, NVIDIA-твики). facts — честные
    сведения для отчёта (loader/icd/kernel_driver/admin_cmd/notes).
    Кэш на сессию: повторные вызовы не дёргают dnf/rpm2cpio заново.
    """
    cached = getattr(vulkan_env_prepare, "_cache", None)
    if cached is not None:
        return cached
    env, facts = {}, {"loader": None, "icd": None, "kernel_driver": None,
                      "admin_cmd": None, "notes": []}
    try:
        VF_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        debug.dbg_exc(e, "vulkan_probe/mkdir")

    loader = _find_lib("libvulkan.so.1",
                       extra_dirs=[VF_DIR / "usr" / "lib64", VF_DIR / "usr" / "lib"])
    if not loader:
        pm, _ = detect_pkg_manager()
        if pm in ("dnf", "yum"):
            rpm_dir = VF_DIR / "rpm"
            try:
                rpm_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            if pm == "dnf":
                cmd = ["dnf", "download", "--destdir", str(rpm_dir),
                       "vulkan-loader", "vulkan-tools"]
            else:
                cmd = ["yumdownloader", "--destdir", str(rpm_dir),
                       "vulkan-loader", "vulkan-tools"]
            rc, out = _run(cmd, timeout=240)
            if rc != 0:
                debug.dbg(f"vulkan_env_prepare: {pm} download rc={rc}: {out[:300]}")
            _extract_rpms(rpm_dir, VF_DIR)
            for libdir in (VF_DIR / "usr" / "lib64", VF_DIR / "usr" / "lib",
                           VF_DIR / "lib64"):
                if (libdir / "libvulkan.so.1").is_file():
                    loader = str(libdir / "libvulkan.so.1")
                    env["LD_LIBRARY_PATH"] = str(libdir) + (
                        ":" + os.environ["LD_LIBRARY_PATH"]
                        if os.environ.get("LD_LIBRARY_PATH") else "")
                    break
            bindir = VF_DIR / "usr" / "bin"
            if bindir.is_dir():
                env["PATH"] = str(bindir) + ":" + os.environ.get("PATH", "")
        if not loader and os.environ.get("WI_VULKAN_SDK") == "1":
            _sdk_fallback(env, facts)
            loader = _find_lib("libvulkan.so.1",
                               extra_dirs=[VF_DIR / "sdk" / "lib"])
        if not loader:
            pm2, inst2 = detect_pkg_manager()
            facts["notes"].append(
                "libvulkan.so.1 не найден. Админ: "
                f"sudo {inst2 or 'dnf install'} vulkan-loader vulkan-tools; "
                "без root: dnf download vulkan-loader + rpm2cpio (см. netcheck)")
    facts["loader"] = loader

    sys_icds = []
    for d in ("/usr/share/vulkan/icd.d", "/etc/vulkan/icd.d",
              "/usr/local/share/vulkan/icd.d",
              str(HOME / ".local" / "share" / "vulkan" / "icd.d")):
        try:
            sys_icds += list(Path(d).glob("*.json"))
        except OSError:
            continue
    if sys_icds:
        facts["icd"] = "system"
    else:
        lib = _find_lib("libGLX_nvidia.so.0")
        if lib:
            try:
                from modules.prefix import nvidia_driver_version, vulkan_api_from_driver
                api = vulkan_api_from_driver(nvidia_driver_version()) or (1, 3)
            except Exception:
                api = (1, 3)
            icd_dir = VF_DIR / "icd"
            try:
                icd_dir.mkdir(parents=True, exist_ok=True)
                icd_path = icd_dir / "nvidia_icd.json"
                icd_path.write_text(json.dumps({
                    "file_format_version": "1.0.0",
                    "ICD": {"library_path": lib,
                            "api_version": f"{api[0]}.{api[1]}.0"},
                }), encoding="utf-8")
                env["VK_DRIVER_FILES"] = str(icd_path)
                env["VK_ICD_FILENAMES"] = str(icd_path)
                facts["icd"] = str(icd_path)
            except OSError as e:
                debug.dbg_exc(e, "vulkan_probe/icd")
        else:
            facts["notes"].append("системных Vulkan ICD нет и libGLX_nvidia.so.0 "
                                  "не найден — драйвер GPU не установлен")

    has_dev = bool(list(Path("/dev").glob("nvidia*")))
    rc, lsmod = _run(["lsmod"], timeout=10)
    nvidia_mod = bool(re.search(r"^nvidia", lsmod, re.M))
    nouveau_mod = bool(re.search(r"^nouveau", lsmod, re.M))
    drm_drv = ""
    try:
        for card in sorted(Path("/sys/class/drm").glob("card[0-9]")):
            drv = (card / "device" / "driver")
            if drv.exists():
                drm_drv = drv.resolve().name
                break
    except OSError:
        pass
    if has_dev or nvidia_mod or drm_drv == "nvidia":
        facts["kernel_driver"] = "nvidia"
        env["__GL_THREADED_OPTIMIZATIONS"] = "1"
        env["__GL_SHADER_DISK_CACHE"] = "1"
        env["__GL_SHADER_DISK_CACHE_SKIP_CLEANUP"] = "1"
        env["DXVK_STATE_CACHE"] = "1"
    elif nouveau_mod or drm_drv == "nouveau":
        facts["kernel_driver"] = "nouveau"
        facts["notes"].append("nouveau: для NVIDIA нужен проприетарный драйвер "
                              "(kernel-модуль ставится только админом)")
    elif drm_drv:
        facts["kernel_driver"] = drm_drv
    else:
        facts["kernel_driver"] = None
        pm3, inst3 = detect_pkg_manager()
        if pm3 in ("dnf", "yum"):
            facts["admin_cmd"] = f"sudo {inst3} kmod-nvidia nvidia-driver"
        elif pm3 == "apt":
            facts["admin_cmd"] = "sudo apt install nvidia-driver"
        else:
            facts["admin_cmd"] = ("kernel-модуль GPU ставится только админом "
                                  "(пакет драйвера вашей дистрибуции)")
        facts["notes"].append("kernel-модуль GPU не загружен — Vulkan на GPU "
                              "невозможно; остальное работает без root")
    vulkan_env_prepare._cache = (env, facts)
    return env, facts


class _AppInfo(C.Structure):
    _fields_ = [("sType", C.c_uint32), ("pNext", C.c_void_p),
                ("pApplicationName", C.c_char_p), ("applicationVersion", C.c_uint32),
                ("pEngineName", C.c_char_p), ("engineVersion", C.c_uint32),
                ("apiVersion", C.c_uint32)]


class _InstInfo(C.Structure):
    _fields_ = [("sType", C.c_uint32), ("pNext", C.c_void_p),
                ("flags", C.c_uint32), ("pApplicationInfo", C.POINTER(_AppInfo)),
                ("enabledLayerCount", C.c_uint32), ("ppEnabledLayerNames", C.c_void_p),
                ("enabledExtensionCount", C.c_uint32), ("ppEnabledExtensionNames", C.c_void_p)]


class _DevProps(C.Structure):
    _fields_ = [("apiVersion", C.c_uint32), ("driverVersion", C.c_uint32),
                ("vendorID", C.c_uint32), ("deviceID", C.c_uint32),
                ("deviceType", C.c_uint32), ("deviceName", C.c_char * 256),
                ("pipelineCacheUUID", C.c_ubyte * 16), ("_pad", C.c_ubyte * 4096)]


def _decode_api(v):
    return (v >> 22, (v >> 12) & 0x3FF, v & 0xFFF)


def vulkan_probe(env=None, libdirs=()):
    """ФАКТ о работоспособности Vulkan: загрузчик + ICD + драйвер.

    Возвращает dict: loader, instance_api, vk_result, gpus [{name, api,
    type, vendor}], ok, error. Никогда не бросает исключений наружу.
    """
    res = {"loader": None, "instance_api": None, "vk_result": None,
           "gpus": [], "ok": False, "error": None}
    dirs = list(libdirs)
    if env and env.get("LD_LIBRARY_PATH"):
        dirs += env["LD_LIBRARY_PATH"].split(":")
    dirs += [str(VF_DIR / "usr" / "lib64"), str(VF_DIR / "usr" / "lib"),
             str(VF_DIR / "sdk" / "lib")]
    vk = None
    for d in dirs:
        p = Path(d) / "libvulkan.so.1"
        if p.is_file():
            try:
                vk = C.CDLL(str(p))
                res["loader"] = str(p)
                break
            except OSError:
                continue
    if vk is None:
        try:
            vk = C.CDLL("libvulkan.so.1")
            res["loader"] = "libvulkan.so.1"
        except OSError as e:
            res["error"] = f"libvulkan.so.1 не загружается: {e}"
            return res
    try:
        vk.vkEnumerateInstanceVersion.argtypes = [C.POINTER(C.c_uint32)]
        vk.vkEnumerateInstanceVersion.restype = C.c_int
        v = C.c_uint32()
        if vk.vkEnumerateInstanceVersion(C.byref(v)) == 0:
            res["instance_api"] = _decode_api(v.value)
        else:
            res["instance_api"] = (1, 0, 0)
    except AttributeError:
        res["instance_api"] = (1, 0, 0)
    try:
        ai = _AppInfo(0, None, b"wine-installer-probe", 0, None, 0, 1 << 22)
        ci = _InstInfo(1, None, 0, C.pointer(ai), 0, None, 0, None)
        vk.vkCreateInstance.argtypes = [C.POINTER(_InstInfo), C.c_void_p,
                                        C.POINTER(C.c_void_p)]
        vk.vkCreateInstance.restype = C.c_int
        inst = C.c_void_p()
        r = vk.vkCreateInstance(C.byref(ci), None, C.byref(inst))
        if r != 0:
            res["vk_result"] = r
            name = VK_RESULTS.get(r, "UNKNOWN")
            res["error"] = (f"ICD: instance НЕ создаётся, VkResult={r} ({name}) "
                            "— драйвер/ICD недоступен")
            return res
        vk.vkEnumeratePhysicalDevices.argtypes = [C.c_void_p,
                                                  C.POINTER(C.c_uint32),
                                                  C.POINTER(C.c_void_p)]
        vk.vkEnumeratePhysicalDevices.restype = C.c_int
        n = C.c_uint32()
        vk.vkEnumeratePhysicalDevices(inst, C.byref(n), None)
        if n.value:
            arr = (C.c_void_p * n.value)()
            vk.vkEnumeratePhysicalDevices(inst, C.byref(n), arr)
            vk.vkGetPhysicalDeviceProperties.argtypes = [C.c_void_p,
                                                         C.POINTER(_DevProps)]
            vk.vkGetPhysicalDeviceProperties.restype = None
            for dev in arr:
                props = _DevProps()
                vk.vkGetPhysicalDeviceProperties(dev, C.byref(props))
                res["gpus"].append({
                    "name": props.deviceName.decode("utf-8", "replace"),
                    "api": _decode_api(props.apiVersion),
                    "type": int(props.deviceType),
                    "vendor": int(props.vendorID),
                })
        vk.vkDestroyInstance.argtypes = [C.c_void_p, C.c_void_p]
        vk.vkDestroyInstance(inst, None)
        res["ok"] = bool(res["gpus"])
        if not res["gpus"]:
            res["error"] = "Vulkan instance создан, но GPU-устройств 0 — ICD не найден"
    except Exception as e:
        debug.dbg_exc(e, "vulkan_probe/probe")
        res["error"] = f"probe: {e}"
    return res


def format_probe(res):
    """Строки-факты для отчёта (game-doctor/vulkan/netcheck)."""
    lines = []
    if res.get("loader"):
        lines.append(f"VULKAN LOADER: {res['loader']}")
    else:
        lines.append(f"VULKAN LOADER: НЕТ — {res.get('error')}")
        return lines
    ia = res.get("instance_api")
    lines.append("VULKAN API (instance): " +
                 (".".join(map(str, ia)) if ia else "неизвестна"))
    if res.get("vk_result") is not None:
        lines.append(res.get("error") or f"VkResult={res['vk_result']}")
        return lines
    gpus = res.get("gpus") or []
    lines.append(f"VULKAN GPU: {len(gpus)} устройств")
    for g in gpus:
        lines.append(f"  - {g['name']} (API {'.'.join(map(str, g['api']))})")
    if not gpus and res.get("error"):
        lines.append(res["error"])
    return lines


def probe_best_api(res):
    """Максимальная версия API среди GPU (tuple (major, minor)) или None."""
    apis = [g["api"][:2] for g in (res.get("gpus") or []) if g.get("api")]
    return max(apis) if apis else None


def software_vulkan_names(res):
    """llvmpipe/lavapipe среди устройств probe (софтверный рендер)."""
    return [g["name"] for g in (res.get("gpus") or [])
            if re.search(r"llvmpipe|lavapipe|softpipe|swrast", g.get("name", ""), re.I)]
