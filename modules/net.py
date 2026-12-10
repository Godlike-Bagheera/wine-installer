"""Сеть: единый SSL-контекст и безопасная распаковка архивов.

Проверка сертификатов по умолчанию СТРОГАЯ (как в обычном Python):
сначала стандартное доверенное хранилище, поверх него добавляются системные
CA из Red OS (/etc/ssl/certs/ca-certificates.crt и т.п.) — так работают и
цепочки GitHub/Mojang, и корни Минцифры, которыми школьная сеть может
подменять TLS (MITM-прокси).

CERT_NONE больше НЕ включён молча; он доступен двумя способами:
  ssl_ctx(insecure=True)                — для мест, где нужен явный фолбек
                                          после SSLCertVerificationError
                                          (см. _open_checked в download.py)
  WI_INSECURE_SSL=1                     — глобально отключить проверку
                                          (страховка на случай, если строгий
                                          режим на какой-то сборке RED OS
                                          всё же сломает скачивание)
Раньше такой контекст копировался 6 раз по модулям; теперь он ОДИН
(minecraft/shaders/download/winetricks берут его отсюда). Ответственность
за целостность содержимого дополнительно держат SHA-хеши
(modules.hash_utils) и сигнатуры файлов (download._looks_binary).
"""
import os
import ssl
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

# Системные хранилища CA: Debian/Ubuntu/Red OS (openssl-linked), плюс каталог
# hash-симлинков для cert-режима. Разные дистрибутивы кладут их в разные места.
_CA_BUNDLE_PATHS = (
    "/etc/ssl/certs/ca-certificates.crt",          # Debian/Ubuntu/RED OS
    "/etc/pki/tls/certs/ca-bundle.crt",            # RHEL/Fedora-путь
    "/etc/ssl/ca-bundle.pem",                      # openSUSE
    "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",  # ca-tools (RED OS)
)
_CA_CERT_DIR = "/etc/ssl/certs"

_ctx_cache = {}


def _warn(msg):
    try:
        from modules.debug import dbg as _dbg
        _dbg(f"net.ssl: {msg}", level="WARN")
    except Exception:
        pass
    # WARN пишем в stderr даже без --debug — тихая деградация безопасности
    # не должна быть невидимой; молчим только если вывод перенаправлен в файл.
    if not sys.stderr.isatty():
        return
    print(f"[net] {msg}", file=sys.stderr)


def _build_ctx(insecure):
    ctx = ssl.create_default_context()
    if insecure:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    # Поверх стандартного хранилища — системные CA (корни Минцифры в RED OS
    # живут именно там; Python их сам не видит, если собран со своим certifi).
    for p in _CA_BUNDLE_PATHS:
        if os.path.isfile(p):
            try:
                ctx.load_verify_locations(cafile=p)
            except Exception:
                pass
    if os.path.isdir(_CA_CERT_DIR):
        try:
            ctx.load_verify_locations(capath=_CA_CERT_DIR)
        except Exception:
            pass
    # Корень MITM-прокси, сохранённый mc-doctor (mcdoctor/mitm-root.pem):
    # если сеть техникума подменяет TLS, а корня нет в системном store,
    # Python-загрузки тоже начинают доверять прокси — без WI_INSECURE_SSL=1.
    try:
        from modules.config import WINE_DIR
        pem = WINE_DIR / "mcdoctor" / "mitm-root.pem"
        if pem.is_file():
            ctx.load_verify_locations(cafile=str(pem))
    except Exception as e:
        _warn(f"mitm-root.pem не загружен: {e}")
    return ctx


