# Paid LLM vs. c2: paired validation

Generated 2026-11-28 by `python tasks.py llm-validate` (`src/dmaic_planner/llm_validation.py`). Aggregates only; per-item results stay in the private course repository.

**LLM:** `gpt-5.6-terra` on the U-M AI gateway (chat API), the app's own zero-shot prompt (`app/llm_predictor.py`), 2 runs per item, probabilities averaged over runs. 120 of 120 replies parsed.

**c2:** the deployed model's out-of-fold probabilities (stratified 5-fold, seeds 42, 123 and 2026, averaged over seeds). The three DMADV items stay in training in every fold, so they have no c2 held-out prediction: the paired comparison uses the other **57 items**.

**Ensemble:** the plain average of the two, weight fixed at 0.5 (not tuned on these labels).

## Head to head on the same 57 items

| Metric | c2 | LLM | Ensemble |
|---|---|---|---|
| Accuracy | 37% | 42% | 44% |
| Macro-F1 | 0.275 | 0.276 | 0.302 |
| Top-2 accuracy | 65% | 61% | 63% |
| Log loss (lower is better) | 1.571 | 2.243 | 1.447 |
| Brier score (lower is better) | 0.785 | 0.887 | 0.725 |
| Calibration error, ECE (lower is better) | 0.134 | 0.352 | 0.059 |
| Mean top probability | 23% | 77% | 50% |

## Is the difference real?

Paired bootstrap over items (5,000 resamples), 95% percentile intervals. An interval that includes 0 means this many items cannot tell the two apart.

| Difference | Accuracy | Macro-F1 | Top-2 accuracy | Log loss | Brier |
|---|---|---|---|---|---|
| LLM minus c2 | +5% [-9%, +19%] | +0.001 [-0.108, +0.112] | -4% [-16%, +9%] | +0.672 [+0.121, +1.257] | +0.102 [-0.088, +0.296] |
| Ensemble minus c2 | +7% [-7%, +21%] | +0.027 [-0.083, +0.136] | -2% [-12%, +9%] | -0.124 [-0.298, +0.052] | -0.060 [-0.154, +0.036] |

Exact McNemar, LLM vs c2: right only by the first 11, only by c2 8, two-sided p = 0.648.

Exact McNemar, Ensemble vs c2: right only by the first 11, only by c2 7, two-sided p = 0.481.

## Calibration

Top-1 probability against how often the top route was right, in equal-width bins. A well-calibrated model's accuracy matches its stated confidence in each bin.

| Bin | c2 n | c2 confidence | c2 accuracy | LLM n | LLM confidence | LLM accuracy |
|---|---|---|---|---|---|---|
| 0.0-0.2 | 0 | – | – | 0 | – | – |
| 0.2-0.4 | 57 | 23% | 37% | 1 | 36% | 0% |
| 0.4-0.6 | 0 | – | – | 9 | 52% | 22% |
| 0.6-0.8 | 0 | – | – | 20 | 70% | 40% |
| 0.8-1.0 | 0 | – | – | 27 | 93% | 52% |

## Where it holds up

Accuracy (macro-F1) by subset, same paired items.

| Subset | n | c2 | LLM | Ensemble |
|---|---|---|---|---|
| test split | 18 | 33% (0.237) | 39% (0.250) | 39% (0.250) |
| train split | 39 | 38% (0.287) | 44% (0.281) | 46% (0.321) |
| gold from one annotator | 43 | 28% (0.212) | 33% (0.200) | 33% (0.199) |
| gold from several annotators | 14 | 64% (0.410) | 71% (0.336) | 79% (0.480) |

## What each model predicts

| Route | Gold | c2 | LLM | Ensemble |
|---|---|---|---|---|
| JUST_DO_IT | 15 | 8 | 1 | 2 |
| KAIZEN_EVENT | 10 | 10 | 13 | 12 |
| DMAIC | 18 | 16 | 23 | 24 |
| DMADV | 0 | 1 | 1 | 1 |
| NOT_CPI | 14 | 22 | 19 | 18 |

## The LLM on all 60 items, and its stability

On all 60 items (DMADV included): accuracy 40%, macro-F1 0.268, top-2 60%, log loss 2.288. One run alone: accuracy 40%, macro-F1 0.288.

Run to run, the LLM's top route changed on 15% of the 60 items it answered more than once.

## Caveats

- 57 items is a small sample: read the intervals, not the point estimates.
- Most gold labels come from a single annotator, and annotators often disagreed with each other, so no model can score near 100% against them.
- The LLM's probabilities are its stated numbers, not frequencies. Log loss floors each probability at 0.001 so one confident miss does not count as infinite.
- c2's numbers are out-of-fold. The LLM is zero-shot and never sees a label, so it needs no folds.
