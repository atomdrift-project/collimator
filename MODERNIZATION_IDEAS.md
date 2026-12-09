# Modernization Ideas

Assessment of collimator's current toolchain and prioritized suggestions for future improvements.

## Summary

For the **core ML, sparse math, and serialization layer**, collimator's stack is already well-suited to high-dimensional sparse malware detection with ultra-low false-positive targets and a Rust production runtime.

The highest-leverage opportunities for better tooling are around **orchestration, Python↔Rust feature parity, corpus snapshotting, environment reproducibility, and hyperparameter optimization**.

---

## What Is Already Best-in-Class

- **LightGBM / XGBoost** (`src/collimator/model.py`, `src/collimator/train.py`): Well-matched to ~2M rows × 10k–25k+ sparse binary/n-gram features with strict tail calibration (L0–L25 per 100M) and deterministic CPU inference. CatBoost tends to be slower on very wide sparse CSR matrices, and deep tabular models struggle to match GBDTs on extreme-tail precision, training cost, and deployment simplicity.
- **NumPy + SciPy CSR (`np.memmap`) + `orjson` + `zstandard` + `psycopg` v3**: High-throughput Python ingestion and sparse array handling. Disk-backed `memmap` CSR streaming (`src/collimator/matrix_store.py`) handles >2³¹ nonzeros without large in-memory copies.
- **ONNX + ONNX Runtime** (`src/collimator/export.py`): Standard, inspectable cross-language contract for shipping Python-trained models into Rust (`Atomdrift Scan` / `litmus`).
- **Ruff + strict mypy + pytest** (`pyproject.toml`): Modern, solid Python code-quality and testing stack.

---

## Candidate Improvements

### 1. Standardize Environment Management on `uv`
- **Current state:** `uv.lock` is maintained, but `Makefile` still bootstraps `.venv` via `python3 -m venv`, `ensurepip`, and `pip install`, and `make lint` / `make test` invoke `pip install` at runtime.
- **Idea:** Move `ruff`, `mypy`, and `pytest` into `[dependency-groups]` / dev extras in `pyproject.toml` and switch the `venv` target to `uv sync --frozen`.
- **Benefits:** Much faster environment setup and strict lockfile reproducibility across dev and CI.

### 2. Decouple Corpus Snapshots from Live PostgreSQL (Apache Parquet + DuckDB / Polars)
- **Current state:** `src/collimator/corpus_snapshot.py` holds an open PostgreSQL `REPEATABLE READ` snapshot (`pg_export_snapshot()` with `idle_in_transaction_session_timeout = 0`) across worker runs. Over multi-hour training jobs, long-lived transactions block `VACUUM` from reclaiming dead tuples and can cause table bloat under active `hopper` ingestion.
- **Idea:** Materialize immutable training snapshots to Zstd-compressed **Apache Parquet** files and query/slice cohorts locally with **DuckDB** or **Polars**.
- **Benefits:** Decouples 7–8 hour training runs from live PostgreSQL, eliminates vacuum/bloat pressure, speeds up backtesting and cohort slicing, and makes historical datasets trivially reproducible.

### 3. Share Feature Extraction Across Python and Rust (`PyO3` + `maturin`)
- **Current state:** Feature extraction is maintained separately in Python (`src/collimator/features.py`) and Rust (`scan` / `litmus`), requiring extensive cross-language parity harnesses (`check_scan_parity.py`, `check_ngram_parity.py`, `azoth_extract_parity.py`, `keyword_parity_fixture.py`).
- **Idea:** Package the Rust feature extractor from `scan` / `litmus` as a Python extension module using **PyO3** and **maturin**, emitting Arrow/NumPy/CSR buffers directly into Python.
- **Benefits:** Eliminates Python-vs-Rust feature-parity drift by construction and substantially accelerates CPU-bound feature extraction.

### 4. Replace or Shrink the ~2,850-Line `Makefile` Orchestrator
- **Current state:** `Makefile` (~155 KB) orchestrates a complex multi-stage ML DAG with checkpoints, resource budgets, OOF splits, and staged validation gates.
- **Idea:** Migrate the core pipeline DAG to a dedicated workflow engine:
  - **Snakemake**: Closest conceptual match to Make (file-driven DAGs), with native Python rules, per-rule CPU/RAM resource scheduling, checkpoints, and cleaner parameterization.
  - **Dagster** (or **Prefect**): Stronger choice if typed asset lineage (corpus → features → specialists → calibrated bundle), structured retries, and a run UI are desired.
  - **DVC**: Useful if Git-adjacent content-addressed caching and versioning of datasets, vocabularies, and model bundles is the primary goal.

### 5. Pair LLM Search (`autocollie`) with Bayesian HPO (`Optuna`) and SQL Analytics (`DuckDB`)
- **Current state:** `autocollie` uses LLM proposals for experiment exploration and stores run records as flat JSON files under `out/experiments/azoth/runs/`.
- **Idea:**
  - Keep LLM-driven search for structural, recipe, and feature-engineering hypotheses, and pair it with **Optuna** (TPE/CMA-ES + multi-fidelity pruning) for tuning continuous/discrete LightGBM hyperparameters (`num_leaves`, `min_child_samples`, `reg_lambda`, `max_delta_step`).
  - Use **DuckDB** directly over `out/experiments/azoth/runs/*.json` (or adopt **MLflow** / **Aim**) for fast ad-hoc querying, regression dashboards, and run-history analytics.

### 6. Simplify Legacy Learner Paths and Evaluate Tree-Specific Inference (Situational)
- **Legacy XGBoost paths:** If production Azoth bundles exclusively train LightGBM, removing or isolating legacy XGBoost training/export paths can simplify maintenance.
- **Tree inference engine:** ONNX Runtime remains the safest universal contract, but where float64 vs. float32 accumulation affects L0–L25 tie-breaking (`README.md`) or binary size/latency is critical, a tree-specific engine such as **Treelite** or a native Rust LightGBM evaluator (e.g., `lightgbm-ars`) can offer faster scoring and explicit float64 accumulation—at the cost of owning a non-ONNX runtime format.

---

## Suggested Priority Order

1. **Low effort, immediate win:**
   - Standardize `Makefile` venv/lint/test targets on `uv sync --frozen`.
   - Point DuckDB at existing `out/experiments/azoth/runs/*.json` for run analytics.
   - Audit/prune unused legacy XGBoost paths if LightGBM is the sole production learner.
2. **Medium effort, high operational value:**
   - Materialize **Parquet** corpus snapshots (with **DuckDB**/**Polars**) to eliminate long-lived PostgreSQL `pg_export_snapshot()` transactions.
   - Add **Optuna** for numeric hyperparameter sweeps alongside `autocollie`.
3. **Higher effort, largest architectural payoff:**
   - Build a shared **Rust (`PyO3` / `maturin`)** feature extractor used by both `collimator` and `scan`.
   - Migrate core training/calibration/validation stages out of `Makefile` into **Snakemake** or **Dagster**.
