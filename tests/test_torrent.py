"""Проверки торрент-клиента (modules/torrent.py) и команды fps (smooth.py)."""
import hashlib
import io
import os
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("WI_FAKE_HOME", "1")

from modules import torrent  # noqa: E402
from modules import launcher  # noqa: E402
from modules import smooth  # noqa: E402
from modules import help as help_mod  # noqa: E402
from modules import wine as wine_mod  # noqa: E402
from modules import gamemode as gm  # noqa: E402
from modules import settings as settings_mod  # noqa: E402
from modules.ui import ARGS_COMMANDS, resolve_command  # noqa: E402
from modules.config import EXPECTED_COMMANDS  # noqa: E402


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    assert cond, name


def capture(fn, *a, **kw):
    buf = io.StringIO()
    with redirect_stdout(buf):
        ret = fn(*a, **kw)
    return ret, buf.getvalue()


tmp = Path(tempfile.mkdtemp())

# ── регистрация команд и справка ──
check("torrent зарегистрирован в ARGS_COMMANDS", "torrent" in ARGS_COMMANDS)
check("синоним «торрент» зарегистрирован", "торрент" in ARGS_COMMANDS)
check("fps зарегистрирован в ARGS_COMMANDS (синоним maxfps)", "fps" in ARGS_COMMANDS)
check("синоним «фпс» зарегистрирован", "фпс" in ARGS_COMMANDS)
check("maxfps и torrent в EXPECTED_COMMANDS",
      "maxfps" in EXPECTED_COMMANDS and "torrent" in EXPECTED_COMMANDS)
check("описания maxfps/torrent в справке есть",
      bool(help_mod.COMMAND_HELP.get("maxfps")) and bool(help_mod.COMMAND_HELP.get("torrent")))
check("синонимы ведут на канонические команды",
      help_mod.ALIASES.get("фпс") == "maxfps" and help_mod.ALIASES.get("торрент") == "torrent")
h1, a1 = resolve_command("torrent")
h2, a2 = resolve_command("торрент utorrent")
check("resolve_command: torrent/торрент → один handler", h1 is h2 and a1 == "" and a2 == "utorrent")
h3, a3 = resolve_command("фпс")
check("resolve_command: фпс → handler maxfps",
      h3 is not None and h3 is ARGS_COMMANDS["maxfps"] and a3 == "")

# ── поиск нативного qBittorrent ──
torrent.TORRENT_DIR = tmp / "torrent"


def _which_qb(name):
    return "/usr/bin/qbittorrent" if name == "qbittorrent" else None


def _which_none(name):
    return None


torrent.shutil.which = _which_qb
check("qBittorrent из PATH найден", torrent.find_qbittorrent() == Path("/usr/bin/qbittorrent"))
torrent.shutil.which = _which_none
check("без PATH и portable — None", torrent.find_qbittorrent() is None)
torrent.TORRENT_DIR.mkdir(parents=True)
appimg = torrent.TORRENT_DIR / "qbittorrent-5.3.1_x86_64.AppImage"
appimg.write_bytes(b"\x7fELF fake")
check("portable AppImage найден", torrent.find_qbittorrent() == appimg)

# ── по умолчанию Wine не тянется ──
launch_calls = []


def _fake_launch(path, engine=None):
    launch_calls.append((Path(path), engine))


def _no_wine_download():
    raise AssertionError("Wine качается ради торрента!")


launcher.launch = _fake_launch
wine_mod.download_wine = _no_wine_download
torrent.WINE_BIN = tmp / "no-wine.AppImage"  # Wine «не скачан»
ret, out = capture(torrent.cmd_torrent, "")
check("torrent по умолчанию запускает нативно", ret is True and launch_calls[-1] == (appimg, "native"))
check("в выводе подчеркнут нативный режим", "нативный" in out)

# ── uTorrent: нет ассета в релизе → инструкция, без скачивания ──
wine_bin = tmp / "wine.AppImage"
wine_bin.write_bytes(b"fake wine")
torrent.WINE_BIN = wine_bin


def _no_download(*a, **kw):
    raise AssertionError("download_file вызван без ассета в релизе!")


def _no_asset():
    return None


torrent.download_file = _no_download
torrent._utorrent_release_asset = _no_asset
ret, out = capture(torrent.cmd_torrent, "utorrent")
check("без ассета uTorrent не запускается", ret is False)
check("инструкция: тег релиза", torrent.UTORRENT_TAG in out)
check("инструкция: имя ассета", torrent.UTORRENT_ASSET in out)
check("инструкция: SHA-256 оригинала", torrent.UTORRENT_SHA256 in out)
check("инструкция: GitHub Releases", "Releases" in out)
check("launcher не вызывался для uTorrent", len(launch_calls) == 1)

# ── uTorrent: ассет только из нашего релиза ──
own = (f"https://github.com/{torrent.UTORRENT_OWNER}/{torrent.UTORRENT_REPO}"
       f"/releases/download/{torrent.UTORRENT_TAG}/{torrent.UTORRENT_ASSET}")
rel = {"assets": [{"name": torrent.UTORRENT_ASSET, "browser_download_url": own}]}
check("свой ассет берётся", torrent._pick_utorrent_asset(rel) == own)
evil = {"assets": [{"name": torrent.UTORRENT_ASSET,
                    "browser_download_url": "https://github.com/evil/repo/releases/download/x/" + torrent.UTORRENT_ASSET}]}
