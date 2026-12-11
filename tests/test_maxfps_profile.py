#!/usr/bin/env python3
"""maxfps: полный профиль максимума FPS — WINEDEBUG, vsync-off (dxvk.conf +
OpenGL), tearing в gamescope, обратимость через бэкап, fsr = ровно один флаг.
Сеть не нужна, HOME изолирован (стиль test_smooth_laa.py)."""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_maxfps_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import smooth, state, gamescope, launcher          # noqa: E402
from modules.commands_extra import cmd_maxfps, MAXFPS_KEYS      # noqa: E402
from modules.settings import load_settings, save_settings, apply_settings  # noqa: E402
from modules.config import SETTINGS_FILE                        # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="maxfps_profile_"))
smooth.get_wine_env = lambda use_dxvk=True, exe_path=None: dict(os.environ, WINEPREFIX=str(tmp))
smooth.detect_gpus = lambda: [("amdgpu", "Radeon Vega")]
smooth.vulkan_probe.vulkan_env_prepare = lambda *a, **k: ({}, {})
CONF = smooth.CACHE_DIR / "dxvk.conf"
BAK = CONF.parent / (CONF.name + ".bak")


def reset():
    """Чистый лист: maxfps выключен, настройки по умолчанию."""
    try:
        SETTINGS_FILE.unlink()
    except FileNotFoundError:
        pass
    for f in (CONF, BAK):
        try:
            f.unlink()
        except FileNotFoundError:
            pass
    apply_settings()


def conf_text():
    return CONF.read_text(encoding="utf-8") if CONF.exists() else ""


print("== 1. Мост settings.json -> state.MAXFPS_MODE ==")
reset()
check("по умолчанию профиль выключен", state.MAXFPS_MODE == "")
cmd_maxfps("")
check("maxfps -> state.MAXFPS_MODE=maxfps", state.MAXFPS_MODE == "maxfps")
cmd_maxfps("fsr")
check("maxfps fsr -> state.MAXFPS_MODE=fsr", state.MAXFPS_MODE == "fsr")
cmd_maxfps("off")
check("off -> state.MAXFPS_MODE пуст", state.MAXFPS_MODE == "")

print("== 2. maxfps fsr отличается РОВНО флагом use_gamescope_fsr ==")
reset()
cmd_maxfps("")
plain = load_settings()
cmd_maxfps("off")
cmd_maxfps("fsr")
withfsr = load_settings()
diff = {k for k in set(plain) | set(withfsr)
        if k != "maxfps_mode" and plain.get(k) != withfsr.get(k)}
check(f"разница только use_gamescope_fsr (получено {sorted(diff)})",
      diff == {"use_gamescope_fsr"})
check("fsr: use_gamescope_fsr True, в maxfps False",
      withfsr["use_gamescope_fsr"] is True and plain["use_gamescope_fsr"] is False)
check("прочие ключи профиля совпадают",
      all(plain[k] == withfsr[k] for k in MAXFPS_KEYS if k != "use_gamescope_fsr"))

print("== 3. WINEDEBUG=-all: fixme-спам Wine заглушен принудительно ==")
reset()
os.environ["WINEDEBUG"] = "+seh,+tid"
check("без maxfps окружение пользователя не трогаем",
      smooth.smooth_env().get("WINEDEBUG") == "+seh,+tid")
cmd_maxfps("")
check("maxfps: WINEDEBUG=-all поверх окружения", smooth.smooth_env().get("WINEDEBUG") == "-all")
cmd_maxfps("fsr")
check("maxfps fsr: WINEDEBUG=-all", smooth.smooth_env().get("WINEDEBUG") == "-all")
cmd_maxfps("off")
check("выкл: WINEDEBUG пользователя возвращён",
      smooth.smooth_env().get("WINEDEBUG") == "+seh,+tid")
os.environ.pop("WINEDEBUG", None)
check("без WINEDEBUG в окружении он и так -all", smooth.smooth_env().get("WINEDEBUG") == "-all")

print("== 4. vsync-off для OpenGL-пути (Mesa/NVIDIA) ==")
reset()
os.environ.pop("vblank_mode", None)
os.environ.pop("__GL_SYNC_TO_VBLANK", None)
e_off = smooth.smooth_env()
check("без maxfps vblank_mode не навязывается", "vblank_mode" not in e_off)
cmd_maxfps("")
e_on = smooth.smooth_env()
check("maxfps: vblank_mode=0 (Mesa)", e_on.get("vblank_mode") == "0")
check("maxfps: __GL_SYNC_TO_VBLANK=0 (NVIDIA)", e_on.get("__GL_SYNC_TO_VBLANK") == "0")
cmd_maxfps("off")
check("выкл: OpenGL-vsync снова не трогаем", "vblank_mode" not in smooth.smooth_env())

print("== 5. dxvk.conf: vsync-off в maxfps, обратимость, идемпотентность ==")
reset()
smooth._ensure_dxvk_conf()
base = conf_text()
check("обычный conf: GPL есть", "enableGraphicsPipelineLibrary = True" in base)
check("обычный conf: vsync-off нет", "syncInterval" not in base and "presentInterval" not in base)
cmd_maxfps("")
on_text = conf_text()
check("maxfps: dxgi.syncInterval = 0", "dxgi.syncInterval = 0" in on_text)
check("maxfps: d3d9.presentInterval = 0", "d3d9.presentInterval = 0" in on_text)
check("maxfps: GPL сохранён", "enableGraphicsPipelineLibrary = True" in on_text)
mtime = CONF.stat().st_mtime_ns
smooth._ensure_dxvk_conf()
check("идемпотентно: файл не перезаписан", CONF.stat().st_mtime_ns == mtime and conf_text() == on_text)
cmd_maxfps("fsr")
check("fsr: тот же conf, что и maxfps", conf_text() == on_text)
cmd_maxfps("off")
check("выкл: vsync-off убран, conf вернулся к обычному", conf_text() == base)
check("выкл: бэкап-файл не остался", not BAK.exists())

