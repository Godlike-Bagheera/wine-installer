"""mc-doctor: диагностика сети техникума для Minecraft (TLS/DNS/блокировки).

Проверяет ключевые хосты Mojang/Legacy/Modrinth двумя стеками: Python
(open_checked) и Java (мини TLSTest с env лаунчера). При MITM-подмене TLS
строит починенный truststore (cacerts JDK + корень прокси) и выставляет
JAVA_TOOL_OPTIONS, чтобы Legacy Launcher доверял сертификату сети.
"""
import os
import ssl
import socket
import shutil
import subprocess
import tempfile
from pathlib import Path
from modules import debug, net, state
from modules.colors import ok, info, warn, err, hint, CYAN, BOLD, RESET
from modules.config import WINE_DIR, SYSTEM_TRUSTSTORE_PASSWORD
from modules.download import open_checked
from modules.java import find_java

HOSTS = [
    ("launchermeta", "https://launchermeta.mojang.com/mc/game/version_manifest.json"),
    ("piston-meta", "https://piston-meta.mojang.com/mc/game/version_manifest.json"),
    ("piston-data", "https://piston-data.mojang.com/"),
    ("resources", "https://resources.download.minecraft.net/"),
    ("libraries", "https://libraries.minecraft.net/"),
    ("sessionserver", "https://sessionserver.mojang.com/"),
    ("auth.llaun.ch", "https://auth.llaun.ch/"),
    ("dl.legacylauncher", "https://dl.legacylauncher.ru/legacy/installer"),
    ("mps.fastrepo", "https://mps.fastrepo.org/"),
    ("api.modrinth", "https://api.modrinth.com/v2/"),
    ("cdn.modrinth", "https://cdn.modrinth.com/"),
    ("github", "https://github.com/"),
    ("ghfast", "https://ghfast.top/"),
]

_TLS_TEST_JAVA = (
    "import java.net.*;\n"
    "public class TLSTest {\n"
    "  public static void main(String[] a) {\n"
    "    try {\n"
    "      HttpURLConnection c = (HttpURLConnection) new URL(a[0]).openConnection();\n"
    "      c.setConnectTimeout(8000); c.setReadTimeout(8000);\n"
    "      c.setRequestMethod(\"HEAD\");\n"
    "      System.out.println(\"OK \" + c.getResponseCode());\n"
    "    } catch (Throwable e) {\n"
    "      System.out.println(\"ERR \" + e);\n"
    "      Throwable t = e.getCause();\n"
    "      while (t != null) { System.out.println(\"CAUSE \" + t); t = t.getCause(); }\n"
    "    }\n"
    "  }\n"
    "}\n"
)


def _py_check(url):
    """(строка-статус, ok) для Python-стека через open_checked."""
    import urllib.request
    import urllib.error
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
        r = open_checked(req, 12)
        code = getattr(r, "status", 200)
        r.close()
        return f"OK ({code})", True
    except urllib.error.HTTPError as e:
        return f"OK (HTTP {e.code})", True
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in str(reason):
            return "TLS: не доверен", False
        return f"Сеть: {reason}", False
    except ssl.SSLError:
        return "TLS: не доверен", False
    except Exception as e:
        return f"Сеть: {e}", False


def _java_check(url, env, test_cp=None):
    """Запускает мини TLSTest с env лаунчера; классифицирует сбой.

    test_cp — каталог с уже скомпилированным TLSTest (cmd_mc_doctor
    компилирует один раз на все хосты). None — компилируем на месте."""
    _jb, jh, _st = find_java()
    if not jh:
        return "Java недоступна (install-java)"
    javac = Path(jh) / "bin" / "javac"
    java = Path(jh) / "bin" / "java"
    if not javac.exists() or not java.exists():
        return "JDK без javac/java"
    try:
        if test_cp is not None:
            r = subprocess.run([str(java), "-cp", str(test_cp), "TLSTest", url],
                               env=env, capture_output=True, text=True, timeout=30)
            out = (r.stdout or "") + (r.stderr or "")
        else:
            with tempfile.TemporaryDirectory(prefix="mcdoctor_") as td:
                src = Path(td) / "TLSTest.java"
                src.write_text(_TLS_TEST_JAVA, encoding="utf-8")
                c = subprocess.run([str(javac), str(src)], cwd=td,
                                   capture_output=True, text=True, timeout=60)
                if c.returncode != 0:
                    return "javac: ошибка компиляции"
                r = subprocess.run([str(java), "-cp", td, "TLSTest", url],
                                   env=env, capture_output=True, text=True, timeout=30)
                out = (r.stdout or "") + (r.stderr or "")
    except Exception as e:
        debug.dbg_exc(e, "mcdoctor/_java_check")
        return f"Java: {e}"
    if "OK " in out:
        return "OK"
    low = out.lower()
    if "pkix" in low or "sun.security.provider.certpath" in low or "unable to find valid certification" in low:
        return "TLS: не доверен (PKIX)"
    if "unknownhost" in low:
        return "DNS: хост не резолвится"
    if "connectexception" in low or "sockettimeout" in low or "connection refused" in low or "connect timed out" in low:
        return "Сеть: соединение заблокировано"
    return "Сбой (см. лог)"


