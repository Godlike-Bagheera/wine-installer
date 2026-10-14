"""Инфраструктура: тесты можно запускать И как скрипты (python tests/test_x.py,
так делает CI), И через pytest (pytest / pytest tests/).

Как это работает:
* Каждый test_*.py — standalone-скрипт: код верхнего уровня печатает
  результаты проверок и вызывает sys.exit(1) при провале. Обычный сбор
  pytest таких файлов ломается ещё на стадии collection: модуль
  импортируется целиком, его side-effects и sys.exit срабатывают внутри
  collection. Поэтому хук pytest_pycollect_makemodule возвращает None для
  наших скриптов — стандартный Python-сборщик (Module/Package) их не
  импортирует ни при `pytest`, ни при `pytest tests/test_x.py`
  (initpath-аргументы тоже проходят через этот хук).
* Вместо этого здесь определён явный wrapper-тест test_standalone_scripts,
  который параметризует все файлы tests/test_*.py и выполняет каждый из них
  отдельным subprocess'ом (интерпретатором текущего pytest-процесса).
  Код возврата транслируется в успех/провал теста, вывод показывается при
  падении. Скрипты при этом НЕ импортируются в процесс pytest.
* Изоляция HOME: каждый standalone-скрипт получает СВОЮ свежую temp-папку
  (её путь приходит в subprocess через env HOME + WI_FAKE_HOME=1, см.
  test_standalone_scripts), а WI_FAKE_HOME=1 запрещает config._resolve_home()
  фолбэк на passwd-дом (/root): иначе под root при недоступном fake-HOME
  фолбек вернул бы реальный /root и тесты начали бы трогать ~/.minecraft
  настоящего пользователя (FileExistsError на /root/.minecraft).
  Раньше HOME подменялся один раз при импорте conftest — это ломало
  повторные прогоны: скрипты пишут миры в $HOME/.minecraft/saves, после
  первого прогона там остаётся «New World», и e2e-проверки loadworlds
  начинали падать («уже есть в игре — пропускаю»).
"""
import glob
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = ROOT / "tests"

# --- изоляция fake-HOME -----------------------------------------------------
# ВАЖНО: os.environ["HOME"] здесь НЕ подменяется глобально. Скрипты получают
# свою temp-папку через env конкретного subprocess (см. test_standalone_scripts):
# общий HOME на весь pytest-процесс делал повторные прогоны несопоставимыми —
# остатки ~/.minecraft/saves от первого прогона сбивали e2e-проверки loadworlds.
# Для прямых вызовов хуков сбора (pytest tests/test_x.py без wrapper'а) ставим
# безобидный несуществующий HOME: с WI_FAKE_HOME=1 config не делает фолбэк на
# passwd-дом (/root), а модуль-скрипт в процессе pytest всё равно не импортируется.
os.environ.setdefault("WI_FAKE_HOME", "1")
if not os.environ.get("HOME", "").startswith("/tmp/fakehome"):
    os.environ["HOME"] = "/tmp/fakehome_pytest_unused"


def _discover_scripts():
    """Все standalone-скрипты tests/test_*.py (список не хардкодится)."""
    return sorted(glob.glob(str(TESTS_DIR / "test_*.py")))


# Совместимость с pytest 9.x: там hookwrapper'ы deprecated и удалены, а
# стандартный Python-сборщик может импортировать test_*.py раньше нашего
# collect_file-хука. Импорт standalone-скрипта = выполнение кода верхнего
# уровня в чужом HOME (ошибки collection). Единственный надёжный перехват
# ДО импорта — pytest_collect_file ниже: он вызывается для каждого файла до
# создания Module-коллектора, и возвращённый _NoCollect полностью заменяет
# обычный сбор (pytest_pycollect_makemodule не определяем сознательно — см.
# комментарий выше). Реальный запуск скриптов делает wrapper
# test_standalone_scripts отдельными subprocess'ами со свежим fake-HOME.


def pytest_collect_file(file_path, parent):
    """Отключает сбор standalone-скриптов стандартным Python-сборщиком.

    Возвращаем КОЛЛЕКТОР (_NoCollect) с нулём детей, а НЕ Item-заглушку:
    Item — листовый узел, и после его возврата pytest считает файл собранным,
    но часть версий pytest всё равно допускает повторный импорт test_*.py
    обычным python-плагингом. Импорт standalone-скрипта = выполнение кода
    верхнего уровня в процессе pytest (чужой HOME, остатки ~/.minecraft от
    предыдущих прогонов -> ложные FAIL и ошибки collection). Collector же
    раскрывается через collect() -> [], и сам файл НИКОГДА не импортируется.
    Работает и для `pytest`, и для `pytest tests/`, и для явного
    `pytest tests/test_x.py`: initpath-аргументы тоже проходят через этот
    хук. Реальный запуск скриптов делает wrapper test_standalone_scripts
    отдельными subprocess'ами со свежим fake-HOME.
    """
    path = Path(str(file_path))
    if path.parent == TESTS_DIR and path.name.startswith("test_") \
            and path.suffix == ".py":
        return _NoCollect.from_parent(parent, path=path, name=path.name)
    return None


class _NoCollect(pytest.Collector):
    """Collector-заглушка: собирает 0 детей, standalone-скрипт не импортируется."""

    def collect(self):
        return []


@pytest.mark.parametrize("script_path", _discover_scripts())
def test_standalone_scripts(script_path):
    """Каждый tests/test_*.py выполняется как отдельный скрипт.

    Изоляция: каждому скрипту выдаётся СВОЯ свежая temp-папка в качестве
    HOME (фолбэка на /root нет благодаря WI_FAKE_HOME=1) — прогоны
    полностью независимы и повторяемы, остатки ~/.minecraft от предыдущих
    запусков не влияют на результат. Папка удаляется после прогона.
    """
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    fake_home = tempfile.mkdtemp(prefix="fakehome_pytest_")
    env["HOME"] = fake_home
    env["WI_FAKE_HOME"] = "1"
    try:
        proc = subprocess.run(
            [sys.executable, script_path],
            capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=300,
        )
    finally:
        shutil.rmtree(fake_home, ignore_errors=True)
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        pytest.fail(f"{Path(script_path).name}: код возврата {proc.returncode}\n"
                    f"--- вывод скрипта ---\n{output}")
