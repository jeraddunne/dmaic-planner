# Paid LLM vs. c2: paired validation

Generated 2026-11-28 by `python tasks.py llm-validate` (`src/dmaic_planner/llm_validation.py`). Aggregates only; per-item results stay in the private course repository.

**LLM:** `gpt-6-sol` on the U-M AI gateway (chat API), the app's own zero-shot prompt (`app/llm_predictor.py`), 2 runs per item, probabilities averaged over runs. 120 of 120 replies parsed.

**c2:** the deployed model's out-of-fold probabilities (stratified 5-fold, seeds 42, 123 and 2026, averaged over seeds). The three DMADV items stay in training in every fold, so they have no c2 held-out prediction: the paired comparison uses the other **57 items**.

**Ensemble:** the plain average of the two, weight fixed at 0.5 (not tuned on these labels).

## Head to head on the same 57 items

| Metric | c2 | LLM | Ensemble |
|---|---|---|---|
| Accuracy | 37% | 40% | 40% |
| Macro-F1 | 0.275 | 0.316 | 0.312 |
| Top-2 accuracy | 65% | 70% | 68% |
| Log loss (lower is better) | 1.571 | 2.807 | 1.493 |
| Brier score (lower is better) | 0.785 | 1.033 | 0.759 |
| Calibration error, ECE (lower is better) | 0.134 | 0.476 | 0.143 |
| Mean top probability | 23% | 88% | 55% |

## Is the difference real?

Paired bootstrap over items (5,000 resamples), 95% percentile intervals. An interval that includes 0 means this many items cannot tell the two apart.

| Difference | Accuracy | Macro-F1 | Top-2 accuracy | Log loss | Brier |
|---|---|---|---|---|---|
| LLM minus c2 | +4% [-12%, +19%] | +0.040 [-0.090, +0.164] | +5% [-9%, +19%] | +1.236 [+0.547, +1.954] | +0.248 [+0.029, +0.468] |
| Ensemble minus c2 | +4% [-12%, +19%] | +0.037 [-0.092, +0.162] | +4% [-7%, +14%] | -0.078 [-0.271, +0.117] | -0.026 [-0.135, +0.082] |

Exact McNemar, LLM vs c2: right only by the first 11, only by c2 9, two-sided p = 0.824.

Exact McNemar, Ensemble vs c2: right only by the first 11, only by c2 9, two-sided p = 0.824.

## Calibration

Top-1 probability against how often the top route was right, in equal-width bins. A well-calibrated model's accuracy matches its stated confidence in each bin.

| Bin | c2 n | c2 confidence | c2 accuracy | LLM n | LLM confidence | LLM accuracy |
|---|---|---|---|---|---|---|
| 0.0-0.2 | 0 | – | – | 0 | – | – |
| 0.2-0.4 | 57 | 23% | 37% | 0 | – | – |
| 0.4-0.6 | 0 | – | – | 7 | 52% | 29% |
| 0.6-0.8 | 0 | – | – | 3 | 76% | 33% |
| 0.8-1.0 | 0 | – | – | 47 | 94% | 43% |

## Where it holds up

Accuracy (macro-F1) by subset, same paired items.

| Subset | n | c2 | LLM | Ensemble |
|---|---|---|---|---|
| test split | 18 | 33% (0.237) | 39% (0.328) | 39% (0.319) |
| train split | 39 | 38% (0.287) | 41% (0.284) | 41% (0.284) |
| gold from one annotator | 43 | 28% (0.212) | 30% (0.224) | 30% (0.222) |
| gold from several annotators | 14 | 64% (0.410) | 71% (0.442) | 71% (0.442) |

## What each model predicts

| Route | Gold | c2 | LLM | Ensemble |
|---|---|---|---|---|
| JUST_DO_IT | 15 | 8 | 5 | 5 |
| KAIZEN_EVENT | 10 | 10 | 16 | 16 |
| DMAIC | 18 | 16 | 17 | 17 |
| DMADV | 0 | 1 | 3 | 2 |
| NOT_CPI | 14 | 22 | 16 | 17 |

## The LLM on all 60 items, and its stability

On all 60 items (DMADV included): accuracy 40%, macro-F1 0.370, top-2 68%, log loss 2.795. One run alone: accuracy 38%, macro-F1 0.360.

Run to run, the LLM's top route changed on 12% of the 60 items it answered more than once.

## Caveats

- 57 items is a small sample: read the intervals, not the point estimates.
- Most gold labels come from a single annotator, and annotators often disagreed with each other, so no model can score near 100% against them.
- The LLM's probabilities are its stated numbers, not frequencies. Log loss floors each probability at 0.001 so one confident miss does not count as infinite.
- c2's numbers are out-of-fold. The LLM is zero-shot and never sees a label, so it needs no folds.
