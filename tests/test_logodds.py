"""Log-odds scoring (src/collimator/logodds.py, model.predict_logit, bundle.Ensemble.predict_logit)."""
from pathlib import Path

import numpy as np
import pytest

from collimator import bundle, logodds


def test_mean_formula_matches_mean_probability_and_survives_saturation():
    rng = np.random.default_rng(0)
    z = rng.normal(0, 4, (5, 1000))
    want = logodds.logit(logodds.expit(z).mean(axis=0))
    assert np.allclose(logodds.mean_probability_logit(z), want, atol=1e-9)
    big = np.array([[40.0], [45.0], [50.0]])  # every probability is 1.0 even in float64
    got = logodds.mean_probability_logit(big)[0]
    assert np.isfinite(got) and 40.0 < got < 42.0  # dominated by the least confident member
    assert logodds.mean_probability_logit(big + 1)[0] > got  # and still ordered


def test_median_matches_the_probability_median():
    rng = np.random.default_rng(1)
    for k in (3, 4):
        z = rng.normal(0, 3, (k, 500))
        want = logodds.logit(np.median(logodds.expit(z), axis=0))
        assert np.allclose(logodds.combine(z, "median"), want, atol=1e-9)


def test_unknown_aggregation_is_refused():
    with pytest.raises(ValueError):
        logodds.combine([np.zeros(3)], "max")


_SHIPPED = Path.home() / ".local/share/atomdrift/scan/models/azoth/filetypes/zip"


@pytest.mark.skipif(not (_SHIPPED / "models").is_dir(), reason="no installed bundle")
def test_shipped_ensemble_logits_reproduce_its_probabilities():
    ens = bundle.Ensemble.load_bundle(_SHIPPED.resolve())
    n = ens.primary._original_features or 2901
    rng = np.random.default_rng(0)
    X = (rng.random((500, n)) < 0.02).astype(np.float32) * rng.random((500, n)).astype(np.float32) * 50
    z = ens.predict_logit(X)
    p = ens.predict_proba(X)
    assert z.dtype == np.float64
    assert np.abs(logodds.expit(z) - p).max() < 2e-7
