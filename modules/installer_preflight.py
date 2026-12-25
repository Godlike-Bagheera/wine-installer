"""Preflight установщиков: MFC42 заранее, до первого запуска Inno Setup.

Класс isskin-репаков: мастер со скином грузит isskin.dll, которому нужен
нативный MFC42. Пробуем доставить MFC42 winetricks'ом ДО первого запуска;
не вышло (нет cabextract/сети) — помечаем exe на тихую установку
(/VERYSILENT: мастер со скином не создаётся). Один раз на exe (флаг
mfc42_preflight), лаунчер не роняем никогда.
"""
import re
from pathlib import Path

from modules import debug
from modules.colors import ok, info, warn, hint

_INSTALLER_RX = re.compile(r"(setup|install|installer)", re.I)


def maybe_preflight(path):
    """Только .exe с именем под (setup|install|installer). True — что-то делали."""
    try:
        p = Path(path)
        if p.suffix.lower() != ".exe" or not _INSTALLER_RX.search(p.name):
            return False
        from modules import autofix
        if autofix.get_fixes(p).get("mfc42_preflight"):
            return False
        if autofix._mfc42_installed(p):
            return False
        autofix.set_fix(p, "mfc42_preflight", True)
        if autofix.srep_repack(exe_path=p):
            # SREP-репак (R.G. Mechanics): MFC42//VERYSILENT/innoextract не лечат.
            warn("Установщик: репак с SREP-распаковщиком (R.G. Mechanics) — под Wine не ставится.")
            hint(autofix.SREP_HINT)
            return True
        info("Установщик: заранее доставляю MFC42 (Inno Setup со скином ISSkin)...")
        try:
            from modules import winetricks
            if winetricks.download_winetricks():
                winetricks.install_via_winetricks(["mfc42"], set(), exe_path=p)
        except Exception as e:
            debug.dbg_exc(e, "preflight/winetricks")
        if autofix._mfc42_installed(p):
            ok("MFC42 доставлен — установщик пойдёт с обычным мастером")
        else:
            autofix.set_fix(p, "inno_silent", True)
            warn("MFC42 доставить не удалось — первый запуск установщика будет тихим (/VERYSILENT).")
            hint("Не подойдёт тихая установка — распакуй репак innoextract и запускай игру напрямую.")
        return True
    except Exception as e:
        debug.dbg_exc(e, "preflight")
        return False
