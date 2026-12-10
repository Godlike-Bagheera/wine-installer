"""netcheck: диагностика зеркал GitHub для сетей РФ (без root).

Пробит КАЖДОЕ зеркало (raw / github-raw / jsdelivr / gh-прокси / codeload /
api.github.com / релизный ассет), печатает OK/FAIL и время, кеширует
рабочее. HTML-заглушки провайдера считаются FAIL. Подсказки по прокси и
системному CA (аналог curl error 60) — в выводе.
"""
import time
import urllib.request

from modules import debug
from modules.colors import ok, err, info, warn, hint, CYAN, RESET
from modules.config import (
    SELFUPDATE_OWNER, SELFUPDATE_REPO, SELFUPDATE_BRANCH, gh_proxies,
)
from modules.download import open_checked, remember_mirror_speed


def _probe(url, timeout=12, accept=None):
    """(ok, seconds, detail) — GET первых байтов, HTML-заглушка = FAIL."""
    t0 = time.time()
    headers = {"User-Agent": "wine-installer-netcheck"}
    if accept:
        headers["Accept"] = accept
    try:
        req = urllib.request.Request(url, headers=headers)
        with open_checked(req, timeout) as r:
            data = r.read(256)
            code = getattr(r, "status", 200)
        dt = time.time() - t0
        html = data.lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith(
            (b"<!doctype html", b"<html"))
        if code == 200 and data and not html:
            return True, dt, f"HTTP {code}"
        return False, dt, f"HTTP {code}" + (" HTML-заглушка" if html else " пусто")
    except Exception as e:
        return False, time.time() - t0, str(e)[:80]


def _endpoints():
    o, r, b = SELFUPDATE_OWNER, SELFUPDATE_REPO, SELFUPDATE_BRANCH
    raw = f"https://raw.githubusercontent.com/{o}/{r}/{b}/README.md"
    eps = [
        ("raw.githubusercontent.com", raw, None),
        ("github.com (raw-редирект)", f"https://github.com/{o}/{r}/raw/{b}/README.md", None),
        ("jsdelivr", f"https://cdn.jsdelivr.net/gh/{o}/{r}@{b}/README.md", None),
        ("codeload.github.com", f"https://codeload.github.com/{o}/{r}/tar.gz/refs/heads/{b}", None),
        ("GitHub (архив)", f"https://github.com/{o}/{r}/archive/refs/heads/{b}.tar.gz", None),
        ("api.github.com", f"https://api.github.com/repos/{o}/{r}/contents/README.md?ref={b}",
         "application/vnd.github.raw"),
        ("github.com (релиз-ассет)",
         "https://github.com/doitsujin/dxvk/releases/download/v2.4.1/dxvk-2.4.1.tar.gz", None),
    ]
    for name, prefix in gh_proxies():
        eps.append((name, prefix + raw, None))
    return eps


def cmd_netcheck(arg=""):
    """Пробит все зеркала, печатает OK/FAIL, кеширует рабочее."""
    info("netcheck: проверяю зеркала GitHub (это может занять ~30 с)...")
    results = []
    for name, url, accept in _endpoints():
        good, dt, detail = _probe(url, accept=accept)
        results.append((name, good, dt, detail))
        mark = f"{CYAN}OK{RESET}  " if good else "FAIL"
        print(f"  [{mark}] {name:28} {dt:5.2f}s  {detail}")
        if good:
            # скорость в КБ/с условная (256 байт), важна сортировка по времени
            remember_mirror_speed(name, 1000.0 / max(dt, 0.01))
    working = [r for r in results if r[1]]
    print()
    if working:
        best = min(working, key=lambda r: r[2])
        ok(f"Рабочих зеркал: {len(working)}/{len(results)}; лучшее: {best[0]} ({best[2]:.2f}s)")
        try:
            from modules.settings import load_settings, save_settings
            s = load_settings()
            s["netcheck_best"] = best[0]
            save_settings(s)
        except Exception as e:
            debug.dbg_exc(e, "netcheck/save")
    else:
        err("Ни одно зеркало не доступно")
        hint("Проверь сеть/прокси. Корпоративный MITM (аналог curl error 60):")
        hint(" _system CA: /etc/pki/tls/certs/ca-bundle.crt (уже подхватывается)")
        hint("  прокси: settings.json -> \"proxy\": \"http://host:port\"")
        hint("  крайний вариант (небезопасно): WI_INSECURE_SSL=1")
    return True
