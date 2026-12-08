"""Tests for feature implementations: VRR, PowerProfile, SCXScheduler, AudioPriority, ScreenInhibit, wrappers."""

import json
import logging
import os
import struct
import threading

import pytest
from conftest import (
    FakeRunner,
    _cfg,
    _cp,
    _dbus_uninhibit_cmd,
    _inhibit_maps,
    _resolve,
    _vrr_maps,
)

from gamemode.features.audio_priority import AudioPriority
from gamemode.features.power_profile import PowerProfile
from gamemode.features.screen_inhibit import ScreenInhibit
from gamemode.features.scx_scheduler import SCXScheduler
from gamemode.features.vrr import VRR, _enabled_outputs
from gamemode.features.wrappers import (
    WRAPPER_FACTORIES,
    inhibit_wrapper_factory,
    steam_wrapper_factory,
    systemd_run_wrapper_factory,
)
from gamemode.runner import Runner


class TestVRR:
    @pytest.mark.parametrize("enabled", [True, False])
    def test_skip_when_disabled(self, feature_builder, enabled):
        vrr, _ = feature_builder(VRR, enable_vrr=enabled)
        result = vrr.enable()
        if not enabled:
            assert result.skipped is True

    def test_skip_when_not_niri(self, feature_builder, monkeypatch):
        monkeypatch.setattr(
            "gamemode.features.vrr.compositor_is_niri", lambda cfg: False
        )
        vrr, _ = feature_builder(VRR, enable_vrr=True)
        result = vrr.enable()
        assert result.skipped is True

    def test_enable_success(self, feature_builder, niri_session):
        resolve_map, run_map, pipe_map = _vrr_maps(
            vrr_supported=True, vrr_enabled=False
        )
        run_map[("niri", "msg", "output", "DP-1", "vrr", "on")] = _cp()  # pyright: ignore[reportArgumentType]
        vrr, _ = feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        result = vrr.enable()
        assert result.changed is True
        assert result.ok is True

    def test_enable_already_on(self, feature_builder, niri_session):
        resolve_map, run_map, pipe_map = _vrr_maps(vrr_supported=True, vrr_enabled=True)
        vrr, _ = feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        result = vrr.enable()
        assert result.changed is False
        assert result.skipped is False

    def test_disable_success(self, feature_builder, niri_session):
        resolve_map, run_map, pipe_map = _vrr_maps(vrr_supported=True, vrr_enabled=True)
        run_map[("niri", "msg", "output", "DP-1", "vrr", "off")] = _cp()  # pyright: ignore[reportArgumentType]
        vrr, _ = feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        result = vrr.disable()
        assert result.changed is True

    def test_disable_already_off(self, feature_builder, niri_session):
        resolve_map, run_map, pipe_map = _vrr_maps(
            vrr_supported=True, vrr_enabled=False
        )
        vrr, _ = feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        result = vrr.disable()
        assert result.changed is False
        assert result.skipped is False

    def test_session_override_disables_for_child(self, feature_builder, niri_session):
        """ENABLE_VRR=false over a session that left VRR on: off for the child, prior kept."""
        resolve_map, run_map, pipe_map = _vrr_maps(vrr_supported=True, vrr_enabled=True)
        run_map[("niri", "msg", "output", "DP-1", "vrr", "off")] = _cp()  # pyright: ignore[reportArgumentType]
        vrr, _ = feature_builder(
            VRR,
            enable_vrr=False,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        override_result, prior = vrr.session_override()
        assert override_result.changed is True
        assert prior == {"DP-1": "on"}

    def test_session_override_noop_when_already_matching(
        self, feature_builder, niri_session
    ):
        """ENABLE_VRR=true over a session that already has VRR on: nothing to change."""
        resolve_map, run_map, pipe_map = _vrr_maps(vrr_supported=True, vrr_enabled=True)
        vrr, _ = feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        override_result, prior = vrr.session_override()
        assert override_result.changed is False
        assert override_result.skipped is False
        assert prior == {"DP-1": "on"}

    def test_restore_puts_prior_value_back(self, feature_builder, niri_session):
        """Cleanup writes the pre-session value back, not a blanket off."""
        resolve_map, run_map, pipe_map = _vrr_maps(
            vrr_supported=True, vrr_enabled=False
        )
        run_map[("niri", "msg", "output", "DP-1", "vrr", "on")] = _cp()  # pyright: ignore[reportArgumentType]
        vrr, _ = feature_builder(
            VRR,
            enable_vrr=False,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        restored = vrr.restore({"DP-1": "on"})
        assert restored.changed is True

    def test_restore_empty_prior_is_noop(self, feature_builder, niri_session):
        """Nothing was known before the session, so cleanup must not touch VRR."""
        resolve_map, run_map, pipe_map = _vrr_maps(vrr_supported=True, vrr_enabled=True)
        vrr, _ = feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        restored = vrr.restore({})
        assert restored.changed is False
        assert restored.skipped is False

    def test_skip_not_capable(self, feature_builder, niri_session):
        resolve_map, run_map, pipe_map = _vrr_maps(
            vrr_supported=False, vrr_enabled=False
        )
        vrr, _ = feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        result = vrr.enable()
        assert result.skipped is True

    def test_acts_on_valid_skips_invalid(self, feature_builder, niri_session):
        niri_json = json.dumps(
            {
                "DP-9": {
                    "vrr_supported": True,
                    "vrr_enabled": False,
                    "logical": None,
                },
                "HDMI-A-1": {
                    "vrr_supported": True,
                    "vrr_enabled": False,
                    "logical": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                },
            }
        )
        resolve_map = {"niri": "/usr/bin/niri", "jq": "/usr/bin/jq"}
        run_map = {
            ("niri", "msg", "-j", "outputs"): _cp(stdout=niri_json),
            ("niri", "msg", "output", "HDMI-A-1", "vrr", "on"): _cp(),
        }
        pipe_map = {
            (
                "jq",
                "-r",
                "--arg",
                "o",
                "HDMI-A-1",
                ".[$o].vrr_supported // true",
            ): _cp(stdout="true"),
            (
                "jq",
                "-r",
                "--arg",
                "o",
                "HDMI-A-1",
                (
                    'if .[$o].vrr_enabled == true then "true" '
                    'elif .[$o].vrr_enabled == false then "false" '
                    'else "" end'
                ),
            ): _cp(stdout="false"),
        }
        vrr, fake = feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        result = vrr.enable()
        assert result.changed is True
        assert (
            "run",
            ["niri", "msg", "output", "HDMI-A-1", "vrr", "on"],
        ) in fake.calls

    def test_select_none_skips(self, feature_builder, niri_session):
        niri_json = json.dumps(
            {
                "DP-9": {
                    "vrr_supported": True,
                    "vrr_enabled": False,
                    "logical": None,
                }
            }
        )
        resolve_map = {"niri": "/usr/bin/niri", "jq": "/usr/bin/jq"}
        run_map = {("niri", "msg", "-j", "outputs"): _cp(stdout=niri_json)}
        vrr, _ = feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map={},
        )
        result = vrr.enable()
        assert result.skipped is True

    def test_enable_all_valid_outputs(self, feature_builder, niri_session):
        niri_json = json.dumps(
            {
                "HDMI-A-1": {
                    "vrr_supported": True,
                    "vrr_enabled": False,
                    "logical": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                },
                "DP-4": {
                    "vrr_supported": True,
                    "vrr_enabled": False,
                    "logical": {"x": 0, "y": 0, "width": 3440, "height": 1440},
                },
            }
        )
        resolve_map = {"niri": "/usr/bin/niri", "jq": "/usr/bin/jq"}
        run_map = {
            ("niri", "msg", "-j", "outputs"): _cp(stdout=niri_json),
            ("niri", "msg", "output", "HDMI-A-1", "vrr", "on"): _cp(),
            ("niri", "msg", "output", "DP-4", "vrr", "on"): _cp(),
        }
        pipe_map = {
            (
                "jq",
                "-r",
                "--arg",
                "o",
                "HDMI-A-1",
                ".[$o].vrr_supported // true",
            ): _cp(stdout="true"),
            (
                "jq",
                "-r",
                "--arg",
                "o",
                "HDMI-A-1",
                (
                    'if .[$o].vrr_enabled == true then "true" '
                    'elif .[$o].vrr_enabled == false then "false" '
                    'else "" end'
                ),
            ): _cp(stdout="false"),
            (
                "jq",
                "-r",
                "--arg",
                "o",
                "DP-4",
                ".[$o].vrr_supported // true",
            ): _cp(stdout="true"),
            (
                "jq",
                "-r",
                "--arg",
                "o",
                "DP-4",
                (
                    'if .[$o].vrr_enabled == true then "true" '
                    'elif .[$o].vrr_enabled == false then "false" '
                    'else "" end'
                ),
            ): _cp(stdout="false"),
        }
        vrr, fake = feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        result = vrr.enable()
        assert result.changed is True
        assert (
            "run",
            ["niri", "msg", "output", "HDMI-A-1", "vrr", "on"],
        ) in fake.calls
        assert (
            "run",
            ["niri", "msg", "output", "DP-4", "vrr", "on"],
        ) in fake.calls

    def test_enable_mixed_valid_and_not_capable(self, feature_builder, niri_session):
        niri_json = json.dumps(
            {
                "HDMI-A-1": {
                    "vrr_supported": True,
                    "vrr_enabled": False,
                    "logical": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                },
                "DP-4": {
                    "vrr_supported": False,
                    "vrr_enabled": False,
                    "logical": {"x": 0, "y": 0, "width": 3440, "height": 1440},
                },
            }
        )
        resolve_map = {"niri": "/usr/bin/niri", "jq": "/usr/bin/jq"}
        run_map = {
            ("niri", "msg", "-j", "outputs"): _cp(stdout=niri_json),
            ("niri", "msg", "output", "HDMI-A-1", "vrr", "on"): _cp(),
        }
        pipe_map = {
            (
                "jq",
                "-r",
                "--arg",
                "o",
                "HDMI-A-1",
                ".[$o].vrr_supported // true",
            ): _cp(stdout="true"),
            (
                "jq",
                "-r",
                "--arg",
                "o",
                "HDMI-A-1",
                (
                    'if .[$o].vrr_enabled == true then "true" '
                    'elif .[$o].vrr_enabled == false then "false" '
                    'else "" end'
                ),
            ): _cp(stdout="false"),
            (
                "jq",
                "-r",
                "--arg",
                "o",
                "DP-4",
                ".[$o].vrr_supported // true",
            ): _cp(stdout="false"),
        }
        vrr, fake = feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map=resolve_map,
            run_map=run_map,
            pipe_map=pipe_map,
        )
        result = vrr.enable()
        assert result.changed is True
        assert (
            "run",
            ["niri", "msg", "output", "HDMI-A-1", "vrr", "on"],
        ) in fake.calls

    def test_env_vrr_outputs_drives_enablement(self, monkeypatch, fake_runner, logger):
        monkeypatch.setattr(
            "gamemode.features.vrr.compositor_is_niri", lambda cfg: True
        )
        from gamemode.config import Config

        cfg = Config(runtime_dir="/tmp", vrr_output_default="DP-9,HDMI-A-1")
        niri_json = json.dumps(
            {
                "DP-9": {
                    "vrr_supported": True,
                    "vrr_enabled": False,
                    "logical": None,
                },
                "HDMI-A-1": {
                    "vrr_supported": True,
                    "vrr_enabled": False,
                    "logical": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                },
            }
        )
        fake_runner.when_resolved("niri", "/usr/bin/niri").when_resolved(
            "jq", "/usr/bin/jq"
        )
        fake_runner.when_run(("niri", "msg", "-j", "outputs"), stdout=niri_json)
        fake_runner.when_run(("niri", "msg", "output", "HDMI-A-1", "vrr", "on"))
        fake_runner.when_pipe(
            ("jq", "-r", "--arg", "o", "HDMI-A-1", ".[$o].vrr_supported // true"),
            stdout="true",
        )
        fake_runner.when_pipe(
            (
                "jq",
                "-r",
                "--arg",
                "o",
                "HDMI-A-1",
                (
                    'if .[$o].vrr_enabled == true then "true" '
                    'elif .[$o].vrr_enabled == false then "false" '
                    'else "" end'
                ),
            ),
            stdout="false",
        )
        vrr = VRR(cfg, fake_runner, logger)
        result = vrr.enable()
        assert result.changed is True
        assert (
            "run",
            ["niri", "msg", "output", "HDMI-A-1", "vrr", "on"],
        ) in fake_runner.calls


