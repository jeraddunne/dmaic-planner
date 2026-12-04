# Paid LLM validation: summary across models

Generated 2026-11-28 by `python tasks.py llm-validate`. Paired comparison on the same 57 items against c2's out-of-fold predictions; each model's detailed report (intervals, McNemar, calibration bins, subsets) is linked.

| Model | Runs | Accuracy | Macro-F1 | Top-2 | Log loss | ECE | Run-to-run flips | Accuracy vs c2 [95% CI] | Log loss vs c2 [95% CI] |
|---|---|---|---|---|---|---|---|---|---|
| c2 (deployed, out-of-fold) | – | 37% | 0.275 | 65% | 1.571 | 0.134 | – | – | – |
| [gpt-5.6-terra](llm_validation_gpt-5_6-terra.md) | 2 | 42% | 0.276 | 61% | 2.243 | 0.352 | 15% | +5% [-9%, +19%] | +0.672 [+0.121, +1.257] |
| gpt-5.6-terra + c2, 50/50 blend | 2 | 44% | 0.302 | 63% | 1.447 | 0.059 | – | +7% [-7%, +21%] | -0.124 [-0.298, +0.052] |
| [gpt-6-sol](llm_validation_gpt-6-sol.md) | 2 | 40% | 0.316 | 70% | 2.807 | 0.476 | 12% | +4% [-12%, +19%] | +1.236 [+0.547, +1.954] |
| gpt-6-sol + c2, 50/50 blend | 2 | 40% | 0.312 | 68% | 1.493 | 0.143 | – | +4% [-12%, +19%] | -0.078 [-0.271, +0.117] |

Read the intervals: with this many items, an interval that includes 0 is no evidence of a difference. Log loss and ECE are lower-is-better.