check("чужой репозиторий отвергается", torrent._pick_utorrent_asset(evil) is None)
evil2 = {"assets": [{"name": torrent.UTORRENT_ASSET,
                     "browser_download_url": "https://filedump.example/" + torrent.UTORRENT_ASSET}]}
check("сторонняя файлопомойка отвергается", torrent._pick_utorrent_asset(evil2) is None)
check("пустой релиз → None", torrent._pick_utorrent_asset({"assets": []}) is None)

# ── uTorrent: SHA-256, portable settings.dat, запуск через launcher ──
payload = b"fake-utorrent-bytes" * 100
good_sha = hashlib.sha256(payload).hexdigest()
torrent.UTORRENT_SHA256 = good_sha  # тестовый пин под тестовый файл
ut_exe = torrent.TORRENT_DIR / torrent.UTORRENT_ASSET


def _fake_download(mirrors, dest, label, min_size_mb=10, silent=False):
    Path(dest).write_bytes(payload)
    return True


def _own_asset():
    return own


torrent.download_file = _fake_download
torrent._utorrent_release_asset = _own_asset
ret, out = capture(torrent.cmd_torrent, "utorrent")
check("uTorrent с верным SHA-256 запускается", ret is True)
check("запуск через launcher (Wine-движок → smooth_env)", launch_calls[-1] == (ut_exe, None))
dat = ut_exe.parent / "settings.dat"
check("settings.dat создан пустым (portable)", dat.is_file() and dat.stat().st_size == 0)
check("SHA-256 подтверждён в выводе", "SHA-256" in out)

mtime = dat.stat().st_mtime_ns
ret, out = capture(torrent.cmd_torrent, "utorrent")
check("повторный запуск идемпотентен", ret is True and dat.stat().st_mtime_ns == mtime)

ut_exe.write_bytes(b"corrupted")
ret, out = capture(torrent.cmd_torrent, "utorrent")
check("битый кэш перекачан и проверен", ret is True and ut_exe.read_bytes() == payload)


def _evil_download(mirrors, dest, label, min_size_mb=10, silent=False):
    Path(dest).write_bytes(b"evil")
    return True


torrent.download_file = _evil_download
ut_exe.unlink()
ret, out = capture(torrent.cmd_torrent, "utorrent")
check("подменённый файл отклонён и удалён", ret is False and not ut_exe.exists())
check("ошибка SHA-256 объяснена", "SHA-256" in out)

# ── fps: одна кнопка, идемпотентность, без падений ──
fake_prefix = tmp / "prefix"
(fake_prefix / "drive_c" / "windows" / "system32").mkdir(parents=True)
st = {"prefix": fake_prefix, "gpus": [("nvidia", "GTX")], "vulkan": True,
      "vk_ver": (1, 3), "soft_vk": False, "dxvk_dir": True, "dxvk_active": True,
      "fsync": True, "kernel": "6.1.0", "comp": "", "fd": 1048576}


def _collect(exe_path=None):
    return dict(st)


def _no_report(s):
    return None


def _dxvk_ok(silent=False):
    return True


def _dxvk_install(exe_path=None):
    return True


def _gm_yes():
    return True


smooth.collect = _collect
smooth.print_report = _no_report
smooth.WINE_BIN = tmp / "no-wine"
smooth.DXVK_DIR = tmp / "no-dxvk"
wine_mod.download_dxvk = _dxvk_ok
wine_mod.install_dxvk_to_wine = _dxvk_install
gm.gamemode_available = _gm_yes
saved = []
fake_settings = {}


def _load():
    return dict(fake_settings)


def _save(d):
    saved.append(dict(d))
    fake_settings.update(d)


def _apply():
    return None


settings_mod.load_settings = _load
settings_mod.save_settings = _save
settings_mod.apply_settings = _apply
ret, out = capture(smooth.cmd_fps)
check("fps возвращает True", ret is True)
check("fps включил gamemode и HUD",
      fake_settings.get("use_gamemode") is True and fake_settings.get("use_dxvk_hud") is True)
check("итог: строка «Сделано»", "Сделано:" in out)
check("итог: строка «Мешает»", "Мешает:" in out)
check("итог: «Запускай игру как обычно — оптимизации применятся сами»",
      "Запускай игру как обычно — оптимизации применятся сами" in out)
n_saved = len(saved)
ret, out = capture(smooth.cmd_fps)
check("fps идемпотентен (повтор не перезаписывает настройки)", ret is True and len(saved) == n_saved)


def _gm_no():
    return False


def _dxvk_fail(silent=False):
    return False


gm.gamemode_available = _gm_no
wine_mod.download_dxvk = _dxvk_fail
st2 = dict(st, gpus=[("nouveau", "NVIDIA")], soft_vk=True, vulkan=False, vk_ver=None)


def _collect2(exe_path=None):
    return dict(st2)


smooth.collect = _collect2
ret, out = capture(smooth.cmd_fps)
check("fps без утилит не падает", ret is True)
check("fps сообщает про nouveau", "nouveau" in out)
check("fps сообщает про llvmpipe", "llvmpipe" in out)

print("\nВСЕ ПРОВЕРКИ TORRENT/FPS ПРОЙДЕНЫ")
