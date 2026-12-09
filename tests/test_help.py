"""Проверки плоской справки (modules/help.py): полнота, описания, один список."""
import io
import os
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("WI_FAKE_HOME", "1")

from modules import help as help_mod  # noqa: E402
from modules.ui import COMMAND_REGISTRY, ARGS_COMMANDS, EXIT_COMMANDS  # noqa: E402
from modules.config import EXPECTED_COMMANDS  # noqa: E402


def check(name, cond):
    print(("OK  " if cond else "FAIL ") + name)
    assert cond, name


ANSI = re.compile(r"\x1b\[[0-9;]*m")


def capture_render(registry=None, args=None, exits=None):
    buf = io.StringIO()
    with redirect_stdout(buf):
        help_mod.render(
            COMMAND_REGISTRY if registry is None else registry,
            ARGS_COMMANDS if args is None else args,
            EXIT_COMMANDS if exits is None else exits,
        )
    return ANSI.sub("", buf.getvalue())


# ── полнота: каждая команда реестров имеет непустое описание ──
all_keys = set(COMMAND_REGISTRY) | set(ARGS_COMMANDS) | set(EXIT_COMMANDS)
canon_names = {help_mod.canonical(k) for k in all_keys}
check("канонические команды == EXPECTED_COMMANDS", canon_names == set(EXPECTED_COMMANDS))
check("все ключи реестров известны (имя или синоним)",
      all(k in help_mod.COMMAND_HELP or k in help_mod.ALIASES for k in all_keys))
check("у каждой канонической команды есть описание",
      all(help_mod.COMMAND_HELP.get(c, "").strip() for c in canon_names))
check("smooth и game-doctor в COMMAND_HELP",
      "smooth" in help_mod.COMMAND_HELP and "game-doctor" in help_mod.COMMAND_HELP)

# ── никаких заглушек ──
bad = []
for c in sorted(canon_names):
    d = help_mod.COMMAND_HELP.get(c, "")
    low = d.lower()
    if (not d.strip() or d.strip() == c or "без описания" in low
            or "todo" in low or low.startswith(c + " —")):
        bad.append(c)
check("описания — не заглушки (не имя команды, не «без описания»/TODO)", not bad)
check("описания одной строкой, до ~90 символов",
      all("\n" not in d and len(d) <= 90 for d in help_mod.COMMAND_HELP.values()))

# ── синонимы корректны и не устарели ──
check("все синонимы ведут на канонические команды с описанием",
      all(v in help_mod.COMMAND_HELP for v in help_mod.ALIASES.values()))
check("все синонимы реально есть в реестрах",
      all(k in all_keys for k in help_mod.ALIASES))
check("синоним не ссылается сам на себя",
      all(k != v for k, v in help_mod.ALIASES.items()))
check("нет описаний для несуществующих команд",
      set(help_mod.COMMAND_HELP) == canon_names)

# ── describe: COMMAND_HELP -> алиас -> docstring ──
check("describe алиаса = описание канонической команды",
      help_mod.describe("плавно") == help_mod.COMMAND_HELP["smooth"])


def _doc_handler():
    """Первая строка докстринга."""


check("describe берёт первую строку docstring для новой команды",
      help_mod.describe("новаякоманда", _doc_handler) == "Первая строка докстринга.")

# ── вывод render: один плоский список ──
out = capture_render()
lines = out.splitlines()
cmd_lines = [ln for ln in lines if re.match(r"^  \S.* — ", ln)]
check("число строк со командами == числу канонических команд",
      len(cmd_lines) == len(canon_names))
check("нет заголовков групп/секций (──, ═══, ╔)",
      not any(("──" in ln or "═══" in ln or "╔" in ln) for ln in lines))
first = lines.index(cmd_lines[0])
last = lines.index(cmd_lines[-1])
check("список сплошной: между командами нет посторонних строк",
      all(re.match(r"^  \S.* — ", ln) for ln in lines[first:last + 1]))

# ── сортировка по каноническому имени, синонимы в той же строке ──
row_names = [ln.strip().split(" — ")[0].strip().split(" / ")[0] for ln in cmd_lines]
check("строки отсортированы по алфавиту канонического имени",
      row_names == sorted(canon_names))
check("алиасы не выводятся отдельными строками",
      not (set(row_names) & set(help_mod.ALIASES)))
row_labels = {ln.strip().split(" — ")[0].strip(): ln for ln in cmd_lines}
ok_aliases = True
for c in sorted(canon_names):
    synonyms = sorted(k for k in all_keys if help_mod.canonical(k) == c and k != c)
    label = " / ".join([c] + synonyms)
    if label not in row_labels:
        ok_aliases = False
check("синонимы каждой команды — в её строке через слэш", ok_aliases)
check("колонка описаний выровнена (одна позиция тире)",
      len({ln.index(" — ") for ln in cmd_lines}) == 1)

# ── динамичность: новая команда в реестре сразу попадает в меню ──
reg2 = dict(COMMAND_REGISTRY)
reg2["тесткоманда"] = _doc_handler
out2 = capture_render(registry=reg2)
check("новая команда из реестра появилась в справке (docstring)",
      any(re.match(r"^  тесткоманда\b.* — Первая строка докстринга\.", ln)
          for ln in out2.splitlines()))
check("после добавления команды строк ровно на одну больше",
      len([ln for ln in out2.splitlines() if re.match(r"^  \S.* — ", ln)])
      == len(canon_names) + 1)

print("\nВСЕ ПРОВЕРКИ СПРАВКИ ПРОЙДЕНЫ")