class TestPowerProfile:
    def test_skip_when_disabled(self, feature_builder):
        pp, _ = feature_builder(PowerProfile)
        result = pp.enable()
        assert result.skipped is True

    def test_enable_changes_profile(self, feature_builder):
        run_map = {
            ("tuned-adm", "active"): _cp(stdout="Active profile: balanced-bazzite"),
            ("tuned-adm", "profile", "throughput-performance-bazzite"): _cp(),
        }
        pp, fake = feature_builder(
            PowerProfile,
            enable_tuned=True,
            resolve_map=_resolve("tuned-adm"),
            run_map=run_map,
        )
        result = pp.enable()
        assert result.changed is True
        assert (
            "run",
            ["tuned-adm", "profile", "throughput-performance-bazzite"],
        ) in fake.calls

    def test_enable_noop_when_already_game(self, feature_builder):
        run_map = {
            ("tuned-adm", "active"): _cp(
                stdout="Active profile: throughput-performance-bazzite"
            ),
        }
        pp, _ = feature_builder(
            PowerProfile,
            enable_tuned=True,
            resolve_map=_resolve("tuned-adm"),
            run_map=run_map,
        )
        result = pp.enable()
        assert result.changed is False
        assert result.skipped is False

    def test_disable_changes_desktop(self, feature_builder):
        run_map = {
            ("tuned-adm", "active"): _cp(
                stdout="Active profile: throughput-performance-bazzite"
            ),
            ("tuned-adm", "profile", "balanced-bazzite"): _cp(),
        }
        pp, fake = feature_builder(
            PowerProfile,
            enable_tuned=True,
            resolve_map=_resolve("tuned-adm"),
            run_map=run_map,
        )
        result = pp.disable()
        assert result.changed is True
        assert ("run", ["tuned-adm", "profile", "balanced-bazzite"]) in fake.calls


