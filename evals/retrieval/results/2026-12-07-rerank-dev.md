# Retrieval: rerank on dev

- Date: 2026-12-07
- Commit: e75e764
- Embedding model: BAAI/bge-small-en-v1.5
- Reranker: cross-encoder/ms-marco-MiniLM-L6-v2
- Corpus: 480 pages, 9005 chunks
- Settings: {"candidates": 50, "chunk_max_tokens": 400, "chunk_min_tokens": 50, "heading_weight": true, "hnsw_ef_search": 100, "keyword_match": "any", "rrf_k": 60, "top_k": 10, "ts_rank_normalization": 0}

| Questions | hit@1 | hit@5 (95% CI) | MRR@10 (95% CI) | p50 ms | p95 ms |
|---|---|---|---|---|---|
| 20 | 0.65 | 0.95 (0.85-1.00) | 0.79 (0.66-0.93) | 650 | 758 |

| Type | Questions | hit@1 | hit@5 | MRR@10 |
|---|---|---|---|---|
| direct | 8 | 0.88 | 1.00 | 0.94 |
| hard | 5 | 0.60 | 1.00 | 0.80 |
| paraphrased | 7 | 0.43 | 0.86 | 0.62 |

## Missed at 5 (1)

- **q21** (paraphrased): Why was nothing added for VAT on a sale to a company in another EU country?
  - expected: `tax/zero-tax`
  - top 5: `tax/digital-products`, `tax/registering`, `tax/how-tax-works`, `tax/registering`, `tax/registering`
