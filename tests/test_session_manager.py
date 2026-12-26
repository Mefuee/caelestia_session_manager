import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time
import unittest
from unittest import mock


MODULE_PATH = Path(__file__).resolve().parents[1] / "src" / "session_manager.py"
SPEC = importlib.util.spec_from_file_location("session_manager", MODULE_PATH)
session_manager = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(session_manager)
# Короткое имя для компактных тестов.
sm = session_manager


def entry(cls, x, y, w, h, workspace=1, **extra):
    item = {
        "class": cls,
        "cmd": cls,
        "workspace": workspace,
        "layout": "dwindle",
        "floating": False,
        "at": [x, y],
        "size": [w, h],
    }
    item.update(extra)
    return item


class DwindlePlanTests(unittest.TestCase):
    def test_uneven_horizontal_split(self):
        plan = session_manager.build_dwindle_plan([
            (0, entry("a", 0, 0, 1152, 1080)),
            (1, entry("b", 1152, 0, 768, 1080)),
        ])
        self.assertEqual([step["index"] for step in plan["steps"]], [0, 1])
        self.assertEqual(plan["steps"][1]["direction"], "r")
        self.assertAlmostEqual(plan["ratios"][0]["ratio"], 0.6)

    def test_nested_right_heavy_layout(self):
        plan = session_manager.build_dwindle_plan([
            (0, entry("a", 0, 0, 960, 1080)),
            (1, entry("b", 960, 0, 960, 540)),
            (2, entry("c", 960, 540, 960, 540)),
        ])
        self.assertEqual([step["index"] for step in plan["steps"]], [0, 1, 2])
        self.assertEqual(plan["steps"][1]["anchor"], 0)
        self.assertEqual(plan["steps"][1]["direction"], "r")
        self.assertEqual(plan["steps"][2]["anchor"], 1)
        self.assertEqual(plan["steps"][2]["direction"], "d")

    def test_nested_left_heavy_layout(self):
        plan = session_manager.build_dwindle_plan([
            (0, entry("a", 0, 0, 400, 540)),
            (1, entry("b", 0, 540, 400, 540)),
            (2, entry("c", 400, 0, 560, 1080)),
        ])
        self.assertEqual([step["index"] for step in plan["steps"]], [0, 2, 1])
        self.assertEqual(plan["steps"][2]["direction"], "d")

    def test_gaps_and_monitor_offset(self):
        plan = session_manager.build_dwindle_plan([
            (0, entry("a", 1925, 5, 950, 1070)),
            (1, entry("b", 2885, 5, 950, 1070)),
        ])
        self.assertIsNotNone(plan)
        self.assertEqual(len(plan["steps"]), 2)

    def test_two_by_two_grid_has_internal_ratio_step(self):
        plan = session_manager.build_dwindle_plan([
            (0, entry("a", 0, 0, 700, 500)),
            (1, entry("b", 0, 500, 700, 500)),
            (2, entry("c", 700, 0, 300, 500)),
            (3, entry("d", 700, 500, 300, 500)),
        ])
        self.assertEqual(len(plan["ratios"]), 2)
        self.assertEqual(len(plan["pixel_ratios"]), 1)
        self.assertAlmostEqual(plan["pixel_ratios"][0]["ratio"], 0.7)

    def test_invalid_geometry_falls_back(self):
        item = entry("a", 0, 0, 100, 100)
        item["size"] = None
        self.assertIsNone(session_manager.build_dwindle_plan([(0, item)]))


class RestorePlanTests(unittest.TestCase):
    def test_workspaces_have_independent_plans(self):
        session = [
            entry("a", 0, 0, 600, 1000, workspace=2),
            entry("b", 600, 0, 400, 1000, workspace=2),
            entry("c", 0, 0, 1000, 500, workspace=1),
            entry("d", 0, 500, 1000, 500, workspace=1),
        ]
        with mock.patch.object(session_manager, "get_workspaces", return_value=[]), \
                mock.patch.object(session_manager, "RESTORE_LAYOUT", True):
            ordered, plans = session_manager.build_restore_plan(session)
        self.assertEqual(set(plans), {"1", "2"})
        self.assertEqual([index for index, _ in ordered], [2, 3, 0, 1])
        self.assertEqual(plans["1"]["steps"][1]["direction"], "d")
        self.assertEqual(plans["2"]["steps"][1]["direction"], "r")

    def test_old_session_uses_current_layout(self):
        session = [entry("a", 0, 0, 500, 1000), entry("b", 500, 0, 500, 1000)]
        for item in session:
            del item["layout"]
        workspaces = [{"id": 1, "name": "1", "tiledLayout": "dwindle"}]
        with mock.patch.object(session_manager, "get_workspaces", return_value=workspaces), \
                mock.patch.object(session_manager, "RESTORE_LAYOUT", True):
            _, plans = session_manager.build_restore_plan(session)
        self.assertIn("1", plans)


