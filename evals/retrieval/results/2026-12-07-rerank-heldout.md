# Retrieval: rerank on heldout

- Date: 2026-12-07
- Commit: e75e764
- Embedding model: BAAI/bge-small-en-v1.5
- Reranker: cross-encoder/ms-marco-MiniLM-L6-v2
- Corpus: 480 pages, 9005 chunks
- Settings: {"candidates": 50, "chunk_max_tokens": 400, "chunk_min_tokens": 50, "heading_weight": true, "hnsw_ef_search": 100, "keyword_match": "any", "rrf_k": 60, "top_k": 10, "ts_rank_normalization": 0}

| Questions | hit@1 | hit@5 (95% CI) | MRR@10 (95% CI) | p50 ms | p95 ms |
|---|---|---|---|---|---|
| 20 | 0.35 | 0.75 (0.55-0.95) | 0.55 (0.39-0.72) | 658 | 752 |

| Type | Questions | hit@1 | hit@5 | MRR@10 |
|---|---|---|---|---|
| direct | 7 | 0.43 | 1.00 | 0.69 |
| hard | 5 | 0.80 | 0.80 | 0.83 |
| paraphrased | 8 | 0.00 | 0.50 | 0.25 |

## Missed at 5 (5)

- **q18** (paraphrased): How can my server be told automatically when something happens in my account, such as a charge going through?
  - expected: `webhooks`, `events/set-up-events`
  - top 5: `api/invoices`, `payments/payment-intents`, `api/subscriptions/object`, `invoicing/automatic-charging`, `connect/charges`
- **q20** (paraphrased): I run a platform and want to decide myself when each seller's earnings are sent to their bank, rather than having it happen on a timer.
  - expected: `connect/manual-payouts`, `connect/manage-connected-account-payouts`
  - top 5: `capital/reporting`, `tax/tax-for-marketplaces`, `connect/saas-platforms-and-marketplaces`, `treasury/connect/moving-money/out-of/outbound-payments`, `capital/reporting`
- **q26** (paraphrased): When will the money from today's sales actually reach my bank account?
  - expected: `payouts`
  - top 5: `capital`, `treasury/connect/money-movement/timelines`, `capital`, `treasury/connect/moving-money/out-of/outbound-transfers`, `treasury/connect/money-movement/timelines`
- **q30** (paraphrased): Before I debit a customer's bank account, can I check that they have enough money in it?
  - expected: `financial-connections/balances`
  - top 5: `payments/bank-debits`, `financial-connections/use-cases`, `payments/bank-debits`, `invoicing/ach-direct-debit`, `financial-connections/use-cases`
- **q34** (hard): I need to refund part of an invoice that had sales tax on it. How do I make sure the tax is adjusted correctly?
  - expected: `tax/invoicing/refunds`
  - top 5: `tax/monitoring`, `invoicing/taxes/tax-rates`, `tax/invoicing`, `tax/subscriptions`, `billing/customer`
