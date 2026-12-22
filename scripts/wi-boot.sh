#!/usr/bin/env bash
# =====================================================================
# ⚠️  ПРАВИЛО БЕЗОПАСНОСТИ — ЧИТАЙ ПЕРЕД ПРАВКАМИ (для людей и ИИ):
# ЗАПРЕЩЕНО добавлять в код токены, пароли, ключи и любые секреты,
# а также код, который ищет / читает / создаёт файлы с токенами на диске.
# Такая логика удалена из проекта НАМЕРЕННО — не возвращай её и аналоги.
# Авторизация — только через настройки пользователя (заполняет он сам).
# Полные правила для ИИ: AGENTS.md в корне. Гард: tests/test_wiboot.py.
# =====================================================================

# wi-boot.sh — персистентность Wine-лаунчера на ПК со сбросом (РЕД ОС 8, без root).
# После перезагрузки стирается всё, кроме «Диска D». Скрипт живёт на D и
# восстанавливает лаунчер/префикс/игры в home. Лаунчер НЕ обязан быть на D —
# restore лишь линкует его (где угодно), игры запускаются с любого пути.
#   disk | save | restore | play <имя|N>
# Переопределения: WI_D_ROOT, WI_REPO, WI_PYTHON. Токены скрипт не читает и не хранит.
set -uo pipefail

WI_PYTHON="${WI_PYTHON:-python3}"
WINE_DIR="$HOME/wine-portable"
STORE_NAME="WI-STORE"

log()  { printf '[wi-boot] %s\n' "$*"; }
warn() { printf '[wi-boot][!] %s\n' "$*" >&2; }

