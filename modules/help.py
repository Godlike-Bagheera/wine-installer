"""Плоская справка лаунчера: один алфавитный список всех команд.

Список строится ДИНАМИЧЕСКИ из реестров COMMAND_REGISTRY / ARGS_COMMANDS /
EXIT_COMMANDS (modules/ui.py) — новая команда попадает в справку автоматически
и не может «потеряться». Описания лежат в COMMAND_HELP (каноническое имя ->
текст), синонимы — в ALIASES (синоним -> каноническое имя). Запасной вариант
для будущих команд — первая строка docstring обработчика (describe).
"""
from modules.colors import CYAN, RESET, hint

# Что делает каждая каноническая команда и зачем она нужна (одна строка).
COMMAND_HELP = {
    "autofix": "Починить последнюю игру по логу: недостающие DLL, отключение DXVK, Wine staging",
    "bin": "Показать утилиты в bin/ (winetricks, aria2c и др.) с размерами",
    "cleanup": "Удалить кэш загрузок (архивы DXVK/JDK) с подтверждением — освободить место",
    "debug": "Показать статус отладки; debug on|off — подробный debug.log, report — архив",
    "debugreport": "Собрать логи, настройки и system-info в debug-report.tar.gz для разработчика",
    "desktop": "Создать ярлык игры на рабочем столе: desktop <имя.exe>",
    "download": "Скачать архив по URL в папку игр, распаковать и запустить найденный .exe",
    "dxvk": "Переустановить DXVK (DirectX→Vulkan) — ускоряет графику Windows-игр",
    "exit": "Выйти из лаунчера и остановить все фоновые игры",
    "export": "Упаковать историю и настройки в tar.gz для переноса на другой ПК",
    "fps": "Одна кнопка максимума FPS: диагностика, DXVK, GameMode, HUD fps, лимит файлов",
    "fo": "Fabulously Optimized под скачанную версию Minecraft (Fabric) — быстрый путь",
    "fo-autofix": "Починить .minecraft: битые профили/версии, пустые моды, докачать client.jar",
    "fonts": "Установить corefonts через winetricks — лечит отсутствующий/битый текст в играх",
    "freegames": "Открыть каталог бесплатных игр: номер — скачать, распаковать и запустить",
    "game-doctor": "Что мешает плавности: драйвер, Vulkan, DXVK, esync + отчёт в logs",
    "games": "Показать историю запусков и какие игры активны прямо сейчас",
    "gamestatus": "Показать активные игры: pid, время работы, путь к .exe и лог",
    "gamemode": "Вкл/выкл GameMode — повышает приоритет игры и FPS (нужен gamemoderun)",
    "gpu-temp": "Показать температуру и загрузку GPU (nvidia-smi или sensors)",
    "help": "Показать эту справку — все команды одним списком",
    "history": "Показать историю запусков: статус, давность и время в игре",
    "hud": "MangoHud: ровные 60 FPS — hud on|off|config, статистика GPU/CPU",
    "maxfps": "Одна кнопка максимума FPS: gamescope+FSR, gamemode, gplasync, без лимита 60",
    "install-java": "Скачать портативную JDK 17 в ~/java — нужна для OptiFine и Legacy",
    "legacy": "Установить Legacy Launcher (portable .jar на Java — обход бага Wine)",
    "loadworlds": "Вернуть миры Minecraft с Диска D обратно в .minecraft/saves",
    "log": "Показать последний лог игры — ошибки Wine и причина вылета",
    "mc-doctor": "Диагностика сети Minecraft (TLS/DNS/MITM) + починка Java-truststore",
    "mc-server": "Скачать портативный Paper-сервер для LAN (EULA и запуск — вручную)",
    "minecraft": "Открыть меню Minecraft: лаунчеры, модпаки, Java, миры, шейдеры",
    "netcheck": "Проверить зеркала GitHub (raw/codeload/api/прокси): OK/FAIL + кеш рабочего",
    "optpacks": "Сборки на оптимизацию: Fabulously Optimized и др. под скачанную версию",
    "optifine": "Скачать и установить OptiFine — FPS и шейдеры для Minecraft",
    "prism": "Установить Prism Launcher — нативный Linux-лаунчер Minecraft",
    "quiet": "Вкл/выкл тихий режим — скрывает шумные строки Wine в выводе",
    "reset": "Удалить Wine-префикс (с подтверждением) — пересоздастся при запуске игры",
    "saveworlds": "Скопировать миры Minecraft из saves на Диск D (бэкап всех инстансов)",
    "selfupdate": "Обновить сам лаунчер с GitHub через зеркала (проверка кода + бэкап)",
    "settings": "Показать/изменить настройки: quiet, gamemode, HUD, gamescope, срок логов",
    "shaders": "Установить шейдер-пак: каталог или shaders <URL> (.zip в shaderpacks)",
    "smooth": "Плавность всех игр: esync/fsync, кэш шейдеров, треддинг GPU; fix — DXVK",
    "steamfix": "Авто-скачать Goldberg и подложить steam_api.dll + appid — запуск без Steam",
    "stopgame": "Остановить фоновую игру по имени или все сразу: stopgame <имя|all>",
    "torrent": "Торрент-клиент: нативный qBittorrent; torrent utorrent — uTorrent через Wine",
    "update": "Перекачать и переустановить Wine и DXVK — свежие версии",
    "verify": "Проверить целостность Wine, DXVK, префикса, winetricks, aria2c и Java",
    "vkd3d": "Установить VKD3D-Proton (D3D12→Vulkan) — новые игры на DirectX 12",
    "vulkan": "Проверить Vulkan без root: загрузчик+ICD+драйвер (ctypes-probe), не vulkaninfo",
    "waitgame": "Дождаться выхода из фоновой игры: waitgame <имя>",
    "worlds": "Меню миров: сохранить на Диск D, загрузить обратно, посмотреть бэкап",
}

