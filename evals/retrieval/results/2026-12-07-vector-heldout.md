# Retrieval: vector on heldout

- Date: 2026-12-07
- Commit: e75e764
- Embedding model: BAAI/bge-small-en-v1.5
- Reranker: none
- Corpus: 480 pages, 9005 chunks
- Settings: {"chunk_max_tokens": 400, "chunk_min_tokens": 50, "hnsw_ef_search": 100, "top_k": 10}

| Questions | hit@1 | hit@5 (95% CI) | MRR@10 (95% CI) | p50 ms | p95 ms |
|---|---|---|---|---|---|
| 20 | 0.55 | 0.80 (0.60-0.95) | 0.66 (0.47-0.84) | 21 | 33 |

| Type | Questions | hit@1 | hit@5 | MRR@10 |
|---|---|---|---|---|
| direct | 7 | 0.71 | 1.00 | 0.86 |
| hard | 5 | 0.60 | 1.00 | 0.77 |
| paraphrased | 8 | 0.38 | 0.50 | 0.42 |

## Missed at 5 (4)

- **q18** (paraphrased): How can my server be told automatically when something happens in my account, such as a charge going through?
  - expected: `webhooks`, `events/set-up-events`
  - top 5: `invoicing/automatic-charging`, `invoicing/integration/workflow-transitions`, `invoicing/automatic-charging`, `invoicing/send-email`, `invoicing/integration/testing`
- **q20** (paraphrased): I run a platform and want to decide myself when each seller's earnings are sent to their bank, rather than having it happen on a timer.
  - expected: `connect/manual-payouts`, `connect/manage-connected-account-payouts`
  - top 5: `capital/reporting`, `capital/reporting`, `radar/rules/reference`, `treasury/connect/build-an-integration`, `treasury/connect/fraud-guide`
- **q26** (paraphrased): When will the money from today's sales actually reach my bank account?
  - expected: `payouts`
  - top 5: `treasury/connect/money-movement/timelines`, `revenue-recognition/methodology`, `treasury/connect/moving-money/fund-a-financial-account`, `treasury/connect/moving-money/out-of/outbound-transfers`, `treasury/connect/moving-money/fund-a-financial-account`
- **q30** (paraphrased): Before I debit a customer's bank account, can I check that they have enough money in it?
  - expected: `financial-connections/balances`
  - top 5: `financial-connections/use-cases`, `payments/bank-debits`, `financial-connections/use-cases`, `invoicing/multi-currency-customers`, `financial-connections/ach-direct-debit-payments`
