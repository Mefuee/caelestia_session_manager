# hyprland-session-manager

Save and restore your Hyprland window session — workspaces, floating
geometry, terminal working directories — with first-class
[Caelestia](https://github.com/caelestia-dots/caelestia) integration.

The manager periodically snapshots your open windows (class, launch command,
workspace, floating state and geometry, terminal `cwd`) into a JSON file and
replays that snapshot on the next Hyprland start: apps are relaunched, moved
to their workspaces, floating windows get their size and position back, and
special workspaces (Caelestia dashboards) are refreshed so their layout
settles correctly.

## Features

- **Automatic restore on login** via a hook in Caelestia's `hypr-user.lua`
- **Automatic saves** — first snapshot 90 s after login, then every 60 s,
  driven by a systemd user timer
- **Launch command auto-detection**: config overrides → `.desktop` files
  (including Flatpak exports and `$XDG_DATA_DIRS`) → live `/proc/<pid>/cmdline`
- **Terminals reopen where they were** — `foot`, `kitty`, `konsole` and
  `Alacritty` out of the box, including foreground commands such as `btop`
  and editor arguments such as `vim /path/to/file`
- **Browser tabs restore automatically** — Firefox/Zen profiles are configured
  to reopen previous windows and tabs; Chromium-family browsers get
  `--restore-last-session`
- **Save on logout/shutdown** — synchronous `hyprland.shutdown` hook plus a
  systemd user service as a fallback
- **Single-instance aware** — `steam`, `discord`, … are launched once even if
  several of their windows were open
- **Exact dwindle layouts** — per-workspace tile positions, split directions
  and ratios are reconstructed from saved geometry; multi-monitor workspace
  assignments are restored when the saved monitor is connected
- Handles splash screens (re-assigns the real window when the splash
  disappears) and re-checks placement after everything settles
- XDG Base Directory layout, atomic session writes, automatic log rotation
- Idempotent, non-destructive installer with a matching uninstaller

## How it works

```
 Hyprland starts
 └─ Caelestia loads ~/.config/caelestia/hypr-user.lua
     └─ dofile(...) loads the manager's lua hook
         ├─ systemctl --user import-environment WAYLAND_DISPLAY
         │              HYPRLAND_INSTANCE_SIGNATURE XDG_RUNTIME_DIR …
         └─ python3 session_manager.py restore
             ├─ relaunch every saved app (terminals with their cwd)
             ├─ move each window to its saved workspace and monitor
             ├─ rebuild dwindle trees, tile sizes and split ratios
             ├─ restore floating size / position
             ├─ verify placement, retry stragglers
             └─ "shake" special workspaces so Hyprland recalculates layout

 every 60 s (systemd user timer)
 └─ python3 session_manager.py save
     └─ ~/.local/state/hyprland-session-manager/session.json

 Hyprland shuts down / systemd user session stops
 └─ python3 session_manager.py save
```

The `import-environment` step is what lets the *systemd user manager* (and
therefore the timer) talk to Hyprland: the save service is guarded by
`ConditionEnvironment=HYPRLAND_INSTANCE_SIGNATURE` and silently does nothing
outside a Hyprland session. The save-on-exit service stops the session before
the user manager can import that variable, so `session_manager.py` falls back
to the newest socket in `$XDG_RUNTIME_DIR/hypr/` itself — same semantics as
the restore unit's wrapper. Only when no socket exists at all does it exit
with a clean error.

## Requirements

| Dependency | Needed for | Notes |
| --- | --- | --- |
| Hyprland 0.55+ (Lua config era) | everything | the manager drives Hyprland with expression-style `hyprctl dispatch` calls (`hl.dsp.*`) |
| python3 ≥ 3.8 | everything | standard library only |
| systemd | autosave timer | user units; the installer warns if the user manager is unreachable |
| Caelestia | auto-restore hook | optional — see [Without Caelestia](#without-caelestia) |

## Quick start

```sh
git clone https://github.com/YOUR_USERNAME/hyprland-session-manager.git
cd hyprland-session-manager
./install.sh
```

Then log into Hyprland — that's it. The first autosave happens 90 s after
the timer starts, afterwards every 60 s.

## What the installer does

`install.sh` is **idempotent**: run it as many times as you like (e.g. after
a `git pull`) — user files are never overwritten.

Step by step:

1. **Checks dependencies.** `python3` ≥ 3.8 is a hard requirement; missing
   `hyprctl` / `systemctl` produce warnings only, so
   the installer also works inside dotfiles bootstrap scripts. `--force`
   skips the hard check.

2. **Installs the program** (tool-owned files, updated on re-install):

   | Repository file | Installed to | Mode |
   | --- | --- | --- |
   | `src/session_manager.py` | `~/.local/share/hyprland-session-manager/src/` | 755 |
   | `caelestia/session-manager.lua` | `~/.local/share/hyprland-session-manager/config/` | 644 |

   If `python3` does not live at `/usr/bin/python3`, the installed lua hook
   is patched to point at the real interpreter.

3. **Installs the systemd user units** into `~/.config/systemd/user/`:
   - `hyprland-session-save.service` — `Type=oneshot`, runs `… save`,
     guarded by `ConditionEnvironment=HYPRLAND_INSTANCE_SIGNATURE`
   - `hyprland-session-save.timer` — first run 90 s after the timer
     activates, then every 60 s (`AccuracySec=5s`)
   - `hyprland-session-save-on-exit.service` — saves when the user session
     stops; the Caelestia hook also saves synchronously on `hyprland.shutdown`
   - `hyprland-session-restore.service` — restores the session on
     `graphical-session.target`; **installed but not enabled** (see
     [Without Caelestia](#without-caelestia) for hookless setups)

4. **Creates the user config — only if it does not exist** —
   `~/.config/hyprland-session-manager/config.json` from
   `config.example.json`. An existing config is checked for JSON validity
   and otherwise left untouched.

5. **Adds the Caelestia hook — only if it is not there yet.** Two lines are
   appended to `~/.config/caelestia/hypr-user.lua` (the file is created if
   you don't have one; Caelestia loads it at the end of its startup
   sequence):

   ```lua
   -- hyprland-session-manager (added by install.sh)
   dofile(os.getenv("HOME") .. "/.local/share/hyprland-session-manager/config/session-manager.lua")
   ```

   The rest of `hypr-user.lua` is never modified, and `uninstall.sh` removes
   exactly these two lines.

5b. **Hyprland hook — opt-in, `--hyprland-hook`.** For bare Hyprland (no
   Caelestia) the same two lines are appended to
   `~/.config/hypr/hyprland.lua` (created if missing). Idempotent; user
   content is never modified; `uninstall.sh` removes exactly these two
   lines again.

6. **Enables the timer** (`systemctl --user daemon-reload && systemctl
   --user enable --now hyprland-session-save.timer`). If the user manager
   is unreachable (installing from a TTY), the installer prints the command
   to run after your next login.

Options: `--force`, `--no-caelestia`, `--no-systemd`, `--hyprland-hook`, `--help`.

### Runtime file locations (XDG)

| Path | Purpose |
| --- | --- |
| `~/.config/hyprland-session-manager/config.json` | user configuration |
| `~/.local/state/hyprland-session-manager/session.json` | the saved session |
| `~/.cache/hyprland-session-manager/session-manager.log` | log, rotated at 256 KiB |
| `~/.cache/hyprland-session.json` | legacy pre-XDG session — migrated automatically on first run |

## Without Caelestia

The Python core only talks to `hyprctl`, so it works on any Hyprland 0.55+
setup.

### Bare Hyprland with `hyprland.lua`

```sh
./install.sh --hyprland-hook
```

This appends the same `dofile(...)` loader the Caelestia hook uses to
`~/.config/hypr/hyprland.lua` (under a marker comment, idempotent, your
config is never modified). `uninstall.sh` removes exactly those two lines.

### No hook at all (systemd only)

The installer also drops in `hyprland-session-restore.service`
(`WantedBy=graphical-session.target`) but does not enable it — enabling it
on top of a lua hook would restore twice. On a hookless setup:

```sh
systemctl --user enable hyprland-session-restore.service
```

and make sure something starts `graphical-session.target` when Hyprland
comes up (e.g. `exec-once = systemctl --user start graphical-session.target`
in your Hyprland config). The unit derives `HYPRLAND_INSTANCE_SIGNATURE`
from the socket in `$XDG_RUNTIME_DIR/hypr/` itself, imports the session
environment for the autosave timer, and runs `restore`.

### Other setups (custom autostart)

Run, once Hyprland is up, the same command the hook runs:

```sh
systemctl --user import-environment WAYLAND_DISPLAY HYPRLAND_INSTANCE_SIGNATURE XDG_RUNTIME_DIR XDG_CURRENT_DESKTOP XDG_SESSION_TYPE
python3 ~/.local/share/hyprland-session-manager/src/session_manager.py restore
```

The `import-environment` part matters: it is what later lets the systemd
timer reach Hyprland.

## Configuration

`~/.config/hyprland-session-manager/config.json` — missing keys fall back
to defaults, and a missing file is fine too.

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `restore_timeout` | int | `45` | maximum seconds to wait for each restored window |
| `startup_delay` | int | `1` | initial delay before launching applications |
| `settle_seconds` | int | `2` | quiet period after the last window before the final placement check |
| `terminal_shell` | string | basename of `$SHELL` | shell launched inside restored terminals |
| `launch_commands` | object | `{}` | per-class launch commands, highest priority |
| `ignore_classes` | list | `["", "xdg-desktop-portal-gtk", "xwaylandvideobridge"]` | window classes never saved — **replaces** the default list |
| `single_instance` | list | `["steam", "discord", "spotify", "org.telegram.desktop", "thunderbird"]` | classes launched once even if several windows were saved — **replaces** the default list |
| `terminals` | object | templates for `foot`, `kitty`, `konsole`, `Alacritty` | command templates; `{cwd}` and `{shell}` are substituted |
| `refresh_special` | bool | `true` | toggle special workspaces after restore to fix their layout |
| `restore_layout` | bool | `true` | reconstruct tiled layouts on `dwindle` workspaces; disable to use default placement |
| `restore_browser_sessions` | bool | `true` | configure Firefox/Zen profile preferences and add Chromium's `--restore-last-session` |
| `opaque_terminal_commands` | bool | `false` | opt-in: launch foot with an opaque, unblurred background only when restoring a foreground command; off by default, so restored terminals inherit the user's theme (transparency, blur) |
| `parallel_launch` | bool | `true` | launch all windows at once and wait for them with one shared `restore_timeout` deadline; disable to launch and place each window one by one |

Merge semantics:

- `launch_commands` and `terminals` are **merged** over the defaults
  (add or override individual keys)
- `ignore_classes` and `single_instance` **replace** the default list
  entirely — copy the defaults in if you only want to add entries

Example — pin launch commands and teach a new terminal:

```json
{
  "launch_commands": {
    "code-oss": "code-oss",
    "org.remmina.Remmina": "remmina"
  },
  "terminals": {
    "ghostty": "ghostty --working-directory={cwd} {shell}"
  },
  "ignore_classes": [
    "",
    "xdg-desktop-portal-gtk",
    "xwaylandvideobridge",
    "my-bar"
  ]
}
```

At save time the launch command for a window is resolved in this order:

1. `launch_commands[class]`
2. the `.desktop` index — `StartupWMClass` or the file name, lowercased
   (`$XDG_DATA_HOME/applications`, Flatpak exports, `$XDG_DATA_DIRS`)
3. the live process command line from `/proc/<pid>/cmdline`

### Session file format

`~/.local/state/hyprland-session-manager/session.json` is a plain JSON
array — handy for inspecting or hand-tweaking a session:

```json
[
  {
    "class": "kitty",
    "cmd": null,
    "workspace": 2,
    "monitor": "eDP-1",
    "layout": "dwindle",
    "floating": false,
    "at": [0, 0],
    "size": [800, 500],
    "cwd": "/home/user/projects",
    "command": "vim '/home/user/projects/main.py'"
  }
]
```

`workspace` is a number for regular workspaces or `"special:name"` for
special ones. `layout` records the workspace's tiled layout, and `monitor`
records its monitor name. For terminals `cmd` is unused — the `terminals`
template rebuilds the launch command. `cwd` is the shell's working directory;
`command` is its foreground process with original arguments. After that command
exits, an interactive shell remains open. Restored terminals inherit the user's
terminal theme as-is (transparency, blur); only when `opaque_terminal_commands`
is explicitly enabled does foot receive per-instance `alpha=1.0` and `blur=no`
for restored commands. The user's global foot configuration and plain shells
are unaffected either way. Animations and the originally focused
workspace/window are restored after the placement pass.

Only arguments known to the process are restored: `vim file.txt` reopens that
file, but buffers opened later through editor commands require editor-specific
integration. Shell pipelines and terminal multiplexers may need manual tuning.

**Trust note:** `command` and `cwd` from `session.json` are consumed at restore
time: `command` is executed through a shell inside the terminal, and `cwd`
becomes its working directory. The session file is a plain user-owned local
file — treat it as trusted input and never restore a session of unknown
provenance.

### Tiled layout restoration

For each `dwindle` workspace, the manager infers the binary split tree from
window rectangles, opens windows in tree order and places each one with
`preselect`. It then applies exact split ratios and corrects remaining size
differences. Set `dwindle:preserve_split = true` so later relayouts keep the
restored split directions. Sessions from older versions use the workspace's
current layout and remain compatible.

Other tiled layouts use Hyprland's default placement. Floating geometry and
workspace assignment are restored independently of `restore_layout`.

### Browser session restoration

When Firefox or Zen appears in a saved session, the manager sets
`browser.startup.page = 3` and `browser.sessionstore.resume_from_crash = true`
in each profile's `user.js`. Existing unrelated preferences are preserved and
unchanged files are not rewritten. Chromium, Chrome, Brave and Vivaldi are
launched with `--restore-last-session`. Private windows do not get that flag.

## Manual usage

```sh
~/.local/share/hyprland-session-manager/src/session_manager.py save      # snapshot now
~/.local/share/hyprland-session-manager/src/session_manager.py restore   # replay
~/.local/share/hyprland-session-manager/src/session_manager.py status    # session file + Hyprland availability
~/.local/share/hyprland-session-manager/src/session_manager.py --help

systemctl --user list-timers hyprland-session-save.timer                 # autosave status
journalctl --user -u hyprland-session-save.service                       # service output
```

`status` is read-only and works outside a Hyprland session (no
`HYPRLAND_INSTANCE_SIGNATURE` needed): it reports the session file path,
mtime, window count and per-class breakdown, plus whether Hyprland answers.

## Troubleshooting

Everything the manager does is logged to
`~/.cache/hyprland-session-manager/session-manager.log`.

| Symptom | What to check |
| --- | --- |
| An app is not restored | the log for `Не удалось определить команду запуска` → add its class to `launch_commands` |
| Windows land on wrong workspaces | raise `settle_seconds`; slow-loading apps need a bigger `restore_timeout` |
| Special workspace layout looks wrong | keep `refresh_special` enabled |
| Nothing is saved | `session_manager.py status` for a quick overview; `systemctl --user list-timers hyprland-session-save.timer`; is `HYPRLAND_INSTANCE_SIGNATURE` imported (did you log in through the Caelestia or `--hyprland-hook` hook)? |
| Terminal reopens in `$HOME` | the shell child of the terminal could not be found in `/proc` |

## Uninstallation

```sh
./uninstall.sh              # asks before touching config / session data
./uninstall.sh --purge      # remove everything, no questions
./uninstall.sh --keep-data  # remove only program files, units and the hook
```

Always removed: the timer and service units, including the restore unit
(the timer is stopped and disabled first),
`~/.local/share/hyprland-session-manager`, and the two hook
lines in `hypr-user.lua` (the file itself is deleted only if the installer
created it and nothing else is left in it). The same two lines are removed
from `~/.config/hypr/hyprland.lua` when it was added via `--hyprland-hook`.

Kept unless you agree (interactive) or pass `--purge`:
`~/.config/hyprland-session-manager` (config),
`~/.local/state/hyprland-session-manager` (session) and
`~/.cache/hyprland-session-manager` (logs).

## Limitations

- Exact tiled reconstruction currently supports `dwindle`; unusual overlapping
  geometry falls back to Hyprland's default placement
- Wayland apps map their windows asynchronously; splash screens are handled,
  but exotic launchers may need `launch_commands` entries
- The session is snapshotted every 60 s, so the last minute before logout
  may be lost
- Flatpak apps whose window class differs from their `.desktop` id may need
  manual `launch_commands` entries

## Roadmap

- [ ] editor-specific buffer and terminal-multiplexer state
- [ ] geometry scaling when a saved monitor has a different resolution
- [ ] config schema versioning

## Repository layout

```
.
├── install.sh / uninstall.sh      deployment scripts (bash)
├── config.example.json            user config template
├── src/session_manager.py         the manager (Python, stdlib only)
├── caelestia/session-manager.lua  Caelestia hook, loaded via hypr-user.lua
├── systemd/                       save service + timer, restore service
└── tests/smoke.sh                 install/uninstall smoke test (used by CI)
```

## Development

```sh
tests/smoke.sh    # install → uninstall → reinstall over user files → uninstall,
                  # all inside a throwaway $HOME
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

CI (GitHub Actions) runs shellcheck, Python syntax and unit tests, JSON
validation and the smoke test on every push and pull request. The Python core
is deliberately dependency-free — please keep it that way.

## License

[MIT](LICENSE). The dwindle BSP inference and restoration planning are adapted
from [hypr-persist](https://github.com/JonathanPitre/hypr-session-restore),
under the [BSD 3-Clause License](LICENSE-hypr-persist).
