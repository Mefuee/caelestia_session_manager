#!/usr/bin/env python3
"""Hyprland Session Manager: сохранение и восстановление оконной сессии.

Использование:
    session_manager.py save      — записать открытые окна в session.json
    session_manager.py restore   — восстановить сессию (обычно вызывает lua-хук)
    session_manager.py status    — показать состояние сессии и Hyprland
"""
import configparser
import glob
import json
import logging
import logging.handlers
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

# Пути соответствуют XDG Base Directory Specification.
CONFIG_HOME = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
STATE_HOME = os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state"))
CACHE_HOME = os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))

CONFIG_DIR = os.path.join(CONFIG_HOME, "hyprland-session-manager")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
STATE_DIR = os.path.join(STATE_HOME, "hyprland-session-manager")
CACHE_DIR = os.path.join(CACHE_HOME, "hyprland-session-manager")
SESSION_FILE = os.path.join(STATE_DIR, "session.json")
SESSION_META_FILE = os.path.join(STATE_DIR, "session-meta.json")
SESSION_VERSION = 2
LOG_FILE = os.path.join(CACHE_DIR, "session-manager.log")
LEGACY_SESSION_FILE = os.path.expanduser("~/.cache/hyprland-session.json")

# Лог не должен расти бесконечно: RotatingFileHandler держит не больше
# LOG_MAX_BYTES на файл и хранит LOG_BACKUP_COUNT резервных копий.
LOG_MAX_BYTES = 256 * 1024
LOG_BACKUP_COUNT = 3


def migrate_legacy_session():
    """Переносит сессию старой версии, не удаляя исходный файл."""
    if os.path.exists(SESSION_FILE) or not os.path.isfile(LEGACY_SESSION_FILE):
        return
    os.makedirs(STATE_DIR, exist_ok=True)
    shutil.copy2(LEGACY_SESSION_FILE, SESSION_FILE)


# Значения по умолчанию. Пользовательские значения из config.json
# переопределяют их; отсутствующий конфиг не мешает запуску программы.
DEFAULT_CONFIG = {
    "restore_timeout": 45,
    "startup_delay": 1,
    "settle_seconds": 2,
    "terminal_shell": os.path.basename(os.environ.get("SHELL") or "/bin/sh"),
    "launch_commands": {},
    "ignore_classes": ["", "xdg-desktop-portal-gtk", "xwaylandvideobridge"],
    "single_instance": ["steam", "discord", "spotify", "org.telegram.desktop", "thunderbird"],
    "terminals": {
        "foot": "foot {options}--working-directory={cwd} {shell}",
        "kitty": "kitty -d {cwd} {shell}",
        "konsole": "konsole --workdir {cwd} -e {shell}",
        "Alacritty": "alacritty --working-directory {cwd} -e {shell}",
    },
    "refresh_special": True,
    "restore_layout": True,
    "restore_browser_sessions": True,
    # По умолчанию выключено: терминалы при restore наследуют тему
    # пользователя (полупрозрачность, blur). Включается осознанно, если
    # нужно визуально отделить терминал с командой от обычного shell.
    "opaque_terminal_commands": False,
    "parallel_launch": True,
}


def as_int(value, name, fallback):
    """Числовые параметры конфига приводим к int, при ошибке — дефолт."""
    try:
        return int(value)
    except (TypeError, ValueError):
        print(f"Параметр {name}={value!r} не число — использую {fallback}.", file=sys.stderr)
        return fallback


