#!/usr/bin/env bash
#
# Smoke test: install into a throwaway $HOME, verify the layout, uninstall,
# then install again over user-modified files to prove idempotency, and
# uninstall once more. Nothing outside a temporary directory is touched.

set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
TEST_HOME="$(mktemp -d)"
trap 'rm -rf -- "$TEST_HOME"' EXIT

# uninstall.sh и session_manager.py honor XDG_* variables. If the caller
# has them exported (common), `HOME=$TEST_HOME` alone would still let the
# uninstaller delete the real state/cache dirs. Pin every XDG location
# at the throwaway home for the whole run.
export HOME="$TEST_HOME"
export XDG_CONFIG_HOME="$TEST_HOME/.config"
export XDG_DATA_HOME="$TEST_HOME/.local/share"
export XDG_STATE_HOME="$TEST_HOME/.local/state"
export XDG_CACHE_HOME="$TEST_HOME/.cache"

# Never let installer/uninstaller tests reach the real user service manager.
# The stub is not a pure no-op: `enable` succeeds only for units that exist
# and carry an [Install] section — exactly what real systemctl requires.
# That lets the smoke test catch a unit that cannot actually be enabled.
MOCK_BIN="$TEST_HOME/bin"
mkdir -p -- "$MOCK_BIN"
cat > "$MOCK_BIN/systemctl" <<'EOF'
#!/bin/sh
# Minimal systemctl stub for the smoke test.
[ "$1" = "--user" ] && shift
[ "$1" = "enable" ] || exit 0
shift
for unit in "$@"; do
    case "$unit" in -*) continue ;; esac
    unit_path="$HOME/.config/systemd/user/$unit"
    if [ ! -f "$unit_path" ]; then
        echo "mock systemctl: unknown unit: $unit" >&2
        exit 1
    fi
    if ! grep -q '^\[Install\]' "$unit_path"; then
        echo "mock systemctl: $unit has no [Install] section, cannot be enabled" >&2
        exit 1
    fi
done
exit 0
EOF
chmod +x "$MOCK_BIN/systemctl"
export PATH="$MOCK_BIN:$PATH"

SCRIPT="$TEST_HOME/.local/share/hyprland-session-manager/src/session_manager.py"
LUA="$TEST_HOME/.local/share/hyprland-session-manager/config/session-manager.lua"
CONFIG="$TEST_HOME/.config/hyprland-session-manager/config.json"
SERVICE_UNIT="$TEST_HOME/.config/systemd/user/hyprland-session-save.service"
TIMER_UNIT="$TEST_HOME/.config/systemd/user/hyprland-session-save.timer"
EXIT_UNIT="$TEST_HOME/.config/systemd/user/hyprland-session-save-on-exit.service"
RESTORE_UNIT="$TEST_HOME/.config/systemd/user/hyprland-session-restore.service"
HOOK="$TEST_HOME/.config/caelestia/hypr-user.lua"
LOADER='dofile(os.getenv("HOME")'

step() { printf '\n=== %s\n' "$*"; }

step "fresh install"
 "$REPO_DIR/install.sh"
[ -x "$SCRIPT" ]
[ -f "$LUA" ]
[ -f "$TEST_HOME/.local/share/hyprland-session-manager/LICENSE-hypr-persist" ]
[ -f "$CONFIG" ]
[ -f "$SERVICE_UNIT" ]
[ -f "$TIMER_UNIT" ]
[ -f "$EXIT_UNIT" ]
[ -f "$RESTORE_UNIT" ]
[ -f "$HOOK" ]
grep -qF "$LOADER" "$HOOK"
grep -qF 'hl.on("hyprland.shutdown"' "$LUA"
echo "layout ok"

step "restore service is enable-able (has [Install])"
# restore-юнит ставится выключенным (вместе с lua-хуком он восстановил бы
# сессию дважды), но hookless-конфигурации должны иметь возможность его
# включить. Стаб systemctl выше падает на `enable` для юнита без секции
# [Install] — именно этот случай и проверяем.
systemctl --user enable hyprland-session-restore.service
echo "enable ok"

step "uninstall (--purge) after a clean install"
 "$REPO_DIR/uninstall.sh" --purge
[ ! -e "$TEST_HOME/.local/share/hyprland-session-manager" ]
[ ! -e "$TEST_HOME/.config/hyprland-session-manager" ]
[ ! -e "$TEST_HOME/.local/state/hyprland-session-manager" ]   # ← new
[ ! -e "$TEST_HOME/.cache/hyprland-session-manager" ]         # ← new
[ ! -e "$SERVICE_UNIT" ]
[ ! -e "$TIMER_UNIT" ]
[ ! -e "$EXIT_UNIT" ]
[ ! -e "$RESTORE_UNIT" ]
[ ! -e "$HOOK" ]   # created by the installer -> removed with it
echo "everything removed"

step "reinstall over user-modified files"
 "$REPO_DIR/install.sh"
printf '{\n  "restore_timeout": 99\n}\n' > "$CONFIG"
printf -- '-- user code\nprint("mine")\n' > "$HOOK"
 "$REPO_DIR/install.sh"
grep -q '"restore_timeout": 99' "$CONFIG"     # user config preserved
grep -qF 'print("mine")' "$HOOK"              # user lua preserved
[ "$(grep -cF "$LOADER" "$HOOK")" -eq 1 ]     # hook added exactly once
echo "user files intact, no duplicates"

step "hyprland hook: opt-in flag, idempotent, never overwrites user config"
HL_HOOK="$TEST_HOME/.config/hypr/hyprland.lua"
[ ! -e "$HL_HOOK" ]                                  # default install must not touch it
mkdir -p -- "$(dirname -- "$HL_HOOK")"
printf -- '-- my hyprland config\n' > "$HL_HOOK"
 "$REPO_DIR/install.sh" --hyprland-hook
grep -qF 'my hyprland config' "$HL_HOOK"             # user config preserved
[ "$(grep -cF "$LOADER" "$HL_HOOK")" -eq 1 ]         # hook added exactly once
 "$REPO_DIR/install.sh" --hyprland-hook              # second run: no duplicates
[ "$(grep -cF "$LOADER" "$HL_HOOK")" -eq 1 ]
echo "hyprland hook ok"

step "final uninstall (--purge) with user lua kept"

 "$REPO_DIR/uninstall.sh" --purge
[ -f "$HOOK" ]                                # user code survives
grep -qF 'print("mine")' "$HOOK"
if grep -qF "$LOADER" "$HOOK"; then           # our lines must be gone
    echo "FAIL: loader line still present in $HOOK" >&2
    exit 1
fi
grep -qF 'my hyprland config' "$HL_HOOK"      # user lua preserved
if grep -qF "$LOADER" "$HL_HOOK"; then        # our lines must be gone
    echo "FAIL: loader line still present in $HL_HOOK" >&2
    exit 1
fi
[ ! -e "$TEST_HOME/.local/state/hyprland-session-manager" ]
[ ! -e "$TEST_HOME/.cache/hyprland-session-manager" ]
[ ! -e "$TEST_HOME/.local/share/hyprland-session-manager" ]
[ ! -e "$TEST_HOME/.config/hyprland-session-manager" ]
echo "clean removal, user lua preserved"

printf '\nsmoke test passed\n'
