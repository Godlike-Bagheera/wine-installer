"""Сборки на оптимизацию Minecraft (Fabric): Fabulously Optimized и др.

Сценарий: в лаунчере скачана версия Fabric, пользователь выбирает «Сборки на
оптимизацию» (команда optpacks / «сборки»). Модуль сам определяет скачанную
версию Minecraft, находит РЕЛИЗ сборки под неё (GitHub-first, Modrinth —
фолбек) и распаковывает .mrpack прямо в игру: моды в mods/, overrides в игру,
Fabric-профиль доводится до конца. Команда `fo` — быстрый путь к Fabulously
Optimized (обёртка над cmd_optpacks без выбора сборки).
"""
import json
import re
import shutil
import time
import urllib.parse
import zipfile
from pathlib import Path

from modules import debug
from modules.colors import ok, info, warn, err, hint, CYAN, YELLOW, BOLD, RESET
from modules.config import (
    WINE_DIR, PRISM_DIR, fo_mrpack_mirrors, find_local_mrpack,
    modrinth_file_mirrors, _ver_tuple,
)
from modules.download import download_file
from modules.java import find_java
from modules.prefix import choose_minecraft_dir
from modules import minecraft as mc

# Реестр сборок на оптимизацию. github=None — релизы только на Modrinth.
OPT_PACKS = [
    {"id": "fabulously-optimized", "name": "Fabulously Optimized",
     "github": "Fabulously-Optimized/fabulously-optimized",
     "modrinth": "fabulously-optimized", "loader": "fabric",
     "desc": "Sodium/Lithium/Iris и др. — самый популярный Fabric-модпак"},
    {"id": "simply-optimized-up-to-date", "name": "Simply Optimized & Up to Date",
     "github": None, "modrinth": "simply-optimized-up-to-date", "loader": "fabric",
     "desc": "только оптимизация, без шейдеров"},
    {"id": "adrenaline", "name": "Adrenaline",
     "github": None, "modrinth": "adrenaline", "loader": "fabric",
     "desc": "лёгкая сборка на максимум FPS"},
]

# «Чистая» версия MC: 26.2 / 1.20.1 / 26.1.2; снапшоты (24w14a) и пререлизы
# (1.21-rc1) не проходят — сборки под них не выкладываются.
_CLEAN_VER = re.compile(r"^\d+(?:\.\d+)*$")
_LOADER_ID = re.compile(r"^(fabric|quilt)-loader-(.+)-(\d+(?:\.\d+)*)$")
# Имя релиза FO: «<версия> for <MC>» (старые «5.2.8» — без «for», см. find_pack_release)
_FOR_MC = re.compile(r"\bfor\s+(\d+(?:\.\d+)*)\s*$")


def _mc_sort_key(v):
    """Fabric первыми, свежие MC первыми."""
    return (0 if v.get("loader") == "fabric" else 1,
            tuple(-n for n in _ver_tuple(v.get("mc", ""))))


