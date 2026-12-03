"""Restore the extraction settings saved with a trained model."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path

from . import features
from .autocollie_selection import replay_feature_env


def route_feature_settings(overrides: dict[str, str]) -> dict[str, str]:
    """Use the current job's resources with the fitted feature settings."""
    return {
        key: value for key, value in overrides.items()
        if not key.startswith(("COLLIMATOR_MEM_", "COLLIMATOR_FIT_"))
    }


@contextmanager
def temporary_feature_env(overrides: dict[str, str]):
    overrides = route_feature_settings(overrides)
    previous = {key: os.environ.get(key) for key in overrides}
    try:
        os.environ.update(overrides)
        features.feature_config_from_env.cache_clear()
        features.allowed_features.cache_clear()
        features.allowed_features()
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        features.feature_config_from_env.cache_clear()
        features.allowed_features.cache_clear()


def scoring_feature_env(route_dir: Path, spec: features.FeatureSpec) -> dict[str, str]:
    """Read the artifact's settings, inferring declared families in older layouts."""
    names = set(spec.feature_names)
    prefixes = {name.partition(":")[0] for name in names}
    attack_counts = {"agg:attack_bigram_count", "agg:attack_trigram_count", "agg:mbc_bigram_count"}
    inferred = {
        "COLLIMATOR_ATTACK_FEATURES": bool(names & (attack_counts | {
            "agg:attack_technique_count", "agg:attack_tactic_count",
            "agg:mbc_behavior_count", "agg:has_attack_and_objective",
        })),
        "COLLIMATOR_ATTACK_NGRAMS": bool(names & attack_counts),
        "COLLIMATOR_ATTACK_CODE_NGRAMS": bool(prefixes & {"atkbi", "atktri", "mbcbi", "mbctri"}),
        "COLLIMATOR_CRIT_CATEGORY_NGRAMS": bool(prefixes & {"crit", "critbi", "crittri"}),
        "COLLIMATOR_TIERED_CRIT_BIGRAMS": "tierbi" in prefixes,
        "COLLIMATOR_TIERED_CRIT_TRIGRAMS": "tiertri" in prefixes,
        "COLLIMATOR_TIERED_CRIT_QUADGRAMS": "tierquad" in prefixes,
    }
    env = {key: "1" if enabled else "0" for key, enabled in inferred.items()}
    recipe = route_dir / "training_config.json"
    if not recipe.is_file():
        recipe = route_dir / "training_provenance.json"
    if recipe.is_file():
        env.update(route_feature_settings(replay_feature_env(json.loads(recipe.read_text()))))
    # The exported specification already includes the training-time column mask.
    env["COLLIMATOR_ALLOWED_FEATURES_FILE"] = ""
    return env
