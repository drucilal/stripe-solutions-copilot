# Hybrid settings tried on the dev split

All runs use the 20 dev questions only. The held-out split was not used for any of this.

| Setting | hit@1 | hit@5 | MRR@10 | Missed at 5 |
|---|---|---|---|---|
| default: any word, heading weight on, k=60, no length normalisation | 0.65 | 0.85 | 0.75 | q19, q21, q29 |
| heading weight off | 0.55 | 0.95 | 0.74 | q21 |
| fusion constant k=20 | 0.65 | 0.80 | 0.72 | q19, q21, q27, q29 |
| fusion constant k=100 | 0.65 | 0.85 | 0.75 | q19, q21, q29 |
| keyword query must match all words | 0.60 | 0.90 | 0.75 | q21, q29 |
| ts_rank normalisation 1 (log of length) | 0.70 | 0.80 | 0.75 | q19, q21, q27, q29 |
| ts_rank normalisation 2 (length) | 0.50 | 0.80 | 0.64 | q19, q21, q27, q29 |
| normalisation 1 and heading weight off | 0.70 | 0.90 | 0.80 | q21, q27 |

## Outcome

Kept the default. Every variant is within one or two questions of it, which on 20
questions is inside the noise (the 95% interval for hit@5 on the default is 0.70-1.00).
Turning the heading weight off gave the best hit@5 (0.95) but the worst hit@1 (0.55), so
it moves answers around rather than finding more of them. Picking a winner from this
table would be fitting to the dev questions.

## Other checks on dev

- Keyword search alone: expected page in the top 5 for 13 of 20 questions.
- Expected page somewhere in the top 50 candidates: keyword 18 of 20, vector 20 of 20,
  hybrid 20 of 20. The reranker therefore always had the right page available on dev.