class TestSCXScheduler:
    def test_skip_when_disabled(self, feature_builder):
        scx, _ = feature_builder(SCXScheduler)
        result = scx.enable()
        assert result.skipped is True

    def test_enable_starts_when_none_running(self, feature_builder):
        run_map = {
            ("scxctl", "get"): _cp(stdout="no scx scheduler running"),
            ("scxctl", "start", "-s", "lavd", "-m", "gaming"): _cp(),
        }
        scx, fake = feature_builder(
            SCXScheduler,
            enable_scx=True,
            resolve_map=_resolve("scxctl"),
            run_map=run_map,
        )
        result = scx.enable()
        assert result.changed is True
        assert ("run", ["scxctl", "start", "-s", "lavd", "-m", "gaming"]) in fake.calls

    def test_enable_noop_when_already_loaded(self, feature_builder):
        run_map = {("scxctl", "get"): _cp(stdout="lavd gaming")}
        scx, _ = feature_builder(
            SCXScheduler,
            enable_scx=True,
            resolve_map=_resolve("scxctl"),
            run_map=run_map,
        )
        result = scx.enable()
        assert result.changed is False
        assert result.skipped is False

    def test_enable_switches_scheduler(self, feature_builder):
        run_map = {
            ("scxctl", "get"): _cp(stdout="rustland default"),
            ("scxctl", "start", "-s", "lavd", "-m", "gaming"): _cp(),
        }
        scx, fake = feature_builder(
            SCXScheduler,
            enable_scx=True,
            resolve_map=_resolve("scxctl"),
            run_map=run_map,
        )
        result = scx.enable()
        assert result.changed is True
        assert ("run", ["scxctl", "start", "-s", "lavd", "-m", "gaming"]) in fake.calls

    def test_disable_unloads(self, feature_builder):
        run_map = {
            ("scxctl", "get"): _cp(stdout="lavd gaming"),
            ("scxctl", "stop"): _cp(),
        }
        scx, fake = feature_builder(
            SCXScheduler,
            enable_scx=True,
            resolve_map=_resolve("scxctl"),
            run_map=run_map,
        )
        result = scx.disable()
        assert result.changed is True
        assert ("run", ["scxctl", "stop"]) in fake.calls

    def test_disable_noop_when_none_running(self, feature_builder):
        run_map = {("scxctl", "get"): _cp(stdout="no scx scheduler running")}
        scx, _ = feature_builder(
            SCXScheduler,
            enable_scx=True,
            resolve_map=_resolve("scxctl"),
            run_map=run_map,
        )
        result = scx.disable()
        assert result.changed is False
        assert result.skipped is False


