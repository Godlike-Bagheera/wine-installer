# Замер FPS (maxfps bench): честные числа из CSV MangoHud, настройки не меняет.
import csv
import subprocess
import tempfile
import time
from pathlib import Path
from modules import debug
from modules.colors import ok, info, warn, hint


def parse_mangohud_csv(path):
    """(средний_fps, 1%_low) из CSV MangoHud или None, если данных мало.
    CSV: строка системной информации, строка заголовков с колонкой fps,
    затем строки данных. 1% low — среднее худшего 1% кадров."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            rows = list(csv.reader(f))
    except OSError:
        return None
    fps_col = None
    data = []
    for row in rows:
        if fps_col is None:
            low = [c.strip().lower() for c in row]
            if "fps" in low:
                fps_col = low.index("fps")
            continue
        if len(row) > fps_col:
            try:
                v = float(row[fps_col])
            except ValueError:
                continue
            if v > 0:
                data.append(v)
    if len(data) < 10:
        return None
    mean = sum(data) / len(data)
    worst = sorted(data)[:max(1, len(data) // 100)]
    low1 = sum(worst) / len(worst)
    return (round(mean, 1), round(low1, 1))


def _bench_conf(folder, seconds):
    conf = Path(folder) / "MangoHud.conf"
    conf.write_text(
        "fps\nframetime\n"
        "autostart_log=1\n"
        f"log_duration={seconds}\n"
        f"output_folder={folder}\n",
        encoding="utf-8")
    return conf


def run_bench(exe_path, seconds=60):
    """Два прогона игры (без профиля / с vsync-off), CSV MangoHud, честные
    числа и рекомендация. settings.json НЕ меняется; state и dxvk.conf
    возвращаются к исходным. gamescope в замер не входит."""
    from modules.mangohud import detect_mangohud
    from modules.smooth import smooth_env, _ensure_dxvk_conf
    from modules.launcher import _build_cmd
    from modules.prefix import ensure_prefix
    from modules import state
    exe_path = Path(exe_path)
    mh = detect_mangohud()
    if not mh:
        warn("Замер невозможен: MangoHud не найден — без него нет CSV с кадрами")
        hint("Ручной A/B: maxfps -> поиграй -> maxfps (выкл) -> сравни плавность")
        hint("Счётчик кадров без root: hud dxvk on")
        return None
    if not ensure_prefix(exe_path=exe_path):
        warn("Префикс не готов — замер не состоялся")
        return None
    seconds = max(15, min(int(seconds), 300))
    saved_mode = getattr(state, "MAXFPS_MODE", "")
    results = {}
    try:
        for label, aggressive in (("без профиля", False), ("с maxfps", True)):
            folder = Path(tempfile.mkdtemp(prefix="wi_bench_"))
            conf = _bench_conf(folder, seconds)
            state.MAXFPS_MODE = "maxfps" if aggressive else ""
            env = smooth_env(use_dxvk=True, exe_path=exe_path, allow_maxfps=aggressive)
            env["MANGOHUD"] = "1"
            env["MANGOHUD_CONFIGFILE"] = str(conf)
            cmd = _build_cmd(exe_path, use_gm=False, allow_gamescope=False,
                             allow_maxfps=aggressive)
            if Path(mh).name == "mangohud":
                cmd = [mh] + cmd
            info(f"Замер «{label}»: игра пойдёт {seconds} с, затем закроется...")
            try:
                proc = subprocess.Popen(cmd, cwd=str(exe_path.parent), env=env,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception as e:
                debug.dbg_exc(e, f"bench/popen/{label}")
                warn(f"Не удалось запустить игру для замера: {e}")
                results[label] = None
                continue
            time.sleep(seconds + 3)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
            csvs = sorted(folder.glob("*.csv"), key=lambda p: p.stat().st_mtime)
            results[label] = parse_mangohud_csv(csvs[-1]) if csvs else None
    finally:
        state.MAXFPS_MODE = saved_mode
        try:
            _ensure_dxvk_conf()
        except Exception as e:
            debug.dbg_exc(e, "bench/conf-restore")
    a, b = results.get("без профиля"), results.get("с maxfps")
    if not a or not b:
        warn("MangoHud не записал CSV (старая версия без autostart_log?) — честных чисел нет")
        hint("Ручной A/B: maxfps -> игра -> maxfps; счётчик кадров: hud dxvk on")
        return None
    info(f"Средний FPS: без={a[0]}, с maxfps={b[0]} | 1% low: без={a[1]}, с={b[1]}")
    if b[0] > a[0] * 1.03 or b[1] > a[1] * 1.03:
        ok("Профиль помогает этой игре. Включить вручную: maxfps")
    elif b[0] < a[0] * 0.97 or b[1] < a[1] * 0.97:
        warn("Профиль УХУДШАЕТ метрики этой игры — не рекомендую maxfps для неё")
    else:
        info("Разница в пределах погрешности — maxfps этой игре мало что даст")
    hint("Замер ничего не менял в настройках; gamescope в замер не входит")
    return results
