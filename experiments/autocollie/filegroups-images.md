# Images group L25 experiments

## December 3, 2026

The first screen tested whether PNG's pooled rule-description vocabulary transfers to the images group with the same training score cutoff. The recipes shared a 12,000-row training cap, 180-tree cap and seed 42. Both saw 746 labeled malware and 6,000 benign training rows, then stopped after one tree. The following results use the exported artifacts on a paired dev cohort of 1,207 malware and 6,000 benign samples.

| Recipe | Experiment key | TP | FP | L25 recall |
|---|---|---:|---:|---:|
| Deployed ensemble | Incumbent | 129 | 1 | 10.69% |
| Small-fit control, cutoff 4 | `87053b84bd2ca020` | 0 | 0 | 0.00% |
| Pooled rule-description keywords, cutoff 4 | `e6870bbef5d4a67f` | 0 | 0 | 0.00% |

The fitted models assigned a constant score, leaving the vocabulary transfer unresolved. The third fit lowered the training cutoff to 0 and kept the feature settings fixed. [Paired reports and fitted keys](../../out/experiments/l25-campaign-20261203/images/) · [PNG research](../../../autocollie/todo.json)

### Full-dev comparison

Cutoff 0 admitted 6,000 labeled malware and 6,000 benign rows under the same caps. The frozen candidate and deployed ensemble were scored on the full images dev cohort at Hopper cutoff `11524279851`, with 1,207 malware and 123,035 benign samples.

| Recipe | Experiment key | TP | FP | L25 recall |
|---|---|---:|---:|---:|
| Deployed ensemble | Incumbent | 127 | 1 | 10.52% |
| Small fit with cutoff 0 | `a87ca7803f753be4` | 228 | 1 | 18.89% |

The candidate caught 212 malware samples at zero FPs versus 126 for the incumbent. Its small-fit L25 estimate was 45.57%. The full cohort's additional benign samples reduced that estimate. Three of 15 fits used. Retest the pooled vocabulary at cutoff 0 after profiling the gains and false positives by format. [Full dev reports](../../out/experiments/l25-campaign-20261203/images/cutoff0/)

All 228 detections from this cutoff-0 candidate came from PNG. The deployed artifact caught 62 PNG and 65 malware across the other formats, including 32 JPEG. Both full-dev false positives were PNG. These format counts apply the same global dev decision cuts to the saved predictions. [By-format counts](../../out/experiments/l25-campaign-20261203/images/cutoff0/full-dev-by-filetype.json)

### Larger training slice

The fourth fit, `2d80810d9ce0ccab`, increased the requested training cap to 60,000 at cutoff 0. It fit all 8,101 eligible malware samples and 30,000 benign samples. It caught **512 of 1,207** dev malware (42.42%) with one false positive across 123,035 benign samples. The earlier cutoff-0 fit caught 228 and the deployed model caught 127 at the same allowance. The larger fit caught 456 PNG, 28 JPEG, 15 ICO, 12 BMP and one SVG malware sample. It recovered much of the non-PNG coverage lost by the smaller fit, while JPEG, GIF and SVG remain below the deployed artifact. The next comparison retests pooled rule-description keywords with this larger training profile. [Full dev reports](../../out/experiments/l25-campaign-20261203/images/larger/) · [By-format counts](../../out/experiments/l25-campaign-20261203/images/larger/full-dev-by-filetype.json)

### Pooled rules and descriptions, larger training slice

At cutoff 0 and the larger cap, pooled rule-description keywords improved full-dev recall from 42.42% to **45.15%**, catching 545 of 1,207 malware at one FP. At zero FPs, it caught 509 versus 367 for the prior leader. The deployed artifact caught 127 at one FP on the same rows. Five fits completed. The sixth fit changed trait path depth from 3 to 4 and dropped to 34.71% full-dev recall at one FP. Depth 3 remains the stronger recipe for these features. [Paired reports for `cf2c53fc516aa921`](../../out/experiments/l25-campaign-20261203/images/pooled_larger/)

On the frozen December 2 dev bundle, assigning a separate cut to each deployed format specialist could reach at most 945 of 1,216 detections on dev with one pooled FP. That optimistic fit allocated the FP to PNG. With cuts fitted on opposite dev halves, one direction caught 505 of 605 at seven FPs and the other caught 464 of 611 at zero FPs. Both halves allowed one FP. The gains indicate a direction for format-specific training, with independent FP transfer still to solve. [Format-specialist analysis](../../out/experiments/l25-campaign-20261203/images/existing-experts-dev.json)

### Full training

The seventh fit removed the training cap and used 8,101 malware and 738,622 benign rows. Its small-dev estimate reached 80.03%. With 123,035 benign rows in full dev, it instead caught 495 of 1,207 (41.01%) at one FP. The prior 60,000-cap pooled recipe held at 545 of 1,207 (45.15%) with the same allowance. The medium training slice remains the leader. [Full training comparison for `16f7ab72b12d2d57`](../../out/experiments/l25-campaign-20261203/images/pooled_full/)

### Report coverage and benign image review

