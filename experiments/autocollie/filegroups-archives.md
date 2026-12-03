# Archives group L25 research

On the shared scope of the historical and published Archives models, the archived max-delta-step-5 artifact `be5698c62f2c9b55` reached 60.89% on a random dev pilot versus 59.73% published, at one FP each. The archived keyword-off artifact reached 55.26% at one FP. The run records use the historical `filegroups/archive` name. [Earlier pilot](../../out/experiments/l25-campaign-20261203/archives/legacy-pilot/)

A second pilot selected the 100 highest-scoring published benign files in the shared scope before reading candidate scores. After refreshing eligibility and restoring each artifact's feature settings, the cap-5 model caught 542 of 2,990 malware (18.13%), versus 1,384 (46.29%) published. Both used one FP across 3,007 benign files. The full Archives route includes formats outside the compared scope. This replay used no fits. [Scope and paired results](../../out/experiments/l25-campaign-20261203/archives/legacy-tail-pilot/)

The published standalone cutoff detected 31 of 232 later malware with zero FPs on the earlier chronological assessment. Its cutoff came from the published dev table. [Published temporal baseline](../../out/experiments/l25-campaign-20261203/published-temporal/filegroups/archives/result.json)