def as_bool(value, name, fallback):
    """Булевы параметры конфига приводим к bool, при ошибке — дефолт.

    В JSON это true/false, но пользователи иногда пишут "yes"/"no" или 0/1 —
    принимаем частые написания, остальное считаем ошибкой и предупреждаем."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
    elif isinstance(value, int) and value in (0, 1):
        return bool(value)
    print(f"Параметр {name}={value!r} не булев — использую {fallback}.", file=sys.stderr)
    return fallback


def load_config():
    config = DEFAULT_CONFIG.copy()
    # Вложенные словари копируем отдельно, чтобы не менять DEFAULT_CONFIG.
    for key in ("launch_commands", "terminals"):
        config[key] = DEFAULT_CONFIG[key].copy()
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            user_config = json.load(f)
        if not isinstance(user_config, dict):
            raise ValueError("корневой элемент конфига должен быть JSON-объектом")
        for key, value in user_config.items():
            if key in ("launch_commands", "terminals") and isinstance(value, dict):
                config[key].update(value)
            elif key in ("ignore_classes", "single_instance") and isinstance(value, list):
                config[key] = value
            elif key in DEFAULT_CONFIG and key not in ("launch_commands", "terminals", "ignore_classes", "single_instance"):
                config[key] = value
    except FileNotFoundError:
        pass
    except (OSError, json.JSONDecodeError, ValueError) as e:
        print(f"Не удалось прочитать конфиг {CONFIG_FILE}: {e}. Использую настройки по умолчанию.", file=sys.stderr)
    # Числовые параметры могли прийти из JSON строками — приводим к норме.
    for key in ("restore_timeout", "startup_delay", "settle_seconds"):
        config[key] = as_int(config[key], key, DEFAULT_CONFIG[key])
    # Булевые флаги тоже могли прийти строками или числами.
    for key in ("refresh_special", "restore_layout", "restore_browser_sessions",
                "opaque_terminal_commands", "parallel_launch"):
        config[key] = as_bool(config[key], key, DEFAULT_CONFIG[key])
    return config


CONFIG = load_config()
RESTORE_TIMEOUT = CONFIG["restore_timeout"]
STARTUP_DELAY = CONFIG["startup_delay"]
SETTLE_SECONDS = CONFIG["settle_seconds"]
TERMINAL_SHELL = CONFIG["terminal_shell"]
LAUNCH_COMMANDS = CONFIG["launch_commands"]
IGNORE_CLASSES = set(CONFIG["ignore_classes"])
SINGLE_INSTANCE = set(CONFIG["single_instance"])
TERMINALS = CONFIG["terminals"]
REFRESH_SPECIAL = CONFIG["refresh_special"]
RESTORE_LAYOUT = CONFIG["restore_layout"]
RESTORE_BROWSER_SESSIONS = CONFIG["restore_browser_sessions"]
OPAQUE_TERMINAL_COMMANDS = CONFIG["opaque_terminal_commands"]
PARALLEL_LAUNCH = CONFIG["parallel_launch"]
# Максимальный возраст дискового кэша .desktop-индекса в секундах.
DESKTOP_INDEX_TTL = 24 * 3600
BROWSER_SESSION_ARGS = {
    "chromium": "--restore-last-session",
    "google-chrome": "--restore-last-session",
    "brave": "--restore-last-session",
    "vivaldi": "--restore-last-session",
}
FIREFOX_PROFILE_ROOTS = {
    "firefox": ["~/.mozilla/firefox"],
    "zen": [
        "~/.zen",
        "~/.var/app/app.zen_browser.zen/.zen",
        "~/.var/app/io.github.zen_browser.zen/.zen",
    ],
}
LAYOUT_SIZE_TOLERANCE = 6
GAP_ROUNDING_BUFFER = 4
# Интервалы опроса состояния при восстановлении (вместо фиксированных sleep).
VERIFY_TIMEOUT = 1.0
VERIFY_POLL = 0.1
SPECIAL_TOGGLE_WAIT = 0.4
FOCUS_SETTLE = 0.1
LAUNCH_POLL = 0.05
SETTLE_POLL = 0.1
LAYOUT_POLL = 0.06
STARTUP_POLL = 0.05
# Максимум итераций сходимости для внутренних пропорций и размеров.
LAYOUT_MAX_ITERATIONS = 6
# Пауза после создания группы окон и число попыток добавить окно в группу:
# Hyprland привязывает группу асинхронно, без задержки w.group может быть nil.
GROUP_SETTLE = 0.15
GROUP_ADD_RETRIES = 3


def setup_logger():
    """Лог в файл с ротацией + дублирование в stdout.

    RotatingFileHandler сам обрезает разросшийся лог (не больше
    LOG_MAX_BYTES на файл, LOG_BACKUP_COUNT копий), поэтому ручное
    обслуживание больше не нужно. Записи содержат дату, а не только
    время — лог переживает ночные границы."""
    logger = logging.getLogger("session_manager")
    if logger.handlers:  # повторный импорт/вызов не плодит обработчики
        return logger
    logger.setLevel(logging.INFO)
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            LOG_FILE, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
        )
        logger.addHandler(file_handler)
    except OSError:
        pass  # недоступный кэш не должен ломать основную работу
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(console)
    return logger


def log(msg):
    setup_logger().info(msg)


# ───────────────────────── Hyprland ─────────────────────────

def get_clients():
    try:
        output = subprocess.check_output(["hyprctl", "clients", "-j"])
        return json.loads(output)
    except Exception as e:
        log(f"Ошибка получения списка окон: {e}")
        return []


def get_monitors():
    try:
        return json.loads(subprocess.check_output(["hyprctl", "monitors", "-j"]))
    except Exception as e:
        log(f"Ошибка получения списка мониторов: {e}")
        return []


def get_workspaces():
    try:
        return json.loads(subprocess.check_output(["hyprctl", "workspaces", "-j"]))
    except Exception as e:
        log(f"Ошибка получения списка рабочих столов: {e}")
        return []


def get_active_workspace():
    try:
        return json.loads(subprocess.check_output(["hyprctl", "activeworkspace", "-j"]))
    except Exception as e:
        log(f"Ошибка получения активного рабочего стола: {e}")
        return {}


def get_active_window():
    try:
        return json.loads(subprocess.check_output(["hyprctl", "activewindow", "-j"]))
    except Exception as e:
        log(f"Ошибка получения активного окна: {e}")
        return {}


def animations_enabled():
    try:
        result = json.loads(subprocess.check_output(["hyprctl", "getoption", "animations:enabled", "-j"]))
        return bool(result.get("bool"))
    except Exception as e:
        log(f"Не удалось получить настройку анимаций: {e}")
        return False


def set_animations_enabled(enabled):
    value = "true" if enabled else "false"
    result = subprocess.run(
        ["hyprctl", "eval", f"hl.config({{ animations = {{ enabled = {value} }} }})"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        log(f"Не удалось изменить анимации: {(result.stdout + result.stderr).strip()}")
        return False
    return True


def focus_workspace(workspace):
    return dispatch(f"hl.dsp.focus({{ workspace = {json.dumps(str(workspace))} }})")


def dispatch(expr):
    """expr — Lua-выражение диспетчера. hyprctl сам оборачивает его в
    `return hl.dispatch(<expr>)`, поэтому внешний hl.dispatch(...) писать не нужно.

    Успех — код 0 и вывод, не начинающийся с `error` (проверено на
    Hyprland 0.57: ok/rc=0 против `error: ...`/rc=7). Подстроковый поиск
    "error" по всему выводу давал ложные срабатывания, когда слово
    встречается в аргументах выражения или в пути к окну."""
    r = subprocess.run(["hyprctl", "dispatch", expr], capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0 or out.lower().startswith("error"):
        log(f"  dispatch не сработал: {expr}\n    ответ: {out}")
        return False
    return True


def move_to_workspace(addr, ws):
    # ws: число или "special:имя". Адрес и имя стола приходят из session.json,
    # поэтому подставляем их через json.dumps — это и Lua-строка, и защита
    # от кавычек/бэкslash'ей в данных.
    return dispatch(
        f"hl.dsp.window.move({{ workspace = {json.dumps(str(ws))}, "
        f"window = {json.dumps('address:' + str(addr))}, follow = false }})"
    )


def set_floating(addr, state):
    action = "enable" if state else "disable"
    return dispatch(
        f"hl.dsp.window.float({{ action = {json.dumps(action)}, "
        f"window = {json.dumps('address:' + str(addr))} }})"
    )


def resize_window(addr, size, relative=False):
    w, h = size
    relative = "true" if relative else "false"
    return dispatch(
        f"hl.dsp.window.resize({{ x = {json.dumps(w)}, y = {json.dumps(h)}, "
        f"relative = {relative}, window = {json.dumps('address:' + str(addr))} }})"
    )


def set_geometry(addr, at, size):
    x, y = at
    resize_window(addr, size)
    dispatch(
        f"hl.dsp.window.move({{ x = {json.dumps(x)}, y = {json.dumps(y)}, "
        f"relative = false, window = {json.dumps('address:' + str(addr))} }})"
    )


def layout_message(message):
    return dispatch(f"hl.dsp.layout({json.dumps(message)})")


def move_workspace_to_monitor(ws, monitor):
    return dispatch(
        f"hl.dsp.workspace.move({{ workspace = {json.dumps(str(ws))}, monitor = {json.dumps(monitor)} }})"
    )


def toggle_special(short_name):
    # В вашем конфиге: hl.dsp.workspace.toggle_special() без аргумента = "special"
    arg = "" if short_name == "special" else json.dumps(short_name)
    return dispatch(f"hl.dsp.workspace.toggle_special({arg})")


def focus_window(addr):
    return dispatch(f"hl.dsp.focus({{ window = {json.dumps('address:' + str(addr))} }})")


def eval_lua(expr):
    """Выполняет Lua-выражение через `hyprctl eval`. Возвращает (ok, вывод).

    В отличие от `dispatch`, `eval` не оборачивает выражение в hl.dispatch и
    используется для чтения/изменения состояния через HL API (hl.get_window,
    window.group:add/remove). Успех — код 0 и вывод без префикса `error`.
    """
    r = subprocess.run(["hyprctl", "eval", expr], capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    ok = r.returncode == 0 and not out.lower().startswith("error")
    if not ok:
        log(f"  eval не сработал: {expr}\n    ответ: {out}")
    return ok, out


def group_of(c):
    """Список адресов группы, в которой состоит окно, или None.

    `clients -j` отдаёт поле `grouped` как массив адресов ВСЕХ окон группы
    (включая само окно). Для не-сгруппированного окна поле отсутствует или
    пустое — возвращаем None.
    """
    grouped = c.get("grouped")
    if isinstance(grouped, list) and len(grouped) > 0:
        return list(grouped)
    return None


def workspace_target(c):
    """Обычный стол -> номер, special workspace (caelestia) -> 'special:имя'."""
    ws = c.get("workspace", {})
    name = ws.get("name", "")
    if name.startswith("special"):
        return name
    return ws.get("id", 1)


# ───────────────────────── Раскладка dwindle ─────────────────────────
# Алгоритм восстановления BSP адаптирован из hypr-persist (BSD-3-Clause),
# см. LICENSE-hypr-persist.


def item_rect(item):
    at, size = item.get("at"), item.get("size")
    if not isinstance(at, (list, tuple)) or not isinstance(size, (list, tuple)):
        return None
    if len(at) != 2 or len(size) != 2:
        return None
    try:
        x, y = (int(v) for v in at)
        w, h = (int(v) for v in size)
    except (TypeError, ValueError):
        return None
    return (x, y, w, h) if w > 0 and h > 0 else None


def ranges_overlap(a_start, a_end, b_start, b_end):
    return a_start < b_end and b_start < a_end


def infer_gap(rects):
    gaps = []
    for _, ax, ay, aw, ah in rects:
        for _, bx, by, bw, bh in rects:
            horizontal_gap = bx - (ax + aw)
            if horizontal_gap > 0 and ranges_overlap(ay, ay + ah, by, by + bh):
                gaps.append(horizontal_gap)
            vertical_gap = by - (ay + ah)
            if vertical_gap > 0 and ranges_overlap(ax, ax + aw, bx, bx + bw):
                gaps.append(vertical_gap)
    return min(gaps, default=0)


def bounding_rect(rects):
    min_x = min(r[1] for r in rects)
    min_y = min(r[2] for r in rects)
    max_x = max(r[1] + r[3] for r in rects)
    max_y = max(r[2] + r[4] for r in rects)
    return min_x, min_y, max_x - min_x, max_y - min_y


def split_candidates(rects, horizontal, tolerance):
    edges = set()
    for _, x, y, w, h in rects:
        edges.update((x, x + w) if horizontal else (y, y + h))
    ordered = sorted(edges)
    candidates = set(ordered)
    for first, second in zip(ordered, ordered[1:]):
        gap = second - first
        if 0 < gap <= tolerance:
            candidates.add(first + gap // 2)
    return sorted(candidates)


def split_bounds(bounds, horizontal, split_at):
    x, y, w, h = bounds
    if horizontal:
        return (x, y, split_at - x, h), (split_at, y, x + w - split_at, h)
    return (x, y, w, split_at - y), (x, split_at, w, y + h - split_at)


def infer_bsp(rects, bounds, tolerance):
    if len(rects) == 1:
        return {"index": rects[0][0]}
    for horizontal in (True, False):
        for split_at in split_candidates(rects, horizontal, tolerance):
            x, y, w, h = bounds
            axis_start, axis_end = (x, x + w) if horizontal else (y, y + h)
            if split_at <= axis_start or split_at >= axis_end:
                continue
            first, second = [], []
            for rect in rects:
                _, rx, ry, rw, rh = rect
                start, end = (rx, rx + rw) if horizontal else (ry, ry + rh)
                if end <= split_at + tolerance:
                    first.append(rect)
                elif start >= split_at - tolerance:
                    second.append(rect)
                else:
                    break
            else:
                if not first or not second:
                    continue
                first_bounds, second_bounds = split_bounds(bounds, horizontal, split_at)
                first_node = infer_bsp(first, first_bounds, tolerance)
                second_node = infer_bsp(second, second_bounds, tolerance)
                if first_node and second_node:
                    total = w if horizontal else h
                    first_size = first_bounds[2] if horizontal else first_bounds[3]
                    return {
                        "horizontal": horizontal,
                        "ratio": first_size / total,
                        "first": first_node,
                        "second": second_node,
                    }
    return None


def first_leaf(node):
    while "index" not in node:
        node = node["first"]
    return node["index"]


def append_bsp_steps(node, steps, anchor=None, direction=None):
    if "index" in node:
        steps.append({"index": node["index"], "anchor": anchor, "direction": direction})
        return
    first = first_leaf(node["first"])
    second = first_leaf(node["second"])
    direction = "r" if node["horizontal"] else "d"
    steps.append({"index": first, "anchor": anchor, "direction": direction})
    steps.append({"index": second, "anchor": first, "direction": direction})
    append_remaining_bsp_steps(node["first"], steps)
    append_remaining_bsp_steps(node["second"], steps)


def append_remaining_bsp_steps(node, steps):
    if "index" in node:
        return
    first = first_leaf(node["first"])
    second = first_leaf(node["second"])
    direction = "r" if node["horizontal"] else "d"
    steps.append({"index": second, "anchor": first, "direction": direction})
    append_remaining_bsp_steps(node["first"], steps)
    append_remaining_bsp_steps(node["second"], steps)


def collect_ratio_steps(node, ratio_steps, pixel_steps):
    if "index" in node:
        return
    first, second = node["first"], node["second"]
    if "index" in first:
        ratio_steps.append({"index": first["index"], "ratio": node["ratio"]})
    elif "index" in second:
        ratio_steps.append({"index": second["index"], "ratio": node["ratio"]})
    else:
        pixel_steps.append({
            "horizontal": node["horizontal"],
            "ratio": node["ratio"],
            "first": first_leaf(first),
            "second": first_leaf(second),
        })
    collect_ratio_steps(first, ratio_steps, pixel_steps)
    collect_ratio_steps(second, ratio_steps, pixel_steps)


def build_dwindle_plan(items):
    indexed = []
    for index, item in items:
        rect = item_rect(item)
        if rect is None:
            return None
        indexed.append((index, *rect))
    if not indexed:
        return None
    tolerance = infer_gap(indexed) + GAP_ROUNDING_BUFFER
    tree = infer_bsp(indexed, bounding_rect(indexed), tolerance)
    if tree is None:
        return None
    steps, ratio_steps, pixel_steps = [], [], []
    append_bsp_steps(tree, steps)
    collect_ratio_steps(tree, ratio_steps, pixel_steps)
    return {"steps": steps, "ratios": ratio_steps, "pixel_ratios": pixel_steps}


def workspace_sort_key(value):
    value = str(value)
    return (0, int(value)) if value.isdigit() else (1, value)


def build_restore_plan(session):
    layouts = {}
    for ws in get_workspaces():
        layouts[str(ws.get("name", ws.get("id", "")))] = ws.get("tiledLayout")
        layouts[str(ws.get("id", ""))] = ws.get("tiledLayout")

    grouped = {}
    for index, item in enumerate(session):
        grouped.setdefault(str(item.get("workspace", 1)), []).append((index, item))

    ordered, planned = [], set()
    plans = {}
    for workspace in sorted(grouped, key=workspace_sort_key):
        tiled = [(i, item) for i, item in grouped[workspace] if not item.get("floating")]
        layout = (tiled[0][1].get("layout") or layouts.get(workspace)) if tiled else None
        plan = None
        if RESTORE_LAYOUT and layout == "dwindle" and not workspace.startswith("special"):
            plan = build_dwindle_plan(tiled)
        if plan:
            plans[workspace] = plan
            for step in plan["steps"]:
                ordered.append((step["index"], step))
                planned.add(step["index"])

    def fallback_key(pair):
        index, item = pair
        at = item.get("at") or [0, 0]
        return workspace_sort_key(item.get("workspace", 1)), bool(item.get("floating")), at[0], at[1], index

    for index, item in sorted(enumerate(session), key=fallback_key):
        if index not in planned:
            ordered.append((index, None))
    return ordered, plans


# ───────────────── Автоопределение команды запуска ─────────────────

def clean_exec(line):
    line = re.sub(r"%[fFuUdDnNickvm]|@@\w*", "", line).replace("%%", "%").strip()
    return re.sub(r"\s+--$", "", line)  # хвостовой "--" остаётся от "%u"


def desktop_file_dirs():
    """Каталоги с .desktop-файлами, от более приоритетных к менее.
    Учитываем XDG_DATA_HOME / XDG_DATA_DIRS и экспорты Flatpak."""
    data_home = os.environ.get("XDG_DATA_HOME", os.path.expanduser("~/.local/share"))
    dirs = [
        os.path.join(data_home, "applications"),
        os.path.expanduser("~/.local/share/flatpak/exports/share/applications"),
        "/var/lib/flatpak/exports/share/applications",
    ]
    for d in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":"):
        if d:
            dirs.append(os.path.join(d, "applications"))
    unique, seen = [], set()
    for d in dirs:
        d = os.path.normpath(d)
        if d not in seen:
            seen.add(d)
            unique.append(d)
    return unique


def build_desktop_index():
    """class (в нижнем регистре) -> команда из .desktop-файла."""
    index = {}
    for d in desktop_file_dirs():  # более ранние каталоги имеют приоритет
        for path in glob.glob(os.path.join(d, "*.desktop")):
            try:
                exec_line = wmclass = None
                in_entry = False
                with open(path, encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("["):
                            in_entry = line == "[Desktop Entry]"
                        elif in_entry and line.startswith("Exec=") and exec_line is None:
                            exec_line = line[5:]
                        elif in_entry and line.startswith("StartupWMClass="):
                            wmclass = line.split("=", 1)[1]
                if not exec_line:
                    continue
                exec_line = clean_exec(exec_line)
                name = os.path.basename(path)[:-len(".desktop")].lower()
                if wmclass:
                    index.setdefault(wmclass.lower(), exec_line)
                index.setdefault(name, exec_line)
            except Exception:
                continue
    return index


def desktop_dir_snapshot():
    """{каталог: {имя_файла: mtime}} для всех .desktop-файлов — отпечаток состояния."""
    snapshot = {}
    for d in desktop_file_dirs():
        files = {}
        for path in glob.glob(os.path.join(d, "*.desktop")):
            try:
                files[os.path.basename(path)] = os.path.getmtime(path)
            except OSError:
                continue
        snapshot[d] = files
    return snapshot


def load_desktop_index():
    """Индекс из дискового кэша или None, если кэш отсутствует/протух/несовпадает."""
    try:
        with open(os.path.join(CACHE_DIR, "desktop-index.json"), encoding="utf-8") as f:
            cache = json.load(f)
        if not isinstance(cache, dict) or not isinstance(cache.get("index"), dict):
            return None
        built_at = cache.get("built_at", 0)
        # В битом/чужом файле здесь может оказаться любой тип JSON:
        # time.time() - built_at для str/None поднял бы TypeError, который
        # except ниже не ловит. Любое не-число (и bool — формально int)
        # считаем испорченным кэшем и перестраиваем индекс.
        if isinstance(built_at, bool) or not isinstance(built_at, (int, float)):
            return None
        if time.time() - built_at > DESKTOP_INDEX_TTL:
            return None
        if cache.get("dirs") != desktop_dir_snapshot():
            return None
        return cache["index"]
    except (OSError, ValueError):
        return None


def save_desktop_index(index):
    """Лучше не писать кэш, чем упасть: любая ошибка OSError игнорируется."""
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        cache = {"built_at": time.time(), "dirs": desktop_dir_snapshot(), "index": index}
        path = os.path.join(CACHE_DIR, "desktop-index.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f)
        os.replace(tmp, path)
    except OSError:
        pass


def get_desktop_index():
    """Ленивый индекс: свежий кэш, иначе пересборка с обновлением кэша."""
    index = load_desktop_index()
    if index is None:
        index = build_desktop_index()
        save_desktop_index(index)
    return index


def cmdline_of(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            args = [a.decode(errors="ignore") for a in f.read().split(b"\0") if a]
        return shlex.join(args) if args else None
    except Exception:
        return None


def resolve_cmd(c, index):
    cls = c.get("class", "")
    if cls in LAUNCH_COMMANDS:
        return LAUNCH_COMMANDS[cls]
    for key in (cls, c.get("initialClass", "")):
        if key and key.lower() in index:
            return index[key.lower()]
    pid = c.get("pid")
    return cmdline_of(pid) if pid else None


def firefox_profiles(root):
    profiles_file = os.path.join(root, "profiles.ini")
    parser = configparser.ConfigParser()
    try:
        parser.read(profiles_file, encoding="utf-8")
    except (OSError, configparser.Error):
        return []
    profiles = []
    for section in parser.sections():
        if not section.startswith("Profile"):
            continue
        path = parser.get(section, "Path", fallback=None)
        if not path:
            continue
        if parser.get(section, "IsRelative", fallback="1") == "1":
            path = os.path.join(root, path)
        profiles.append(path)
    return profiles


def ensure_firefox_session_restore(root):
    preferences = (
        ("browser.startup.page", "3"),
        ("browser.sessionstore.resume_from_crash", "true"),
    )
    for profile in firefox_profiles(root):
        user_js = os.path.join(profile, "user.js")
        try:
            with open(user_js, encoding="utf-8") as f:
                content = f.read()
        except FileNotFoundError:
            content = ""
        except OSError as e:
            log(f"Не удалось прочитать {user_js}: {e}")
            continue

        lines = content.splitlines()
        for name, value in preferences:
            pattern = re.compile(rf'^\s*user_pref\(\s*"{re.escape(name)}"\s*,.*\);\s*$')
            replacement = f'user_pref("{name}", {value});'
            for index, line in enumerate(lines):
                if pattern.match(line):
                    lines[index] = replacement
                    break
            else:
                lines.append(replacement)
        updated = "\n".join(lines).rstrip() + "\n"
        if updated == content:
            continue
        try:
            tmp = user_js + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(updated)
            os.replace(tmp, user_js)
            log(f"Автовосстановление вкладок включено: {profile}")
        except OSError as e:
            log(f"Не удалось обновить {user_js}: {e}")


def configure_browser_sessions(session):
    if not RESTORE_BROWSER_SESSIONS:
        return
    classes = {item.get("class") for item in session}
    for cls in classes:
        for root in FIREFOX_PROFILE_ROOTS.get(cls, []):
            root = os.path.expanduser(root)
            if os.path.isfile(os.path.join(root, "profiles.ini")):
                ensure_firefox_session_restore(root)


def read_process_table():
    processes = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return processes
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding="utf-8", errors="ignore") as f:
                raw = f.read()
            end = raw.rfind(")")
            fields = raw[end + 2:].split()
            pid = int(name)
            processes[pid] = {
                "pid": pid,
                "comm": raw[raw.find("(") + 1:end],
                "ppid": int(fields[1]),
                "pgrp": int(fields[2]),
                "tpgid": int(fields[5]),
            }
        except (OSError, ValueError, IndexError):
            continue
    return processes


def get_terminal_state(terminal_pid):
    processes = read_process_table()
    children = {}
    for process in processes.values():
        children.setdefault(process["ppid"], []).append(process)

    descendants = {}
    queue = [(terminal_pid, 0)]
    while queue:
        pid, depth = queue.pop(0)
        for child in children.get(pid, []):
            if child["pid"] in descendants:
                continue
            child["depth"] = depth + 1
            descendants[child["pid"]] = child
            queue.append((child["pid"], depth + 1))

    shell_names = {"sh", "bash", "dash", "zsh", "fish", "csh", "tcsh", "nu", os.path.basename(TERMINAL_SHELL)}
    shells = [p for p in descendants.values() if p["comm"] in shell_names]
    if not shells:
        return None, None
    shell = min(shells, key=lambda p: (p["depth"], p["pid"]))
    try:
        cwd = os.readlink(f"/proc/{shell['pid']}/cwd")
    except OSError:
        cwd = None

    foreground = shell["tpgid"]
    if foreground > 0 and foreground != shell["pgrp"]:
        group = [
            p for p in descendants.values()
            if p["pgrp"] == foreground and p["comm"] not in shell_names
        ]
    else:
        group = [p for p in descendants.values() if p["comm"] not in shell_names]
    if not group:
        return cwd, None
    process = next(
        (p for p in group if p["pid"] == foreground),
        max(group, key=lambda p: (p["depth"], p["pid"])),
    )
    return cwd, cmdline_of(process["pid"])


def get_cwd(pid):
    return get_terminal_state(pid)[0]


# ───────────────────────── Сохранение ─────────────────────────

def save_session():
    index = get_desktop_index()
    monitors = {m.get("id"): m.get("name") for m in get_monitors()}
    layouts = {}
    for ws in get_workspaces():
        layouts[str(ws.get("name", ws.get("id", "")))] = ws.get("tiledLayout")
        layouts[str(ws.get("id", ""))] = ws.get("tiledLayout")
    session = []
    for c in get_clients():
        cls = c.get("class", "")
        if cls in IGNORE_CLASSES or not c.get("mapped", True):
            continue
        cmd = resolve_cmd(c, index)
        if not cmd and cls not in TERMINALS:
            log(f"Не удалось определить команду запуска для {cls}, пропускаю")
            continue
        workspace = c.get("workspace", {})
        workspace_key = str(workspace.get("name", workspace.get("id", "")))
        entry = {
            "class": cls,
            "cmd": cmd,
            "workspace": workspace_target(c),
            "monitor": monitors.get(c.get("monitor")),
            "layout": layouts.get(workspace_key) or layouts.get(str(workspace.get("id", ""))),
            "floating": bool(c.get("floating")),
            "at": c.get("at"),
            "size": c.get("size"),
        }
        if cls in TERMINALS and c.get("pid"):
            entry["cwd"], command = get_terminal_state(c["pid"])
            if command:
                entry["command"] = command
        group = group_of(c)
        if group:
            entry["grouped"] = group
        session.append(entry)

    if not session:
        log("Окон для сохранения нет — старую сессию не перезаписываю.")
        return

    # Формат v2: версия в отдельном файле рядом с session.json.
    # Старый плоский массив остаётся читаемым (см. load_session),
    # поэтому миграция не нужна.
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = SESSION_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(session, f, ensure_ascii=False, indent=1)
    os.replace(tmp, SESSION_FILE)
    # Метаданные пишем так же атомарно: обрыв записи не должен оставить
    # полу-fайл рядом с рабочей сессией.
    meta_tmp = SESSION_META_FILE + ".tmp"
    with open(meta_tmp, "w", encoding="utf-8") as f:
        json.dump({"version": SESSION_VERSION}, f)
    os.replace(meta_tmp, SESSION_META_FILE)
    configure_browser_sessions(session)
    log(f"Сессия сохранена. Окон: {len(session)}: {[s['class'] for s in session]}")


# ──────────────────────── Восстановление ────────────────────────

def build_cmd(item):
    cls = item["class"]
    if cls in TERMINALS:
        cwd = item.get("cwd") or os.path.expanduser("~")
        # Пустая терминальная оболочка в конфиге — не приговор: оборачиваем
        # команды в sh, а не в пустую строку.
        shell = TERMINAL_SHELL or "sh"
        if item.get("command"):
            script = f"{item['command']}; exec {shlex.quote(shell)}"
            shell = shlex.join([shell, "-c", script])
        options = ""
        if cls == "foot" and item.get("command") and OPAQUE_TERMINAL_COMMANDS:
            options = "-o colors-dark.alpha=1.0 -o colors-dark.blur=no "
        template = TERMINALS[cls]
        try:
            return template.format(cwd=shlex.quote(cwd), shell=shell, options=options)
        except (KeyError, IndexError, ValueError) as e:
            # Битый пользовательский шаблон (неизвестный плейсхолдер и т.п.)
            # не должен ронять восстановление всей сессии.
            log(f"Шаблон терминала {cls!r} нерасторжим ({e}); использую дефолт.")
            fallback = DEFAULT_CONFIG["terminals"].get(cls)
            if fallback:
                try:
                    return fallback.format(
                        cwd=shlex.quote(cwd), shell=shell, options=options
                    )
                except (KeyError, IndexError, ValueError):
                    pass
            return item.get("cmd") or cls
    cmd = LAUNCH_COMMANDS.get(cls) or item.get("cmd")
    if not cmd:
        return None
    cmd = re.sub(r"\s+--$", "", cmd)
    browser_arg = BROWSER_SESSION_ARGS.get(cls) if RESTORE_BROWSER_SESSIONS else None
    if browser_arg and browser_arg not in cmd and "--private-window" not in cmd:
        cmd = f"{cmd} {browser_arg}"
    return cmd


def place_window(c, item):
    addr = c["address"]
    cls = item["class"]
    target = item.get("workspace", 1)

    if str(workspace_target(c)) != str(target):
        move_to_workspace(addr, target)

    at, size = item.get("at"), item.get("size")
    if item.get("floating") and at and size:
        if not c.get("floating"):
            set_floating(addr, True)
        set_geometry(addr, at, size)
    elif c.get("floating") and "floating" in item:
        set_floating(addr, False)

    log(f"  {cls} → {target}" + (f" @ {at} {size}" if item.get("floating") else ""))


def verify_placement(placed):
    """Перечитываем окна и повторяем перенос, если окно оказалось не там.

    Ждём состояния, а не время: пока есть окна не на своих местах, делаем
    повторные попытки (перенос + короткий poll). Если Hyprland так и не
    уложил окна, последний прогон всё равно повторяет перенос — поведение
    как у прежней версии с фиксированным sleep(0.2), но на практике
    проверка обычно проходит с первой попытки."""
    deadline = time.monotonic() + VERIFY_TIMEOUT
    while True:
        clients = {c["address"]: c for c in get_clients()}
        bad = 0
        for addr, item in placed:
            c = clients.get(addr)
            if not c:
                log(f"  {item['class']}: окно пропало")
                continue
            target, actual = item.get("workspace", 1), workspace_target(c)
            if str(actual) != str(target):
                bad += 1
                log(f"  {item['class']}: сейчас на {actual}, ожидалось {target} — повторяю перенос")
                move_to_workspace(addr, target)
        if not bad:
            log("Проверка: все окна на своих местах.")
            return
        if time.monotonic() >= deadline:
            return
        time.sleep(VERIFY_POLL)


def refresh_special_workspaces(placed):
    """Показываем и сразу скрываем special workspace, в который перенесли окна,
    чтобы Hyprland пересчитал в нём раскладку."""
    by_ws = {}
    for addr, item in placed:
        ws = str(item.get("workspace", ""))
        if ws.startswith("special"):
            by_ws.setdefault(ws, []).append(addr)
    if not by_ws:
        return
    shown = {m.get("specialWorkspace", {}).get("name") for m in get_monitors()}
    for name, addrs in by_ws.items():
        if name in shown:
            continue  # уже показан — не трогаем
        short = name.split(":", 1)[1] if ":" in name else name
        log(f"  обновляю {name}")
        if not toggle_special(short):
            continue
        time.sleep(SPECIAL_TOGGLE_WAIT)
        for a in addrs:  # то же, что делает клик по окну в панели
            focus_window(a)
            time.sleep(FOCUS_SETTLE)
        toggle_special(short)


def place_tiled_window(c, item, anchor_addr=None, direction=None):
    addr = c["address"]
    target = item.get("workspace", 1)
    if str(workspace_target(c)) != str(target):
        move_to_workspace(addr, target)

    if anchor_addr:
        if not c.get("floating"):
            set_floating(addr, True)
        focus_window(anchor_addr)
        layout_message(f"preselect {direction}")
        set_floating(addr, False)
    elif c.get("floating"):
        set_floating(addr, False)
    log(f"  {item['class']} → {target}, tiled")


def restore_window_item(item, c, step, addresses):
    if step:
        anchor_addr = addresses.get(step["anchor"]) if step["anchor"] is not None else None
        place_tiled_window(c, item, anchor_addr, step["direction"])
    else:
        place_window(c, item)


def take_existing_window(item, existing):
    candidates = existing.get(item["class"], [])
    if not candidates:
        return None
    rect = item_rect(item)

    def distance(c):
        if rect is None:
            return 0
        x, y, _, _ = rect
        cx, cy = c.get("at") or [x, y]
        return (cx - x) ** 2 + (cy - y) ** 2

    best = min(candidates, key=distance)
    candidates.remove(best)
    return best


def dispatch_launch(item):
    """Отправляет команду запуска окна, не дожидаясь его появления.

    Возвращает True, если команда отправлена. Используется в режиме
    параллельного запуска, когда ожидание всех окон делает wait_for_launches."""
    cls = item["class"]
    cmd = build_cmd(item)
    if not cmd:
        log(f"Нет команды запуска для {cls}")
        return False
    log(f"Запуск {cmd}...")
    return dispatch(f"hl.dsp.exec_cmd({json.dumps(cmd)})")


def launch_and_wait(item, known):
    if not dispatch_launch(item):
        return None
    cls = item["class"]
    deadline = time.monotonic() + RESTORE_TIMEOUT
    while time.monotonic() < deadline:
        for c in get_clients():
            addr = c.get("address")
            if c.get("class") == cls and addr not in known and c.get("mapped", True):
                known.add(addr)
                return c
        time.sleep(LAUNCH_POLL)
    log(f"Не дождался окна {cls} за {RESTORE_TIMEOUT} с")
    return None


def wait_for_launches(pending, known):
    """Ждёт появления всех параллельно запущенных окон одним общим poll-циклом.

    pending — список пар (index, item); возвращает {index: client}. На всю
    пачку даётся один дедлайн RESTORE_TIMEOUT: окна запускаются одновременно,
    и медленное приложение не должно продлевать ожидание остальных. Окна
    одного класса сопоставляются в порядке плана, каждый адрес расходуется
    один раз."""
    found = {}
    remaining = list(pending)
    deadline = time.monotonic() + RESTORE_TIMEOUT
    while remaining and time.monotonic() < deadline:
        clients = get_clients()
        still_waiting = []
        for index, item in remaining:
            cls = item["class"]
            match = next((
                c for c in clients
                if c.get("class") == cls
                and c.get("address") not in known
                and c.get("mapped", True)
            ), None)
            if match is None:
                still_waiting.append((index, item))
                continue
            known.add(match["address"])
            found[index] = match
        if not still_waiting:
            break
        remaining = still_waiting
        time.sleep(LAUNCH_POLL)
    for index, item in remaining:
        log(f"Не дождался окна {item['class']} за {RESTORE_TIMEOUT} с")
    return found


def bind_saved_monitors(session):
    available = {m.get("name") for m in get_monitors()}
    bound = set()
    for item in session:
        workspace = item.get("workspace", 1)
        monitor = item.get("monitor")
        key = (str(workspace), monitor)
        if not monitor or key in bound or str(workspace).startswith("special"):
            continue
        bound.add(key)
        if monitor in available:
            move_workspace_to_monitor(workspace, monitor)
        else:
            log(f"Монитор {monitor} не подключен; рабочий стол {workspace} остаётся на текущем мониторе")


def settle_and_recover(session, steps, addresses, known):
    settle_deadline = time.monotonic() + SETTLE_SECONDS
    missing_since = {}
    while addresses:
        now = time.monotonic()
        clients = get_clients()
        alive = {c.get("address") for c in clients}
        missing = [index for index, addr in addresses.items() if addr not in alive]
        for index in missing:
            item = session[index]
            replacement = next((
                c for c in clients
                if c.get("class") == item["class"] and c.get("address") not in known and c.get("mapped", True)
            ), None)
            if replacement:
                addr = replacement["address"]
                known.add(addr)
                addresses[index] = addr
                restore_window_item(item, replacement, steps.get(index), addresses)
                missing_since.pop(index, None)
                settle_deadline = now + SETTLE_SECONDS
                log(f"  окно {item['class']} заменено после закрытия заставки")
                continue
            missing_since.setdefault(index, now)
            if now - missing_since[index] >= RESTORE_TIMEOUT:
                log(f"  окно {item['class']} закрылось и не появилось снова")
                del addresses[index]
                missing_since.pop(index, None)
        if not any(addr not in alive for addr in addresses.values()) and now >= settle_deadline:
            return
        time.sleep(SETTLE_POLL)


def correct_internal_ratios(plan, addresses, clients=None):
    """Подгоняет внутренние пропорции сплитов.

    clients — необязательный снимок get_clients(); если не передан,
    каждый проход заново опрашивает Hyprland. Возвращает последний свежий
    снимок (или None, если состояние после ресайза не перечитывалось),
    чтобы вызывающий мог переиспользовать его без лишнего hyprctl-вызова."""
    steps = plan["pixel_ratios"]
    if not steps:
        return None
    last_delta = {}
    for _ in range(min(len(steps) + 2, LAYOUT_MAX_ITERATIONS)):
        if clients is None:
            clients = {c.get("address"): c for c in get_clients()}
        dispatched = False
        out_of_tolerance = False
        for step in steps:
            first_addr = addresses.get(step["first"])
            second_addr = addresses.get(step["second"])
            first = clients.get(first_addr)
            second = clients.get(second_addr)
            if not first or not second:
                continue
            axis = 0 if step["horizontal"] else 1
            first_extent = first["size"][axis]
            second_extent = second["size"][axis]
            target = round(step["ratio"] * (first_extent + second_extent))
            delta = target - first_extent
            if abs(delta) <= LAYOUT_SIZE_TOLERANCE:
                continue
            out_of_tolerance = True
            key = (step["first"], step["second"])
            if last_delta.get(key) == delta:
                continue
            last_delta[key] = delta
            resize = (delta, 0) if step["horizontal"] else (0, delta)
            resize_window(first_addr, resize, relative=True)
            dispatched = True
            break
        if not out_of_tolerance or not dispatched:
            # В этом проходе ресайзов не было — снимок ещё свежий.
            return clients
        # Снимок устарел после resize — перечитываем состояние.
        clients = None
        time.sleep(LAYOUT_POLL)
    return None


def converge_tiled_sizes(session, plan, addresses, clients=None):
    """Подтягивает размеры тайлов к сохранённым.

    clients — необязательный снимок get_clients(); если не передан,
    каждый проход заново опрашивает Hyprland."""
    indices = sorted(step["index"] for step in plan["steps"])
    best_seen = {}
    for _ in range(min(len(indices) + 2, LAYOUT_MAX_ITERATIONS)):
        if clients is None:
            clients = {c.get("address"): c for c in get_clients()}
        dispatched = False
        out_of_tolerance = False
        for index in indices:
            addr = addresses.get(index)
            c = clients.get(addr)
            rect = item_rect(session[index])
            if not c or rect is None:
                continue
            _, _, saved_w, saved_h = rect
            dw = saved_w - c["size"][0]
            dh = saved_h - c["size"][1]
            if abs(dw) <= LAYOUT_SIZE_TOLERANCE and abs(dh) <= LAYOUT_SIZE_TOLERANCE:
                continue
            out_of_tolerance = True
            magnitude = abs(dw) + abs(dh)
            if best_seen.get(index, sys.maxsize) <= magnitude:
                continue
            best_seen[index] = magnitude
            resize_window(addr, (saved_w, saved_h))
            dispatched = True
            break
        if not out_of_tolerance or not dispatched:
            return
        # Снимок устарел после resize — перечитываем состояние.
        clients = None
        time.sleep(LAYOUT_POLL)


def apply_layout_ratios(session, plans, addresses):
    for workspace in sorted(plans, key=workspace_sort_key):
        plan = plans[workspace]
        if any(step["index"] not in addresses for step in plan["steps"]):
            log(f"Рабочий стол {workspace}: не все окна восстановлены, пропорции не изменяю")
            continue
        for step in plan["ratios"]:
            addr = addresses[step["index"]]
            focus_window(addr)
            layout_message(f"splitratio {step['ratio'] * 2:.6f} exact")
        # correct_internal_ratios возвращает прочитанный им снимок; если после
        # ресайзов состояние устарело и не перечитывалось — читаем заново.
        # converge_tiled_sizes затем переиспользует тот же снимок: если
        # размеры уже в допуске, он не тратит ни одного hyprctl.
        clients = correct_internal_ratios(plan, addresses)
        if clients is None:
            clients = {c.get("address"): c for c in get_clients()}
        converge_tiled_sizes(session, plan, addresses, clients=clients)


# Типы полей session.json, которые restore действительно читает. Отсутствующее
# поле допустимо (сессии v1 хранят не все поля), Null допустим там, где save
# его пишет (cmd у не-терминалов без команды, layout при неизвестном столе,
# monitor при отсутствующем ключе) — но если поле есть и не Null, его тип
# сверяется: повреждённый файл отклоняется целиком на загрузке, а не роняет
# restore в середине выполнения.
_SESSION_FIELD_TYPES = {
    "cmd": (str, type(None)),
    "workspace": (int, str),
    "monitor": (str, type(None)),
    "layout": (str, type(None)),
    "floating": bool,
    "cwd": (str, type(None)),
    "command": str,
}


def _validate_session_fields(session):
    """Проверяет типы полей окон session.json; бросает ValueError."""
    for item in session:
        cls = item.get("class")
        for field, types in _SESSION_FIELD_TYPES.items():
            if field in item and not isinstance(item[field], types):
                raise ValueError(f"окно {cls!r}: поле {field!r} неверного типа")
        for field in ("at", "size"):
            value = item.get(field)
            if value is None:
                continue
            if not (isinstance(value, list) and len(value) == 2
                    and all(isinstance(n, (int, float)) and not isinstance(n, bool)
                            for n in value)):
                raise ValueError(f"окно {cls!r}: поле {field!r} должно быть парой чисел")
        grouped = item.get("grouped")
        if grouped is not None and not (
                isinstance(grouped, list) and all(isinstance(a, str) for a in grouped)):
            raise ValueError(f"окно {cls!r}: поле 'grouped' должно быть списком адресов")


def load_session():
    """Читает session.json (и, при наличии, session-meta.json).

    Возвращает список окон или None, если сессию прочитать нельзя.
    Формат v1 (плоский массив) читается так же, как v2: окно-словарь
    валидируется одинаково, версия нужна только для диагностики."""
    if not os.path.exists(SESSION_FILE):
        log("Файл сессии не найден.")
        return None
    try:
        with open(SESSION_FILE, "r", encoding="utf-8") as f:
            session = json.load(f)
        if not isinstance(session, list) or not all(isinstance(item, dict) for item in session):
            raise ValueError("корневой элемент сессии должен быть массивом окон")
        if any(not isinstance(item.get("class"), str) or not item["class"] for item in session):
            raise ValueError("у каждого окна должен быть непустой строковый class")
        _validate_session_fields(session)
    except (OSError, json.JSONDecodeError, ValueError) as e:
        log(f"Не удалось прочитать сессию: {e}")
        return None
    if os.path.isfile(SESSION_META_FILE):
        try:
            with open(SESSION_META_FILE, "r", encoding="utf-8") as f:
                meta = json.load(f)
            version = meta.get("version") if isinstance(meta, dict) else None
            if version != SESSION_VERSION:
                log(f"Формат сессии v{version}, ожидался v{SESSION_VERSION}; "
                    "пытаюсь восстановить как есть.")
        except (OSError, json.JSONDecodeError, ValueError):
            pass  # битая метаданная не мешает восстановлению
    return session


def wait_for_hyprland():
    """Ждёт готовности Hyprland вместо фиксированного sleep в начале restore.

    Lua-хук может сработать до того, как композитор полностью инициализирован,
    и hyprctl в этот момент ещё не отвечает. Опрашиваем `monitors` до первой
    успешной выдачи, но не дольше STARTUP_DELAY секунд: на живой сессии первый
    же опрос обычно проходит сразу, а в самом плохом случае теряем не больше
    прежней задержки. По истечении дедлайна возвращаем False — восстановление
    всё равно продолжается, последующие вызовы hyprctl сообщат о проблеме."""
    deadline = time.monotonic() + STARTUP_DELAY
    while True:
        if get_monitors():
            return True
        if time.monotonic() >= deadline:
            log(f"Hyprland не ответил за {STARTUP_DELAY} с; продолжаю восстановление.")
            return False
        time.sleep(STARTUP_POLL)


def collect_groups(session):
    """Уникальные группы окон из сессии.

    Каждая группа — список адресов (в порядке сохранения). Окна одной группы
    дублируют один и тот же `grouped`, поэтому дедуплицируем по frozenset.
    Возвращает список списков адресов.
    """
    seen = set()
    groups = []
    for item in session:
        group = item.get("grouped")
        if not isinstance(group, list) or len(group) < 2:
            continue
        key = frozenset(group)
        if key in seen:
            continue
        seen.add(key)
        groups.append(list(group))
    return groups


def restore_groups(session, addresses):
    """Восстанавливает группы окон по сохранённому полю `grouped`.

    Вызывается ПОСЛЕ раскладки окон (когда все окна на своих местах). Для
    каждой сохранённой группы, все окна которой уже восстановлены:
      1. создаём группу из первого окна через диспетчер `hl.dsp.group.toggle`
         (он же расторгает существующую группу, поэтому сначала проверяем,
         что окно ещё не сгруппировано);
      2. добавляем остальные окна через HL API `window.group:add` (eval).

    Окна, чьи адреса не восстановлены (приложение не запустилось), пропускаются.
    """
    groups = collect_groups(session)
    if not groups:
        return
    restored = 0
    for group in groups:
        addrs = [a for a in group if a in addresses.values()]
        if len(addrs) < 2:
            log(f"Группа пропущена: восстановлено только {len(addrs)} из {len(group)} окон")
            continue
        first, rest = addrs[0], addrs[1:]
        # toggle создаёт группу из одного окна; без задержки следующий eval
        # может застать окно ещё без привязанной группы (w.group == nil).
        # Адреса подставляем через json.dumps: в Lua двойные кавычки —
        # тоже строковый литерал, а кавычки/бэкslash'и в данных экранируются.
        if not dispatch(f"hl.dsp.group.toggle({{ window = {json.dumps('address:' + first)} }})"):
            log(f"Не удалось создать группу для {first}")
            continue
        time.sleep(GROUP_SETTLE)
        for addr in rest:
            # Hyprland привязывает группу асинхронно; проверяем фактическое
            # состояние через clients -j (поле grouped), а не результат eval.
            for attempt in range(GROUP_ADD_RETRIES):
                eval_lua(
                    f"local w = hl.get_window({json.dumps('address:' + first)}); "
                    f"if w and w.group then w.group:add(hl.get_window({json.dumps('address:' + addr)})) end"
                )
                time.sleep(GROUP_SETTLE)
                clients = {c.get("address"): c for c in get_clients()}
                grouped = clients.get(addr, {}).get("grouped") or []
                if first in grouped:
                    break
            else:
                log(f"Не удалось добавить {addr} в группу {first}")
        restored += 1
    if restored:
        log(f"Восстановлено групп: {restored}")


def restore_session_impl():
    session = load_session()
    if session is None:
        return
    log(f"Восстановление сессии. Окон: {len(session)}")

    wait_for_hyprland()
    original_workspace = get_active_workspace().get("id")
    original_window = get_active_window().get("address")
    ordered, plans = build_restore_plan(session)
    bind_saved_monitors(session)

    clients = get_clients()
    known = {c.get("address") for c in clients}
    existing = {}
    for c in clients:
        if c.get("mapped", True):
            existing.setdefault(c.get("class"), []).append(c)

    addresses = {}
    steps = {}
    launched_single = set()
    pending = []   # (index, item) — запущенные окна, ждём появления (параллельный режим)
    resolved = {}  # index -> client, уже известные окна в параллельном режиме

    for index, step in ordered:
        item = session[index]
        cls = item["class"]
        steps[index] = step
        c = take_existing_window(item, existing)
        if c is None:
            if cls in SINGLE_INSTANCE and cls in launched_single:
                log(f"{cls}: дополнительные окна не запускаются в режиме single-instance")
                continue
            if PARALLEL_LAUNCH:
                if dispatch_launch(item):
                    if cls in SINGLE_INSTANCE:
                        launched_single.add(cls)
                    pending.append((index, item))
                continue
            c = launch_and_wait(item, known)
            if cls in SINGLE_INSTANCE:
                launched_single.add(cls)
        if c is None:
            continue
        if PARALLEL_LAUNCH:
            # Раскладку откладываем до появления всех окон: якоря ссылаются на
            # более ранние окна плана, а итоговый цикл по ordered сохраняет порядок.
            resolved[index] = c
            continue
        addresses[index] = c["address"]
        restore_window_item(item, c, step, addresses)

    if PARALLEL_LAUNCH:
        resolved.update(wait_for_launches(pending, known))
        for index, step in ordered:
            c = resolved.get(index)
            if c is None:
                continue
            addresses[index] = c["address"]
            restore_window_item(session[index], c, step, addresses)

    settle_and_recover(session, steps, addresses, known)
    apply_layout_ratios(session, plans, addresses)

    placed = [(addr, session[index]) for index, addr in addresses.items()]
    verify_placement(placed)
    if REFRESH_SPECIAL:
        refresh_special_workspaces(placed)
    restore_groups(session, addresses)
    if original_workspace is not None and str(get_active_workspace().get("id")) != str(original_workspace):
        focus_workspace(original_workspace)
    if original_window and get_active_window().get("address") != original_window:
        focus_window(original_window)
    log("Восстановление завершено.")


def restore_session():
    animations_were_enabled = animations_enabled()
    animations_disabled = animations_were_enabled and set_animations_enabled(False)
    try:
        restore_session_impl()
    finally:
        if animations_disabled:
            set_animations_enabled(True)


def resolve_instance_signature():
    """Сигнатура инстанса Hyprland для hyprctl или None, если сессии нет.

    Приоритет у HYPRLAND_INSTANCE_SIGNATURE. Если переменная не задана —
    например, systemd-пользовательский менеджер не получил её при импорте
    окружения (путь save-on-exit при выходе из сессии) — берём самый свежий
    сокет в $XDG_RUNTIME_DIR/hypr/: те же семантики, что и обёртка в
    hyprland-session-restore.service (ls -1t | head -n1)."""
    sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    if sig:
        return sig
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    sock_dir = os.path.join(runtime, "hypr")
    try:
        names = os.listdir(sock_dir)
    except OSError:
        return None
    if not names:
        return None

    def mtime(name):
        try:
            return os.path.getmtime(os.path.join(sock_dir, name))
        except OSError:
            return 0.0

    # Самый свежий по mtime; при равенстве — лексикографически, чтобы
    # выбор не зависел от порядка выдачи каталога.
    return max(names, key=lambda name: (mtime(name), name))


def status():
    """Диагностика: состояние файла сессии и доступность Hyprland.

    Работает и вне сессии Hyprland (без HYPRLAND_INSTANCE_SIGNATURE):
    статус сохранённой сессии полезен именно для отладки до логина.
    Ничего не изменяет и не завершается ошибкой."""
    if not os.path.exists(SESSION_FILE):
        print(f"Сессия: не найдена ({SESSION_FILE})")
    else:
        stat = os.stat(SESSION_FILE)
        mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime))
        print(f"Сессия: {SESSION_FILE}")
        print(f"  изменена: {mtime}, размер: {stat.st_size} байт")
        version = None
        if os.path.isfile(SESSION_META_FILE):
            try:
                with open(SESSION_META_FILE, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                if isinstance(meta, dict):
                    version = meta.get("version")
            except (OSError, json.JSONDecodeError):
                pass  # битая метаданная — просто не покажем версию
        if version is not None:
            print(f"  формат: v{version}")
        session = load_session()
        if session is None:
            print("  состояние: нечитаемая сессия (подробности в логе)")
        else:
            classes = {}
            workspaces = {}
            for item in session:
                classes[item["class"]] = classes.get(item["class"], 0) + 1
                ws = str(item.get("workspace", "?"))
                workspaces[ws] = workspaces.get(ws, 0) + 1
            print(f"  окон: {len(session)}")
            print("  классы: " + ", ".join(
                f"{cls} ×{count}" for cls, count in sorted(classes.items())))
            print("  воркспейсы: " + ", ".join(
                f"{ws} ×{count}" for ws, count in sorted(workspaces.items())))
    sig = resolve_instance_signature()
    if not sig:
        print("Hyprland: недоступен (нет HYPRLAND_INSTANCE_SIGNATURE и сокета "
              "в $XDG_RUNTIME_DIR/hypr/)")
        return
    # hyprctl подключается по сигнатуре из окружения — экспортируем её,
    # даже если пришли из сокета.
    os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = sig
    try:
        monitors = get_monitors()
    except Exception:
        print("Hyprland: не отвечает (hyprctl monitors завершился с ошибкой)")
        return
    if monitors:
        names = ", ".join(m.get("name", "?") for m in monitors)
        print(f"Hyprland: отвечает, мониторы: {names}")
    else:
        print("Hyprland: не отвечает (hyprctl monitors вернул пустой список)")


def main(argv=None):
    """Точка входа. Возвращает код возврата процесса.

    save/restore требуют живой Hyprland: сигнатура инстанса берётся из
    HYPRLAND_INSTANCE_SIGNATURE, а если она не задана (например, systemd-
    пользовательский менеджер не получил её при импорте окружения — путь
    save-on-exit при выходе из сессии) — выводится из самого свежего сокета
    в $XDG_RUNTIME_DIR/hypr/. Если сокета тоже нет, сессии Hyprland нет и
    выхода сразу с понятной ошибкой и кодом 1.
    Исключение — status: он и для запуска вне сессии и задуман."""
    argv = list(sys.argv[1:] if argv is None else argv)
    arg = argv[0] if argv else ""
    if arg in ("-h", "--help"):
        print(__doc__.strip())
        return 0
    if arg not in ("save", "restore", "status"):
        print("Использование: session_manager.py [save|restore|status]", file=sys.stderr)
        return 2
    if arg == "status":
        status()
        return 0
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        sig = resolve_instance_signature()
        if not sig:
            print(
                "Hyprland недоступен: HYPRLAND_INSTANCE_SIGNATURE не задан, "
                "и сокет инстанса не найден в ${XDG_RUNTIME_DIR:-/run/user/"
                "<uid>}/hypr/. Скрипт запущен вне сессии Hyprland. Запускайте "
                "save/restore из lua-хука Hyprland или systemd-сервиса с "
                "импортированным окружением.",
                file=sys.stderr,
            )
            return 1
        # Экспортируем найденную сигнатуру, чтобы hyprctl в дочерних
        # процессах подключился к нужному инстансу.
        os.environ["HYPRLAND_INSTANCE_SIGNATURE"] = sig
    migrate_legacy_session()
    if arg == "save":
        save_session()
    else:
        restore_session()
    return 0


if __name__ == "__main__":
    sys.exit(main())
