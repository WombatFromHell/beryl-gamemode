"""VRR (Virtual Refresh Rate) feature."""

from __future__ import annotations

import json
import logging

from gamemode.compositor import compositor_is_niri, compositor_is_umbriel
from gamemode.config import Config
from gamemode.feature import (
    FeatureResult,
    _BaseFeature,
)
from gamemode.runner import Runner


def _enabled_outputs(text: str) -> list[str]:
    """Connector names marked 'Enabled: yes' in `umbriel outputs` text.

    umbriel has no JSON mode for outputs, so this parses the human listing:
    a block starts at a non-indented line (first word = connector name) and
    carries an indented 'Enabled: yes/no' field.
    """
    enabled: list[str] = []
    name: str | None = None
    on = False
    for line in text.splitlines():
        if line and not line[0].isspace():
            if name is not None and on:
                enabled.append(name)
            name, on = line.split(maxsplit=1)[0], False
        elif line.strip().startswith("Enabled:"):
            on = line.split(":", 1)[1].strip().lower() == "yes"
    if name is not None and on:
        enabled.append(name)
    return enabled


class VRR(_BaseFeature):
    _JQ_VRR_SUPPORTED = ".[$o].vrr_supported // true"
    _JQ_VRR_ENABLED = 'if .[$o].vrr_enabled == true then "true" elif .[$o].vrr_enabled == false then "false" else "" end'

    def __init__(self, config: Config, runner: Runner, log: logging.Logger) -> None:
        super().__init__(config, runner, log)
        # No feature label: a missing binary is reported by validate_deps
        # (registry-gated), not at construction — umbriel hosts lack niri.
        self._niri_cmd = self._run.make_checked_runner("niri", "")
        self._umbriel_cmd = self._run.make_checked_runner("umbriel", "")
        # Set by _ready_targets on every entry point; None = unsupported host.
        self._backend: str | None = None

    @property
    def _feature_enabled(self) -> bool:
        return self._cfg.enable_vrr

    def _outputs_json(self) -> dict | None:
        capture = self._run.capture(["niri", "msg", "-j", "outputs"])
        if capture.returncode != 0 or not capture.stdout:
            return None
        try:
            return json.loads(capture.stdout)
        except json.JSONDecodeError:
            return None

    def _targets(self) -> list[str]:
        """Outputs VRR may touch: connected AND enabled, narrowed to VRR_OUTPUTS when set.

        ponytail: one niri capture per call; no cross enable/disable cache.
        """
        outputs = self._outputs_json()
        if outputs is None:
            return []
        candidates = [
            name.strip()
            for name in self._cfg.vrr_output_default.split(",")
            if name.strip()
        ]
        names = candidates or outputs
        return [
            name
            for name in names
            if (info := outputs.get(name)) and info.get("logical") is not None
        ]

    def _aggregate(self, results: list[FeatureResult]) -> FeatureResult:
        errors = [r for r in results if not r.ok]
        if errors:
            return FeatureResult.error("; ".join(r.detail for r in errors))
        changed = [r for r in results if r.changed]
        if changed:
            return FeatureResult.did_change("; ".join(r.detail for r in changed))
        if all(r.skipped for r in results):
            return FeatureResult.skip("; ".join(r.detail for r in results if r.skipped))
        return FeatureResult.noop()

    def _jq_query(self, jq_expr: str, output: str) -> str | None:
        """Run *jq_expr* against the niri outputs map with `$o` bound to *output*."""
        if not self._run.require("jq", "VRR"):
            return None
        data_result = self._run.capture(["niri", "msg", "-j", "outputs"])
        if data_result.returncode != 0:
            return None
        jq_argv = ["jq", "-r", "--arg", "o", output, jq_expr]
        jq_result = self._run.pipe(jq_argv, data_result.stdout)
        if jq_result.returncode != 0:
            return None
        return jq_result.stdout.strip()

    def _is_capable(self, output: str) -> bool:
        return self._jq_query(self._JQ_VRR_SUPPORTED, output) == "true"

    def _current(self, output: str) -> str:
        enabled = self._jq_query(self._JQ_VRR_ENABLED, output)
        if enabled is None:
            return ""
        return {"true": "on", "false": "off"}.get(enabled, "")

    def _set(self, output: str, state: str) -> bool:
        if not self._niri_cmd.is_available:
            return False
        return self._niri_cmd.run_ok(["niri", "msg", "output", output, "vrr", state])

    # -- umbriel backend ---------------------------------------------------
    # No capability query exists (`umbriel outputs` is text-only), so every
    # enabled output is a target and umbriel applies or ignores per display.
    # Policies: disabled|always|fullscreen|fullscreen_any; runtime overrides
    # via `config set/unset` last until the compositor exits.

    def _umbriel_targets(self) -> list[str]:
        capture = self._run.capture(["umbriel", "outputs"])
        if capture.returncode != 0 or not capture.stdout:
            return []
        enabled = _enabled_outputs(capture.stdout)
        chosen = [
            name.strip()
            for name in self._cfg.vrr_output_default.split(",")
            if name.strip()
        ]
        return [name for name in chosen if name in enabled] if chosen else enabled

    def _umbriel_current(self, output: str) -> str:
        """Effective vrr policy; "" means no section/override (default disabled)."""
        result = self._run.capture(["umbriel", "config", "get", f"output.{output}.vrr"])
        return result.stdout.strip() if result.returncode == 0 else ""

    def _umbriel_set(self, output: str, policy: str) -> bool:
        if not self._umbriel_cmd.is_available:
            return False
        # json.dumps yields the quoted TOML string literal umbriel requires.
        return self._umbriel_cmd.run_ok(
            ["umbriel", "config", "set", f"output.{output}.vrr", json.dumps(policy)]
        )

    def _umbriel_toggle(self, output: str, policy: str) -> FeatureResult:
        current = self._umbriel_current(output)
        if (current or "disabled") == policy:
            return FeatureResult.noop()
        if self._umbriel_set(output, policy):
            return FeatureResult.did_change(
                f"{current or 'disabled'} → {policy} on {output}"
            )
        return FeatureResult.error("toggle failed")

    def _umbriel_restore(self, output: str, policy: str) -> FeatureResult:
        current = self._umbriel_current(output)
        if (current or "disabled") == (policy or "disabled"):
            return FeatureResult.noop()
        if policy == "":
            # No override was in effect before: drop ours so file/default applies.
            ok = self._umbriel_cmd.run_ok(
                ["umbriel", "config", "unset", f"output.{output}.vrr"]
            )
            detail = f"{current} → disabled (default) on {output}"
        else:
            ok = self._umbriel_set(output, policy)
            detail = f"{current or 'disabled'} → {policy} on {output}"
        return (
            FeatureResult.did_change(detail)
            if ok
            else FeatureResult.error("restore failed")
        )

    def _apply(self, desired: str, targets: list[str]) -> FeatureResult:
        return self._aggregate(
            [self._vrr_toggle(output, desired) for output in targets]
        )

    def _ready_targets(self) -> tuple[list[str], str | None]:
        """Outputs this feature may touch, plus the reason it may not."""
        if compositor_is_niri(self._cfg):
            self._backend = "niri"
            targets = self._targets()
            return (targets, None) if targets else ([], "no connected+enabled output")
        self._backend = "umbriel" if compositor_is_umbriel(self._cfg) else None
        if self._backend is None:
            return [], "no supported compositor (niri or umbriel)"
        targets = self._umbriel_targets()
        return (targets, None) if targets else ([], "no enabled output")

    def _toggle(self, desired: str) -> FeatureResult:
        targets, skip = self._ready_targets()
        if skip:
            return FeatureResult.skip(skip)
        return self._apply(desired, targets)

    def _do_enable(self) -> FeatureResult:
        return self._toggle("on")

    def _do_disable(self) -> FeatureResult:
        return self._toggle("off")

    def session_override(self) -> tuple[FeatureResult, dict[str, str]]:
        """Apply this invocation's ENABLE_VRR over a held session, and report what to restore.

        Not gated by `_feature_enabled`: ENABLE_VRR is the desired state here, not
        an on/off switch for the feature, so a wrapper can turn VRR off for its
        child while an `on` session holds the state.
        """
        targets, skip = self._ready_targets()
        if skip:
            return FeatureResult.skip(skip), {}
        if self._backend == "umbriel":
            # "" entries are kept: restore must unset overrides we created.
            prior = {output: self._umbriel_current(output) for output in targets}
        else:
            prior = {
                output: current
                for output in targets
                if (current := self._current(output))
            }
        desired = "on" if self._cfg.enable_vrr else "off"
        return self._apply(desired, targets), prior

    def restore(self, prior: dict[str, str]) -> FeatureResult:
        """Put the pre-session VRR value back on each output the session touched."""
        if not prior:
            return FeatureResult.noop()
        if self._backend == "umbriel":
            return self._aggregate(
                [
                    self._umbriel_restore(output, policy)
                    for output, policy in prior.items()
                ]
            )
        return self._aggregate(
            [self._vrr_toggle(output, desired) for output, desired in prior.items()]
        )

    def _vrr_toggle(self, output: str, desired: str) -> FeatureResult:
        if self._backend == "umbriel":
            return self._umbriel_toggle(
                output, {"on": "always", "off": "disabled"}[desired]
            )
        current = self._current(output)
        if current == "":
            return FeatureResult.skip(f"output '{output}' not found")
        if not self._is_capable(output):
            return FeatureResult.skip(f"output '{output}' not VRR-capable")
        if current == desired:
            return FeatureResult.noop()
        ok = self._set(output, desired)
        if ok:
            return FeatureResult.did_change(f"{current} → {desired} on {output}")
        return FeatureResult.error("toggle failed")
