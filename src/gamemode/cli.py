"""CLI parser, usage string, and main entry point."""

from __future__ import annotations

import os
import sys

from gamemode.__version__ import _get_version
from gamemode.actions import action_off, action_on, action_status, action_wrapper
from gamemode.config import Config
from gamemode.dependencies import validate_deps
from gamemode.features.screen_inhibit import warn_idle_partial_pair
from gamemode.logging_setup import setup_logging
from gamemode.registry import default_toggle_string
from gamemode.runner import Runner


def _invocation_name() -> str:
    """Return the command the user typed to invoke this tool."""
    return os.path.basename(sys.argv[0])


USAGE_TEMPLATE = """\
Usage: {cmd} [MODE] [COMMAND...]

Gamemode {_version_} — Performance toggle for gaming sessions.

MODES:
  on              Activate gaming mode (applies TOGGLE_FEATURES)
  off             Deactivate gaming mode, restore desktop defaults (always force cleanup)
  status          Show current state and diagnostics
  -- <command>    Wrapper mode: enable features, run <command>, auto-cleanup on exit
                  Applies WRAPPER_FEATURES only. If 'on' already holds the session,
                  command wrappers still apply and VRR is re-asserted for this child
                  per ENABLE_VRR (false runs the child with VRR off); the session's
                  prior VRR values are restored when the child exits.
                  <command> may also be given without -- (bare command is wrapper mode).
                  If <command> isn't an executable (e.g. a shell function), it runs
                  via $SHELL: fish works as-is; bash needs it in ~/.bashrc, zsh in
                  ~/.zshenv; sh has no fallback — wrap it in a real executable then.

CONFIGURATION:
  File: $HOME/.config/gamemode.conf (KEY=VALUE format, # comments supported)
  Env vars override file values.

FEATURE ROUTING (comma-separated, case-insensitive):
  TOGGLE_FEATURES   Applied by 'on'/'off'. Default: {_toggle_default_}
  WRAPPER_FEATURES  Applied by wrapper mode. Default: systemd_run,steam,inhibit

ENVIRONMENT:
  All env vars override config file values.
  Booleans accept: true/false, 1/0, yes/no.

  General:
    GAMEMODE_DEBUG=1     Enable debug logging (console at DEBUG + $XDG_RUNTIME_DIR/gamemode/gamemode.log)
    XDG_RUNTIME_DIR      State dir and log file location (default: /tmp)

  Feature Toggles:
    ENABLE_VRR               Enable VRR feature (default: true)
    ENABLE_SCX_SCHEDULER     Enable SCX scheduler feature (default: true)
    ENABLE_PERFORMANCE_MODE  Enable tuned power profile (default: false)
    ENABLE_SCREEN_KEEP_AWAKE Enable screen inhibit (default: true)
    ENABLE_SLEEP_INHIBIT     Enable per-process systemd-inhibit (sleep) wrapper (default: true)
    ENABLE_IDLE_MONITOR      Enable KB&M idle monitor (default: auto if both IDLE_CMD and ACTIVE_CMD are set)
    ENABLE_AUDIO_PRIORITY_BOOST  Enable PulseAudio low-latency (default: false)
    ENABLE_STEAM_ENV         Enable Steam env wrapper (default: true)
    ENABLE_SYSTEMD_RUN       Enable systemd-run wrapper (default: true)

  VRR:
    VRR_OUTPUTS         Comma-delimited candidate outputs; when set, only these
                        connected AND enabled outputs get VRR. When unset, VRR is
                        auto-enabled on ALL connected, enabled, VRR-capable outputs.
    ENABLE_VRR          In wrapper mode this is the desired state, not a switch:
                        ENABLE_VRR=false runs that child with VRR off, and the value
                        'on' had left is restored when the child exits.

  SCX Scheduler:
    SCX_SCHEDULER       Scheduler name (default: lavd)
    SCX_SCHEDULER_MODE  Scheduler mode (default: gaming)

  Tuned:
    GAME_PROFILE     Power profile for gaming (default: throughput-performance-bazzite)
    DESKTOP_PROFILE  Power profile for desktop (default: balanced-bazzite)

  Audio:
    PULSE_LATENCY_MSEC  PulseAudio latency in ms (default: 60)

  Steam:
    STEAM_ENV_SCRIPT  Path to Steam env script (default: PATH lookup for
                      steam-env-base.sh; set to empty string to disable)

  Systemd-Run:
    SYSTEMD_RUN_ARGS  systemd-run arguments
                      (default: --user --scope --slice=app.slice
                       --property=CPUWeight=500 --property=IOWeight=500)

  Idle Monitor:
    ENABLE_IDLE_MONITOR Enable KB&M idle monitor (default: auto if both IDLE_CMD and ACTIVE_CMD are set,
                        or set to 1 to enable with only one)
    IDLE_CMD            Command run on idle transition (default: "")
    ACTIVE_CMD          Command run on active transition (default: "")
    IDLE_TIMEOUT        Idle timeout seconds (0 = auto from DMS settings, default: 300)
    IDLE_POLL_INTERVAL  Polling interval in seconds (default: 1)

EXAMPLES:
  {cmd} on                          # Toggle on
  {cmd} off                         # Toggle off
  {cmd} -- steam                    # Wrapper: launch steam
  {cmd} -- ~/Games/hero/main.sh     # Wrapper: run a game directly
  ENABLE_SYSTEMD_RUN=false {cmd} -- steam  # Disable systemd-run wrapper
  TOGGLE_FEATURES=vrr,scx {cmd} on  # Only enable VRR & SCX
"""


def _get_usage() -> str:
    cmd = _invocation_name()
    return USAGE_TEMPLATE.format(
        cmd=cmd,
        _version_=_get_version(),
        _toggle_default_=default_toggle_string(),
    )


VERSION = "Gamemode " + _get_version()


def cli_parse(argv: list[str] | None = None) -> tuple[str | None, list[str]]:
    if argv is None:
        argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(_get_usage(), end="")
        return "help", []
    if argv[0] in ("-V", "--version"):
        print(VERSION)
        return "version", []
    mode = argv[0]
    if mode in ("on", "off", "status"):
        return mode, []
    if mode == "--":
        command = argv[1:]
        if not command:
            print("Error: wrapper mode requires a command after '--'", file=sys.stderr)
            print(_get_usage(), end="", file=sys.stderr)
            return None, []
        return "wrapper", command
    return "wrapper", argv


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    mode, command = cli_parse(argv)
    if mode is None:
        return 1
    if mode in ("help", "version"):
        return 0

    config = Config.from_env()
    debug = config.debug
    log = setup_logging(config, to_file=debug, debug=debug)
    runner = Runner(log)
    if not validate_deps(config, runner, log):
        return 1

    if mode in ("on", "wrapper"):
        warn_idle_partial_pair(config, log, "idle monitor enabled with partial pair")

    if mode == "on":
        return action_on(config, runner, log)
    if mode == "off":
        return action_off(config, runner, log)
    if mode == "status":
        return action_status(config)
    return action_wrapper(config, runner, log, command)
