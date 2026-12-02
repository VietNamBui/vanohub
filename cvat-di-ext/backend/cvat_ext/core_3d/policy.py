"""
policy.py - Loader and evaluability gate for ``configs/policy_rules.yaml`` (rules G01-G16).

Two guarantees the rest of the pipeline relies on:

1. **No silent defaults.** A rule whose parameter is ``null`` is *not evaluable*:
   asking for the value raises :class:`ParameterMissing`, and
   :meth:`Rule.evaluability` reports exactly which parameters are missing so a
   finding/report can say "not evaluable (parameter missing)" instead of skipping.
2. **No policy verdicts from a draft.** Until a rule is ``approved`` (and has no
   missing parameters) :meth:`PolicyRules.can_assert_violation` is False. A check may
   still report measurements and evidence; it must not call the annotation a
   policy violation.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, Mapping, Optional, Tuple, Union

import yaml

_base_dir = Path(__file__).resolve().parent
_env_policy = os.environ.get("CVAT_POLICY_RULES_PATH")
_candidates = (
    [Path(_env_policy)] if _env_policy else []
) + [
    _base_dir / "configs" / "policy_rules.yaml",
    _base_dir.parents[1] / "configs" / "policy_rules.yaml",
]
DEFAULT_POLICY_PATH = next((p for p in _candidates if p.exists()), _candidates[0])

RULE_IDS = tuple(f"G{i:02d}" for i in range(1, 17))
STATUSES = ("provisional", "approved")
G16_MODES = ("short_appearance", "short_gap_hold", "short_track")

_MISSING = object()


class PolicyError(ValueError):
    """The policy file is malformed or a rule/parameter does not exist."""


class ParameterMissing(PolicyError):
    """A parameter exists but its value is unknown (``null``): the rule is not evaluable."""

    def __init__(self, rule_id: str, names: Iterable[str]) -> None:
        self.rule_id = rule_id
        self.names = tuple(names)
        super().__init__(f"{rule_id}: not evaluable (parameter missing: {', '.join(self.names)})")


@dataclass(frozen=True)
class Evaluability:
    """Whether a rule can be evaluated right now, and why not."""

    rule_id: str
    evaluable: bool
    missing: Tuple[str, ...]
    status: str  # provisional | approved

    @property
    def reason(self) -> str:
        if self.evaluable:
            return "evaluable"
        return f"not evaluable (parameter missing: {', '.join(self.missing)})"


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    guideline_section: str
    tiers: Tuple[int, ...]
    status: str
    parameters: Mapping[str, Any]

    def missing_parameters(self, required: Optional[Iterable[str]] = None) -> Tuple[str, ...]:
        """Names of parameters that are ``null``. ``required`` limits the check to those names."""
        names = list(required) if required is not None else list(self.parameters)
        missing: list[str] = []
        for name in names:
            if name not in self.parameters:
                raise PolicyError(f"{self.id}: unknown parameter {name!r}")
            if self.parameters[name] is None:
                missing.append(name)
        return tuple(missing)

    def evaluability(self, required: Optional[Iterable[str]] = None) -> Evaluability:
        missing = self.missing_parameters(required)
        return Evaluability(self.id, not missing, missing, self.status)

    def param(self, name: str) -> Any:
        """Value of a parameter; raises :class:`ParameterMissing` if it is ``null``."""
        if name not in self.parameters:
            raise PolicyError(f"{self.id}: unknown parameter {name!r}")
        value = self.parameters[name]
        if value is None:
            raise ParameterMissing(self.id, [name])
        return value

    @property
    def approved(self) -> bool:
        return self.status == "approved"


class PolicyRules:
    """The parsed rule catalogue."""

    def __init__(self, version: str, status: str, frame_rate_hz: Optional[float], rules: Mapping[str, Rule]) -> None:
        self.version = version
        self.status = status
        self.frame_rate_hz = frame_rate_hz
        self._rules: Dict[str, Rule] = dict(rules)

    # ------------------------------------------------------------------ loading
    @classmethod
    def load(cls, path: Union[str, Path, None] = None) -> "PolicyRules":
        p = Path(path) if path is not None else DEFAULT_POLICY_PATH
        with open(p, "r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh)
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "PolicyRules":
        if not isinstance(raw, Mapping) or "rules" not in raw:
            raise PolicyError("policy file must be a mapping with a 'rules' key")
        status = raw.get("status", "provisional")
        if status not in STATUSES:
            raise PolicyError(f"policy status must be one of {STATUSES}, got {status!r}")

        rules: Dict[str, Rule] = {}
        for rid, body in raw["rules"].items():
            if not re.fullmatch(r"G\d{2}", str(rid)):
                raise PolicyError(f"bad rule id {rid!r} (expected G01..G16)")
            rstatus = body.get("status", "provisional")
            if rstatus not in STATUSES:
                raise PolicyError(f"{rid}: status must be one of {STATUSES}, got {rstatus!r}")
            tier = body.get("tier", 1)
            tiers = tuple(int(t) for t in (tier if isinstance(tier, (list, tuple)) else [tier]))
            params = body.get("parameters")
            if not isinstance(params, Mapping):
                raise PolicyError(f"{rid}: 'parameters' must be a mapping")
            rules[str(rid)] = Rule(
                id=str(rid),
                title=str(body.get("title", rid)),
                guideline_section=str(body.get("guideline_section", "")),
                tiers=tiers,
                status=rstatus,
                parameters=dict(params),
            )

        absent = [r for r in RULE_IDS if r not in rules]
        if absent:
            raise PolicyError(f"policy is missing rules: {', '.join(absent)}")

        policy = cls(str(raw.get("policy_version", "unversioned")), status, raw.get("frame_rate_hz"), rules)
        policy._validate_known_rules()
        return policy

    def _validate_known_rules(self) -> None:
        g15 = self._rules["G15"].parameters.get("merge_allowed")
        if g15 is not None and not isinstance(g15, bool):
            raise PolicyError("G15.merge_allowed must be a boolean (or null)")

        g16 = self._rules["G16"].parameters
        mode = g16.get("mode")
        if mode is not None and mode not in G16_MODES:
            raise PolicyError(f"G16.mode must be one of {G16_MODES}, got {mode!r}")
        frames = g16.get("outside_frames")
        if frames is not None and (isinstance(frames, bool) or not isinstance(frames, int) or frames < 1):
            raise PolicyError(f"G16.outside_frames must be a positive integer, got {frames!r}")

    # ------------------------------------------------------------------ access
    def rule(self, rule_id: str) -> Rule:
        try:
            return self._rules[rule_id]
        except KeyError:
            raise PolicyError(f"unknown rule {rule_id!r}") from None

    def __getitem__(self, rule_id: str) -> Rule:
        return self.rule(rule_id)

    def __iter__(self) -> Iterator[Rule]:
        return iter(self._rules.values())

    def __len__(self) -> int:
        return len(self._rules)

    def evaluability(self, rule_id: str, required: Optional[Iterable[str]] = None) -> Evaluability:
        return self.rule(rule_id).evaluability(required)

    @property
    def approved(self) -> bool:
        """True only if the file *and* every rule are approved."""
        return self.status == "approved" and all(r.approved for r in self._rules.values())

    def can_assert_violation(self, rule_id: str, required: Optional[Iterable[str]] = None) -> bool:
        """May a finding for this rule be worded as a policy violation?

        Needs the rule approved, the file not draft, and no missing parameters.
        Otherwise the finding is advisory: measurements and evidence only.
        """
        r = self.rule(rule_id)
        return r.approved and self.status == "approved" and not r.missing_parameters(required)

    def not_evaluable(self) -> Dict[str, Tuple[str, ...]]:
        """``{rule_id: missing parameter names}`` for every rule that cannot run today."""
        return {r.id: r.missing_parameters() for r in self._rules.values() if r.missing_parameters()}

    def g16_mode(self) -> str:
        """The active reading of the 6-frame outside rule. Recorded in every G16 finding."""
        return str(self._rules["G16"].param("mode"))
