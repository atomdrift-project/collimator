"""Versions of collimator's own computations, for cache keys.

A cache key names what a cached result was computed from: its data by content
(the database snapshot, a feature spec, model files) and collimator's code by
these numbers. Editing a source file does not invalidate anything by itself.

Bump a stage when a change alters what it computes from the same inputs: a
feature's value, which rows a pass lists, a fit, a score. Leave it when the
change cannot alter an output (a refactor, a speed-up, logging), so every cache
survives it. When unsure, bump: a needless bump costs one recomputation; a
missed one serves stale results.

Library versions (numpy, lightgbm, …) and scan's feature ABI are versions too and
are keyed as such (cache_identity.code_revision). A scan change that alters
features without moving its ABI needs FEATURES bumped here.

PIPELINE_VERSION (repository root) is the same idea for nightly resume receipts.
"""

# Which rows a corpus pass lists and what it reads of them (data.py, filegroups.py).
CORPUS = 1

# Extracted features and vocabularies: features.py, keywords.py, vocabulary.py,
# combinations.py and rust/combinations, matrix_store.py, allowlist.py, and the
# rows scan's extractor (rust/extract-rows) returns.
FEATURES = 1

# Fits, export and inference: train.py, model.py, fit_resources.py, tail.py,
# export.py, onnx_projection.py, bundle.py, thresholds/.
TRAINING = 1

# Route scores azoth_calibrate_ensemble.py shares between its stages.
CALIBRATION = 1