def ssl_ctx(insecure=False):
    """Единый SSL-контекст проекта (см. docstring модуля).

    По умолчанию строгий: стандартные CA + системные бандлы RED OS.
    insecure=True — CERT_NONE (использовать только как фолбек после
    SSLCertVerificationError или при WI_INSECURE_SSL=1).
    """
    global _ctx_cache
    if not isinstance(_ctx_cache, dict):  # защита от старых кэшей/тестов
        _ctx_cache = {}
    env_insecure = os.environ.get("WI_INSECURE_SSL") == "1"
    if env_insecure and not insecure:
        insecure = True
    if insecure and not _ctx_cache.get("_warned"):
        _ctx_cache["_warned"] = True
        _warn("SSL-контекст без проверки сертификатов (WI_INSECURE_SSL=1 "
              "или явный insecure=True)")
    key = "insecure" if insecure else "strict"
    if key not in _ctx_cache:
        _ctx_cache[key] = _build_ctx(insecure)
    return _ctx_cache[key]


def invalidate_ctx_cache():
    """Сбросить кэш строгого контекста (mc-doctor сохранил новый корень)."""
    if isinstance(_ctx_cache, dict):
        _ctx_cache.pop("strict", None)


def is_insecure():
    """True, если глобально отключена проверка сертификатов (env-флаг)."""
    return os.environ.get("WI_INSECURE_SSL") == "1"


# ─────────────────────────────────────────────────────────────────────
#  Безопасная распаковка (защита от path traversal / zip-slip)
# ─────────────────────────────────────────────────────────────────────

def _safe_target(dest_dir, member_name):
    """Путь внутри dest_dir для имени из архива или None, если имя опасное.

    Отсекается: абсолютные пути, '..', выход за пределы dest_dir
    (в т.ч. через симлинки-предки), Windows-префиксы вида C:/path.
    """
    name = str(member_name).replace("\\", "/")
    if not name or name.startswith("/") or ":" in name.split("/")[0]:
        return None
    parts = []
    for seg in name.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            return None
        parts.append(seg)
    if not parts:
        return None
    dest_root = os.path.realpath(str(dest_dir))
    target = os.path.realpath(os.path.join(dest_root, *parts))
    if target != dest_root and not target.startswith(dest_root + os.sep):
        return None
    return target


def _safe_tar_member(dest_dir, m):
    """Имя безопасно И (для symlink/hardlink) цель ссылки не выходит из dest.

    На Python < 3.12 фильтра data нет: член с безопасным именем, но ссылкой
    наружу (linkname ../../etc) иначе создавал бы канал записи за пределы
    каталога распаковки."""
    target = _safe_target(dest_dir, m.name)
    if target is None:
        return False
    if m.issym() or m.islnk():
        root = os.path.realpath(str(dest_dir))
        if m.issym():
            link = os.path.join(os.path.dirname(target), m.linkname)
        else:
            link = os.path.join(root, m.linkname)
        rp = os.path.realpath(link)
        if rp != root and not rp.startswith(root + os.sep):
            return False
    return True


def safe_extract_tar(archive, dest_dir):
    """tar.extractall с фильтрацией опасных имён (работает на Python 3.9+)."""
    with tarfile.open(archive) as tar:
        members = [m for m in tar.getmembers()
                   if _safe_tar_member(dest_dir, m)]
        try:
            # Python 3.12+: встроенный фильтр data (на 3.9 TypeError — тихо мимо)
            tar.extractall(dest_dir, members=members, filter="data")
        except TypeError:
            tar.extractall(dest_dir, members=members)


