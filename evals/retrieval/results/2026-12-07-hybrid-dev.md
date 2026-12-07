# Retrieval: hybrid on dev

- Date: 2026-12-07
- Commit: e75e764
- Embedding model: BAAI/bge-small-en-v1.5
- Reranker: none
- Corpus: 480 pages, 9005 chunks
- Settings: {"candidates": 50, "chunk_max_tokens": 400, "chunk_min_tokens": 50, "heading_weight": true, "hnsw_ef_search": 100, "keyword_match": "any", "rrf_k": 60, "top_k": 10, "ts_rank_normalization": 0}

| Questions | hit@1 | hit@5 (95% CI) | MRR@10 (95% CI) | p50 ms | p95 ms |
|---|---|---|---|---|---|
| 20 | 0.65 | 0.85 (0.70-1.00) | 0.75 (0.58-0.90) | 112 | 184 |

| Type | Questions | hit@1 | hit@5 | MRR@10 |
|---|---|---|---|---|
| direct | 8 | 0.75 | 1.00 | 0.85 |
| hard | 5 | 0.80 | 1.00 | 0.90 |
| paraphrased | 7 | 0.43 | 0.57 | 0.53 |

## Missed at 5 (3)

- **q19** (paraphrased): I want to keep a shopper's card details now and bill them a few weeks later when they are not on my site. What is the right way to do that?
  - expected: `payments/save-and-reuse`, `payments/setup-intents`
  - top 5: `payments/buy-now-pay-later`, `disputes/monitoring-programs`, `issuing/cards/physical`, `terminal/features/saving-payment-details/overview`, `terminal/features/saving-payment-details/overview`
- **q21** (paraphrased): Why was nothing added for VAT on a sale to a company in another EU country?
  - expected: `tax/zero-tax`
  - top 5: `tax/invoicing/tax-ids`, `billing/customer/tax-ids`, `invoicing/customer/tax-ids`, `tax/registering`, `tax/how-tax-works`
- **q29** (paraphrased): If card numbers never touch my server, do I still have card-industry obligations for protecting data, and how do I show I meet them?
  - expected: `security/guide`
  - top 5: `security`, `disputes/prevention/card-testing`, `disputes/prevention/card-testing`, `js`, `issuing/elements`