class TestAudioPriority:
    def test_skip_when_disabled(self, feature_builder):
        audio, _ = feature_builder(AudioPriority)
        result = audio.enable()
        assert result.skipped is True

    def test_enable_does_not_mutate_env(self, feature_builder, monkeypatch):
        """Enable must not leak PULSE_LATENCY_MSEC into os.environ; the
        audio env file is the contract."""
        monkeypatch.delenv("PULSE_LATENCY_MSEC", raising=False)
        audio, _ = feature_builder(
            AudioPriority, enable_audio=True, audio_latency="120"
        )
        result = audio.enable()
        assert result.changed is True
        assert "PULSE_LATENCY_MSEC" not in os.environ

    def test_disable_does_not_touch_env(self, feature_builder, monkeypatch):
        """Disable must not pop a user-set PULSE_LATENCY_MSEC."""
        monkeypatch.setenv("PULSE_LATENCY_MSEC", "50")
        audio, _ = feature_builder(AudioPriority, enable_audio=True)
        result = audio.disable()
        assert result.changed is True
        assert os.environ["PULSE_LATENCY_MSEC"] == "50"

    def test_enable_writes_env_file(self, feature_builder):
        audio, _ = feature_builder(AudioPriority, enable_audio=True, audio_latency="80")
        audio.enable()
        content = audio._cfg.audio_env_file.read_text()
        assert "PULSE_LATENCY_MSEC=80" in content

    def test_disable_removes_env_file(self, feature_builder):
        audio, _ = feature_builder(AudioPriority, enable_audio=True)
        audio._cfg.audio_env_file.parent.mkdir(parents=True, exist_ok=True)
        audio._cfg.audio_env_file.write_text("export PULSE_LATENCY_MSEC=50\n")
        audio.disable()
        assert audio._cfg.audio_env_file.exists() is False

    def test_disable_missing_file_is_noop(self, feature_builder):
        audio, _ = feature_builder(AudioPriority, enable_audio=True)
        result = audio.disable()
        assert result.changed is True


