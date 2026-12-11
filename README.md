# Wine Installer + Game Launcher

Запуск Windows-игр на Linux без sudo. Плюс установка Minecraft
(Legacy / Prism / сборки на оптимизацию / OptiFine).

## Установка

**GitHub:**
```bash
git clone https://github.com/Godlike-Bagheera/wine-installer.git
cd wine-installer
python3 wine.py
```

Или просто одной строкой:
```bash
bash install.sh
```

## Возможности

- 🎮 Запуск `.exe` / `.msi` / `.lnk` через Wine AppImage
- 🚀 DXVK (d3d9 / d3d10 / d3d11) + автоматическая установка в префикс
- 🧩 Winetricks: автофиксы отсутствующих DLL (vcrun*, d3dx*, xact, ...)
- ⛏ Minecraft: Prism, Legacy Launcher, сборки на оптимизацию, OptiFine, Fabric
  (`optpacks` / «сборки»: скрипт САМ определяет скачанную в лаунчере версию
  Fabric и ставит релиз сборки под неё — Fabulously Optimized (GitHub-first,
  Modrinth-фолбек; старые релизы без «for MC» — через точечный тег),
  Simply Optimized & Up to Date, Adrenaline. .mrpack распаковывается как zip:
  моды в `mods/`, overrides в игру, Fabric-профиль доводится до конца —
  сборка работает сразу при запуске скачанной версии. Чужие моды переносятся
  в `mods_backup_<дата>` (не удаляются). Скачивание через gh-прокси; локальный
  `.mrpack` рядом с wine.py или в `~/wine-portable/` — офлайн-переопределение,
  в git НЕ коммитится. `fo` — быстрый путь к Fabulously Optimized без выбора
  сборки)
- ☕ Портативная JDK 17 (Temurin) для OptiFine installer
- 🎯 GameMode, MangoHud, gamescope (опционально, через `config.py`)
- 📜 История запусков, логи на каждую игру, `debugreport`
- 🌍 Мультизеркала (ghfast.top / ghproxy.net / …) + докачка + slow-mode
- 📦 Экспорт истории/настроек (`export`)
- 🌡  Температура GPU (`gpu-temp`) — nvidia-smi или sensors
- 🆓 Каталог бесплатных игр (`freegames`)
- 🩺 Автопочинка сборки Fabulously Optimized (`fo-autofix`)
- 🔥 Одна кнопка максимума FPS (`maxfps` / `fps` / `фпс`): GameMode + gplasync + gamescope + vsync off; повтор — выкл; `maxfps fsr` — +FSR
- 🧲 Торрент-клиент (`torrent`): нативный qBittorrent, опционально uTorrent 2.2.1

## Команды

Введи `help` внутри программы — увидишь полную справку.

## Как получить максимум FPS

Порядок действий (после установки и после каждого обновления лаунчера):

1. `selfupdate` — обновить сам лаунчер (свежие фиксы и зеркала).
2. `game-doctor` — диагностика: что мешает плавности (драйвер, Vulkan, DXVK).
3. `maxfps` (синонимы `fps` / `фпс` / `turbo` / `макс`) — одна кнопка: GameMode,
   gplasync (асинхронные шейдеры), gamescope, снятие лимита 60 FPS, лимит файлов,
   принудительный **vsync off** (`dxvk.conf`: `dxgi.syncInterval = 0`,
   `d3d9.presentInterval = 0`; для OpenGL — `vblank_mode=0` / `__GL_SYNC_TO_VBLANK=0`)
   и заглушенный лог Wine (`WINEDEBUG=-all`, fixme-спам реально ест FPS).
   В gamescope добавляется `--immediate-flips` (tearing) — только если сборка
   gamescope знает этот флаг. **Возможны разрывы кадра** — это плата за максимум FPS.
   Повтор той же команды — выключение с возвратом настроек как были
   (vsync-off снимается, свой `dxvk.conf` возвращается из `dxvk.conf.bak`).
   `maxfps fsr` — то же + FSR-апскейл 720p→1080p (отличие ровно один флаг).
   DXVK ставится/обновляется при запуске игры автоматически;
   принудительная переустановка — `smooth fix`.
4. Запускай игру как обычно — оптимизации применятся сами.

Что даёт прирост:

| Оптимизация | Эффект |
|---|---|
| DXVK (DirectX → Vulkan) | D3D9/10/11 идут через Vulkan вместо OpenGL (wined3d) — главный прирост, часто в разы |
| esync / fsync | убирают накладные расходы синхронизации Wine — ровнее frametime, меньше фризов |
| GameMode | приоритет CPU и governor «performance» — несколько % FPS и меньше микрофризов |
| Постоянный кэш шейдеров | повторные запуски без stutter'ов компиляции шейдеров |
| Отключение композитора на время игры | меньше задержка ввода и лишняя работа GPU |
| Лимит открытых файлов | esync не упирается в «too many open files» |
| DXVK HUD (fps) | счётчик кадров в углу — сразу видно, что работает |
| vsync off (`maxfps`) | кадр не ждёт развёртку монитора: FPS выше потолка Гц, меньше задержка ввода (возможны разрывы) |
| `WINEDEBUG=-all` (`maxfps`) | Wine не пишет fixme-спам в лог — заметно меньше просадок в болтливых играх |

