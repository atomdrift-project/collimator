# Build group L25 experiments

On the December 3 snapshot, 479 of the 568 labeled Makefile training positives had scanner risk below the deployed group's cutoff of 4. The first two fits shared cutoff 0, one seed and a 30,000-sample cap. Fit `fb8f1a3f6ce0aaff` added the 5,000-term context vocabulary used by the Makefile specialist. Fit `4d172aab2d9439a3` used the group recipe as the matched control.

Each caught 15 of 33 full-dev malware samples (45.45%) at one FP among 10,978 benign samples. The deployed three-seed group caught 18 (54.55%) at one FP. Dev contained 32 malicious Makefiles and one malicious PBX project, with benign CMake and Dockerfile coverage. Both fits are recorded in autocollie research history. [Paired dev results](../../out/experiments/l25-campaign-20261203/build/context/)