print("== 6. Чужой dxvk.conf сохраняется в .bak и возвращается ==")
reset()
CONF.parent.mkdir(parents=True, exist_ok=True)
user_conf = "# мой личный конфиг\ndxvk.hud = fps\n"
CONF.write_text(user_conf, encoding="utf-8")
cmd_maxfps("")
check("чужой conf сохранён в dxvk.conf.bak", BAK.exists() and BAK.read_text(encoding="utf-8") == user_conf)
check("в maxfps conf наш (vsync-off)", "dxgi.syncInterval = 0" in conf_text())
cmd_maxfps("off")
check("выкл: пользовательский conf возвращён из .bak", conf_text() == user_conf)
check("выкл: .bak удалён", not BAK.exists())

print("== 7. DXVK_CONFIG (inline) повторяет conf ==")
reset()
cmd_maxfps("")
e = smooth.smooth_env()
inline = e.get("DXVK_CONFIG", "")
check("inline: GPL", "enableGraphicsPipelineLibrary = True" in inline)
check("inline: syncInterval=0", "dxgi.syncInterval = 0" in inline)
check("inline: presentInterval=0", "d3d9.presentInterval = 0" in inline)
check("DXVK_CONFIG_FILE указывает на наш conf", e.get("DXVK_CONFIG_FILE") == str(CONF))
cmd_maxfps("off")
inline_off = smooth.smooth_env().get("DXVK_CONFIG", "")
check("выкл: inline без vsync-off", "syncInterval" not in inline_off and "GPL" not in inline_off)

print("== 8. gamescope: --immediate-flips только если сборка его знает ==")
gamescope._flag_cache.clear()
w = gamescope.build_wrapper(["wine", "g.exe"], fsr=False, tearing=True)
check("tearing=True -> --immediate-flips до --",
      "--immediate-flips" in w and w.index("--immediate-flips") < w.index("--"))
w2 = gamescope.build_wrapper(["wine", "g.exe"], fsr=True, tearing=True)
check("fsr+tearing: оба флага", "-F" in w2 and "fsr" in w2 and "--immediate-flips" in w2)
check("по умолчанию tearing выключен", "--immediate-flips" not in gamescope.build_wrapper(["wine"]))


class FakeRun:
    def __init__(self, out):
        self.stdout, self.stderr, self.returncode = out, "", 0


with mock.patch.object(gamescope.subprocess, "run", return_value=FakeRun("--immediate-flips  Enable immediate flips")):
    check("supports_flag: флаг есть в --help -> True", gamescope.supports_flag("/usr/bin/gamescope") is True)
gamescope._flag_cache.clear()
with mock.patch.object(gamescope.subprocess, "run", return_value=FakeRun("-W, --output-width")):
    check("supports_flag: старый gamescope -> False", gamescope.supports_flag("/usr/bin/gamescope") is False)
gamescope._flag_cache.clear()
with mock.patch.object(gamescope.subprocess, "run", side_effect=OSError("нет бинаря")):
    check("supports_flag: ошибка запуска -> False", gamescope.supports_flag("/usr/bin/gamescope") is False)
check("supports_flag: пустой путь -> False", gamescope.supports_flag(None) is False)
gamescope._flag_cache.clear()
with mock.patch.object(gamescope.subprocess, "run", return_value=FakeRun("--immediate-flips")) as m:
    gamescope.supports_flag("/usr/bin/gamescope")
    gamescope.supports_flag("/usr/bin/gamescope")
    check("supports_flag: результат закэширован (1 запуск)", m.call_count == 1)

print("== 9. launcher: tearing только в профиле maxfps ==")
reset()
exe = tmp / "game.exe"
exe.write_bytes(b"MZ")
state.USE_GAMESCOPE = True
state.USE_GAMESCOPE_FSR = False
with mock.patch.object(gamescope, "find_gamescope", return_value="/usr/bin/gamescope"), \
     mock.patch.object(gamescope, "supports_flag", return_value=True):
    cmd_off = launcher._build_cmd(exe, use_gm=False)
    check("maxfps выкл -> без --immediate-flips", "--immediate-flips" not in cmd_off)
    cmd_maxfps("")
    cmd_on = launcher._build_cmd(exe, use_gm=False)
    check("maxfps вкл -> --immediate-flips", "--immediate-flips" in cmd_on)
    cmd_maxfps("fsr")
    cmd_fsr = launcher._build_cmd(exe, use_gm=False)
    check("maxfps fsr -> FSR и tearing", "-F" in cmd_fsr and "--immediate-flips" in cmd_fsr)
with mock.patch.object(gamescope, "find_gamescope", return_value="/usr/bin/gamescope"), \
     mock.patch.object(gamescope, "supports_flag", return_value=False):
    check("старый gamescope -> флага нет (запуск не ломается)",
          "--immediate-flips" not in launcher._build_cmd(exe, use_gm=False))
cmd_maxfps("off")
state.USE_GAMESCOPE = False

print("== 10. Повторное выключение не падает и не портит conf ==")
reset()
cmd_maxfps("")
cmd_maxfps("")
text_after = conf_text()
check("после toggle conf обычный", "syncInterval" not in text_after)
cmd_maxfps("off")
check("off при выключенном: conf не изменился", conf_text() == text_after)
check("настройки возвращены к дефолту", load_settings().get("maxfps_mode", "") == "")

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ MAXFPS-ПРОФИЛЯ ПРОЙДЕНЫ")