find_d() {
    if [ -n "${WI_D_ROOT:-}" ] && [ -d "${WI_D_ROOT}" ]; then
        printf '%s\n' "$WI_D_ROOT"; return 0
    fi
    local user="${USER:-${LOGNAME:-}}"
    local desks=("$HOME/Рабочий стол" "$HOME/Desktop")
    if command -v xdg-user-dir >/dev/null 2>&1; then
        desks+=("$(xdg-user-dir DESKTOP 2>/dev/null)")
    fi
    local labels=("Диск D" "Диск Д" "Диск_D" "Диск_Д" "Disk D" "Disk_D" "_D" "_Д" "D")
    local d lbl
    for d in "${desks[@]}"; do
        [ -d "$d" ] || continue
        for lbl in "${labels[@]}"; do
            if [ -d "$d/$lbl" ]; then printf '%s\n' "$d/$lbl"; return 0; fi
        done
    done
    local roots=("/mnt" "/media/$user" "/run/media/$user" "$HOME")
    local r vol name low
    for r in "${roots[@]}"; do
        [ -d "$r" ] || continue
        for vol in "$r"/*; do
            [ -d "$vol" ] || continue
            name="$(basename "$vol")"
            low="$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]')"
            case "$low" in
                "диск d"|"диск д"|"диск_d"|"диск_д"|"disk d"|"disk_d"|"_d"|"_д"|"d")
                    printf '%s\n' "$vol"; return 0 ;;
            esac
        done
    done
    return 1
}

D_ROOT="$(find_d || true)"
STORE="${D_ROOT:+$D_ROOT/$STORE_NAME}"

find_repo() {
    if [ -n "${WI_REPO:-}" ] && [ -f "$WI_REPO/wine.py" ]; then
        printf '%s\n' "$WI_REPO"; return 0
    fi
    local self; self="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    if [ -f "$self/wine.py" ]; then printf '%s\n' "$self"; return 0; fi
    local c
    for c in "$HOME/wine-installer" "$D_ROOT/wine-installer" "$STORE/repo"; do
        if [ -n "$c" ] && [ -f "$c/wine.py" ]; then printf '%s\n' "$c"; return 0; fi
    done
    return 1
}

cmd_disk() {
    if [ -z "$D_ROOT" ]; then warn "Диск D не найден"; return 1; fi
    log "Диск D: $D_ROOT"
    log "Хранилище: $STORE"
    if [ -d "$STORE" ]; then ls -la "$STORE" 2>/dev/null || true
    else log "Хранилище ещё не создано (wi-boot.sh save)"; fi
}

cmd_save() {
    if [ -z "$D_ROOT" ]; then warn "Диск D не найден — сохранять некуда"; return 1; fi
    local repo; repo="$(find_repo || true)"
    mkdir -p "$STORE" || { warn "нет доступа на запись к $STORE"; return 1; }
    if [ -n "$repo" ]; then
        # Источник может быть самим хранилищем (WI_REPO=STORE/repo или симлинк
        # ~/wine-installer -> STORE/repo после restore) — тогда rm -rf удалял
        # источник. Сравниваем реальные пути и копирование пропускаем.
        local rp sp
        rp="$(realpath "$repo" 2>/dev/null || printf '%s' "$repo")"
        sp="$(realpath "$STORE/repo" 2>/dev/null || printf '%s' "$STORE/repo")"
        if [ "$rp" = "$sp" ]; then
            log "репо уже в хранилище ($repo) — копирование не нужно"
        else
            rm -rf "$STORE/repo"
            # Копируем РЕАЛЬНЫЙ путь: лаунчер может быть симлинком на флешку —
            # cp -a сохранил бы саму ссылку, и после сброса копия на D была бы битой.
            cp -a "$rp" "$STORE/repo" && log "репо сохранено: $repo -> $STORE/repo"
        fi
    else
        warn "репо лаунчера не найдено (WI_REPO?) — пропускаю"
    fi
    if [ -d "$WINE_DIR" ]; then
        rm -rf "$STORE/portable"
        mkdir -p "$STORE/portable"
        # Префиксы (prefix/prefixes) едут отдельно в prefix.tar.gz — не гоняем
        # гигабайты drive_c на флешку зря.
        if tar -C "$WINE_DIR" --exclude='./prefix' --exclude='./prefixes' -cf - . \
                | tar -C "$STORE/portable" -xf -; then
            log "portable сохранён: $WINE_DIR -> $STORE/portable"
        else
            warn "не удалось скопировать portable в $STORE/portable"
        fi
    fi
    local proots=()
    [ -d "$WINE_DIR/prefix" ] && proots+=("prefix")
    [ -d "$WINE_DIR/prefixes" ] && proots+=("prefixes")
    if [ "${#proots[@]}" -gt 0 ]; then
        # .wineboot_lock служебный: после restore чужой pid из него может быть
        # «живым», и ensure_prefix ждал бы до 300 с. В архив не кладём.
        if tar -C "$WINE_DIR" --exclude='.wineboot_lock' -czf "$STORE/prefix.tar.gz" "${proots[@]}"; then
            log "префиксы сохранены: ${proots[*]}"
        else
            warn "не удалось упаковать префиксы в $STORE/prefix.tar.gz"
        fi
    fi
    # qBittorrent: конфиг + снимки возобновления (fastresume) переживают сброс.
    if [ -d "$HOME/.config/qBittorrent" ]; then
        mkdir -p "$STORE/qbit"
        rm -rf "$STORE/qbit/config"
        cp -a "$HOME/.config/qBittorrent" "$STORE/qbit/config" && log "qBittorrent config сохранён"
    fi
    if [ -d "$HOME/.local/share/qBittorrent" ]; then
        mkdir -p "$STORE/qbit"
        rm -rf "$STORE/qbit/data"
        cp -a "$HOME/.local/share/qBittorrent" "$STORE/qbit/data" && log "qBittorrent data сохранён"
    fi
    # Кэши закачек под HOME (вне WINE_DIR) — стираются сбросом ПК.
    # Guards [ -d ]: пустой HOME не меняет поведение (контракт test_wiboot).
    # Goldberg/aria2c/winetricks/torrent живут в WINE_DIR — уже в portable.
    local _c _src
    for _c in java prism tlauncher minecraft; do
        case "$_c" in
            java) _src="$HOME/java" ;;
            prism) _src="$HOME/prism" ;;
            tlauncher) _src="$HOME/.tlauncher" ;;
            minecraft) _src="$HOME/.minecraft" ;;
        esac
        if [ -d "$_src" ]; then
            mkdir -p "$STORE/cache"
            rm -rf "$STORE/cache/$_c"
            cp -a "$_src" "$STORE/cache/$_c" && log "кэш $_c сохранён"
        fi
    done
    {
        if [ -f "$WINE_DIR/history.json" ] && command -v "$WI_PYTHON" >/dev/null 2>&1; then
            "$WI_PYTHON" - "$WINE_DIR/history.json" <<'PY' 2>/dev/null || true
import json, sys
try:
    for g in json.load(open(sys.argv[1], encoding="utf-8")).get("games", []):
        if isinstance(g, dict) and g.get("path"):
            print(g["path"])
except Exception:
    pass
PY
        fi
        if [ -d "$HOME/games" ]; then
            # Пишем РЕАЛЬНЫЕ пути: путь самой ссылки (~/games/GameA) при restore
            # давал ln -sfn на себя -> петля ELOOP, и игра исчезала.
            for g in "$HOME/games"/*; do
                [ -e "$g" ] || continue
                realpath "$g" 2>/dev/null || printf '%s\n' "$g"
            done
        fi
    } | sort -u > "$STORE/games.txt"
    cp -f "${BASH_SOURCE[0]}" "$D_ROOT/wi-boot.sh" 2>/dev/null || true
    chmod +x "$D_ROOT/wi-boot.sh" 2>/dev/null || true
    log "save готов"
}

# Линкует каталог игры в ~/games безопасно:
#  - не линкует путь на самого себя (старый games.txt с путями ссылок -> ELOOP);
#  - реальный каталог/файл в приёмнике не трогает (данные важнее);
#  - коллизия имён (две игры Same из разных корней) -> имя Same-2, Same-3, ...;
#  - идемпотентен: повторный restore не меняет уже правильные ссылки.
link_game() {
    local target="$1" name dest rt rd i
    name="$(basename "$target")"
    dest="$HOME/games/$name"
    [ "$target" != "$dest" ] || return 0
    rt="$(realpath "$target" 2>/dev/null || printf '%s' "$target")"
    i=1
    while :; do
        [ "$i" -eq 1 ] || dest="$HOME/games/$name-$i"
        if [ ! -e "$dest" ] && [ ! -L "$dest" ]; then break; fi
        rd="$(realpath "$dest" 2>/dev/null || printf '%s' "$dest")"
        [ "$rt" = "$rd" ] && return 0
        if [ -L "$dest" ] && [ ! -e "$dest" ]; then break; fi
        if [ ! -L "$dest" ]; then
            warn "пропускаю $dest: реальный каталог/файл (данные важнее)"
            i=$((i+1)); continue
        fi
        i=$((i+1))
    done
    ln -sfn "$target" "$dest"
}

cmd_restore() {
    if [ -z "$D_ROOT" ] || [ ! -d "$STORE" ]; then
        warn "Хранилище на D не найдено (сначала save)"; return 1
    fi
    if [ -d "$STORE/repo" ]; then
        local inst="$HOME/wine-installer"
        if [ -e "$inst" ] && [ ! -L "$inst" ]; then
            # Реальный каталог (обычный клон) — данные важнее: ln -sfn создал бы
            # внутри repo-симлинк, а find_repo продолжал бы брать старый клон.
            warn "$inst — реальный каталог, не трогаю (данные важнее); ссылка не поставлена"
        else
            ln -sfn "$STORE/repo" "$inst"
            log "лаунчер: $inst -> $STORE/repo"
        fi
    fi
    if [ -d "$STORE/portable" ]; then
        mkdir -p "$WINE_DIR"
        cp -a "$STORE/portable/." "$WINE_DIR/"
        log "portable возвращён в $WINE_DIR"
    fi
    if [ -d "$STORE/qbit/config" ]; then
        mkdir -p "$HOME/.config/qBittorrent"
        cp -a "$STORE/qbit/config/." "$HOME/.config/qBittorrent/"
        log "qBittorrent config возвращён"
    fi
    if [ -d "$STORE/qbit/data" ]; then
        mkdir -p "$HOME/.local/share/qBittorrent"
        cp -a "$STORE/qbit/data/." "$HOME/.local/share/qBittorrent/"
        log "qBittorrent data возвращён"
    fi
    # Кэши закачек: merge-копия (cp -a source/. target/), идемпотентно.
    local _c _dst
    for _c in java prism tlauncher minecraft; do
        if [ -d "$STORE/cache/$_c" ]; then
            case "$_c" in
                java) _dst="$HOME/java" ;;
                prism) _dst="$HOME/prism" ;;
                tlauncher) _dst="$HOME/.tlauncher" ;;
                minecraft) _dst="$HOME/.minecraft" ;;
            esac
            mkdir -p "$_dst"
            cp -a "$STORE/cache/$_c/." "$_dst/" && log "кэш $_c возвращён"
        fi
    done
    if [ -f "$STORE/prefix.tar.gz" ]; then
        mkdir -p "$WINE_DIR"
        if tar -C "$WINE_DIR" -xzf "$STORE/prefix.tar.gz"; then
            # Старые архивы могли содержать .wineboot_lock: после restore это
            # всегда протухший lock (другая загрузка/машина). Снимаем.
            find "$WINE_DIR/prefix" "$WINE_DIR/prefixes" -maxdepth 2 \
                -name '.wineboot_lock' -type f -delete 2>/dev/null || true
            log "префиксы распакованы в home"
        else
            warn "не удалось распаковать $STORE/prefix.tar.gz"
        fi
    fi
    if [ -f "$STORE/games.txt" ]; then
        mkdir -p "$HOME/games"
        while IFS= read -r g; do
            [ -n "$g" ] || continue
            if [ -f "$g" ]; then
                target="$(dirname "$g")"
            elif [ -d "$g" ]; then
                target="$g"
            else
                continue
            fi
            [ -e "$target" ] && link_game "$target"
        done < "$STORE/games.txt"
        log "игры слинкованы в $HOME/games"
    fi
    log "restore готов — запускай: $WI_PYTHON $HOME/wine-installer/wine.py"
}

cmd_play() {
    local arg="${1:-}"
    if [ -z "$arg" ]; then warn "Использование: wi-boot.sh play <имя.exe|номер>"; return 1; fi
    cmd_restore || true
    local repo; repo="$(find_repo || true)"
    if [ -z "$repo" ]; then warn "лаунчер не найден"; return 1; fi
    log "запуск игры «$arg» через лаунчер"
    printf '%s\nexit\n' "$arg" | "$WI_PYTHON" "$repo/wine.py"
}

case "${1:-}" in
    disk)    cmd_disk ;;
    save)    cmd_save ;;
    restore) cmd_restore ;;
    play)    shift; cmd_play "${1:-}" ;;
    *)
        cat <<'USAGE'
wi-boot.sh — персистентность Wine-лаунчера (без root)
  disk            показать Диск D и хранилище
  save            сохранить portable+префикс+репо+игры на D
  restore         вернуть всё в home (идемпотентно)
  play <имя|N>    restore + запуск игры через лаунчер
USAGE
        ;;
esac