# Синонимы -> каноническое имя. В справке показываются в той же строке
# через слэш (games / игры), отдельными строками не выводятся.
ALIASES = {
    "?": "help", "помощь": "help", "справка": "help",
    "отладка": "debugreport",
    "игры": "games",
    "майнкрафт": "minecraft",
    "майнкрафт fo": "fo", "minecraft fo": "fo",
    "сборки": "optpacks", "майнкрафт сборки": "optpacks", "minecraft optpacks": "optpacks",
    "foautofix": "fo-autofix", "фо-автофикс": "fo-autofix",
    "автофикс": "autofix", "автофиксигр": "autofix",
    "mcdoctor": "mc-doctor",
    "сеть": "netcheck",
    "доктор": "game-doctor",
    "самообновление": "selfupdate",
    "очистка": "cleanup",
    "mcserver": "mc-server",
    "оф": "optifine", "майнкрафт optifine": "optifine", "minecraft optifine": "optifine",
    "майнкрафт prism": "prism", "minecraft prism": "prism",
    "майнкрафт legacy": "legacy", "minecraft legacy": "legacy",
    "сохранитьмиры": "saveworlds", "миры на диск": "saveworlds", "worlds-save": "saveworlds",
    "загрузитьмиры": "loadworlds", "миры с диска": "loadworlds", "worlds-load": "loadworlds",
    "миры": "worlds", "дискd": "worlds", "диск d": "worlds",
    "шрифты": "fonts",
    "вулкан": "vulkan",
    "mangohud": "hud",
    "turbo": "maxfps", "макс": "maxfps", "максимум": "maxfps",
    "d3d12": "vkd3d",
    "проверка": "verify",
    "обновить": "update",
    "история": "history",
    "сброс": "reset",
    "лог": "log",
    "утилиты": "bin",
    "java": "install-java",
    "gtemp": "gpu-temp", "темп": "gpu-temp",
    "free": "freegames", "free-games": "freegames", "фри": "freegames",
    "состояниеигр": "gamestatus", "статусигр": "gamestatus",
    "тихо": "quiet",
    "настройки": "settings",
    "остановитьигру": "stopgame", "стопигра": "stopgame",
    "ждатьигру": "waitgame",
    "шейдеры": "shaders", "шейдер": "shaders",
    "экспорт": "export",
    "ярлык": "desktop",
    "скачать": "download",
    "плавно": "smooth",
    "фпс": "fps",
    "торрент": "torrent",
    "quit": "exit", "q": "exit", "выход": "exit",
}


def canonical(name):
    """Каноническое имя команды: синоним -> основное имя, иначе само имя."""
    return ALIASES.get(name, name)


def describe(name, handler=None):
    """Описание команды: COMMAND_HELP -> каноническое имя алиаса -> docstring."""
    if name in COMMAND_HELP:
        return COMMAND_HELP[name]
    canon = canonical(name)
    if canon in COMMAND_HELP:
        return COMMAND_HELP[canon]
    doc = (getattr(handler, "__doc__", None) or "").strip()
    return doc.splitlines()[0].strip() if doc else ""


def render(registry, args_registry, exit_commands):
    """Плоский список: одна строка на команду, синонимы через слэш, по алфавиту.

    Никаких групп/секций: строки идут подряд, колонка описаний выровнена
    по самой длинной строке с синонимами. Источник строк — только реестры,
    поэтому добавление команды в реестр автоматически добавляет её в меню.
    """
    groups = {}
    handlers = {}
    for key, handler in list(registry.items()) + list(args_registry.items()):
        name = canonical(key)
        groups.setdefault(name, []).append(key)
        handlers.setdefault(name, handler)
    for key in exit_commands:
        groups.setdefault(canonical(key), []).append(key)
    rows = []
    for name in sorted(groups):
        synonyms = sorted(k for k in groups[name] if k != name)
        label = " / ".join([name] + synonyms)
        rows.append((label, describe(name, handlers.get(name))))
    width = max((len(label) for label, _ in rows), default=0)
    for label, desc in rows:
        if desc:
            print(f"  {CYAN}{label.ljust(width)}{RESET} — {desc}")
        else:
            print(f"  {CYAN}{label}{RESET}")
    hint("Запуск игры: введи имя .exe, номер из истории или !! (последняя игра).")
    print()