def detect_mc_versions(game_dir):
    """Скачанные версии: versions/<id>/<id>.json -> [{"id","mc","loader","loader_version"}].

    mc — inheritsFrom, иначе из id (срезая префикс fabric-loader-<ver>-).
    loader — по libraries (net.fabricmc:fabric-loader / net.quiltmc:quilt-loader /
    net.minecraftforge:forge), иначе по имени id. Битые json и снапшоты
    пропускаются. Сортировка: Fabric первыми, свежие MC первыми.
    """
    out = []
    vroot = Path(game_dir) / "versions"
    if not vroot.is_dir():
        return out
    for vd in sorted(vroot.iterdir()):
        if not vd.is_dir():
            continue
        pj = vd / f"{vd.name}.json"
        if not pj.exists():
            continue
        try:
            prof = json.loads(pj.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(prof, dict):
            continue
        vid = vd.name
        mc_ver = prof.get("inheritsFrom") or ""
        loader = None
        loader_version = None
        for lib in prof.get("libraries") or []:
            nm = (lib or {}).get("name", "") if isinstance(lib, dict) else ""
            parts = nm.split(":")
            if nm.startswith("net.fabricmc:fabric-loader:"):
                loader = "fabric"
                loader_version = parts[2] if len(parts) > 2 else loader_version
            elif nm.startswith("net.quiltmc:quilt-loader:"):
                loader = "quilt"
                loader_version = parts[2] if len(parts) > 2 else loader_version
            elif nm.startswith("net.minecraftforge:forge:"):
                loader = "forge"
                loader_version = parts[2] if len(parts) > 2 else loader_version
        if not mc_ver:
            m = _LOADER_ID.match(vid)
            if m:
                mc_ver = m.group(3)
                loader = loader or m.group(1)
                loader_version = loader_version or m.group(2)
            else:
                mc_ver = vid
        if loader is None:
            low = vid.lower()
            if "fabric" in low:
                loader = "fabric"
            elif "quilt" in low:
                loader = "quilt"
            elif "forge" in low:
                loader = "forge"
            else:
                loader = "vanilla"
        if not mc_ver or not _CLEAN_VER.match(str(mc_ver)):
            continue
        out.append({"id": vid, "mc": str(mc_ver), "loader": loader,
                    "loader_version": loader_version})
    out.sort(key=_mc_sort_key)
    return out


def detect_prism_versions():
    """Инстансы Prism Launcher: PRISM_DIR/instances/*/mmc-pack.json.

    Компоненты net.minecraft (версия MC), net.fabricmc.fabric-loader и т.п.
    game_dir = instance/.minecraft; пометка prism=True.
    """
    out = []
    inst_root = Path(PRISM_DIR) / "instances"
    if not inst_root.is_dir():
        return out
    for inst in sorted(inst_root.iterdir()):
        pj = inst / "mmc-pack.json"
        if not inst.is_dir() or not pj.exists():
            continue
        try:
            data = json.loads(pj.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        mc_ver = None
        loader = "vanilla"
        loader_version = None
        for c in data.get("components") or []:
            if not isinstance(c, dict):
                continue
            uid = c.get("uid", "")
            ver = c.get("version")
            if uid == "net.minecraft":
                mc_ver = ver
            elif uid == "net.fabricmc.fabric-loader":
                loader, loader_version = "fabric", ver
            elif uid == "net.quiltmc.quilt-loader":
                loader, loader_version = "quilt", ver
            elif uid in ("net.minecraftforge", "net.neoforged"):
                loader, loader_version = "forge", ver
        if not mc_ver or not _CLEAN_VER.match(str(mc_ver)):
            continue
        out.append({"id": inst.name, "mc": str(mc_ver), "loader": loader,
                    "loader_version": loader_version, "prism": True,
                    "game_dir": inst / ".minecraft"})
    out.sort(key=_mc_sort_key)
    return out


def pick_mc_version(versions):
    """Одна версия — авто; несколько — нумерованное меню; 0 — отмена (None)."""
    if not versions:
        return None
    if len(versions) == 1:
        v = versions[0]
        ok(f"Скачанная версия одна: {v['loader']} {v['mc']} ({v['id']})")
        return v
    print(f"{BOLD}Скачанные версии Minecraft:{RESET}")
    for i, v in enumerate(versions, 1):
        tag = " [Prism]" if v.get("prism") else ""
        lv = f", loader {v['loader_version']}" if v.get("loader_version") else ""
        print(f"  {CYAN}{i}{RESET}) {v['loader']} {v['mc']}{lv} — {v['id']}{tag}")
    print(f"  {CYAN}0{RESET}) Отмена")
    try:
        choice = input(f"{YELLOW}Выбор [1]: {RESET}").strip() or "1"
    except (KeyboardInterrupt, EOFError):
        return None
    if choice == "0":
        return None
    try:
        idx = int(choice) - 1
    except ValueError:
        return versions[0]
    if 0 <= idx < len(versions):
        return versions[idx]
    return versions[0]


def _assets_to_release(r, tag, mc_ver, source="github"):
    """Ассеты релиза -> dict релиза. .mrpack приоритетнее .zip.

    auto-update.zip (только overrides) НЕ считается сборкой и исключается.
    """
    assets = r.get("assets") or []
    mrpack = next((a for a in assets
                   if a.get("name", "").endswith(".mrpack")
                   and a.get("browser_download_url")
                   and mc._fo_is_release(a["name"])), None)
    zip_a = next((a for a in assets
                  if a.get("name", "").endswith(".zip")
                  and "auto-update" not in a.get("name", "").lower()
                  and a.get("browser_download_url")
                  and mc._fo_is_release(a["name"])), None)
    if not mrpack and not zip_a:
        return None
    primary = mrpack or zip_a
    return {"tag": tag, "version": tag.lstrip("v"), "mc": mc_ver,
            "mrpack_url": mrpack["browser_download_url"] if mrpack else None,
            "mrpack_name": mrpack["name"] if mrpack else None,
            "zip_url": zip_a["browser_download_url"] if zip_a else None,
            "zip_name": zip_a["name"] if zip_a else None,
            "size": primary.get("size", 0), "source": source}


def gh_release_for_mc(pack, mc):
    """Релиз сборки под MC из GitHub Releases (страницы 1-3 по 100).

    Только не draft/не prerelease и _fo_is_release; имя «<ver> for <MC>»
    матчится regex'ом точно против mc. Возвращает dict или None.
    """
    from modules import minecraft as mcm   # параметр mc перекрывает алиас модуля
    repo = pack.get("github")
    if not repo or not mc:
        return None
    for page in (1, 2, 3):
        url = f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
        try:
            releases = mcm._github_get_json(url, timeout=30)
        except Exception as e:
            debug.dbg_exc(e, "modpacks/gh_releases")
            return None
        if not isinstance(releases, list) or not releases:
            break
        for r in releases:
            if r.get("draft") or r.get("prerelease"):
                continue
            tag = r.get("tag_name", "")
            name = r.get("name") or ""
            if not mcm._fo_is_release(tag, name):
                continue
            m = _FOR_MC.search(name)
            if not m or m.group(1) != mc:
                continue
            rel = _assets_to_release(r, tag, mc)
            if rel:
                return rel
    return None


def modrinth_release_for_mc(pack, mc=None):
    """Modrinth-фолбек: version_type=release, game_versions=[mc], loaders=[fabric].

    Возвращает первый .mrpack-файл подходящей версии (dict) или None.
    """
    from modules import minecraft as mcm
    slug = pack.get("modrinth") or pack["id"]
    loader = pack.get("loader", "fabric")
    url = f"https://api.modrinth.com/v2/project/{slug}/version"
    if mc:
        url += ("?game_versions=" + urllib.parse.quote(json.dumps([mc]))
                + "&loaders=" + urllib.parse.quote(json.dumps([loader])))
    try:
        versions = mcm._http_get_json(url, timeout=30)
    except Exception as e:
        debug.dbg_exc(e, "modpacks/modrinth")
        return None
    if not isinstance(versions, list):
        return None
    for v in versions:
        if v.get("version_type") != "release":
            continue
        gvs = v.get("game_versions") or []
        if mc and mc not in gvs:
            continue
        if loader not in (v.get("loaders") or []):
            continue
        f = next((f for f in v.get("files", [])
                  if f.get("filename", "").endswith(".mrpack") and f.get("url")), None)
        if not f:
            continue
        return {"tag": "v" + str(v.get("version_number", "")),
                "version": v.get("version_number", ""),
                "mc": mc or (gvs[0] if gvs else None),
                "mrpack_url": f["url"], "mrpack_name": f["filename"],
                "zip_url": None, "zip_name": None,
                "size": f.get("size", 0), "source": "modrinth"}
    return None


def _gh_release_by_tag(pack, tag, mc_ver):
    """Точечный GitHub /releases/tags/<tag> (для старых релизов без «for MC»)."""
    from modules import minecraft as mcm
    repo = pack.get("github")
    if not repo:
        return None
    url = f"https://api.github.com/repos/{repo}/releases/tags/{urllib.parse.quote(tag)}"
    try:
        r = mcm._github_get_json(url, timeout=30)
    except Exception as e:
        debug.dbg_exc(e, "modpacks/gh_tag")
        return None
    if not isinstance(r, dict) or r.get("draft") or r.get("prerelease"):
        return None
    if not mcm._fo_is_release(r.get("tag_name", ""), r.get("name") or ""):
        return None
    return _assets_to_release(r, r.get("tag_name", tag), mc_ver)


def find_pack_release(pack, mc):
    """GitHub-first; если пусто — Modrinth, и для паков с github точечный тег.

    Старые релизы FO называются просто «5.2.8» (без «for <MC>») — по имени их
    не сматчить. Modrinth подсказывает version_number, затем точечный GitHub
    /releases/tags/v<номер> — скачивание всё равно через GitHub-ассет.
    """
    rel = gh_release_for_mc(pack, mc)
    if rel:
        return rel
    rel = modrinth_release_for_mc(pack, mc)
    if not rel:
        return None
    if pack.get("github"):
        num = rel.get("version") or ""
        for tag in ("v" + num, num):
            tagged = _gh_release_by_tag(pack, tag, mc)
            if tagged:
                return tagged
    return rel


def latest_pack_release(pack):
    """Самый свежий стабильный релиз (когда скачанных версий MC ещё нет)."""
    from modules import minecraft as mcm
    repo = pack.get("github")
    if repo:
        for page in (1, 2, 3):
            url = f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
            try:
                releases = mcm._github_get_json(url, timeout=30)
            except Exception as e:
                debug.dbg_exc(e, "modpacks/gh_latest")
                releases = None
            if not isinstance(releases, list) or not releases:
                break
            for r in releases:
                if r.get("draft") or r.get("prerelease"):
                    continue
                tag = r.get("tag_name", "")
                name = r.get("name") or ""
                if not mcm._fo_is_release(tag, name):
                    continue
                m = _FOR_MC.search(name)
                rel = _assets_to_release(r, tag, m.group(1) if m else None)
                if rel:
                    return rel
    return modrinth_release_for_mc(pack, None)


def _backup_foreign_mods(game_dir, manifest):
    """Чужие *.jar из mods/ (которых нет в манифесте сборки) — в mods_backup_<ts>.

    Перенос, не удаление: старые версии модов не должны конфликтовать со
    сборкой, но и терять их нельзя. Возвращает число перенесённых файлов.
    """
    mods = Path(game_dir) / "mods"
    if not mods.is_dir():
        return 0
    own = set()
    for e in manifest.get("files", []):
        p = e.get("path", "")
        if p.startswith("mods/") and p.endswith(".jar"):
            own.add(p[len("mods/"):])
    foreign = [p for p in sorted(mods.glob("*.jar")) if p.name not in own]
    if not foreign:
        return 0
    backup = mods.parent / ("mods_backup_" + time.strftime("%Y%m%d_%H%M%S"))
    backup.mkdir(parents=True, exist_ok=True)
    moved = 0
    for p in foreign:
        try:
            shutil.move(str(p), str(backup / p.name))
            moved += 1
        except Exception as e:
            debug.dbg_exc(e, "modpacks/backup_mods")
    if moved:
        warn(f"Чужие моды ({moved}) перенесены в {backup.name} (не удалены)")
    return moved


def _safe_cache_name(name, fallback):
    """basename из сетевого API: '../../evil' не должен уводить запись за кэш."""
    name = str(name or "").replace("\\", "/").rstrip("/")
    base = name.rsplit("/", 1)[-1]
    if not base or base in (".", ".."):
        base = fallback
    return base


def _download_mrpack(rel):
    """Скачивает .mrpack релиза в кэш WINE_DIR (зеркала + автофикс битого кэша)."""
    url = rel.get("mrpack_url")
    if not url:
        return None
    name = _safe_cache_name(rel.get("mrpack_name") or f"{rel.get('version', 'pack')}.mrpack", "pack.mrpack")
    dest = Path(WINE_DIR) / name
    if dest.exists() and mc._validate_mrpack(dest):
        ok(f".mrpack уже в кэше: {name}")
        return dest
    if dest.exists():
        warn("Кэш .mrpack битый — автофикс: удаляю и качаю заново")
        mc._autofix_remove(dest)
    if rel.get("source") == "github":
        mirrors = fo_mrpack_mirrors(url)
    else:
        mirrors = modrinth_file_mirrors(url) or [("Modrinth CDN (прямой)", url)]
    dest.parent.mkdir(parents=True, exist_ok=True)
    info(f"Скачиваю {name}...")
    if download_file(mirrors, dest, name, min_size_mb=0):
        if mc._validate_mrpack(dest):
            return dest
        warn("Скачанный .mrpack не прошёл проверку — автофикс: перекачиваю")
        mc._autofix_remove(dest)
        if download_file(mirrors, dest, name, min_size_mb=0) and mc._validate_mrpack(dest):
            return dest
    return None


def _install_zip_fallback(pack, rel, game_dir):
    """Запасной путь: .zip-ассет релиза (modlist.html + overrides)."""
    if not rel.get("zip_url"):
        err(f"Не удалось скачать .mrpack «{pack['name']}» {rel.get('version', '')}")
        hint("Проверь сеть/зеркала; офлайн: положи .mrpack рядом с wine.py или в ~/wine-portable/")
        return False
    warn(".mrpack недоступен — пробую запасной .zip")
    zname = _safe_cache_name(rel.get("zip_name") or f"{rel.get('version', 'pack')}.zip", "pack.zip")
    zdest = Path(WINE_DIR) / zname
    zdest.parent.mkdir(parents=True, exist_ok=True)
    if rel.get("source") == "github":
        mirrors = fo_mrpack_mirrors(rel["zip_url"])
    else:
        mirrors = modrinth_file_mirrors(rel["zip_url"]) or [("direct", rel["zip_url"])]
    if not download_file(mirrors, zdest, zname, min_size_mb=0):
        err("Запасной .zip тоже не скачался")
        return False
    if not mc.unpack_fo_zip_to_game(zdest, game_dir, rel.get("version", "")):
        return False
    ok(f"Сборка установлена: {pack['name']} {rel.get('version', '')} (Minecraft {rel.get('mc') or '?'})")
    hint("Запусти в лаунчере версию Fabric — моды сборки уже в mods/")
    hint("Шейдеры: команда `shaders` (положи .zip в shaderpacks/)")
    return True


def install_pack(pack, game_dir, mc=None, rel=None):
    """Ставит сборку в game_dir: релиз под mc -> .mrpack -> mods/ + overrides.

    Офлайн-переопределение: локальный .mrpack (find_local_mrpack), если его
    manifest MC совпадает. Чужие моды переносятся в mods_backup_<ts>.
    """
    from modules import minecraft as mcm
    game_dir = Path(game_dir)
    info(f"{BOLD}{pack['name']}{RESET} -> {game_dir}")
    mrpack_path = None
    if mc:
        local = find_local_mrpack()
        if local and mcm._mrpack_version_from_manifest(local) == mc:
            info(f"Локальный .mrpack под MC {mc}: {local} (офлайн-режим)")
            mrpack_path = Path(local)
            rel = rel or {"version": "local", "mc": mc, "source": "local"}
    if mrpack_path is None:
        if rel is None:
            rel = find_pack_release(pack, mc) if mc else latest_pack_release(pack)
        if not rel:
            err(f"Релиз «{pack['name']}» для Minecraft {mc or '?'} не найден")
            hint("Проверь сеть; офлайн: положи .mrpack рядом с wine.py или в ~/wine-portable/")
            return False
        mc = mc or rel.get("mc")
        mrpack_path = _download_mrpack(rel)
        if mrpack_path is None:
            return _install_zip_fallback(pack, rel, game_dir)
    try:
        with zipfile.ZipFile(mrpack_path, "r") as z:
            manifest = json.loads(z.read("modrinth.index.json").decode("utf-8"))
    except Exception as e:
        debug.dbg_exc(e, "modpacks/manifest")
        err(f"modrinth.index.json: {e}")
        return False
    _backup_foreign_mods(game_dir, manifest)
    java_bin = "java"
    try:
        found = find_java()
        if found and found[0]:
            java_bin = found[0]
    except Exception as e:
        debug.dbg_exc(e, "modpacks/find_java")
    if not mcm.unpack_mrpack_to_game(mrpack_path, game_dir, java_bin):
        err("Распаковка сборки не удалась")
        return False
    ver = (rel or {}).get("version") or manifest.get("versionId") or "?"
    ok(f"Сборка установлена: {pack['name']} {ver} (Minecraft {mc})")
    hint(f"Запусти в лаунчере скачанную версию Fabric {mc} — моды сборки уже в mods/ и заработают сразу")
    hint("Шейдеры: команда `shaders` (Iris из сборки читает shaderpacks/*.zip)")
    return True


def _pick_pack_menu():
    """Нумерованное меню выбора сборки из OPT_PACKS; 0 — отмена."""
    print(f"{BOLD}Сборки на оптимизацию (Fabric):{RESET}")
    for i, p in enumerate(OPT_PACKS, 1):
        src = "GitHub+Modrinth" if p.get("github") else "Modrinth"
        print(f"  {CYAN}{i}{RESET}) {p['name']} — {p['desc']} [{src}]")
    print(f"  {CYAN}0{RESET}) Отмена")
    try:
        choice = input(f"{YELLOW}Выбор [1]: {RESET}").strip() or "1"
    except (KeyboardInterrupt, EOFError):
        return None
    if choice == "0":
        return None
    try:
        idx = int(choice) - 1
    except ValueError:
        return OPT_PACKS[0]
    if 0 <= idx < len(OPT_PACKS):
        return OPT_PACKS[idx]
    return OPT_PACKS[0]


def cmd_optpacks(pack_id=None):
    """«Сборки на оптимизацию»: детект скачанной версии -> релиз -> установка.

    pack_id задан (это `fo`) — меню выбора сборки пропускается. Если скачанных
    версий нет — свежий релиз ставится с нуля (Fabric-профиль создастся сам).
    """
    info(f"{BOLD}Сборки на оптимизацию (Fabric){RESET}")
    game_dir = choose_minecraft_dir(auto=True)
    if game_dir is None:
        warn("Папка игры не найдена (.minecraft / game у Legacy).")
        try:
            manual = input(f"{YELLOW}Путь к .minecraft (Enter — отмена): {RESET}").strip()
        except (KeyboardInterrupt, EOFError):
            manual = ""
        if not manual:
            return False
        game_dir = Path(manual).expanduser()
        if not game_dir.is_dir():
            err(f"Папка не существует: {game_dir}")
            return False
    game_dir = Path(game_dir)
    versions = detect_mc_versions(game_dir) + detect_prism_versions()
    chosen = pick_mc_version(versions)
    if versions and chosen is None:
        return False
    if chosen:
        mc_ver = chosen["mc"]
        target_dir = Path(chosen.get("game_dir") or game_dir)
        if chosen.get("prism") and chosen.get("loader") != "fabric":
            warn("В Prism-инстансе нет Fabric: Edit Instance -> Install Fabric")
        elif chosen.get("loader") not in ("fabric", "quilt"):
            warn(f"Выбрана версия {chosen.get('loader')} — сборка Fabric; "
                 "моды лягут в mods/, но заработают в Fabric-профиле")
    else:
        mc_ver = None
        target_dir = game_dir
        warn("Скачанных версий Minecraft не найдено — ставлю свежий релиз с нуля "
             "(Fabric-профиль создастся сам)")
    if pack_id:
        pack = next((p for p in OPT_PACKS if p["id"] == pack_id), None)
        if pack is None:
            err(f"Неизвестная сборка: {pack_id}")
            return False
    else:
        pack = _pick_pack_menu()
        if pack is None:
            return False
    return install_pack(pack, target_dir, mc=mc_ver)
