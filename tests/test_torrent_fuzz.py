#!/usr/bin/env python3
"""Фазз-тесты torrent_fix (пункт 8): случайные/битые входы, инвариант
«никогда не портим чужое». Фиксированный seed — воспроизводимо.
Регрессионная страховка: зелёная на текущем коде."""
import os
import random
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["HOME"] = tempfile.mkdtemp(prefix="fakehome_fuzz_")
os.environ["WI_FAKE_HOME"] = "1"

from modules import torrent_fix as tf  # noqa: E402

fails = []


def check(name, cond):
    if not cond:
        fails.append(name)
        print("FAIL " + name)


rng = random.Random(20261222)
tmp = Path(tempfile.mkdtemp(prefix="fuzz_"))
FREE = tf._FREE_KEYS
EOLS = ["\n", "\r\n"]
VALUES = ["", "eth0", "192.168.1.5", "юникод-значение", "  spaced  ", "0", "false"]

print("== INI: 300 случайных конфигов ==")
for i in range(300):
    lines = []
    sections = ["[Preferences]", "[BitTorrent]", "[LegalNotice]", "[Секция]"]
    rng.shuffle(sections)
    for sec in sections:
        lines.append(sec + rng.choice(EOLS))
        for _ in range(rng.randrange(0, 8)):
            if sec == "[Preferences]" and rng.random() < 0.6:
                k = rng.choice(list(FREE))
                v = rng.choice([FREE[k]] + VALUES)
            else:
                k = rng.choice(["Session\\Port", "Downloads\\SavePath", "КлючЮникод", "SomeKey"])
                v = rng.choice(VALUES)
            lines.append(f"{k}={v}" + rng.choice(EOLS))
        if rng.random() < 0.5:
            lines.append(rng.choice(EOLS))
        if rng.random() < 0.3:
            lines.append("# комментарий" + rng.choice(EOLS))
    original = "".join(lines).encode("utf-8")
    p = tmp / f"cfg_{i}.conf"
    p.write_bytes(original)
    changed = tf.sanitize_config(p)
    check(f"ini{i}: только free-ключи в результате", all(k in FREE for k in changed))
    out_lines = p.read_bytes().decode("utf-8").splitlines(keepends=True)
    orig_lines = original.decode("utf-8").splitlines(keepends=True)
    check(f"ini{i}: число строк сохранено", len(orig_lines) == len(out_lines))
    section = None
    for a, b in zip(orig_lines, out_lines):
        s = a.strip()
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1]
            check(f"ini{i}: заголовок цел", a == b)
            continue
        if section == "Preferences" and "=" in a and a.partition("=")[0].strip() in FREE:
            continue
        check(f"ini{i}: чужая строка байт-в-байт", a == b)
    mtime = p.stat().st_mtime_ns
    again = tf.sanitize_config(p)
    check(f"ini{i}: идемпотентность (повтор=[])", again == [])
    check(f"ini{i}: mtime не изменился", p.stat().st_mtime_ns == mtime)

print("== INI: 200 битых byte-входов — без исключений ==")
for i in range(200):
    p = tmp / f"broken_{i}.conf"
    p.write_bytes(rng.randbytes(rng.randrange(0, 4096)))
    try:
        tf.sanitize_config(p)
    except Exception as e:
        check(f"broken{i}: без исключений ({e})", False)

print("== bencode: 300 случайных снимков ==")
P_OLD, P_NEW = tf._PATCHES[0]
A_OLD, A_NEW = tf._PATCHES[1]


def filler(n):
    return bytes(rng.randrange(128, 256) for _ in range(n))


for i in range(300):
    d = tmp / f"bt_{i}"
    d.mkdir()
    expect = {"paused": 0, "auto_managed": 0, "corrupt": 0}
    originals = {}
    for j in range(2):
        np_, na = rng.randrange(0, 4), rng.randrange(0, 4)
        parts = [filler(rng.randrange(1, 40))]
        inserts = [P_OLD] * np_ + [A_OLD] * na
        rng.shuffle(inserts)
        for ins in inserts:
            parts.append(ins)
            parts.append(filler(rng.randrange(1, 40)))
        blob = b"".join(parts)
        name = f"s{j}.fastresume"
        (d / name).write_bytes(blob)
        originals[name] = blob
        expect["paused"] += np_
        expect["auto_managed"] += na
    empty_expected = rng.random() < 0.3
    if empty_expected:
        (d / "empty.fastresume").write_bytes(b"")
        expect["corrupt"] = 1
    alien = filler(64)
    (d / "x.torrent").write_bytes(alien)
    (d / "notes.txt").write_text("чужой файл")
    counts = tf.heal_fastresume(d)
    check(f"ben{i}: counts совпадают", counts == expect)
    for name, blob in originals.items():
        new = (d / name).read_bytes()
        check(f"ben{i}: длина не изменилась", len(new) == len(blob))
        restored = new.replace(P_NEW, P_OLD).replace(A_NEW, A_OLD)
        check(f"ben{i}: обратная замена восстанавливает оригинал", restored == blob)
    check(f"ben{i}: чужие файлы целы",
          (d / "x.torrent").read_bytes() == alien
          and (d / "notes.txt").read_text() == "чужой файл")
    again = tf.heal_fastresume(d)
    check(f"ben{i}: повторный heal=0",
          again == {"paused": 0, "auto_managed": 0, "corrupt": 0})
    if any(expect.values()):
        check(f"ben{i}: backup создан", d.with_name(d.name + ".wi-bak").is_dir())
    if empty_expected:
        q = d.with_name(d.name + ".wi-corrupt")
        check(f"ben{i}: пустой снимок в карантине", (q / "empty.fastresume").exists())

print()
if fails:
    print(f"ПРОВАЛЕНО: {len(fails)}")
    sys.exit(1)
print("ФАЗЗ-ИНВАРИАНТЫ TORRENT_FIX СОБЛЮДЕНЫ")