def safe_extract_zip(archive, dest_dir):
    """zipfile.extractall с фильтрацией опасных имён (zip-slip)."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            target = _safe_target(dest, info.filename)
            if target is None:
                continue
            z.extract(info, dest)


# ---------- Zstandard (.tar.zst) без root ----------
# Новые релизы VKD3D-Proton упакованы в .tar.zst. На РЕД ОС 8 нет гарантии
# CLI zstd / tar --zstd, но libzstd.so.1 есть (зависимость rpm) — распаковка
# через ctypes, как vulkan_probe работает с libvulkan. Фолбэк: CLI zstd.
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


def _zstd_decompress(src, dst):
    """Потоковая распаковка zstd через libzstd.so.1 (ctypes). True/False."""
    import ctypes
    lib = None
    for name in ("libzstd.so.1", "libzstd.so"):
        try:
            lib = ctypes.CDLL(name)
            break
        except OSError:
            continue
    if lib is None:
        return False

    class InBuf(ctypes.Structure):
        _fields_ = [("src", ctypes.c_void_p), ("size", ctypes.c_size_t),
                    ("pos", ctypes.c_size_t)]

    class OutBuf(ctypes.Structure):
        _fields_ = [("dst", ctypes.c_void_p), ("size", ctypes.c_size_t),
                    ("pos", ctypes.c_size_t)]

    lib.ZSTD_createDStream.restype = ctypes.c_void_p
    lib.ZSTD_initDStream.argtypes = [ctypes.c_void_p]
    lib.ZSTD_initDStream.restype = ctypes.c_size_t
    lib.ZSTD_decompressStream.argtypes = [ctypes.c_void_p,
                                          ctypes.POINTER(OutBuf),
                                          ctypes.POINTER(InBuf)]
    lib.ZSTD_decompressStream.restype = ctypes.c_size_t
    lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
    lib.ZSTD_isError.restype = ctypes.c_uint
    lib.ZSTD_freeDStream.argtypes = [ctypes.c_void_p]
    lib.ZSTD_DStreamOutSize.restype = ctypes.c_size_t
    ds = lib.ZSTD_createDStream()
    if not ds:
        return False
    try:
        lib.ZSTD_initDStream(ds)
        out_size = lib.ZSTD_DStreamOutSize() or (128 * 1024)
        out_buf = ctypes.create_string_buffer(out_size)
        with open(src, "rb") as fin:
            data = fin.read()
        cdata = ctypes.c_char_p(data)
        in_buf = InBuf(ctypes.cast(cdata, ctypes.c_void_p), len(data), 0)
        with open(dst, "wb") as fout:
            while in_buf.pos < in_buf.size:
                ob = OutBuf(ctypes.cast(out_buf, ctypes.c_void_p), out_size, 0)
                ret = lib.ZSTD_decompressStream(ds, ctypes.byref(ob),
                                                ctypes.byref(in_buf))
                if lib.ZSTD_isError(ret):
                    return False
                if ob.pos:
                    fout.write(out_buf.raw[:ob.pos])
                if ret == 0:
                    if in_buf.pos < in_buf.size:
                        lib.ZSTD_initDStream(ds)
                    else:
                        break
        return True
    finally:
        lib.ZSTD_freeDStream(ds)


def safe_extract_tar_zst(archive, dest_dir):
    """Распаковка .tar.zst: zstd->tar (ctypes libzstd / CLI), затем tar."""
    import tempfile
    import shutil
    archive = Path(archive)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_tar = tempfile.mkstemp(suffix=".tar", dir=str(dest_dir))
    os.close(fd)
    done = False
    try:
        done = _zstd_decompress(archive, tmp_tar)
    except Exception:
        done = False
    if not done:
        zstd = shutil.which("zstd") or shutil.which("unzstd")
        if not zstd:
            os.unlink(tmp_tar)
            raise RuntimeError("нет libzstd/zstd для распаковки .tar.zst")
        with open(tmp_tar, "wb") as out:
            r = subprocess.run([zstd, "-dc", str(archive)], stdout=out,
                               stderr=subprocess.DEVNULL)
        if r.returncode != 0:
            os.unlink(tmp_tar)
            raise RuntimeError("zstd CLI не смог распаковать архив")
    try:
        safe_extract_tar(tmp_tar, dest_dir)
    finally:
        if os.path.exists(tmp_tar):
            os.unlink(tmp_tar)


def extract_archive_auto(archive, dest_dir):
    """Формат по магическим байтам: .tar.zst (zstd) или .tar.gz/tar."""
    archive = Path(archive)
    with open(archive, "rb") as f:
        magic = f.read(4)
    if magic == ZSTD_MAGIC:
        safe_extract_tar_zst(archive, dest_dir)
    else:
        safe_extract_tar(archive, dest_dir)