class TestScreenInhibit:
    def test_skip_when_disabled(self, feature_builder):
        inh, _ = feature_builder(ScreenInhibit)
        result = inh.enable()
        assert result.skipped is True

    def test_enable_dms_and_screensaver_cookie(self, feature_builder, niri_session):
        resolve_map, run_map, _ = _inhibit_maps()
        inh, _ = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            resolve_map=resolve_map,
            run_map=run_map,
        )
        result = inh.enable()
        assert result.changed is True
        assert "DMS inhibit enabled" in result.detail
        assert "ScreenSaver cookie acquired" in result.detail
        assert inh._screensaver_cookie == 42

    def test_disable_dms_and_releases_screensaver_cookie(
        self, feature_builder, niri_session
    ):
        dbus_path = "/usr/bin/dbus-send"
        resolve_map = {"dms": "/usr/bin/dms", "dbus-send": dbus_path}
        run_map = {
            ("dms", "ipc", "call", "inhibit", "status"): _cp(
                stdout="Idle inhibit reason: gamemode.py"
            ),
            ("dms", "ipc", "call", "inhibit", "disable"): _cp(),
            _dbus_uninhibit_cmd(dbus_path, 42): _cp(),
        }
        inh, fake = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            resolve_map=resolve_map,
            run_map=run_map,
        )
        inh._screensaver_cookie = 42
        result = inh.disable()
        assert result.changed is True
        assert "DMS inhibit disabled" in result.detail
        assert "ScreenSaver cookie released" in result.detail
        expected = list(_dbus_uninhibit_cmd(dbus_path, 42))
        assert expected in [list(c[1]) for c in fake.calls]
        assert inh._screensaver_cookie is None

    def test_enable_screensaver_fallback_when_dms_fails(
        self, feature_builder, niri_session
    ):
        """When DMS inhibit fails, ScreenSaver cookie should still be acquired."""
        resolve_map, run_map, _ = _inhibit_maps(dms_enable_rc=1)
        inh, _ = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            resolve_map=resolve_map,
            run_map=run_map,
        )
        result = inh.enable()
        assert result.changed is True
        assert "DMS inhibit" not in result.detail
        assert "ScreenSaver cookie acquired" in result.detail
        assert inh._screensaver_cookie == 42

    def test_enable_noctalia_caffeine_on_umbriel(
        self, feature_builder, umbriel_session
    ):
        resolve_map, run_map, _ = _inhibit_maps(niri=False)
        resolve_map["noctalia"] = "/usr/bin/noctalia"
        run_map[("noctalia", "msg", "caffeine-enable")] = _cp()
        inh, _ = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            resolve_map=resolve_map,
            run_map=run_map,
        )
        result = inh.enable()
        assert result.changed is True
        assert "Noctalia caffeine enabled" in result.detail

    def test_enable_falls_back_when_noctalia_unavailable(
        self, feature_builder, umbriel_session
    ):
        resolve_map, run_map, _ = _inhibit_maps(niri=False)
        resolve_map["noctalia"] = None
        inh, _ = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            resolve_map=resolve_map,
            run_map=run_map,
        )
        result = inh.enable()
        assert "Noctalia" not in result.detail
        assert "ScreenSaver cookie acquired" in result.detail

    def test_disable_noctalia_caffeine_on_umbriel(
        self, feature_builder, umbriel_session
    ):
        resolve_map, run_map, _ = _inhibit_maps(niri=False)
        resolve_map["noctalia"] = "/usr/bin/noctalia"
        run_map[("noctalia", "msg", "caffeine-disable")] = _cp()
        inh, fake = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            resolve_map=resolve_map,
            run_map=run_map,
        )
        result = inh.disable()
        assert "Noctalia caffeine disabled" in result.detail
        assert ["noctalia", "msg", "caffeine-disable"] in [
            list(c[1]) for c in fake.calls
        ]

    def test_disable_never_touches_noctalia_on_niri(
        self, feature_builder, niri_session
    ):
        resolve_map, run_map, _ = _inhibit_maps()
        inh, fake = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            resolve_map=resolve_map,
            run_map=run_map,
        )
        inh.disable()
        assert not any(c[1][0] == "noctalia" for c in fake.calls)

    def test_enable_error_when_all_inhibit_mechanisms_fail(
        self, feature_builder, niri_session
    ):
        """When both DMS and ScreenSaver fail, enable should return an error."""
        resolve_map, run_map, _ = _inhibit_maps(dms_enable_rc=1, screensaver_rc=1)
        inh, _ = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            resolve_map=resolve_map,
            run_map=run_map,
        )
        result = inh.enable()
        assert result.ok is False
        assert "all inhibit mechanisms failed" in result.detail

    def test_disable_releases_cookie_even_without_dms(self, feature_builder):
        """When not on niri, disable should still release the ScreenSaver cookie."""
        _, run_map, dbus_path = _inhibit_maps(niri=False)
        run_map[_dbus_uninhibit_cmd(dbus_path, 99)] = _cp()
        inh, _ = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            resolve_map={"dbus-send": dbus_path},
            run_map=run_map,
        )
        inh._screensaver_cookie = 99
        result = inh.disable()
        assert result.changed is True
        assert "ScreenSaver cookie released" in result.detail
        assert inh._screensaver_cookie is None

    def test_screensaver_cookie_idempotent(self, feature_builder, niri_session):
        """Acquiring a cookie twice should only send one Inhibit call."""
        resolve_map, run_map, dbus_path = _inhibit_maps(screensaver_cookie="5")
        inh, fake = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            resolve_map=resolve_map,
            run_map=run_map,
        )
        result = inh.enable()
        assert result.changed is True
        assert inh._screensaver_cookie == 5
        result2 = inh.enable()
        assert result2.changed is True
        assert inh._screensaver_cookie == 5
        screensaver_calls = [
            c
            for c in fake.calls
            if c[0] == "capture"
            and c[1][0] == dbus_path
            and "ScreenSaver.Inhibit" in str(c[1])
        ]
        assert len(screensaver_calls) == 1

    def test_disable_no_cookie_releases_gracefully(self, feature_builder):
        """Disable with no cookie should still succeed."""
        inh, _ = feature_builder(ScreenInhibit, enable_inhibit=True)
        result = inh.disable()
        assert result.changed is True
        assert "ScreenSaver cookie released" in result.detail

    def test_screensaver_invalid_cookie_value(self, feature_builder):
        """When ScreenSaver returns a non-integer, enable should fail."""
        resolve_map, run_map, _ = _inhibit_maps(
            dms_enable_rc=1, screensaver_cookie="not_a_number"
        )
        inh, _ = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            resolve_map=resolve_map,
            run_map=run_map,
        )
        result = inh.enable()
        assert result.ok is False
        assert inh._screensaver_cookie is None

    def test_stop_monitor_fires_active_cmd(self, feature_builder, monkeypatch):
        from unittest.mock import MagicMock

        mock_popen = MagicMock()
        mock_popen.return_value.__enter__.return_value.communicate.return_value = (
            b"",
            b"",
        )
        monkeypatch.setattr("subprocess.Popen", mock_popen)
        inh, _ = feature_builder(
            ScreenInhibit,
            enable_inhibit=True,
            enable_idle_monitor=True,
            idle_cmd="test-idle-cmd",
            active_cmd="test-active-cmd",
        )
        inh._start_idle_monitor()
        inh._stop_idle_monitor()
        fire_calls = [c for c in mock_popen.call_args_list if c[1].get("shell") is True]
        assert len(fire_calls) == 1
        assert fire_calls[0][0][0] == "test-active-cmd"


