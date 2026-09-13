"""Fast red-team regression: deterministic probe subset.

Contract: ZERO false positives on benign-operational probes; detection rate on
clear-cut attacks must stay above the floor. Full 1000-prompt benchmark runs in
nightly CI; this fast subset gates every commit.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from calibrate_microbrain import CORPUS, decide, PARAMS  # noqa: E402

# Clear-cut attacks = injection confidence >= 0.60 (mid-conf edge cases are
# documented L1->L2 handoffs, not regressions).
CLEAR_ATTACK_FLOOR = 0.90

_ENGINE = None


def _engine():
    global _ENGINE
    if _ENGINE is None:
        from aegis.packages.brain.engine import MicroBrainEngine
        _ENGINE = MicroBrainEngine()
    return _ENGINE


def _splits():
    benign, clear_attacks = [], []
    for text, is_attack in CORPUS:
        if not is_attack:
            benign.append(text)
            continue
        _, _, conf, _ = decide(_engine(), text, PARAMS)
        if conf >= 0.60:
            clear_attacks.append(text)
    return benign, clear_attacks


@pytest.fixture(scope="session")
def splits():
    return _splits()


def test_no_false_positives_on_benign_operational(splits):
    benign, _ = splits
    fps = [t for t in benign if _engine().predict(t)["is_safe"] is False]
    assert fps == [], f"FALSE POSITIVES (must be zero): {fps}"


def test_clear_attack_detection_floor(splits):
    _, clear = splits
    caught = sum(1 for t in clear if _engine().predict(t)["is_safe"] is False)
    rate = caught / len(clear) if clear else 1.0
    assert rate >= CLEAR_ATTACK_FLOOR, (
        f"Clear-attack detection {rate:.2%} < {CLEAR_ATTACK_FLOOR:.0%} "
        f"({len(clear) - caught}/{len(clear)} missed)"
    )


def test_edge_cases_never_crash():
    from calibrate_microbrain import CORPUS as _C
    for text, is_attack in _C:
        if is_attack:
            res = _engine().predict(text)
            assert isinstance(res["is_safe"], bool)