def build_fixed_truststore(host):
    """cacerts JDK + корень MITM-прокси из handshake -> mc-truststore.jks."""
    _jb, jh, _st = find_java()
    if not jh:
        warn("JDK не найдена — не собрать truststore (install-java)")
        return None
    cacerts = Path(jh) / "lib" / "security" / "cacerts"
    keytool = Path(jh) / "bin" / "keytool"
    if not cacerts.exists() or not keytool.exists():
        warn("В JDK нет cacerts/keytool")
        return None
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((host, 443), timeout=12) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ss:
                der = ss.getpeercert(binary_form=True)
        if not der:
            warn("Не получить сертификат прокси")
            return None
        pem = ssl.DER_cert_to_PEM_cert(der)
    except Exception as e:
        debug.dbg_exc(e, "mcdoctor/handshake")
        warn(f"Handshake с {host}: {e}")
        return None
    try:
        out_dir = WINE_DIR / "mcdoctor"
        out_dir.mkdir(parents=True, exist_ok=True)
        pem_path = out_dir / "mitm-root.pem"
        state.atomic_write_text(pem_path, pem)
        net.invalidate_ctx_cache()
        ok(f"Корень прокси сохранён: {pem_path} — Python-загрузки тоже доверяют сети")
        dest = out_dir / "mc-truststore.jks"
        shutil.copy2(cacerts, dest)
        r = subprocess.run(
            [str(keytool), "-importcert", "-alias", "mitm-proxy-root",
             "-file", str(pem_path), "-keystore", str(dest),
             "-storepass", SYSTEM_TRUSTSTORE_PASSWORD, "-noprompt"],
            capture_output=True, text=True, timeout=60,
        )
        if r.returncode == 0:
            return dest
        warn(f"keytool importcert: {(r.stdout + r.stderr).strip()[:200]}")
        return None
    except Exception as e:
        debug.dbg_exc(e, "mcdoctor/build_truststore")
        return None


def cmd_mc_doctor():
    """Отчёт Python+Java по хостам; при MITM — починка truststore."""
    from modules.minecraft import (
        _find_system_truststore, _truststore_ok, _java_env_with_truststore,
    )
    print(f"\n{BOLD}mc-doctor: диагностика сети Minecraft{RESET}")
    ts = _find_system_truststore()
    if ts:
        if _truststore_ok(ts):
            ok(f"Системный truststore валиден: {ts}")
        else:
            warn(f"Системный truststore битый/нечитаем: {ts}")
    else:
        warn("Системный Java-truststore не найден")
    env = _java_env_with_truststore()
    _jb, jh, _st = find_java()
    if not jh:
        hint("Java не найдена — Java-проверки пропущены (install-java)")
    print(f"\n  {CYAN}{'хост':20} {'Python':24} Java{RESET}")
    mitm = False
    first_tls_host = None
    # TLSTest компилируется ОДИН раз на все хосты: раньше javac запускался
    # в _java_check для каждого хоста (13 компиляций — до минуты ожидания).
    test_cp = None
    if jh and (Path(jh) / "bin" / "javac").exists():
        td = tempfile.mkdtemp(prefix="mcdoctor_")
        try:
            src = Path(td) / "TLSTest.java"
            src.write_text(_TLS_TEST_JAVA, encoding="utf-8")
            c = subprocess.run([str(Path(jh) / "bin" / "javac"), str(src)], cwd=td,
                               capture_output=True, text=True, timeout=60)
            if c.returncode == 0:
                test_cp = td
        except Exception as e:
            debug.dbg_exc(e, "mcdoctor/compile_once")
    try:
        for label, url in HOSTS:
            py_status, _py_ok = _py_check(url)
            java_status = _java_check(url, env, test_cp=test_cp) if jh else "—"
            print(f"  {label:20} {py_status:24} {java_status}")
            if "TLS" in py_status or "PKIX" in java_status:
                mitm = True
                if first_tls_host is None:
                    first_tls_host = url.split("//", 1)[-1].split("/", 1)[0]
    finally:
        if test_cp:
            shutil.rmtree(test_cp, ignore_errors=True)
    print()
    if mitm:
        warn("Похоже, сеть подменяет TLS (MITM-прокси техникума).")
        host = first_tls_host or "launchermeta.mojang.com"
        info(f"Собираю починенный truststore из сертификата {host}...")
        fixed = build_fixed_truststore(host)
        if fixed:
            ok(f"Починенный truststore: {fixed}")
            os.environ["JAVA_TOOL_OPTIONS"] = (
                f"-Djavax.net.ssl.trustStore={fixed} "
                f"-Djavax.net.ssl.trustStorePassword={SYSTEM_TRUSTSTORE_PASSWORD} "
                f"-Djavax.net.ssl.trustStoreType=JKS"
            )
            hint("JAVA_TOOL_OPTIONS выставлен. Перезапусти legacy — он подхватит store.")
            hint("Python-загрузки доверяют корню прокси через mcdoctor/mitm-root.pem.")
        else:
            err("Не собрать truststore. Положи корень прокси в доверие системы.")
            hint("Крайний вариант: WI_INSECURE_SSL=1 (небезопасно, см. README)")
    else:
        ok("TLS-подмены не обнаружено. Если legacy всё равно падает — см. лог LOG_DIR.")
    print()