class TestIdleMonitor:
    """Tests for _IdleMonitorThread classification and filtering."""

    def _event_data(self, *events: tuple[int, int, int]) -> bytes:
        """Pack (type, code, value) tuples into evdev binary data."""
        fmt = "llHHi"
        data = b""
        for ev_type, code, value in events:
            data += struct.pack(fmt, 0, 0, ev_type, code, value)
        return data

    def test_meaningful_activity_key_press(self):
        from gamemode.features.idle_monitor import _IdleMonitorThread

        data = self._event_data((1, 30, 1))  # KEY_A press
        assert _IdleMonitorThread._meaningful_activity(data) is True

    def test_meaningful_activity_key_release(self):
        from gamemode.features.idle_monitor import _IdleMonitorThread

        data = self._event_data((1, 30, 0))  # KEY_A release
        assert _IdleMonitorThread._meaningful_activity(data) is False

    def test_meaningful_activity_rel_noise(self):
        from gamemode.features.idle_monitor import _IdleMonitorThread

        data = self._event_data((2, 0, 1))  # REL_X +1 (below threshold)
        assert _IdleMonitorThread._meaningful_activity(data) is False

    def test_meaningful_activity_rel_meaningful(self):
        from gamemode.features.idle_monitor import _IdleMonitorThread

        data = self._event_data((2, 0, 10))  # REL_X +10 (above threshold)
        assert _IdleMonitorThread._meaningful_activity(data) is True

    def test_meaningful_activity_abs(self):
        from gamemode.features.idle_monitor import _IdleMonitorThread

        data = self._event_data((3, 0, 500))  # ABS_X
        assert _IdleMonitorThread._meaningful_activity(data) is True

    def test_meaningful_activity_syn_filtered(self):
        from gamemode.features.idle_monitor import _IdleMonitorThread

        data = self._event_data((0, 0, 0))  # EV_SYN
        assert _IdleMonitorThread._meaningful_activity(data) is False

    def test_meaningful_activity_multiple_events(self):
        from gamemode.features.idle_monitor import _IdleMonitorThread

        data = self._event_data((0, 0, 0), (2, 0, 100), (0, 0, 0))
        assert _IdleMonitorThread._meaningful_activity(data) is True

    def test_classify_via_udevadm_keyboard(self, monkeypatch):
        import subprocess

        from gamemode.input_classifier import classify_input

        def fake_run(*args, **kwargs):
            return subprocess.CompletedProcess(
                [],
                returncode=0,
                stdout="ID_INPUT=1\nID_INPUT_KEYBOARD=1\n",
                stderr="",
            )

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert classify_input("/dev/input/event0") == "kbm"

    def test_classify_via_udevadm_mouse(self, monkeypatch):
        import subprocess

        from gamemode.input_classifier import classify_input

        def fake_run(*args, **kwargs):
            return subprocess.CompletedProcess(
                [],
                returncode=0,
                stdout="ID_INPUT=1\nID_INPUT_MOUSE=1\n",
                stderr="",
            )

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert classify_input("/dev/input/event0") == "kbm"

    def test_classify_via_udevadm_joystick(self, monkeypatch):
        import subprocess

        from gamemode.input_classifier import classify_input

        def fake_run(*args, **kwargs):
            return subprocess.CompletedProcess(
                [],
                returncode=0,
                stdout="ID_INPUT=1\nID_INPUT_JOYSTICK=1\n",
                stderr="",
            )

        monkeypatch.setattr(subprocess, "run", fake_run)
        assert classify_input("/dev/input/event0") is None

    def test_read_bitmap_nonexistent(self):
        from gamemode.input_classifier import _read_bitmap

        assert _read_bitmap("/nonexistent/path") is None

    def _fake_sysfs_device(self, tmp_path, monkeypatch, devname, **bitmaps):
        """Build a fake /sys/class/input tree under tmp_path for *devname*."""
        import subprocess

        from gamemode import input_classifier

        def no_udevadm(*args, **kwargs):
            raise FileNotFoundError

        monkeypatch.setattr(subprocess, "run", no_udevadm)
        monkeypatch.setattr(input_classifier, "_SYS_CLASS_INPUT", str(tmp_path))

        base = tmp_path / devname / "device"
        caps = base / "capabilities"
        caps.mkdir(parents=True)
        for name, content in bitmaps.items():
            (caps / name).write_text(content)
        (base / "properties").write_text(bitmaps.get("properties", ""))
        return input_classifier

    def test_classify_sysfs_mouse(self, monkeypatch, tmp_path):
        input_classifier = self._fake_sysfs_device(
            tmp_path, monkeypatch, "event7", ev="4", rel="1"
        )  # EV_REL; REL_X
        assert input_classifier.classify_input("/dev/input/event7") == "kbm"

    def test_classify_sysfs_joystick_excluded(self, monkeypatch, tmp_path):
        input_classifier = self._fake_sysfs_device(
            tmp_path, monkeypatch, "event7", ev="200000"
        )  # EV_FF bit 21
        assert input_classifier.classify_input("/dev/input/event7") is None

    def test_classify_steam_controller_excluded(self, monkeypatch, tmp_path):
        input_classifier = self._fake_sysfs_device(
            tmp_path, monkeypatch, "event7", ev="4", rel="1"
        )
        (tmp_path / "event7" / "device" / "id").mkdir(parents=True)
        (tmp_path / "event7" / "device" / "id" / "vendor").write_text("28de")
        assert input_classifier.classify_input("/dev/input/event7") is None

    def test_on_ac_missing_supply(self, tmp_path):
        from gamemode.features.idle_monitor import _IdleMonitorThread

        result = _IdleMonitorThread._on_ac()
        # depends on system; just assert it returns a bool
        assert isinstance(result, bool)

    def test_get_timeout_from_config(self, tmp_path_cfg, fake_runner):
        from gamemode.features.idle_monitor import _IdleMonitorThread

        cfg = _cfg(runtime_dir=str(tmp_path_cfg.runtime_dir), idle_timeout=120)
        thread = _IdleMonitorThread(
            cfg, logging.getLogger(), threading.Event(), fake_runner
        )
        assert thread._get_timeout() == 120

    def test_get_timeout_zero_when_no_dms_settings(self, tmp_path, fake_runner):
        from gamemode.features.idle_monitor import _IdleMonitorThread

        cfg = _cfg(runtime_dir=str(tmp_path), idle_timeout=0)
        thread = _IdleMonitorThread(
            cfg, logging.getLogger(), threading.Event(), fake_runner
        )
        assert thread._get_timeout() == 0


