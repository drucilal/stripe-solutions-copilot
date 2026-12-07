# Retrieval: hybrid on heldout

- Date: 2026-12-07
- Commit: e75e764
- Embedding model: BAAI/bge-small-en-v1.5
- Reranker: none
- Corpus: 480 pages, 9005 chunks
- Settings: {"candidates": 50, "chunk_max_tokens": 400, "chunk_min_tokens": 50, "heading_weight": true, "hnsw_ef_search": 100, "keyword_match": "any", "rrf_k": 60, "top_k": 10, "ts_rank_normalization": 0}

| Questions | hit@1 | hit@5 (95% CI) | MRR@10 (95% CI) | p50 ms | p95 ms |
|---|---|---|---|---|---|
| 20 | 0.50 | 0.65 (0.45-0.85) | 0.60 (0.41-0.78) | 113 | 187 |

| Type | Questions | hit@1 | hit@5 | MRR@10 |
|---|---|---|---|---|
| direct | 7 | 0.71 | 0.86 | 0.79 |
| hard | 5 | 0.60 | 1.00 | 0.80 |
| paraphrased | 8 | 0.25 | 0.25 | 0.31 |

## Missed at 5 (7)

- **q12** (direct): How long do ACH and wire transfers take with Treasury for platforms?
  - expected: `treasury/connect/money-movement/timelines`
  - top 5: `treasury/connect/legacy/v1/examples/sample-app`, `get-started/account/add-funds`, `treasury/connect/how-treasury-for-platforms-works`, `treasury/connect`, `payments/bank-transfers`
- **q18** (paraphrased): How can my server be told automatically when something happens in my account, such as a charge going through?
  - expected: `webhooks`, `events/set-up-events`
  - top 5: `payments/advanced/save-during-payment`, `invoicing/automatic-charging`, `payments/advanced/save-during-payment`, `connect/charges`, `payments/save-and-reuse`
- **q20** (paraphrased): I run a platform and want to decide myself when each seller's earnings are sent to their bank, rather than having it happen on a timer.
  - expected: `connect/manual-payouts`, `connect/manage-connected-account-payouts`
  - top 5: `capital/reporting`, `capital/reporting`, `capital/how-capital-for-platforms-works`, `treasury/connect/fraud-guide`, `treasury/connect/legacy/v1`
- **q22** (paraphrased): The card reader in my shop keeps going offline. What do our Wi-Fi and firewall have to allow for it to work?
  - expected: `terminal/network-requirements`
  - top 5: `terminal/quickstart`, `terminal/readers/stripe-reader-s700-s710`, `terminal/readers/stripe-reader-s700-s710`, `terminal/references/testing`, `terminal/quickstart`
- **q24** (paraphrased): Chargebacks have pushed my account below zero. Can I top it up from my bank?
  - expected: `get-started/account/add-funds`
  - top 5: `issuing/adding-funds-to-your-card-program`, `treasury/connect/moving-money/out-of/outbound-transfers`, `treasury/connect/moving-money/out-of/outbound-transfers`, `treasury/connect/moving-money/out-of/outbound-transfers`, `treasury/connect/moving-money/fund-a-financial-account`
- **q26** (paraphrased): When will the money from today's sales actually reach my bank account?
  - expected: `payouts`
  - top 5: `treasury/connect/moving-money/out-of/outbound-transfers`, `treasury/connect/moving-money/out-of/outbound-transfers`, `treasury/connect/moving-money/out-of/outbound-transfers`, `treasury/connect/moving-money/out-of/outbound-transfers`, `treasury/connect/moving-money/out-of/outbound-transfers`
- **q30** (paraphrased): Before I debit a customer's bank account, can I check that they have enough money in it?
  - expected: `financial-connections/balances`
  - top 5: `financial-connections/ach-direct-debit-payments`, `financial-connections/ach-direct-debit-payments`, `financial-connections/ach-direct-debit-payments`, `payments/bank-debits`, `invoicing/ach-direct-debit`
