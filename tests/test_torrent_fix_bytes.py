#!/usr/bin/env python3
"""torrent_fix.sanitize_config: байтовая точность правки INI.

Баг: конфиг читался decode("utf-8","replace") и писался обратно encode("utf-8") —
любые НЕ-UTF-8 байты в чужих строках (путь в cp1251/latin-1, бинарный мусор)
заменялись на U+FFFD при правке свободного ключа. Инвариант «никогда не портим
чужое» нарушался. Тест ловит порчу и проверяет контракты (CRLF, unicode,
идемпотентность, только free-ключи, чужие секции не трогаем)."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_sanitize_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import torrent_fix as tf  # noqa: E402

fails = []


def check(name, cond):
    print(f"  {'OK ' if cond else 'FAIL'} {name}")
    if not cond:
        fails.append(name)


tmp = Path(tempfile.mkdtemp(prefix="sanitize_"))


def write(name, data):
    p = tmp / name
    p.write_bytes(data)
    return p


print("== 1. НЕ-UTF-8 байты в чужой строке сохраняются при правке free-ключа ==")
raw = (b"[Preferences]\r\n"
       b"Connection\\Interface=eth0\r\n"
       b"[AutoRun]\r\n"
       b"Path=\xff\xfe\xd0\xc0\r\n")
p = write("bad_utf8.conf", raw)
changed = tf.sanitize_config(p)
out = p.read_bytes()
check("изменён только free-ключ", changed == ["Connection\\Interface"])
check("free-ключ сброшен", b"Connection\\Interface=\r\n" in out)
check("чужая строка с НЕ-UTF-8 байтами цела байт-в-байт",
      b"Path=\xff\xfe\xd0\xc0\r\n" in out)
check("нет подстановки U+FFFD", b"\xef\xbf\xbd" not in out)

print("== 2. валидный unicode + CRLF: чужие строки байт-в-байт ==")
raw2 = ("[Preferences]\r\n"
        "Connection\\Interface=eth0\r\n"
        "Network\\Proxy\\Type=2\r\n"
        "[BitTorrent]\r\n"
        "Session\\Port=6881\r\n"
        "Downloads\\SavePath=/home/юзер/Загрузки\r\n").encode("utf-8")
p2 = write("unicode.conf", raw2)
ch2 = tf.sanitize_config(p2)
out2 = p2.read_bytes()
check("изменены только free-ключи", set(ch2) == {"Connection\\Interface", "Network\\Proxy\\Type"})
check("порт не тронут", b"Session\\Port=6881\r\n" in out2)
check("unicode-путь цел", "Downloads\\SavePath=/home/юзер/Загрузки\r\n".encode("utf-8") in out2)
check("CRLF сохранён", out2.count(b"\r\n") == raw2.count(b"\r\n"))

print("== 3. идемпотентность: повтор=[] и mtime не меняется ==")
mt = p2.stat().st_mtime_ns
again = tf.sanitize_config(p2)
check("повторный вызов = []", again == [])
check("mtime не изменился", p2.stat().st_mtime_ns == mt)
check("байты не изменились", p2.read_bytes() == out2)

print("== 4. free-ключи уже свободны + НЕ-UTF-8 в чужой строке -> файл не трогаем ==")
raw4 = (b"[Preferences]\n"
        b"Connection\\Interface=\n"
        b"[Misc]\n"
        b"Junk=\x80\x81\x82\n")
p4 = write("already_free.conf", raw4)
mt4 = p4.stat().st_mtime_ns
ch4 = tf.sanitize_config(p4)
check("изменений нет", ch4 == [])
check("файл не перезаписан (mtime)", p4.stat().st_mtime_ns == mt4)
check("байты идентичны", p4.read_bytes() == raw4)

print("== 5. одноимённый ключ в ЧУЖОЙ секции не трогаем ==")
raw5 = (b"[BitTorrent]\n"
        b"Connection\\Interface=eth9\n"
        b"[Preferences]\n"
        b"Network\\Proxy\\IP=1.2.3.4\n")
p5 = write("other_section.conf", raw5)
ch5 = tf.sanitize_config(p5)
out5 = p5.read_bytes()
check("изменён только Preferences-ключ", ch5 == ["Network\\Proxy\\IP"])
check("чужая секция цела", b"[BitTorrent]\nConnection\\Interface=eth9\n" in out5)

print("== 6. НЕ-UTF-8 в СТАРОМ значении free-ключа: сброс корректен, прочее цело ==")
raw6 = (b"[Preferences]\n"
        b"Network\\Proxy\\IP=\xff\xfe\n"
        b"[Keep]\n"
        b"Data=\x90\x91\n")
p6 = write("free_garbage.conf", raw6)
ch6 = tf.sanitize_config(p6)
out6 = p6.read_bytes()
check("free-ключ сброшен", ch6 == ["Network\\Proxy\\IP"] and b"Network\\Proxy\\IP=\n" in out6)
check("чужая строка цела", b"Data=\x90\x91\n" in out6)

print("== 7. пустой/отсутствующий конфиг -> [] без исключений ==")
p7 = write("empty.conf", b"")
check("пустой -> []", tf.sanitize_config(p7) == [])
check("отсутствующий -> []", tf.sanitize_config(tmp / "nope.conf") == [])

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    for n in fails:
        print("  FAIL:", n)
    sys.exit(1)
print("ВСЕ ПРОВЕРКИ БАЙТОВОЙ ТОЧНОСТИ SANITIZE ПРОЙДЕНЫ")