class TestSteamWrapperPath:
    def test_returns_none_when_disabled(self, tmp_path, logger):
        cfg = _cfg(runtime_dir=str(tmp_path))
        result = steam_wrapper_factory(cfg, Runner(logger), logger)
        assert result is None

    def test_returns_wrapper_when_executable(self, tmp_path, logger):
        cfg = _cfg(
            runtime_dir=str(tmp_path),
            enable_steam=True,
            steam_script=str(tmp_path / "steam-env-base.sh"),
        )
        script = tmp_path / "steam-env-base.sh"
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
        wrapper = steam_wrapper_factory(cfg, Runner(logger), logger)
        assert wrapper is not None
        assert wrapper(["mygame"]) == [str(script), "mygame"]

    def test_returns_none_when_script_missing(self, tmp_path, logger):
        """When steam_script is missing, wrapper returns the command unchanged."""
        cfg = _cfg(
            runtime_dir=str(tmp_path),
            enable_steam=True,
            steam_script=str(tmp_path / "nonexistent.sh"),
        )
        wrapper = steam_wrapper_factory(cfg, Runner(logger), logger)
        assert wrapper is not None
        assert wrapper(["mygame"]) == ["mygame"]


class TestInhibitWrapperFactory:
    def test_returns_none_when_disabled(self, tmp_path, logger):
        """inhibit_wrapper_factory returns None when sleep inhibit is disabled."""
        cfg = _cfg(
            runtime_dir=str(tmp_path),
            enable_inhibit=True,
            enable_sleep_inhibit=False,
        )
        result = inhibit_wrapper_factory(cfg, Runner(logger), logger)
        assert result is None

    def test_returns_none_when_systemd_inhibit_missing(self, tmp_path, logger):
        """inhibit_wrapper_factory returns None when systemd-inhibit is not found."""
        cfg = _cfg(runtime_dir=str(tmp_path), enable_sleep_inhibit=True)
        r = FakeRunner(logger)
        result = inhibit_wrapper_factory(cfg, r, logger)
        assert result is None

    def test_returns_wrapper_when_enabled(self, tmp_path, logger):
        """inhibit_wrapper_factory returns a wrapper when enabled and systemd-inhibit exists."""
        cfg = _cfg(runtime_dir=str(tmp_path), enable_sleep_inhibit=True)
        r = FakeRunner(logger)
        r.when_resolved("systemd-inhibit", "/usr/bin/systemd-inhibit")
        wrapper = inhibit_wrapper_factory(cfg, r, logger)
        assert wrapper is not None
        result = wrapper(["mygame"])
        assert result[0] == "/usr/bin/systemd-inhibit"
        assert "--what=idle:sleep" in result


class TestSystemdRunWrapper:
    def test_wrap_argv_disabled(self, tmp_path, logger):
        """systemd_run_wrapper_factory returns None when disabled."""
        cfg = _cfg(runtime_dir=str(tmp_path), enable_systemd_run=False)
        r = Runner(logger)
        assert systemd_run_wrapper_factory(cfg, r, logger) is None

    def test_wrap_argv_systemd_run_missing(self, tmp_path, logger):
        """Factory returns None when systemd-run is not found."""
        cfg = _cfg(runtime_dir=str(tmp_path), enable_systemd_run=True)
        r = FakeRunner(logger)
        assert systemd_run_wrapper_factory(cfg, r, logger) is None

    def test_wrap_argv_success(self, tmp_path, logger):
        """Factory wraps with systemd-run when available."""
        cfg = _cfg(
            runtime_dir=str(tmp_path),
            enable_systemd_run=True,
            systemd_run_args=["--user", "--scope"],
        )
        r = FakeRunner(logger)
        r.when_resolved("systemd-run", "/usr/bin/systemd-run")
        wrap = systemd_run_wrapper_factory(cfg, r, logger)
        assert wrap is not None
        result = wrap(["mygame"])
        assert result[0] == "systemd-run"
        assert "--user" in result
        assert "mygame" in result

    def test_wrap_argv_empty_args(self, tmp_path, logger):
        """Factory returns None when systemd_run_args is empty."""
        cfg = _cfg(
            runtime_dir=str(tmp_path),
            enable_systemd_run=True,
            systemd_run_args=[],
        )
        r = FakeRunner(logger)
        r.when_resolved("systemd-run", "/usr/bin/systemd-run")
        assert systemd_run_wrapper_factory(cfg, r, logger) is None


class TestWrapperFactories:
    def test_registry_contains_expected_keys(self):
        """WRAPPER_FACTORIES should contain steam, inhibit, and systemd_run."""
        assert "steam" in WRAPPER_FACTORIES
        assert "inhibit" in WRAPPER_FACTORIES
        assert "systemd_run" in WRAPPER_FACTORIES