The eighth fit added sparse hard-negative mining (`6bbca7f4321a1053`) and caught 523 of 1,207 (43.33%) at one FP. The ninth requested an ablation, but the prefix matcher kept all four requested columns. Its 48.30% result cannot estimate the effect of removing those columns. Both fits count toward the cap. [Hard-negative comparison](../../out/experiments/l25-campaign-20261203/images/pooled_hnm/) · [Ninth fit](../../out/experiments/l25-campaign-20261203/images/pooled_structure_ablation/)

Two highly scored benign PNGs had valid chunks and no trailing bytes. One matched the SHA-256 of the gitMDM dashboard published by the project. No Hopper label change was warranted. In the cached training slice, 22.8% of benign images and 96.2% of malware had zero reported nesting depth. The binary-region measurement was zero or absent for 5.2% of benign images and 75.9% of malware. The model attributed part of both benign scores to structural and binary-region measurements. [Static review](../../out/experiments/l25-campaign-20261203/images/review/static-review.json) · [Model contributions](../../out/experiments/l25-campaign-20261203/images/review/candidate-contributions.json) · [gitMDM dashboard](https://raw.githubusercontent.com/codeGROOVE-dev/gitMDM/HEAD/media/dashboard.png)

The tenth and eleventh fits shared the same training snapshot and full dev cohort. The emitted feature spec confirms the ablated fit removed exactly the four requested columns. It caught 491 of 1,207 (40.68%) at one FP, versus 421 (34.88%) for the matched control. At zero FPs, the ablation caught 420 versus 384 for the control. The earlier pooled recipe still led at both budgets. Both new configs are saved in autocollie research history. [Matched control and verified ablation](../../out/experiments/l25-campaign-20261203/images/matched_structure_ablation/)

The twelfth and thirteenth fits isolated a 3× weight on benign PNGs after recurrent false positives across four saved dev scoring runs all had that format. The two fits shared a frozen snapshot, identical feature layout, seed, and screening revision. The weighted model `0cf20e32bfa34c47` caught 445 of 1,207 dev malware at one FP. The control `c6682bfea805f8d4` caught 509 and the earlier pooled recipe caught 545 at the same allowance. Both new fits remain in research history. [Paired PNG weighting results](../../out/experiments/l25-campaign-20261203/images/png_weight/)

On the original structural-ablation dev rows, the fixed log-odds mean of the pooled lead and the ablated model caught 596 of 1,207 malware (49.38%) at one FP. The individual artifacts caught 545 and 491. The combined ranking would need 55 FPs for 80% recall on these dev rows. The comparison used no new fits or test rows. [Fixed score comparisons](../../out/experiments/l25-campaign-20261203/images/matched_structure_ablation/fixed-score-combinations.json)

The promotion assessment preselected the pooled recipe `cf2c53fc516aa921` from dev. An archival score check compared the deployed Images model's stored probabilities with its scores on current dev reports. Among 256 benign files selected from the stored score tail, 45 scores moved by more than 0.01. The same change occurred for none of 256 random benign files and three of 249 still eligible random malware files. The assessment now scores the incumbent, candidate, and primary companion models on the same current reports for the archived SHA dev and test IDs. Routing cuts are locked on dev before test scoring. This check used zero fits. [Dev score audit](../../out/experiments/l25-campaign-20261203/images/pooled-larger-locked-routing/archived-dev-score-audit.json) · [Matched replay](../../out/experiments/l25-campaign-20261203/images/current-primary-assessment.log)

On the locked SHA-test cohort, the candidate alone caught 558 of 1,194 malware, compared with 121 for the incumbent group. The candidate produced two FPs across 122,133 benign files, exceeding the standalone allowance of one. Among primary-only routed policies, the candidate caught 907 malware with thirteen FPs and the recalibrated incumbent caught 899 with eight FPs. The candidate added two detections and three FPs for JPEG, and six detections and two FPs for PNG. Both formats allowed one FP. The artifact passed Scan parity on 18 cases with a maximum probability error of 5.96 × 10⁻⁸. The candidate remains in research. This assessment used zero fits. [Frozen policies](../../out/experiments/l25-campaign-20261203/images/current-primary-locked-routing/policy-lock.json) · [Matched results](../../out/experiments/l25-campaign-20261203/images/current-primary-locked-routing/result.json) · [Scan parity](../../out/experiments/l25-campaign-20261203/images/current-primary-locked-routing/scan-parity.log)

The two new PNG FPs first fired on the Images group threshold. Of the four JPEGs newly flagged by the replacement policy, one first fired on the Images threshold and three on the learned blend. One JPEG flagged by the incumbent was missed by the replacement, making the net JPEG increase three FPs. All six newly flagged files contained decodable image data with no bytes after the image end. Offline Atomscan classified all six as benign with no severe static findings, supporting their existing `good` labels. A separate dev-only agreement screen found no advance for JPEG or PNG at equal FP counts within the allowance. The newer PNG dev half held six malware samples. Zero model fits used. [Decision attribution](../../out/experiments/l25-campaign-20261203/images/current-primary-locked-routing/false-positive-attribution.json) · [Label review](../../out/experiments/l25-campaign-20261203/images/current-primary-locked-routing/label-review/verdicts.json) · [Dev agreement screen](../../out/experiments/l25-campaign-20261203/images/current-primary-locked-routing/primary-agreement-dev.json)
