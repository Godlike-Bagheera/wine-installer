"""Поиск и установка портативной JDK 17/21."""
import os
import re
import subprocess
from pathlib import Path
from modules import debug, net
from modules.colors import ok, info, warn, err, hint, MAGENTA, BOLD, RESET
from modules.config import JAVA_DIR, JDK_MIRRORS, JDK21_MIRRORS
from modules.download import download_file


def _check_jdk(jdk_path):
    java_bin = jdk_path / "bin" / "java"
    if not java_bin.exists() or not os.access(java_bin, os.X_OK):
        return False
    try:
        r = subprocess.run(
            [str(java_bin), "-version"],
            capture_output=True, text=True, timeout=15,
        )
        out = r.stdout + r.stderr
        return r.returncode == 0 and "version" in out.lower()
    except Exception:
        return False


def find_java():
    from modules.config import HOME
    if JAVA_DIR.exists():
        for jdk in JAVA_DIR.glob("jdk-*"):
            if _check_jdk(jdk):
                return str(jdk / "bin" / "java"), str(jdk), "OK (портативная)"
    for base in [HOME / ".jdks", HOME / "jdks"]:
        if base.exists():
            for jdk in base.iterdir():
                if jdk.is_dir() and _check_jdk(jdk):
                    return str(jdk / "bin" / "java"), str(jdk), "OK (.jdks)"
    for root in ["/usr/lib/jvm", "/opt", "/usr/lib64/jvm"]:
        p = Path(root)
        if not p.exists():
            continue
        try:
            for lib in p.rglob("libawt_xawt.so"):
                jdk = lib.parent.parent
                if _check_jdk(jdk):
                    return str(jdk / "bin" / "java"), str(jdk), "OK (системная)"
        except Exception:
            continue
    import shutil
    java_path = shutil.which("java")
    if java_path:
        return java_path, None, "headless (без GUI)"
    return None, None, "не найдена"


def install_portable_java(major=17):
    """Ставит портативную Temurin JDK указанного major (17 или 21).

    major=21 — для Minecraft 1.20.5+; каталог общий (~/java), распаковка
    даёт jdk-21.* рядом с jdk-17.* — старые версии MC продолжают работать."""
    mirrors = JDK21_MIRRORS if major == 21 else JDK_MIRRORS
    info(f"{BOLD}Установка портативной JDK {major} (Temurin){RESET}")
    JAVA_DIR.mkdir(parents=True, exist_ok=True)
    for jdk in JAVA_DIR.glob(f"jdk-{major}*"):
        if _check_jdk(jdk):
            ok(f"JDK уже есть: {jdk}")
            return True
    archive = JAVA_DIR / f"jdk{major}.tar.gz"
    if not download_file(mirrors, archive, f"JDK {major}", min_size_mb=50):
        err("Не удалось скачать JDK")
        return False
    # SHA-256 (Adoptium публикует <asset>.sha256.txt). Best-effort: хеш недоступен
    # — пропускаем; подтверждённое несовпадение — удаляем битый архив.
    try:
        from modules.download import download_sha256_text, parse_sha256
        from modules.hash_utils import verify_sha256
        orig_name = mirrors[0][1].rsplit("/", 1)[-1]
        text = download_sha256_text([(n, u + ".sha256.txt") for n, u in mirrors])
        expected = parse_sha256(text, orig_name)
        if expected and not verify_sha256(archive, expected)[0]:
            err("SHA-256 JDK не совпал — удаляю битый архив")
            try:
                archive.unlink()
            except OSError:
                pass
            return False
        if not expected:
            err("JDK: нет SHA-256 суммы (.sha256.txt) — не принимаю непроверенный архив")
            hint("Сумма не скачалась (сеть/прокси). Повтори позже: архив сохранён "
                 "и будет сверен перед распаковкой.")
            return False
        ok("SHA-256 JDK проверен")
    except Exception as e:
        debug.dbg_exc(e, "install_portable_java/sha256")
        err("JDK: проверка SHA-256 не удалась — не принимаю непроверенный архив")
        return False
    info("Распаковываю...")
    try:
        net.safe_extract_tar(archive, JAVA_DIR)
        archive.unlink()
    except Exception as e:
        debug.dbg_exc(e, "install_portable_java/extract")
        err(f"Распаковка: {e}")
        return False
    for jdk in JAVA_DIR.glob(f"jdk-{major}*"):
        if _check_jdk(jdk):
            ok(f"JDK установлена: {jdk}")
            hint(f"Java: {jdk}/bin/java")
            return True
    err("JDK распакована, но не прошла проверку")
    return False


def mc_java_major(mc_version):
    """Какая Java нужна версии MC: 21 (1.20.5+), 17 (1.17–1.20.4), 8 (старые).

    None — версия не распознана (снапшот/модпак): ничего не форсируем."""
    m = re.match(r"^1\.(\d+)(?:\.(\d+))?$", str(mc_version or ""))
    if not m:
        return None
    minor = int(m.group(1))
    patch = int(m.group(2) or 0)
    if minor > 20 or (minor == 20 and patch >= 5):
        return 21
    if minor >= 17:
        return 17
    return 8


def find_java_for(major):
    """Портативная JDK конкретного major из JAVA_DIR: (bin, home, статус)."""
    if JAVA_DIR.exists():
        for jdk in JAVA_DIR.glob(f"jdk-{major}*"):
            if _check_jdk(jdk):
                return str(jdk / "bin" / "java"), str(jdk), "OK (портативная)"
    return None, None, "не найдена"


def ensure_java_for_mc(mc_version):
    """MC 1.20.5+ требует Java 21: ставит портативную JDK 21, если её нет.

    Никогда не роняет установку игры — только предупреждает и подсказывает
    путь, который надо выбрать в настройках Java у LL/Prism."""
    try:
        if mc_java_major(mc_version) != 21:
            return None
        _jb, jh, _st = find_java_for(21)
        if jh:
            return jh
        info(f"Minecraft {mc_version} требует Java 21 — ставлю портативную JDK 21...")
        if install_portable_java(21):
            _jb, jh, _st = find_java_for(21)
            if jh:
                hint(f"В настройках лаунчера (раздел Java) укажи: {jh}/bin/java")
                return jh
        warn("JDK 21 не скачалась — новые версии MC могут не запуститься")
        return None
    except Exception as e:
        debug.dbg_exc(e, "ensure_java_for_mc")
        return None


def cmd_install_java():
    java_bin, java_home, status = find_java()
    if java_home:
        ok(f"Java с GUI уже есть: {java_home}")
        return
    warn(f"Java: {status}")
    print()
    info("Для OptiFine installer нужна Java с GUI (AWT).")
    hint("Скачаю портативную JDK 17 в ~/java (200 МБ)?")
    try:
        answer = input(f"{MAGENTA}Скачать? [Y/n]: {RESET}").strip().lower()
    except (KeyboardInterrupt, EOFError):
        return
    if answer not in ("", "y", "yes", "д", "да"):
        info("Отменено.")
        return
    install_portable_java()