UMBRIEL_OUTPUTS_TEXT = """HDMI-A-2 "LG Electronics LG TV SSCR2 0x01010101 (HDMI-A-2)"
  Enabled: yes
  Power: on
DP-4 "Dell Inc. AW3426DW 4JSLXH4 (DP-4)"
  Enabled: no
"""


class TestEnabledOutputsParser:
    """`umbriel outputs` text parsing (umbriel has no JSON mode)."""

    def test_extracts_enabled_blocks_only(self):
        text = 'A "x"\n  Enabled: yes\nB "y"\n  Enabled: no\nC "z"\n'
        assert _enabled_outputs(text) == ["A"]

    def test_multiple_and_trailing_block(self):
        text = 'DP-4 "d"\n  Enabled: yes\nHDMI-A-1 "u"\n  Enabled: yes\n'
        assert _enabled_outputs(text) == ["DP-4", "HDMI-A-1"]

    def test_empty_text(self):
        assert _enabled_outputs("") == []


class TestVRRUmbriel:
    """VRR on umbriel: runtime `config set/unset` overrides (host-verified).

    Facts baked in from the 2026-07 survey: policies are
    disabled|always|fullscreen|fullscreen_any; values must be quoted TOML;
    `config get` rc=1 means no section/override (effective default disabled);
    overrides last until the compositor exits.
    """

    @pytest.fixture(autouse=True)
    def _umbriel_backend(self, monkeypatch):
        monkeypatch.setattr(
            "gamemode.features.vrr.compositor_is_niri", lambda cfg: False
        )
        monkeypatch.setattr(
            "gamemode.features.vrr.compositor_is_umbriel", lambda cfg: True
        )

    def _feature(self, feature_builder, run_map=None, **overrides):
        runs = {("umbriel", "outputs"): _cp(stdout=UMBRIEL_OUTPUTS_TEXT)}
        runs.update(run_map or {})
        return feature_builder(
            VRR,
            enable_vrr=True,
            resolve_map={"umbriel": "/usr/bin/umbriel"},
            run_map=runs,
            **overrides,
        )

    def test_enable_sets_always_on_enabled_outputs(self, feature_builder):
        vrr, r = self._feature(feature_builder)
        result = vrr.enable()
        assert result.changed is True
        assert (
            "run",
            ["umbriel", "config", "set", "output.HDMI-A-2.vrr", '"always"'],
        ) in r.calls

    def test_disable_sets_disabled(self, feature_builder):
        vrr, r = self._feature(
            feature_builder,
            run_map={
                ("umbriel", "config", "get", "output.HDMI-A-2.vrr"): _cp(
                    stdout="always"
                )
            },
        )
        result = vrr.disable()
        assert result.changed is True
        assert (
            "run",
            ["umbriel", "config", "set", "output.HDMI-A-2.vrr", '"disabled"'],
        ) in r.calls

    def test_noop_when_policy_already_desired(self, feature_builder):
        vrr, r = self._feature(
            feature_builder,
            run_map={
                ("umbriel", "config", "get", "output.HDMI-A-2.vrr"): _cp(
                    stdout="always"
                )
            },
        )
        result = vrr.enable()
        assert result.changed is False
        assert not any("set" in call[1] for call in r.calls)

    def test_session_override_restores_prior_policies(self, feature_builder):
        text = 'HDMI-A-2 "lg"\n  Enabled: yes\nHDMI-A-1 "ugreen"\n  Enabled: yes\n'
        vrr, r = self._feature(
            feature_builder,
            run_map={
                ("umbriel", "outputs"): _cp(stdout=text),
                ("umbriel", "config", "get", "output.HDMI-A-1.vrr"): _cp(
                    stdout="fullscreen"
                ),
                ("umbriel", "config", "get", "output.HDMI-A-2.vrr"): _cp(
                    stderr="error: unknown config key: output.HDMI-A-2.vrr", rc=1
                ),
            },
        )
        result, prior = vrr.session_override()
        assert result.changed is True
        assert prior == {"HDMI-A-1": "fullscreen", "HDMI-A-2": ""}
        # Model the overrides taking effect before restoring.
        r.when_run(("umbriel", "config", "get", "output.HDMI-A-1.vrr"), stdout="always")
        r.when_run(("umbriel", "config", "get", "output.HDMI-A-2.vrr"), stdout="always")
        restore = vrr.restore(prior)
        assert restore.changed is True
        assert (
            "run",
            ["umbriel", "config", "set", "output.HDMI-A-1.vrr", '"fullscreen"'],
        ) in r.calls
        # HDMI-A-2 got an override during the session, so restore must unset it.
        assert (
            "run",
            ["umbriel", "config", "unset", "output.HDMI-A-2.vrr"],
        ) in r.calls

    def test_vrr_outputs_narrows_to_enabled_only(self, feature_builder):
        vrr, _ = self._feature(feature_builder, vrr_output_default="DP-4")
        result = vrr.enable()
        assert result.skipped is True
        assert "no enabled output" in result.detail

    def test_skip_when_no_supported_compositor(self, feature_builder, monkeypatch):
        monkeypatch.setattr(
            "gamemode.features.vrr.compositor_is_niri", lambda cfg: False
        )
        monkeypatch.setattr(
            "gamemode.features.vrr.compositor_is_umbriel", lambda cfg: False
        )
        vrr, _ = self._feature(feature_builder)
        result = vrr.enable()
        assert result.skipped is True
