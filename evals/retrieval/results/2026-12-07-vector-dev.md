# Retrieval: vector on dev

- Date: 2026-12-07
- Commit: e75e764
- Embedding model: BAAI/bge-small-en-v1.5
- Reranker: none
- Corpus: 480 pages, 9005 chunks
- Settings: {"chunk_max_tokens": 400, "chunk_min_tokens": 50, "hnsw_ef_search": 100, "top_k": 10}

| Questions | hit@1 | hit@5 (95% CI) | MRR@10 (95% CI) | p50 ms | p95 ms |
|---|---|---|---|---|---|
| 20 | 0.65 | 0.90 (0.75-1.00) | 0.77 (0.62-0.91) | 20 | 31 |

| Type | Questions | hit@1 | hit@5 | MRR@10 |
|---|---|---|---|---|
| direct | 8 | 0.88 | 1.00 | 0.94 |
| hard | 5 | 0.80 | 1.00 | 0.90 |
| paraphrased | 7 | 0.29 | 0.71 | 0.49 |

## Missed at 5 (2)

- **q21** (paraphrased): Why was nothing added for VAT on a sale to a company in another EU country?
  - expected: `tax/zero-tax`
  - top 5: `tax/digital-products`, `tax/how-tax-works`, `tax/customer-locations`, `tax/calculating`, `tax/invoicing/tax-ids`
- **q29** (paraphrased): If card numbers never touch my server, do I still have card-industry obligations for protecting data, and how do I show I meet them?
  - expected: `security/guide`
  - top 5: `security`, `issuing/cards/virtual`, `issuing/cards/virtual`, `disputes/monitoring-programs`, `issuing/3d-secure`