**Важно: nouveau / llvmpipe.** Свободный драйвер NVIDIA `nouveau` и софтверный
Vulkan `llvmpipe` (рендер на CPU) сводят прирост к нулю. Нужен проприетарный
драйвер NVIDIA (для AMD/Intel — Mesa с аппаратным Vulkan); его установка
требует root: например `sudo ubuntu-drivers autoinstall` (Ubuntu) или пакет
`nvidia-driver` своего дистрибутива. Без этого `game-doctor` честно напишет, что мешает.

**Minecraft — отдельный путь:** ускоряется через `prism` + `optpacks`
(сборки на оптимизацию: Fabulously Optimized, Simply Optimized & Up to Date,
Adrenaline — Sodium и другие моды), Wine для него не нужен. Команда `maxfps`
оптимизирует именно Wine-игры.

## Торрент-клиент

- `torrent` (синоним `торрент`) — нативный qBittorrent **без Wine**: поиск в
  PATH, затем portable-сборка (официальный AppImage с GitHub qBittorrent).
  Wine ради торрента не скачивается.
- `torrent utorrent` — опционально uTorrent 2.2.1 build 25302 (последняя версия
  без рекламы/майнера) через Wine. Скачивается **только** из GitHub Releases
  этого репозитория (тег `utorrent-2.2.1-25302`, ассет проверяется по SHA-256
  оригинала). Если ассета в релизе нет — команда печатает инструкцию, как
  владельцу его туда положить, и ничего не качает со сторонних сайтов.
  Портативный режим: рядом с exe создаётся пустой `settings.dat`. Запуск идёт
  через общий launcher — оптимизации `smooth_env` применяются сами.

## Требования

- Linux x86_64
- Python 3.9+
- ~2 ГБ свободного места
- Без root / sudo (Wine работает от пользователя)

## Настройки окружения

### Где что хранится

Все данные скрипт пишет **только в домашнюю папку** (`$HOME`), ничего не требует
и не трогает системные директории:

| Путь | Назначение |
|---|---|
| `~/wine-portable/` | Wine AppImage, префиксы, bin-утилиты — всё ядро лаунчера |
| `~/wine-portable/prefix/` | Windows-префикс по умолчанию (`WINEPREFIX`) |
| `~/wine-portable/prefixes/` | Дополнительные префиксы |
| `~/wine-portable/logs/` | Логи запуска каждой игры + `debug.log` |
| `~/wine-portable/history.json` | История запусков |
| `~/wine-portable/settings.json` | Пользовательские настройки |
| `~/wine-portable/.mirror_cache` | Кэш доступности зеркал скачивания |
| `~/games/` | Каталог игр для поиска `.exe` |
| `~/prism/` | Prism Launcher |
| `~/java/` | Портативная JDK 17 (Temurin) |

### Миры на «Диске D» (RED OS, откат системы после перезагрузки)

Команды `saveworlds` / `loadworlds` / `worlds` копируют миры из всех найденных
`.minecraft/saves` в папку `minecraft-worlds/` на Диске D и обратно. Скрипт
автоматически ищет Диск D среди: `~/Рабочий стол/Диск D`, `~/Desktop/Disk D`,
смонтированных томов в `/media`, `/run/media`, `/mnt` с именами вида «Диск D»,
«D», «New Volume». Если по пути нельзя писать (сетевой read-only ресурс вроде
`mnt`), скрипт честно об этом предупредит и предложит указать путь вручную.
Старые копии миров на диске не удаляются — они переименовываются в
`saves.bak-ГГГГММДД-ЧЧММСС`.

Переопределить домашнюю папку можно стандартной переменной `HOME` —
всё вышеперечисленное «поедет» за ней.

### Переменные окружения

| Переменная | Эффект |
|---|---|
| `WI_DEBUG=1` | Подробный лог в `~/wine-portable/logs/debug.log` (то же самое, что флаг `--debug`) |
| `WI_INSECURE_SSL=1` | Отключить проверку TLS-сертификатов при скачивании. По умолчанию проверка **строгая**: стандартные CA Python + системные хранилища RED OS (`/etc/ssl/certs`, `/etc/pki/...`). Если сертификат не прошёл (например, школьный MITM-прокси с корнем Минцифры, которого нет в доверии), лаунчер печатает предупреждение и прерывает закачку — автоматического фолбека без проверки сертификатов нет; `=1` явно отключает проверку (небезопасно), `=0` оставляет строгую проверку. Флаг применяется и к aria2c (`--check-certificate`) |
| `HOME` | Корень всех путей хранения (см. таблицу выше) |
| `WINEDEBUG`, `DXVK_HUD`, `MANGOHUD` … | Стандартные переменные Wine/DXVK/MangoHud — скрипт копирует твоё окружение (`os.environ.copy()`) и поверх ставит только нужное (`WINEPREFIX`, `WINEDLLOVERRIDES`), поэтому любые свои переменные можно задать в shell и они дойдут до игры |

### Полный конфиг

Логика выбора зеркал, версий DXVK/Winetricks/JDK лежат в `modules/config.py`
(только константы, без логики). Меню `settings` внутри программы позволяет
менять пользовательские опции без правки кода: они сохраняются в
`~/wine-portable/settings.json` (`quiet`, `gamemode`, `dxvkhud`, `mangohud`,
`gamescope`, `tts`, `pergameprefix`, `logdays`, а также свои зеркала GitHub
через ключ `gh_proxies`).

## Лицензия

MIT — см. [LICENSE](LICENSE).