class AnimationTests(unittest.TestCase):
    def test_animations_are_restored_after_failure(self):
        with mock.patch.object(session_manager, "animations_enabled", return_value=True), \
                mock.patch.object(session_manager, "set_animations_enabled", return_value=True) as set_enabled, \
                mock.patch.object(session_manager, "restore_session_impl", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                session_manager.restore_session()
        self.assertEqual([call.args[0] for call in set_enabled.call_args_list], [False, True])


class PlacementTests(unittest.TestCase):
    def test_first_tile_does_not_steal_focus(self):
        client = {
            "address": "0xa",
            "workspace": {"id": 1, "name": "1"},
            "floating": False,
        }
        with mock.patch.object(session_manager, "dispatch") as dispatch, \
                mock.patch.object(session_manager, "log", lambda _: None):
            session_manager.place_tiled_window(client, entry("a", 0, 0, 100, 100))
        dispatch.assert_not_called()

    def test_anchored_tile_uses_preselect(self):
        client = {
            "address": "0xb",
            "workspace": {"id": 1, "name": "1"},
            "floating": False,
        }
        with mock.patch.object(session_manager, "dispatch", return_value=True) as dispatch, \
                mock.patch.object(session_manager, "log", lambda _: None):
            session_manager.place_tiled_window(
                client, entry("b", 100, 0, 100, 100), "0xa", "r",
            )
        expressions = [call.args[0] for call in dispatch.call_args_list]
        self.assertIn('hl.dsp.focus({ window = "address:0xa" })', expressions)
        self.assertIn('hl.dsp.layout("preselect r")', expressions)


class BrowserTests(unittest.TestCase):
    def test_firefox_preferences_enable_restore_without_touching_other_settings(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root, "profiles.ini").write_text(
                "[Profile0]\nName=default\nIsRelative=1\nPath=default\n",
                encoding="utf-8",
            )
            profile = Path(root, "default")
            profile.mkdir()
            user_js = profile / "user.js"
            user_js.write_text(
                'user_pref("browser.startup.page", 1);\n'
                'user_pref("custom.setting", true);\n',
                encoding="utf-8",
            )
            with mock.patch.object(session_manager, "log", lambda _: None):
                session_manager.ensure_firefox_session_restore(root)
                first = user_js.read_text(encoding="utf-8")
                session_manager.ensure_firefox_session_restore(root)
                second = user_js.read_text(encoding="utf-8")

        self.assertIn('user_pref("browser.startup.page", 3);', first)
        self.assertIn('user_pref("browser.sessionstore.resume_from_crash", true);', first)
        self.assertIn('user_pref("custom.setting", true);', first)
        self.assertEqual(first, second)

    def test_chromium_restore_argument_is_added_once(self):
        item = entry("chromium", 0, 0, 100, 100)
        with mock.patch.object(session_manager, "RESTORE_BROWSER_SESSIONS", True):
            command = session_manager.build_cmd(item)
            private = session_manager.build_cmd(entry(
                "chromium", 0, 0, 100, 100, cmd="chromium --private-window",
            ))
        self.assertEqual(command, "chromium --restore-last-session")
        self.assertNotIn("restore-last-session", private)


class TerminalTests(unittest.TestCase):
    def processes(self, command_pid=None):
        shell_tpgid = command_pid or 200
        processes = {
            100: {"pid": 100, "comm": "foot", "ppid": 1, "pgrp": 100, "tpgid": -1},
            200: {"pid": 200, "comm": "fish", "ppid": 100, "pgrp": 200, "tpgid": shell_tpgid},
        }
        if command_pid:
            processes[command_pid] = {
                "pid": command_pid,
                "comm": "vim" if command_pid == 301 else "btop",
                "ppid": 200,
                "pgrp": command_pid,
                "tpgid": command_pid,
            }
        return processes

    def test_idle_terminal_has_no_command(self):
        with mock.patch.object(session_manager, "read_process_table", return_value=self.processes()), \
                mock.patch.object(session_manager.os, "readlink", return_value="/home/user/project"):
            cwd, command = session_manager.get_terminal_state(100)
        self.assertEqual(cwd, "/home/user/project")
        self.assertIsNone(command)

    def test_foreground_btop_is_captured(self):
        with mock.patch.object(session_manager, "read_process_table", return_value=self.processes(300)), \
                mock.patch.object(session_manager.os, "readlink", return_value="/home/user"), \
                mock.patch.object(session_manager, "cmdline_of", return_value="btop"):
            cwd, command = session_manager.get_terminal_state(100)
        self.assertEqual(cwd, "/home/user")
        self.assertEqual(command, "btop")

    def test_command_without_job_control_is_captured(self):
        processes = self.processes(300)
        processes[200]["tpgid"] = 200
        processes[300]["pgrp"] = 200
        with mock.patch.object(session_manager, "read_process_table", return_value=processes), \
                mock.patch.object(session_manager.os, "readlink", return_value="/home/user"), \
                mock.patch.object(session_manager, "cmdline_of", return_value="btop"):
            _, command = session_manager.get_terminal_state(100)
        self.assertEqual(command, "btop")

    def test_only_terminals_with_commands_are_opaque(self):
        # Шаблон foot из пользовательского конфига может не содержать
        # {options}, поэтому патчим его на дефолтный.
        with mock.patch.object(session_manager, "TERMINAL_SHELL", "fish"), \
                mock.patch.object(session_manager, "OPAQUE_TERMINAL_COMMANDS", True), \
                mock.patch.object(session_manager, "TERMINALS",
                                  {"foot": "foot {options}--working-directory={cwd} {shell}"}):
            plain = session_manager.build_cmd(entry("foot", 0, 0, 100, 100))
            vim = session_manager.build_cmd(entry("foot", 0, 0, 100, 100, command="vim"))
        self.assertNotIn("colors-dark.alpha", plain)
        self.assertIn("colors-dark.alpha=1.0", vim)
        self.assertIn("colors-dark.blur=no", vim)

    def test_vim_arguments_are_preserved(self):
        with mock.patch.object(session_manager, "read_process_table", return_value=self.processes(301)), \
                mock.patch.object(session_manager.os, "readlink", return_value="/home/user"), \
                mock.patch.object(session_manager, "cmdline_of", return_value="vim '/tmp/a b.txt'"):
            _, command = session_manager.get_terminal_state(100)
        item = entry("foot", 0, 0, 100, 100, cwd="/home/user", command=command)
        with mock.patch.object(session_manager, "TERMINAL_SHELL", "fish"):
            argv = session_manager.shlex.split(session_manager.build_cmd(item))
        self.assertEqual(argv[-1], "vim '/tmp/a b.txt'; exec fish")
        self.assertEqual(argv[-2:], ["-c", argv[-1]])


class FakeHyprland:
    def __init__(self):
        self.clients = []
        self.commands = []
        self.launched = []
        self.counter = 0

    def get_clients(self):
        return copy.deepcopy(self.clients)

    def dispatch(self, expr):
        self.commands.append(expr)
        if expr.startswith("hl.dsp.exec_cmd("):
            cmd = json.loads(expr[len("hl.dsp.exec_cmd("):-1])
            self.launched.append(cmd)
            self.counter += 1
            self.clients.append({
                "address": f"0x{self.counter:x}",
                "class": cmd,
                "mapped": True,
                "workspace": {"id": 1, "name": "1"},
                "floating": False,
                "at": [0, 0],
                "size": [100, 100],
            })
            return True
        address = re.search(r'window = "address:([^"]+)"', expr)
        if not address:
            return True
        client = next((c for c in self.clients if c["address"] == address.group(1)), None)
        if client is None:
            return True
        if "hl.dsp.window.move" in expr and "workspace =" in expr:
            workspace = json.loads(re.search(r'workspace = ("(?:[^"\\]|\\.)*")', expr).group(1))
            client["workspace"] = {
                "id": int(workspace) if workspace.isdigit() else workspace,
                "name": workspace,
            }
        elif "hl.dsp.window.float" in expr:
            client["floating"] = 'action = "enable"' in expr
        elif "hl.dsp.window.resize" in expr and "relative = false" in expr:
            width, height = re.search(r"x = (\d+), y = (\d+)", expr).groups()
            client["size"] = [int(width), int(height)]
        return True


class RestoreIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.animations_patch = mock.patch.object(session_manager, "animations_enabled", return_value=False)
        self.animations_patch.start()

    def tearDown(self):
        self.animations_patch.stop()

    def test_restore_rebuilds_layout_in_bsp_order(self):
        session = [
            entry("a", 10, 10, 600, 1000, workspace=2),
            entry("b", 610, 10, 400, 500, workspace=2),
            entry("c", 610, 510, 400, 500, workspace=2),
        ]
        fake = FakeHyprland()
        with tempfile.TemporaryDirectory() as directory:
            session_file = Path(directory) / "session.json"
            session_file.write_text(json.dumps(session), encoding="utf-8")
            patches = [
                mock.patch.object(session_manager, "SESSION_FILE", str(session_file)),
                mock.patch.object(session_manager, "get_clients", fake.get_clients),
                mock.patch.object(session_manager, "get_workspaces", return_value=[]),
                mock.patch.object(session_manager, "get_monitors", return_value=[{"name": "DP-1"}]),
                mock.patch.object(session_manager, "get_active_workspace", side_effect=[{"id": 1}, {"id": 2}]),
                mock.patch.object(session_manager, "get_active_window", side_effect=[{"address": "0xoriginal"}, {"address": "0xother"}]),
                mock.patch.object(session_manager, "dispatch", fake.dispatch),
                mock.patch.object(session_manager, "RESTORE_TIMEOUT", 1),
                mock.patch.object(session_manager, "SETTLE_SECONDS", 0),
                mock.patch.object(session_manager, "REFRESH_SPECIAL", False),
                mock.patch.object(session_manager, "RESTORE_LAYOUT", True),
                mock.patch.object(session_manager, "SINGLE_INSTANCE", set()),
                mock.patch.object(session_manager.time, "sleep", lambda _: None),
                mock.patch.object(session_manager, "log", lambda _: None),
            ]
            for patch in patches:
                patch.start()
            try:
                session_manager.restore_session()
            finally:
                for patch in reversed(patches):
                    patch.stop()

        self.assertEqual(fake.launched, ["a", "b", "c"])
        self.assertIn('hl.dsp.layout("preselect r")', fake.commands)
        self.assertIn('hl.dsp.layout("preselect d")', fake.commands)
        self.assertIn('hl.dsp.layout("splitratio 1.200000 exact")', fake.commands)
        self.assertIn('hl.dsp.layout("splitratio 1.000000 exact")', fake.commands)
        self.assertEqual(fake.commands[-2:], [
            'hl.dsp.focus({ workspace = "1" })',
            'hl.dsp.focus({ window = "address:0xoriginal" })',
        ])
        self.assertEqual([c["workspace"]["id"] for c in fake.clients], [2, 2, 2])
        self.assertEqual([c["size"] for c in fake.clients], [[600, 1000], [400, 500], [400, 500]])

    def test_invalid_session_does_not_call_hyprland(self):
        with tempfile.TemporaryDirectory() as directory:
            session_file = Path(directory) / "session.json"
            session_file.write_text("not json", encoding="utf-8")
            with mock.patch.object(session_manager, "SESSION_FILE", str(session_file)), \
                    mock.patch.object(session_manager, "get_clients") as get_clients, \
                    mock.patch.object(session_manager, "log", lambda _: None):
                session_manager.restore_session()
        get_clients.assert_not_called()

    def test_session_without_window_class_does_not_call_hyprland(self):
        with tempfile.TemporaryDirectory() as directory:
            session_file = Path(directory) / "session.json"
            session_file.write_text('[{"workspace": 1}]', encoding="utf-8")
            with mock.patch.object(session_manager, "SESSION_FILE", str(session_file)), \
                    mock.patch.object(session_manager, "get_clients") as get_clients, \
                    mock.patch.object(session_manager, "log", lambda _: None):
                session_manager.restore_session()
        get_clients.assert_not_called()


class ParallelLaunchTests(unittest.TestCase):
    """Пункт 4b: параллельный запуск окон с общим дедлайном ожидания."""

    SESSION = [
        entry("a", 10, 10, 600, 1000, workspace=2),
        entry("b", 610, 10, 400, 500, workspace=2),
        entry("c", 610, 510, 400, 500, workspace=2),
    ]

    def setUp(self):
        self.animations_patch = mock.patch.object(session_manager, "animations_enabled", return_value=False)
        self.animations_patch.start()

    def tearDown(self):
        self.animations_patch.stop()

    def run_restore(self, fake, parallel):
        with tempfile.TemporaryDirectory() as directory:
            session_file = Path(directory) / "session.json"
            session_file.write_text(json.dumps(self.SESSION), encoding="utf-8")
            patches = [
                mock.patch.object(session_manager, "SESSION_FILE", str(session_file)),
                mock.patch.object(session_manager, "get_clients", fake.get_clients),
                mock.patch.object(session_manager, "get_workspaces", return_value=[]),
                mock.patch.object(session_manager, "get_monitors", return_value=[{"name": "DP-1"}]),
                mock.patch.object(session_manager, "get_active_workspace", side_effect=[{"id": 1}, {"id": 2}]),
                mock.patch.object(session_manager, "get_active_window", side_effect=[{"address": "0xoriginal"}, {"address": "0xother"}]),
                mock.patch.object(session_manager, "dispatch", fake.dispatch),
                mock.patch.object(session_manager, "RESTORE_TIMEOUT", 1),
                mock.patch.object(session_manager, "SETTLE_SECONDS", 0),
                mock.patch.object(session_manager, "REFRESH_SPECIAL", False),
                mock.patch.object(session_manager, "RESTORE_LAYOUT", True),
                mock.patch.object(session_manager, "SINGLE_INSTANCE", set()),
                mock.patch.object(session_manager, "PARALLEL_LAUNCH", parallel),
                mock.patch.object(session_manager.time, "sleep", lambda _: None),
                mock.patch.object(session_manager, "log", lambda _: None),
            ]
            for patch in patches:
                patch.start()
            try:
                session_manager.restore_session()
            finally:
                for patch in reversed(patches):
                    patch.stop()

    @staticmethod
    def positions(commands, marker):
        return [i for i, cmd in enumerate(commands) if marker in cmd]

    def test_parallel_mode_dispatches_all_launches_before_placement(self):
        fake = FakeHyprland()
        self.run_restore(fake, parallel=True)

        self.assertEqual(fake.launched, ["a", "b", "c"])
        exec_positions = self.positions(fake.commands, "hl.dsp.exec_cmd(")
        move_positions = self.positions(fake.commands, "hl.dsp.window.move")
        self.assertEqual(len(exec_positions), 3)
        # Все три запуска отправлены до первой команды раскладки.
        self.assertLess(max(exec_positions), min(move_positions))
        # Итоговая раскладка та же, что в последовательном режиме.
        self.assertEqual([c["workspace"]["id"] for c in fake.clients], [2, 2, 2])
        self.assertEqual([c["size"] for c in fake.clients], [[600, 1000], [400, 500], [400, 500]])

    def test_sequential_mode_places_window_before_next_launch(self):
        fake = FakeHyprland()
        self.run_restore(fake, parallel=False)

        self.assertEqual(fake.launched, ["a", "b", "c"])
        exec_positions = self.positions(fake.commands, "hl.dsp.exec_cmd(")
        move_positions = self.positions(fake.commands, "hl.dsp.window.move")
        # Второй запуск происходит только после размещения первого окна.
        self.assertGreater(exec_positions[1], min(move_positions))
        self.assertEqual([c["workspace"]["id"] for c in fake.clients], [2, 2, 2])
        self.assertEqual([c["size"] for c in fake.clients], [[600, 1000], [400, 500], [400, 500]])

    def test_wait_for_launches_matches_same_class_in_plan_order(self):
        foot1 = {"address": "0x1", "class": "foot", "mapped": True}
        foot2 = {"address": "0x2", "class": "foot", "mapped": True}
        kitty = {"address": "0x3", "class": "kitty", "mapped": True}
        pending = [(0, {"class": "foot"}), (1, {"class": "foot"}), (2, {"class": "kitty"})]
        known = set()
        with mock.patch.object(session_manager, "get_clients", side_effect=[[foot1], [foot1, foot2, kitty]]), \
                mock.patch.object(session_manager, "RESTORE_TIMEOUT", 1), \
                mock.patch.object(session_manager.time, "sleep", lambda _: None), \
                mock.patch.object(session_manager, "log", lambda _: None):
            found = session_manager.wait_for_launches(pending, known)
        self.assertEqual(found[0]["address"], "0x1")
        self.assertEqual(found[1]["address"], "0x2")
        self.assertEqual(found[2]["address"], "0x3")
        self.assertEqual(known, {"0x1", "0x2", "0x3"})

    def test_wait_for_launches_times_out_for_missing_window(self):
        pending = [(0, {"class": "ghost"})]
        with mock.patch.object(session_manager, "get_clients", return_value=[]), \
                mock.patch.object(session_manager, "RESTORE_TIMEOUT", 0), \
                mock.patch.object(session_manager, "log") as log:
            found = session_manager.wait_for_launches(pending, set())
        self.assertEqual(found, {})
        log.assert_any_call("Не дождался окна ghost за 0 с")


class ConfigCoercionTests(unittest.TestCase):
    """Приведение типов значений конфига в load_config."""

    def test_load_config_coerces_bool_and_int_strings(self):
        with tempfile.TemporaryDirectory() as directory:
            config_file = Path(directory) / "config.json"
            config_file.write_text(json.dumps({
                "parallel_launch": "no",
                "restore_layout": "yes",
                "restore_timeout": "30",
            }), encoding="utf-8")
            with mock.patch.object(session_manager, "CONFIG_FILE", str(config_file)):
                config = session_manager.load_config()
        self.assertIs(config["parallel_launch"], False)
        self.assertIs(config["restore_layout"], True)
        self.assertEqual(config["restore_timeout"], 30)

    def test_load_config_rejects_non_bool_value(self):
        with tempfile.TemporaryDirectory() as directory:
            config_file = Path(directory) / "config.json"
            config_file.write_text(json.dumps({"parallel_launch": "maybe"}), encoding="utf-8")
            with mock.patch.object(session_manager, "CONFIG_FILE", str(config_file)), \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                config = session_manager.load_config()
        self.assertIs(config["parallel_launch"], True)
        self.assertIn("parallel_launch", stderr.getvalue())


class DesktopIndexCacheTests(unittest.TestCase):
    """Пункт 4a: дисковый кэш .desktop-индекса с инвалидацией по mtime и TTL."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cache_dir = self.root / "cache"
        self.apps = self.root / "apps"
        self.apps.mkdir()
        self.write_desktop("foo.desktop", "Exec=/usr/bin/foo\nStartupWMClass=Bar\n")
        patcher = mock.patch.multiple(
            session_manager,
            CACHE_DIR=str(self.cache_dir),
            desktop_file_dirs=lambda: [str(self.apps)],
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def write_desktop(self, name, body):
        (self.apps / name).write_text("[Desktop Entry]\n" + body, encoding="utf-8")

    def touch(self, name, offset=5):
        # Гарантированно меняем mtime, даже если запись попала в тот же такт.
        stamp = time.time() + offset
        os.utime(self.apps / name, (stamp, stamp))

    def test_cache_hit_skips_rebuild(self):
        first = session_manager.get_desktop_index()
        self.assertEqual(first["foo"], "/usr/bin/foo")
        # StartupWMClass кладётся в индекс в нижнем регистре.
        self.assertEqual(first["bar"], "/usr/bin/foo")
        self.assertTrue((self.cache_dir / "desktop-index.json").is_file())
        with mock.patch.object(session_manager, "build_desktop_index") as rebuild:
            second = session_manager.get_desktop_index()
        rebuild.assert_not_called()
        self.assertEqual(second, first)

    def test_changed_desktop_file_invalidates_cache(self):
        session_manager.get_desktop_index()
        self.write_desktop("foo.desktop", "Exec=/usr/bin/foo-new\n")
        self.touch("foo.desktop")
        index = session_manager.get_desktop_index()
        self.assertEqual(index["foo"], "/usr/bin/foo-new")

    def test_new_desktop_file_invalidates_cache(self):
        session_manager.get_desktop_index()
        # Ключ не пересекается ни с name ("foo"), ни со StartupWMClass ("bar")
        # foo.desktop: иначе результат пересборки зависит от порядка glob'а
        # (setdefault не переписывает существующий ключ) — тест падал бы
        # на ФС с другим порядком выдачи каталога, например в CI.
        self.write_desktop("baz.desktop", "Exec=/usr/bin/baz\n")
        self.touch("baz.desktop")
        index = session_manager.get_desktop_index()
        self.assertEqual(index["baz"], "/usr/bin/baz")

    def test_expired_ttl_rebuilds(self):
        session_manager.get_desktop_index()
        with mock.patch.object(session_manager, "DESKTOP_INDEX_TTL", -1), \
                mock.patch.object(session_manager, "build_desktop_index",
                                  wraps=session_manager.build_desktop_index) as rebuild:
            session_manager.get_desktop_index()
        rebuild.assert_called_once()

    def test_corrupt_cache_rebuilds(self):
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / "desktop-index.json").write_text("{не json", encoding="utf-8")
        with mock.patch.object(session_manager, "build_desktop_index",
                               wraps=session_manager.build_desktop_index) as rebuild:
            index = session_manager.get_desktop_index()
        rebuild.assert_called_once()
        self.assertEqual(index["foo"], "/usr/bin/foo")

    def test_non_numeric_built_at_rebuilds(self):
        # Пункт ревью: в битом кэше built_at может оказаться не-числом
        # (строка, null, bool, объект). time.time() - built_at для str/None
        # поднял бы TypeError, который except (OSError, ValueError) не ловит,
        # и get_desktop_index упал бы. Кэш должен считаться испорченным
        # и индекс — перестроен.
        for bad in ("12345", None, True, {"built": "now"}):
            with self.subTest(built_at=bad):
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                cache = {
                    "built_at": bad,
                    "dirs": session_manager.desktop_dir_snapshot(),
                    "index": {"foo": "/usr/bin/stale"},
                }
                (self.cache_dir / "desktop-index.json").write_text(
                    json.dumps(cache), encoding="utf-8")
                with mock.patch.object(session_manager, "build_desktop_index",
                                       return_value={"foo": "/usr/bin/foo"}) as rebuild:
                    index = session_manager.get_desktop_index()
                rebuild.assert_called_once()
                self.assertEqual(index, {"foo": "/usr/bin/foo"})


class StartupWaitTest(unittest.TestCase):
    """wait_for_hyprland(): poll готовности вместо фиксированного sleep."""

    def test_ready_on_first_poll_does_not_sleep(self):
        with mock.patch.object(sm, "get_monitors", return_value=[{"name": "DP-1"}]) as monitors, \
                mock.patch.object(sm.time, "sleep") as sleep:
            self.assertTrue(sm.wait_for_hyprland())
        monitors.assert_called_once()
        sleep.assert_not_called()

    def test_waits_until_monitors_appear(self):
        responses = [[], [], [{"name": "DP-1"}]]
        sleeps = []
        with mock.patch.object(sm, "get_monitors", side_effect=responses), \
                mock.patch.object(sm.time, "sleep", sleeps.append), \
                mock.patch.object(sm, "log") as log:
            self.assertTrue(sm.wait_for_hyprland())
        self.assertEqual(len(sleeps), 2)
        self.assertTrue(all(s == sm.STARTUP_POLL for s in sleeps))
        log.assert_not_called()

    def test_gives_up_after_startup_delay(self):
        with mock.patch.object(sm, "get_monitors", return_value=[]), \
                mock.patch.object(sm.time, "sleep", lambda _: None), \
                mock.patch.object(sm, "STARTUP_DELAY", 0.05), \
                mock.patch.object(sm, "log") as log:
            self.assertFalse(sm.wait_for_hyprland())
        self.assertTrue(any("не ответил" in str(call) for call in log.call_args_list))


class SaveTests(unittest.TestCase):
    def test_save_keeps_geometry_layout_and_monitor_per_workspace(self):
        clients = [
            {
                "address": "0xa",
                "class": "a",
                "mapped": True,
                "workspace": {"id": 1, "name": "1"},
                "monitor": 0,
                "floating": False,
                "at": [10, 20],
                "size": [700, 500],
            },
            {
                "address": "0xb",
                "class": "b",
                "mapped": True,
                "workspace": {"id": 2, "name": "2"},
                "monitor": 1,
                "floating": False,
                "at": [1920, 20],
                "size": [600, 400],
            },
        ]
        workspaces = [
            {"id": 1, "name": "1", "tiledLayout": "dwindle"},
            {"id": 2, "name": "2", "tiledLayout": "master"},
        ]
        monitors = [{"id": 0, "name": "eDP-1"}, {"id": 1, "name": "HDMI-A-1"}]
        with tempfile.TemporaryDirectory() as directory:
            session_file = Path(directory) / "session.json"
            meta_file = Path(directory) / "session-meta.json"
            with mock.patch.object(session_manager, "SESSION_FILE", str(session_file)), \
                    mock.patch.object(session_manager, "SESSION_META_FILE", str(meta_file)), \
                    mock.patch.object(session_manager, "STATE_DIR", directory), \
                    mock.patch.object(session_manager, "get_clients", return_value=clients), \
                    mock.patch.object(session_manager, "get_workspaces", return_value=workspaces), \
                    mock.patch.object(session_manager, "get_monitors", return_value=monitors), \
                    mock.patch.object(session_manager, "get_desktop_index", return_value={}), \
                    mock.patch.object(session_manager, "resolve_cmd", side_effect=lambda c, _: c["class"]), \
                    mock.patch.object(session_manager, "log", lambda _: None):
                session_manager.save_session()
            saved = json.loads(session_file.read_text(encoding="utf-8"))

        self.assertEqual(saved[0]["workspace"], 1)
        self.assertEqual(saved[0]["layout"], "dwindle")
        self.assertEqual(saved[0]["monitor"], "eDP-1")
        self.assertEqual(saved[0]["at"], [10, 20])
        self.assertEqual(saved[0]["size"], [700, 500])
        self.assertEqual(saved[1]["workspace"], 2)
        self.assertEqual(saved[1]["layout"], "master")
        self.assertEqual(saved[1]["monitor"], "HDMI-A-1")

    def test_session_meta_is_written_atomically(self):
        # Метаданные пишутся по схеме tmp + os.replace, как и session.json:
        # обрыв записи не должен оставить полу-fайл рядом с сессией.
        clients = [
            {
                "address": "0xa",
                "class": "a",
                "mapped": True,
                "workspace": {"id": 1, "name": "1"},
                "monitor": 0,
                "floating": False,
                "at": [10, 20],
                "size": [700, 500],
            },
        ]
        with tempfile.TemporaryDirectory() as directory:
            session_file = Path(directory) / "session.json"
            meta_file = Path(directory) / "session-meta.json"
            with mock.patch.object(session_manager, "SESSION_FILE", str(session_file)), \
                    mock.patch.object(session_manager, "SESSION_META_FILE", str(meta_file)), \
                    mock.patch.object(session_manager, "STATE_DIR", directory), \
                    mock.patch.object(session_manager, "get_clients", return_value=clients), \
                    mock.patch.object(session_manager, "get_workspaces", return_value=[]), \
                    mock.patch.object(session_manager, "get_monitors", return_value=[]), \
                    mock.patch.object(session_manager, "get_desktop_index", return_value={}), \
                    mock.patch.object(session_manager, "resolve_cmd", side_effect=lambda c, _: c["class"]), \
                    mock.patch.object(session_manager.os, "replace", wraps=os.replace) as replace_mock, \
                    mock.patch.object(session_manager, "log", lambda _: None):
                session_manager.save_session()
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            replaced = [str(call.args[1]) for call in replace_mock.call_args_list]

        self.assertEqual(meta, {"version": session_manager.SESSION_VERSION})
        self.assertEqual(replaced, [str(session_file), str(meta_file)])
        self.assertFalse(Path(str(meta_file) + ".tmp").exists())
        self.assertFalse(Path(str(session_file) + ".tmp").exists())


class ExampleConfigTest(unittest.TestCase):
    """config.example.json должен быть валидным и актуальным."""

    @staticmethod
    def example_config():
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "config.example.json",
        )
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)

    def test_example_config_is_valid(self):
        config = self.example_config()
        # Все ключи примера должны быть реально поддержаны скриптом.
        self.assertTrue(set(config).issubset(sm.DEFAULT_CONFIG))
        # Оболочка терминала не должна быть захардкожена: fish — лишь
        # пример, и в дефолтах у него есть fallback ("").
        self.assertNotIn("terminal_shell", config)
        self.assertIsInstance(sm.DEFAULT_CONFIG["terminal_shell"], str)

    def test_opaque_terminal_commands_is_opt_in(self):
        # По умолчанию выключено: восстановленные терминалы наследуют тему
        # пользователя (прозрачность, blur), а не плоский серый фон.
        self.assertIs(sm.DEFAULT_CONFIG["opaque_terminal_commands"], False)
        self.assertIs(self.example_config().get("opaque_terminal_commands"), False)


class BuildCmdBrokenTemplateTest(unittest.TestCase):
    """Битый пользовательский шаблон терминала не должен ронять restore."""

    def test_broken_template_falls_back_to_default(self):
        with mock.patch.object(sm, "TERMINALS", {"foot": "foot --nope={bad}"}), \
                mock.patch.object(sm, "TERMINAL_SHELL", ""), \
                mock.patch.object(sm, "OPAQUE_TERMINAL_COMMANDS", False):
            cmd = sm.build_cmd(entry("foot", 0, 0, 100, 100))
        self.assertIsNotNone(cmd)
        self.assertTrue(cmd.startswith("foot "))

    def test_empty_shell_wraps_command_in_sh(self):
        with mock.patch.object(sm, "TERMINAL_SHELL", ""), \
                mock.patch.object(sm, "OPAQUE_TERMINAL_COMMANDS", False):
            cmd = sm.build_cmd(entry("foot", 0, 0, 100, 100, command="vim"))
        self.assertIn("sh -c", cmd)
        self.assertIn("vim", cmd)


class DispatchParsingTest(unittest.TestCase):
    """Разбор ответа hyprctl dispatch: успех — ok/rc=0, ошибка — error/rc!=0."""

    @staticmethod
    def run_dispatch(stdout, stderr="", returncode=0):
        with mock.patch.object(sm.subprocess, "run",
                               return_value=mock.Mock(stdout=stdout, stderr=stderr,
                                                      returncode=returncode)), \
                mock.patch.object(sm, "log"):
            return sm.dispatch("hl.dsp.exec_cmd(\"true\")")

    def test_success_ok(self):
        self.assertTrue(self.run_dispatch("ok\n"))

    def test_error_message_is_failure(self):
        self.assertFalse(self.run_dispatch("error: return hl.dispatch(x): boom\n",
                                           returncode=7))

    def test_nonzero_returncode_is_failure_even_with_ok_text(self):
        self.assertFalse(self.run_dispatch("ok\n", returncode=1))

    def test_error_word_in_arguments_is_not_failure(self):
        # Старая проверка `"error" in out.lower()` давала ложный провал,
        # когда слово "error" встречалось в аргументах выражения.
        self.assertTrue(self.run_dispatch("ok\n"))


class DispatchEscapingTest(unittest.TestCase):
    """Адреса, имена столов и группы из session.json экранируются json.dumps.

    Значения попадают в Lua-выражение диспетчера; без экранирования кавычка
    в данных закрыла бы строковый литерал и подменила restante выражения."""

    def setUp(self):
        patcher = mock.patch.object(sm, "dispatch")
        self.dispatch_mock = patcher.start()
        self.addCleanup(patcher.stop)

    def expr(self, index=0):
        return self.dispatch_mock.call_args_list[index][0][0]

    def test_move_to_workspace_escapes_address_and_workspace(self):
        sm.move_to_workspace('0xa"; pwned()', 'special:"x"')
        self.assertEqual(
            self.expr(),
            'hl.dsp.window.move({ workspace = "special:\\"x\\"", '
            'window = "address:0xa\\"; pwned()", follow = false })',
        )

    def test_set_floating_escapes_address(self):
        sm.set_floating('0xa"x', True)
        self.assertEqual(
            self.expr(),
            'hl.dsp.window.float({ action = "enable", window = "address:0xa\\"x" })',
        )

    def test_resize_window_escapes_address(self):
        sm.resize_window('0xa"x', [700, 500])
        self.assertEqual(
            self.expr(),
            'hl.dsp.window.resize({ x = 700, y = 500, relative = false, '
            'window = "address:0xa\\"x" })',
        )

    def test_set_geometry_escapes_address(self):
        sm.set_geometry('0xa"x', [10, 20], [300, 400])
        self.assertEqual(
            self.expr(0),
            'hl.dsp.window.resize({ x = 300, y = 400, relative = false, '
            'window = "address:0xa\\"x" })',
        )
        self.assertEqual(
            self.expr(1),
            'hl.dsp.window.move({ x = 10, y = 20, relative = false, '
            'window = "address:0xa\\"x" })',
        )

    def test_toggle_special_escapes_name(self):
        sm.toggle_special('na"me')
        self.assertEqual(self.expr(), 'hl.dsp.workspace.toggle_special("na\\"me")')

    def test_toggle_special_without_name_stays_argumentless(self):
        sm.toggle_special("special")
        self.assertEqual(self.expr(), "hl.dsp.workspace.toggle_special()")

    def test_focus_window_escapes_address(self):
        sm.focus_window('0xa"x')
        self.assertEqual(
            self.expr(),
            'hl.dsp.focus({ window = "address:0xa\\"x" })',
        )


def _env_without_sig(runtime):
    """Окружение без HYPRLAND_INSTANCE_SIGNATURE с запиненным XDG_RUNTIME_DIR.

    Без пина XDG_RUNTIME_DIR тесты падали бы на машине с живым Hyprland:
    резолв нашёл бы настоящий сокет вместо ожидаемого fail-fast."""
    env = {k: v for k, v in os.environ.items()
           if k != "HYPRLAND_INSTANCE_SIGNATURE"}
    env["XDG_RUNTIME_DIR"] = runtime
    return env


def _make_socket(runtime, name, mtime):
    """Псевдоним инстанса в $runtime/hypr/ — так Hyprland раскладывает сокеты."""
    sock_dir = os.path.join(runtime, "hypr")
    os.makedirs(sock_dir, exist_ok=True)
    path = os.path.join(sock_dir, name)
    os.makedirs(path, exist_ok=True)
    os.utime(path, (mtime, mtime))


class MainEntryTest(unittest.TestCase):
    """main(): fail-fast вне Hyprland, резолв сигнатуры и коды возврата."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        # Пустой runtime-каталог: ни одного сокета — fail-fast гарантирован.
        self.empty_runtime = os.path.join(self._tmp.name, "runtime")
        os.makedirs(self.empty_runtime)

    def test_save_without_hyprland_env_fails_fast(self):
        with mock.patch.dict(os.environ, _env_without_sig(self.empty_runtime),
                             clear=True), \
                mock.patch.object(sm, "save_session") as save, \
                mock.patch.object(sm, "migrate_legacy_session") as migrate, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            rc = sm.main(["save"])
        self.assertEqual(rc, 1)
        save.assert_not_called()
        migrate.assert_not_called()
        self.assertIn("Hyprland недоступен", stderr.getvalue())

    def test_restore_without_hyprland_env_fails_fast(self):
        with mock.patch.dict(os.environ, _env_without_sig(self.empty_runtime),
                             clear=True), \
                mock.patch.object(sm, "restore_session") as restore, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            rc = sm.main(["restore"])
        self.assertEqual(rc, 1)
        restore.assert_not_called()
        self.assertIn("Hyprland недоступен", stderr.getvalue())

    def test_save_resolves_signature_from_socket_dir(self):
        # Регрессия к ревью: save-on-exit systemd запускает без
        # HYPRLAND_INSTANCE_SIGNATURE — сигнатура должна браться из
        # самого свежего сокета, а save выполняться, а не падать fail-fast.
        runtime = os.path.join(self._tmp.name, "rt-save")
        _make_socket(runtime, "abc123", 100)
        seen = {}

        def fake_save():
            seen["sig"] = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")

        with mock.patch.dict(os.environ, _env_without_sig(runtime), clear=True), \
                mock.patch.object(sm, "migrate_legacy_session"), \
                mock.patch.object(sm, "save_session", side_effect=fake_save):
            rc = sm.main(["save"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen["sig"], "abc123")

    def test_restore_resolves_signature_from_socket_dir(self):
        runtime = os.path.join(self._tmp.name, "rt-restore")
        _make_socket(runtime, "sig999", 100)
        seen = {}

        def fake_restore():
            seen["sig"] = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")

        with mock.patch.dict(os.environ, _env_without_sig(runtime), clear=True), \
                mock.patch.object(sm, "restore_session", side_effect=fake_restore):
            rc = sm.main(["restore"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen["sig"], "sig999")

    def test_save_with_hyprland_env_runs(self):
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig"}), \
                mock.patch.object(sm, "migrate_legacy_session"), \
                mock.patch.object(sm, "save_session") as save:
            rc = sm.main(["save"])
        self.assertEqual(rc, 0)
        save.assert_called_once()

    def test_unknown_command_returns_2(self):
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig"}):
            self.assertEqual(sm.main(["bogus"]), 2)
            self.assertEqual(sm.main([]), 2)

    def test_help_returns_0_without_env(self):
        env = {k: v for k, v in os.environ.items()
               if k != "HYPRLAND_INSTANCE_SIGNATURE"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(sm.main(["--help"]), 0)
            self.assertEqual(sm.main(["-h"]), 0)


class ResolveInstanceSignatureTests(unittest.TestCase):
    """resolve_instance_signature(): приоритет окружения, свежий сокет, None."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.runtime = os.path.join(self._tmp.name, "runtime")
        os.makedirs(self.runtime)

    def test_prefers_env_signature(self):
        _make_socket(self.runtime, "socket-sig", 200)
        env = _env_without_sig(self.runtime)
        env["HYPRLAND_INSTANCE_SIGNATURE"] = "env-sig"
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(sm.resolve_instance_signature(), "env-sig")

    def test_picks_newest_socket(self):
        # Семантика обёртки restore-сервиса: ls -1t | head -n1.
        _make_socket(self.runtime, "old-sig", 100)
        _make_socket(self.runtime, "new-sig", 200)
        with mock.patch.dict(os.environ, _env_without_sig(self.runtime), clear=True):
            self.assertEqual(sm.resolve_instance_signature(), "new-sig")

    def test_returns_none_for_empty_runtime_dir(self):
        os.makedirs(os.path.join(self.runtime, "hypr"))
        with mock.patch.dict(os.environ, _env_without_sig(self.runtime), clear=True):
            self.assertIsNone(sm.resolve_instance_signature())

    def test_returns_none_when_runtime_dir_missing(self):
        missing = os.path.join(self._tmp.name, "missing")
        with mock.patch.dict(os.environ, _env_without_sig(missing), clear=True):
            self.assertIsNone(sm.resolve_instance_signature())


class StatusTests(unittest.TestCase):
    """Пункт 5a: CLI-команда status — диагностика, работает вне Hyprland."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.session_file = os.path.join(self.tmp.name, "session.json")
        self.meta_file = os.path.join(self.tmp.name, "session-meta.json")
        for name, path in (("SESSION_FILE", self.session_file),
                           ("SESSION_META_FILE", self.meta_file)):
            patcher = mock.patch.object(sm, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)
        log_patcher = mock.patch.object(sm, "log", lambda _: None)
        log_patcher.start()
        self.addCleanup(log_patcher.stop)
        env_patcher = mock.patch.dict(os.environ, {}, clear=False)
        env_patcher.start()
        os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
        # Пинюем XDG_RUNTIME_DIR на пустой каталог: без этого на машине с
        # живым Hyprland resolve_instance_signature() нашёл бы настоящий
        # сокет, и статус зависел бы от окружения запуска.
        runtime_dir = os.path.join(self.tmp.name, "runtime")
        os.makedirs(runtime_dir, exist_ok=True)
        os.environ["XDG_RUNTIME_DIR"] = runtime_dir
        self.addCleanup(env_patcher.stop)

    def run_status(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            rc = sm.main(list(argv) or ["status"])
        return rc, stdout.getvalue()

    def test_missing_session_without_hyprland_reports_both(self):
        rc, out = self.run_status()
        self.assertEqual(rc, 0)
        self.assertIn("не найдена", out)
        self.assertIn("недоступен", out)

    def test_valid_session_reports_counts_and_monitors(self):
        with open(self.session_file, "w", encoding="utf-8") as f:
            json.dump([
                {"class": "foot", "workspace": 1},
                {"class": "foot", "workspace": 1},
                {"class": "firefox", "workspace": 2},
            ], f)
        with open(self.meta_file, "w", encoding="utf-8") as f:
            json.dump({"version": sm.SESSION_VERSION}, f)
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig"}), \
                mock.patch.object(sm, "get_monitors",
                                  return_value=[{"name": "DP-1"}, {"name": "HDMI-A-1"}]):
            rc, out = self.run_status()
        self.assertEqual(rc, 0)
        self.assertIn("окон: 3", out)
        self.assertIn("foot ×2", out)
        self.assertIn("firefox ×1", out)
        self.assertIn("1 ×2", out)
        self.assertIn("2 ×1", out)
        self.assertIn(f"v{sm.SESSION_VERSION}", out)
        self.assertIn("DP-1, HDMI-A-1", out)

    def test_corrupt_session_reports_unreadable(self):
        with open(self.session_file, "w", encoding="utf-8") as f:
            f.write("[{broken")
        rc, out = self.run_status()
        self.assertEqual(rc, 0)
        self.assertIn("нечитаема", out)

    def test_signature_without_responsive_hyprland(self):
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig"}), \
                mock.patch.object(sm, "get_monitors", return_value=[]):
            rc, out = self.run_status()
        self.assertEqual(rc, 0)
        self.assertIn("не отвечает", out)

    def test_status_does_not_require_hyprland_env(self):
        # main(["status"]) не должен требовать HYPRLAND_INSTANCE_SIGNATURE
        # и не должен трогать save/restore.
        with mock.patch.object(sm, "save_session") as save, \
                mock.patch.object(sm, "restore_session") as restore:
            rc, _ = self.run_status()
        self.assertEqual(rc, 0)
        save.assert_not_called()
        restore.assert_not_called()


class LoadSessionTest(unittest.TestCase):
    """load_session(): чтение v1/v2, битые данные, версия в meta."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.session_file = os.path.join(self.tmp.name, "session.json")
        self.meta_file = os.path.join(self.tmp.name, "session-meta.json")
        for name, path in (("SESSION_FILE", self.session_file),
                           ("SESSION_META_FILE", self.meta_file)):
            patcher = mock.patch.object(sm, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)
        log_patcher = mock.patch.object(sm, "log")
        self.log_mock = log_patcher.start()
        self.addCleanup(log_patcher.stop)

    def write(self, data, name="session.json"):
        with open(os.path.join(self.tmp.name, name), "w", encoding="utf-8") as f:
            json.dump(data, f)

    def test_missing_session_returns_none(self):
        self.assertIsNone(sm.load_session())

    def test_valid_v1_array_reads(self):
        self.write([{"class": "foot", "cmd": "foot"}])
        self.assertEqual(sm.load_session(), [{"class": "foot", "cmd": "foot"}])

    def test_invalid_root_type_returns_none(self):
        self.write({"class": "foot"})
        self.assertIsNone(sm.load_session())

    def test_entry_without_class_returns_none(self):
        self.write([{"cmd": "foot"}])
        self.assertIsNone(sm.load_session())

    def test_corrupt_json_returns_none(self):
        with open(self.session_file, "w", encoding="utf-8") as f:
            f.write("[{broken")
        self.assertIsNone(sm.load_session())

    def test_current_version_meta_is_silent(self):
        self.write([{"class": "foot"}])
        self.write({"version": sm.SESSION_VERSION}, "session-meta.json")
        self.assertEqual(sm.load_session(), [{"class": "foot"}])
        self.log_mock.assert_not_called()

    def test_future_version_meta_warns_but_loads(self):
        self.write([{"class": "foot"}])
        self.write({"version": sm.SESSION_VERSION + 1}, "session-meta.json")
        self.assertEqual(sm.load_session(), [{"class": "foot"}])
        self.assertTrue(any("v3" in str(call) for call in self.log_mock.call_args_list))

    def test_corrupt_meta_does_not_block_load(self):
        self.write([{"class": "foot"}])
        with open(self.meta_file, "w", encoding="utf-8") as f:
            f.write("{broken")
        self.assertEqual(sm.load_session(), [{"class": "foot"}])

    def test_wrong_field_type_returns_none(self):
        self.write([{"class": "foot", "workspace": ["1"]}])
        self.assertIsNone(sm.load_session())
        self.assertTrue(any("workspace" in str(call) for call in self.log_mock.call_args_list))

    def test_floating_must_be_bool(self):
        self.write([{"class": "foot", "floating": "yes"}])
        self.assertIsNone(sm.load_session())

    def test_geometry_must_be_pairs_of_numbers(self):
        self.write([{"class": "foot", "at": [1, "2"]}])
        self.assertIsNone(sm.load_session())
        self.write([{"class": "foot", "size": [1, 2, 3]}])
        self.assertIsNone(sm.load_session())

    def test_grouped_must_be_list_of_addresses(self):
        self.write([{"class": "foot", "grouped": "0xa"}])
        self.assertIsNone(sm.load_session())

    def test_null_cmd_monitor_layout_are_valid(self):
        # save_session пишет None для cmd не-терминалов без команды,
        # layout при неизвестном столе и monitor при отсутствующем ключе.
        item = {"class": "foot", "cmd": None, "monitor": None, "layout": None}
        self.write([item])
        self.assertEqual(sm.load_session(), [item])


class VerifyPlacementTest(unittest.TestCase):
    """verify_placement(): ожидание состояния вместо фиксированного sleep."""

    def setUp(self):
        self.placed = [("0xa", {"class": "a", "workspace": 2})]
        self.moves = []
        self.clock = {"t": 0.0}

    def _patch(self, snapshots):
        calls = {"n": 0}

        def get_clients():
            snapshot = snapshots[min(calls["n"], len(snapshots) - 1)]
            calls["n"] += 1
            return snapshot

        def move(addr, ws):
            self.moves.append((addr, ws))
            return True

        def sleep(seconds):
            self.clock["t"] += seconds

        return [
            mock.patch.object(sm, "get_clients", get_clients),
            mock.patch.object(sm, "move_to_workspace", side_effect=move),
            mock.patch.object(sm.time, "sleep", sleep),
            mock.patch.object(sm.time, "monotonic", lambda: self.clock["t"]),
            mock.patch.object(sm, "VERIFY_TIMEOUT", 0.3),
            mock.patch.object(sm, "VERIFY_POLL", 0.1),
            mock.patch.object(sm, "log", lambda _: None),
        ]

    def _run(self, patches):
        for patch in patches:
            patch.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])
        sm.verify_placement(self.placed)

    def test_all_placed_first_attempt_no_sleep(self):
        good = [{"address": "0xa", "workspace": {"id": 2, "name": "2"}}]
        self._run(self._patch([good]))
        self.assertEqual(self.moves, [])
        self.assertEqual(self.clock["t"], 0.0)

    def test_wrong_workspace_retries_until_placed(self):
        wrong = [{"address": "0xa", "workspace": {"id": 1, "name": "1"}}]
        good = [{"address": "0xa", "workspace": {"id": 2, "name": "2"}}]
        self._run(self._patch([wrong, good]))
        self.assertEqual(self.moves, [("0xa", 2)])
        self.assertEqual(self.clock["t"], 0.1)

    def test_gives_up_after_timeout(self):
        wrong = [{"address": "0xa", "workspace": {"id": 1, "name": "1"}}]
        self._run(self._patch([wrong]))
        # 0.3 / 0.1 => 3 паузы и 4 проверки (первая + 3 повтора).
        self.assertEqual(len(self.moves), 4)
        self.assertAlmostEqual(self.clock["t"], 0.3)


class LayoutConvergenceCacheTest(unittest.TestCase):
    """correct_internal_ratios / converge_tiled_sizes: снимок clients вместо
    повторных вызовов get_clients()."""

    def test_converge_uses_provided_snapshot_without_polling(self):
        session = [entry("a", 0, 0, 800, 600)]
        plan = {"steps": [{"index": 0}], "pixel_ratios": []}
        snapshot = {"0x1": {"address": "0x1", "size": [800, 600]}}
        with mock.patch.object(sm, "get_clients") as get_clients, \
                mock.patch.object(sm, "resize_window") as resize, \
                mock.patch.object(sm, "log", lambda _: None):
            sm.converge_tiled_sizes(session, plan, {0: "0x1"}, clients=snapshot)
        get_clients.assert_not_called()
        resize.assert_not_called()

    def test_converge_resizes_when_snapshot_off(self):
        session = [entry("a", 0, 0, 800, 600)]
        plan = {"steps": [{"index": 0}], "pixel_ratios": []}
        snapshot = {"0x1": {"address": "0x1", "size": [700, 600]}}
        with mock.patch.object(sm, "get_clients") as get_clients, \
                mock.patch.object(sm, "resize_window") as resize, \
                mock.patch.object(sm.time, "sleep", lambda _: None), \
                mock.patch.object(sm, "log", lambda _: None):
            sm.converge_tiled_sizes(session, plan, {0: "0x1"}, clients=snapshot)
        resize.assert_called_once_with("0x1", (800, 600))
        # После resize снимок инвалидирован — один честный повторный опрос,
        # а не по одному на каждую итерацию.
        get_clients.assert_called_once()

    def test_correct_ratios_uses_provided_snapshot(self):
        plan = {"pixel_ratios": [
            {"first": 0, "second": 1, "ratio": 0.5, "horizontal": True},
        ]}
        addresses = {0: "0x1", 1: "0x2"}
        snapshot = {
            "0x1": {"address": "0x1", "size": [600, 500]},
            "0x2": {"address": "0x2", "size": [400, 500]},
        }
        with mock.patch.object(sm, "get_clients") as get_clients, \
                mock.patch.object(sm, "resize_window") as resize, \
                mock.patch.object(sm.time, "sleep", lambda _: None), \
                mock.patch.object(sm, "log", lambda _: None):
            sm.correct_internal_ratios(plan, addresses, clients=snapshot)
        # first=600, second=400 => цель 500, дельта -100 (горизонтально).
        resize.assert_called_once_with("0x1", (-100, 0), relative=True)
        # Снимок отработан без опроса; get_clients вызван ровно один раз —
        # уже после инвалидации снимка.
        get_clients.assert_called_once()

    def test_correct_ratios_returns_fresh_snapshot_when_no_resize(self):
        plan = {"pixel_ratios": [
            {"first": 0, "second": 1, "ratio": 0.5, "horizontal": True},
        ]}
        addresses = {0: "0x1", 1: "0x2"}
        snapshot = [
            {"address": "0x1", "size": [500, 500]},
            {"address": "0x2", "size": [500, 500]},
        ]
        with mock.patch.object(sm, "get_clients", return_value=snapshot), \
                mock.patch.object(sm, "log", lambda _: None):
            result = sm.correct_internal_ratios(plan, addresses)
        self.assertEqual(result, {"0x1": snapshot[0], "0x2": snapshot[1]})

    def test_correct_ratios_returns_none_after_stale_resize(self):
        plan = {"pixel_ratios": [
            {"first": 0, "second": 1, "ratio": 0.5, "horizontal": True},
        ]}
        addresses = {0: "0x1", 1: "0x2"}
        snapshots = [
            [
                {"address": "0x1", "size": [600, 500]},
                {"address": "0x2", "size": [400, 500]},
            ],
            [
                {"address": "0x1", "size": [500, 500]},
                {"address": "0x2", "size": [500, 500]},
            ],
        ]
        calls = {"n": 0}

        def get_clients():
            snapshot = snapshots[min(calls["n"], len(snapshots) - 1)]
            calls["n"] += 1
            return snapshot

        with mock.patch.object(sm, "get_clients", get_clients), \
                mock.patch.object(sm, "resize_window") as resize, \
                mock.patch.object(sm.time, "sleep", lambda _: None), \
                mock.patch.object(sm, "log", lambda _: None):
            result = sm.correct_internal_ratios(plan, addresses)
        resize.assert_called_once()
        # После ресайза снимок устарел, но повторный опрос подтвердил
        # допуск — возвращаем свежий снимок, вызывающий переиспользует его.
        self.assertEqual(result, {"0x1": snapshots[1][0], "0x2": snapshots[1][1]})
        self.assertEqual(calls["n"], 2)

    def test_apply_layout_ratios_reuses_snapshot_without_extra_poll(self):
        session = [entry("a", 0, 0, 800, 600), entry("b", 0, 800, 800, 600)]
        # pixel_ratios не пуст, но уже в допуске — correct_internal_ratios
        # прочитает снимок и вернёт его; converge переиспользует тот же.
        plan = {"steps": [{"index": 0}, {"index": 1}], "ratios": [], "pixel_ratios": [
            {"first": 0, "second": 1, "ratio": 0.5, "horizontal": True},
        ]}
        addresses = {0: "0x1", 1: "0x2"}
        snapshot = [
            {"address": "0x1", "size": [800, 600]},
            {"address": "0x2", "size": [800, 600]},
        ]
        with mock.patch.object(sm, "get_clients", return_value=snapshot) as get_clients, \
                mock.patch.object(sm, "resize_window") as resize, \
                mock.patch.object(sm, "focus_window"), \
                mock.patch.object(sm, "layout_message"), \
                mock.patch.object(sm, "log", lambda _: None):
            sm.apply_layout_ratios(session, {1: plan}, addresses)
        # Размеры уже в допуске: ни ресайза, снимок прочитан ровно один раз
        # и переиспользован обоими проходами сходимости.
        resize.assert_not_called()
        get_clients.assert_called_once()

    def test_converge_stops_after_max_iterations(self):
        session = [entry("a", 0, 0, 800, 600)]
        plan = {"steps": [{"index": 0}], "pixel_ratios": []}
        # Снимок всегда «плохой» — resize никогда не помогает.
        snapshot = {"0x1": {"address": "0x1", "size": [700, 600]}}
        with mock.patch.object(sm, "get_clients", return_value=[snapshot["0x1"]]), \
                mock.patch.object(sm, "resize_window") as resize, \
                mock.patch.object(sm.time, "sleep", lambda _: None), \
                mock.patch.object(sm, "log", lambda _: None):
            sm.converge_tiled_sizes(session, plan, {0: "0x1"})
        self.assertLessEqual(resize.call_count, sm.LAYOUT_MAX_ITERATIONS)


class GroupTests(unittest.TestCase):
    def test_group_of_returns_none_for_ungrouped(self):
        self.assertIsNone(sm.group_of({"address": "0x1"}))
        self.assertIsNone(sm.group_of({"address": "0x1", "grouped": []}))

    def test_group_of_returns_list_for_grouped(self):
        self.assertEqual(sm.group_of({"address": "0x1", "grouped": ["0x1", "0x2"]}), ["0x1", "0x2"])

    def test_collect_groups_dedupes_and_skips_singles(self):
        session = [
            entry("a", 0, 0, 100, 100, grouped=["0x1", "0x2"]),
            entry("b", 0, 0, 100, 100, grouped=["0x1", "0x2"]),  # та же группа
            entry("c", 0, 0, 100, 100, grouped=["0x3"]),         # одиночка — не группа
            entry("d", 0, 0, 100, 100, grouped=["0x4", "0x5"]),  # вторая группа
        ]
        groups = sm.collect_groups(session)
        self.assertEqual(groups, [["0x1", "0x2"], ["0x4", "0x5"]])

    def test_restore_groups_creates_and_adds(self):
        session = [
            entry("a", 0, 0, 100, 100, grouped=["0x1", "0x2"]),
            entry("b", 0, 0, 100, 100, grouped=["0x1", "0x2"]),
        ]
        addresses = {0: "0x1", 1: "0x2"}
        dispatched = []
        evalled = []
        # После add окно 0x2 должно оказаться в группе 0x1.
        clients_after = [
            {"address": "0x1", "grouped": ["0x1", "0x2"]},
            {"address": "0x2", "grouped": ["0x1", "0x2"]},
        ]
        with mock.patch.object(sm, "dispatch", side_effect=lambda e: dispatched.append(e) or True), \
                mock.patch.object(sm, "eval_lua", side_effect=lambda e: evalled.append(e) or (True, "")), \
                mock.patch.object(sm, "get_clients", return_value=clients_after), \
                mock.patch.object(sm.time, "sleep", lambda _: None), \
                mock.patch.object(sm, "log", lambda _: None):
            sm.restore_groups(session, addresses)
        # Первый вызов — создание группы из первого окна.
        self.assertEqual(len(dispatched), 1)
        self.assertIn("hl.dsp.group.toggle", dispatched[0])
        self.assertIn("address:0x1", dispatched[0])
        # Второй — добавление второго окна через group:add.
        self.assertEqual(len(evalled), 1)
        self.assertIn("group:add", evalled[0])
        self.assertIn("address:0x2", evalled[0])

    def test_restore_groups_skips_incomplete(self):
        session = [
            entry("a", 0, 0, 100, 100, grouped=["0x1", "0x2"]),
            entry("b", 0, 0, 100, 100, grouped=["0x1", "0x2"]),
        ]
        # Восстановлено только одно окно — группа не создаётся.
        addresses = {0: "0x1"}
        dispatched = []
        with mock.patch.object(sm, "dispatch", side_effect=lambda e: dispatched.append(e) or True), \
                mock.patch.object(sm, "log", lambda _: None):
            sm.restore_groups(session, addresses)
        self.assertEqual(dispatched, [])

    def test_restore_groups_noop_without_groups(self):
        session = [entry("a", 0, 0, 100, 100)]
        dispatched = []
        with mock.patch.object(sm, "dispatch", side_effect=lambda e: dispatched.append(e) or True), \
                mock.patch.object(sm, "log", lambda _: None):
            sm.restore_groups(session, {0: "0x1"})
        self.assertEqual(dispatched, [])

    def test_restore_groups_escapes_addresses(self):
        # Адрес группы приходит из session.json (поле grouped) — кавычка в
        # данных не должна ломать Lua-выражения toggle и group:add.
        evil = '0x2"; pwned()'
        session = [
            entry("a", 0, 0, 100, 100, grouped=["0x1", evil]),
            entry("b", 0, 0, 100, 100, grouped=["0x1", evil]),
        ]
        addresses = {0: "0x1", 1: evil}
        dispatched = []
        evalled = []
        clients_after = [
            {"address": "0x1", "grouped": ["0x1", evil]},
            {"address": evil, "grouped": ["0x1", evil]},
        ]
        with mock.patch.object(sm, "dispatch", side_effect=lambda e: dispatched.append(e) or True), \
                mock.patch.object(sm, "eval_lua", side_effect=lambda e: evalled.append(e) or (True, "")), \
                mock.patch.object(sm, "get_clients", return_value=clients_after), \
                mock.patch.object(sm.time, "sleep", lambda _: None), \
                mock.patch.object(sm, "log", lambda _: None):
            sm.restore_groups(session, addresses)
        self.assertEqual(dispatched, ['hl.dsp.group.toggle({ window = "address:0x1" })'])
        self.assertEqual(
            evalled,
            ['local w = hl.get_window("address:0x1"); '
             'if w and w.group then w.group:add(hl.get_window("address:0x2\\"; pwned()")) end'],
        )


class MonitorBindingTests(unittest.TestCase):
    def session_with(self, **extra):
        item = entry("foot", 0, 0, 100, 100)
        item.update(extra)
        return [item]

    def test_bound_to_available_monitor(self):
        session = self.session_with(monitor="HDMI-A-1")
        with mock.patch.object(sm, "get_monitors",
                               return_value=[{"name": "eDP-1"}, {"name": "HDMI-A-1"}]), \
                mock.patch.object(sm, "move_workspace_to_monitor") as move, \
                mock.patch.object(sm, "log", lambda _: None):
            sm.bind_saved_monitors(session)
        move.assert_called_once_with(1, "HDMI-A-1")

    def test_missing_monitor_is_skipped_with_log(self):
        session = self.session_with(monitor="DP-1")
        with mock.patch.object(sm, "get_monitors", return_value=[{"name": "eDP-1"}]), \
                mock.patch.object(sm, "move_workspace_to_monitor") as move, \
                mock.patch.object(sm, "log") as log:
            sm.bind_saved_monitors(session)
        move.assert_not_called()
        log.assert_called_once()
        self.assertIn("DP-1", log.call_args[0][0])

    def test_special_workspace_is_not_bound(self):
        session = self.session_with(workspace="special:game", monitor="eDP-1")
        with mock.patch.object(sm, "get_monitors", return_value=[{"name": "eDP-1"}]), \
                mock.patch.object(sm, "move_workspace_to_monitor") as move, \
                mock.patch.object(sm, "log", lambda _: None):
            sm.bind_saved_monitors(session)
        move.assert_not_called()

    def test_duplicate_workspace_monitor_pairs_bound_once(self):
        session = self.session_with(monitor="HDMI-A-1") + self.session_with(monitor="HDMI-A-1")
        with mock.patch.object(sm, "get_monitors", return_value=[{"name": "HDMI-A-1"}]), \
                mock.patch.object(sm, "move_workspace_to_monitor") as move, \
                mock.patch.object(sm, "log", lambda _: None):
            sm.bind_saved_monitors(session)
        move.assert_called_once_with(1, "HDMI-A-1")


class SpecialWorkspaceTests(unittest.TestCase):
    def test_special_workspace_is_toggled_and_windows_focused(self):
        placed = [
            ("0xa", {"workspace": "special:game"}),
            ("0xb", {"workspace": "special:game"}),
        ]
        with mock.patch.object(sm, "get_monitors", return_value=[]), \
                mock.patch.object(sm, "toggle_special", return_value=True) as toggle, \
                mock.patch.object(sm, "focus_window") as focus, \
                mock.patch.object(sm.time, "sleep", lambda _: None), \
                mock.patch.object(sm, "log", lambda _: None):
            sm.refresh_special_workspaces(placed)
        # Показать special, сфокусировать окна, снова скрыть.
        self.assertEqual(toggle.call_args_list, [mock.call("game"), mock.call("game")])
        self.assertEqual(focus.call_args_list, [mock.call("0xa"), mock.call("0xb")])

    def test_already_shown_special_is_left_alone(self):
        placed = [("0xa", {"workspace": "special:game"})]
        monitors = [{"specialWorkspace": {"name": "special:game"}}]
        with mock.patch.object(sm, "get_monitors", return_value=monitors), \
                mock.patch.object(sm, "toggle_special") as toggle, \
                mock.patch.object(sm, "focus_window") as focus, \
                mock.patch.object(sm, "log", lambda _: None):
            sm.refresh_special_workspaces(placed)
        toggle.assert_not_called()
        focus.assert_not_called()

    def test_without_special_windows_nothing_happens(self):
        placed = [("0xa", {"workspace": 1})]
        with mock.patch.object(sm, "get_monitors") as monitors, \
                mock.patch.object(sm, "toggle_special") as toggle:
            sm.refresh_special_workspaces(placed)
        monitors.assert_not_called()
        toggle.assert_not_called()

    def test_failed_toggle_skips_focus(self):
        placed = [("0xa", {"workspace": "special:game"})]
        with mock.patch.object(sm, "get_monitors", return_value=[]), \
                mock.patch.object(sm, "toggle_special", return_value=False) as toggle, \
                mock.patch.object(sm, "focus_window") as focus, \
                mock.patch.object(sm, "log", lambda _: None):
            sm.refresh_special_workspaces(placed)
        toggle.assert_called_once_with("game")
        focus.assert_not_called()


class SettleRecoverTests(unittest.TestCase):
    def test_replacement_window_is_recovered(self):
        session = [entry("foot", 0, 0, 100, 100)]
        addresses = {0: "0xold"}
        known = {"0xold"}
        clients = [{"address": "0xnew", "class": "foot", "mapped": True}]
        # monotonic: дедлайн + два прохода цикла (замена, затем settled).
        with mock.patch.object(sm, "get_clients", return_value=clients), \
                mock.patch.object(sm.time, "monotonic",
                                  side_effect=[0, sm.SETTLE_SECONDS, 2 * sm.SETTLE_SECONDS]), \
                mock.patch.object(sm.time, "sleep", lambda _: None), \
                mock.patch.object(sm, "restore_window_item") as restore, \
                mock.patch.object(sm, "log", lambda _: None):
            sm.settle_and_recover(session, {}, addresses, known)
        restore.assert_called_once()
        item, c, step, addrs = restore.call_args[0]
        self.assertEqual(c["address"], "0xnew")
        self.assertIsNone(step)
        self.assertEqual(addresses, {0: "0xnew"})
        self.assertIn("0xnew", known)

    def test_gone_window_is_dropped_after_timeout(self):
        session = [entry("foot", 0, 0, 100, 100)]
        addresses = {0: "0xold"}
        known = {"0xold"}
        with mock.patch.object(sm, "get_clients", return_value=[]), \
                mock.patch.object(sm.time, "monotonic",
                                  side_effect=[0, 0, sm.RESTORE_TIMEOUT + 1]), \
                mock.patch.object(sm.time, "sleep", lambda _: None), \
                mock.patch.object(sm, "log") as log:
            sm.settle_and_recover(session, {}, addresses, known)
        self.assertEqual(addresses, {})
        log.assert_any_call("  окно foot закрылось и не появилось снова")

    def test_settled_session_returns_without_recovery(self):
        session = [entry("foot", 0, 0, 100, 100)]
        addresses = {0: "0xa"}
        clients = [{"address": "0xa", "class": "foot", "mapped": True}]
        with mock.patch.object(sm, "get_clients", return_value=clients) as clients_mock, \
                mock.patch.object(sm.time, "monotonic",
                                  side_effect=[0, 0, sm.SETTLE_SECONDS]), \
                mock.patch.object(sm.time, "sleep", lambda _: None), \
                mock.patch.object(sm, "restore_window_item") as restore, \
                mock.patch.object(sm, "log", lambda _: None):
            sm.settle_and_recover(session, {}, addresses, known=set())
        self.assertEqual(clients_mock.call_count, 2)
        restore.assert_not_called()
        self.assertEqual(addresses, {0: "0xa"})


class TerminalSaveTests(unittest.TestCase):
    def save_with_terminal(self, terminal_state):
        clients = [{
            "address": "0xt",
            "class": "foot",
            "pid": 100,
            "mapped": True,
            "workspace": {"id": 1, "name": "1"},
            "monitor": 0,
            "floating": False,
            "at": [0, 0],
            "size": [100, 100],
        }]
        workspaces = [{"id": 1, "name": "1", "tiledLayout": "dwindle"}]
        monitors = [{"id": 0, "name": "eDP-1"}]
        with tempfile.TemporaryDirectory() as directory:
            session_file = Path(directory) / "session.json"
            # SESSION_META_FILE — конкатенация на момент импорта модуля,
            # поэтому патчится отдельно от STATE_DIR (иначе save_session
            # пишет мету в реальный state-каталог, а в CI — падает:
            # его просто нет).
            meta_file = Path(directory) / "session-meta.json"
            with mock.patch.object(sm, "SESSION_FILE", str(session_file)), \
                    mock.patch.object(sm, "SESSION_META_FILE", str(meta_file)), \
                    mock.patch.object(sm, "STATE_DIR", directory), \
                    mock.patch.object(sm, "get_clients", return_value=clients), \
                    mock.patch.object(sm, "get_workspaces", return_value=workspaces), \
                    mock.patch.object(sm, "get_monitors", return_value=monitors), \
                    mock.patch.object(sm, "get_desktop_index", return_value={}), \
                    mock.patch.object(sm, "resolve_cmd", side_effect=lambda c, _: "foot"), \
                    mock.patch.object(sm, "TERMINALS", {"foot": "foot {options} {shell}"}), \
                    mock.patch.object(sm, "get_terminal_state", return_value=terminal_state), \
                    mock.patch.object(sm, "log", lambda _: None):
                sm.save_session()
            return json.loads(session_file.read_text(encoding="utf-8"))

    def test_terminal_cwd_and_command_are_saved(self):
        saved = self.save_with_terminal(("/home/user/project", "vim"))
        self.assertEqual(saved[0]["cwd"], "/home/user/project")
        self.assertEqual(saved[0]["command"], "vim")

    def test_idle_terminal_has_no_command_key(self):
        saved = self.save_with_terminal(("/home/user", None))
        self.assertEqual(saved[0]["cwd"], "/home/user")
        self.assertNotIn("command", saved[0])


if __name__ == "__main__":
    unittest.main()
