# Archives group L25 research

On the shared scope of the historical and published Archives models, the archived max-delta-step-5 artifact `be5698c62f2c9b55` reached 60.89% on a random dev pilot versus 59.73% published, at one FP each. The archived keyword-off artifact reached 55.26% at one FP. The run records use the historical `filegroups/archive` name. [Earlier pilot](../../out/experiments/l25-campaign-20261203/archives/legacy-pilot/)

A second pilot selected the 100 highest-scoring published benign files in the shared scope before reading candidate scores. After refreshing eligibility and restoring each artifact's feature settings, the cap-5 model caught 542 of 2,990 malware (18.13%), versus 1,384 (46.29%) published. Both used one FP across 3,007 benign files. The full Archives route includes formats outside the compared scope. This replay used no fits. [Scope and paired results](../../out/experiments/l25-campaign-20261203/archives/legacy-tail-pilot/)

The published standalone cutoff detected 31 of 232 later malware with zero FPs on the earlier chronological assessment. Its cutoff came from the published dev table. [Published temporal baseline](../../out/experiments/l25-campaign-20261203/published-temporal/filegroups/archives/result.json)

The saved Archives model scored 30,902 malware and 223,911 benign dev rows across its current format scope. A shared L25 cutoff caught 10,058 malware (32.55%) at one FP. The best same-dev allocation of that one FP across format-specific cutoffs could catch at most 14,480 (46.86%), allocating the FP to ZIP. ZIP alone supplied 14,162 malware, and the bound caught at most 4,749 of them. The bound excludes 2,616 rows without a finite eligible saved score. A 9,000-row dev pilot retains 503 high-scoring benign files across formats together with a deterministic sample of the other benign and malicious rows. This audit used zero fits. [Format counts and pilot](../../out/experiments/l25-campaign-20261203/archives/full-scope-format-dev/scope.json)

The published-layout control `a7a724e5e014cef5` and TAR-style hard-negative fit `b7a2ada13b556d2d` shared the same train matrix of 8,000 malware and 8,000 benign samples. The treatment weighted the highest-scoring 0.5% of training benign files by 12. On the same 2,991 malware and 6,006 benign dev rows after refreshing eligibility and labels, the control caught 695 malware (23.24%), the treatment caught 607 (20.29%), and the published model caught 1,252 (41.86%). Each used one FP. Both runs are in Autocollie research, bringing Archives to two of 15 fits. [Training proof](../../out/experiments/l25-campaign-20261203/archives/sparse-hnm/fit-audit.json) · [Paired comparison](../../out/experiments/l25-campaign-20261203/archives/sparse-hnm/comparison.json)
## Cycle `20261214T141000-filegroups-archives` — 2026-12-14T14:10:00Z

| spec key | idea | status | PR AUC | ROC AUC | F1 | wall_s | log |
|----------|------|--------|--------|---------|----|--------|-----|
| `` | control | fail | — | — | — | 531 | [log](out/autocollie/runs/2026-12-14T14-12-06_20261214T141000-filegroups-archives_control.log) |

<details><summary>Spec details</summary>

- **`control`** `EXP_MAX_TEST_SAMPLES=20000 EXP_TRAIN_SAMPLES=30000` — accepted configuration at this training budget; the reference for this cycle's screens

</details>

