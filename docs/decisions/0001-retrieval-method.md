# 0001: Retrieval method for the docs index

Date: 2026-12-07
Status: accepted

## Problem

The agent has to look things up in Stripe's documentation before it designs an
integration. I indexed 480 docs pages as 9,005 chunks in Postgres and needed to pick
how the agent searches them. The choice affects every later piece of the project, so
I wanted it backed by a measurement rather than by what is fashionable.

## Options considered

All three sit behind the same `Retriever` interface, so switching is a one-line change.

1. **Vector search.** Embed the question with `BAAI/bge-small-en-v1.5` and take the
   nearest chunks by cosine distance (pgvector, HNSW index). One model call and one
   query. It can only find text that the embedding model considers similar.
2. **Hybrid search.** The top 50 chunks from vector search plus the top 50 from
   Postgres full-text search, merged with reciprocal rank fusion (k=60). It should
   help when a question contains an exact term. It costs a second, slower query, and
   Postgres ranks keyword matches without knowing which words are rare.
3. **Hybrid plus a reranker.** The 50 hybrid candidates re-scored by a cross-encoder,
   `cross-encoder/ms-marco-MiniLM-L6-v2`, which reads the question and each chunk
   together. It is the most accurate design on paper and by far the slowest.

For the reranker I also looked at `ms-marco-MiniLM-L12-v2` (same published accuracy at
about half the speed), `BAAI/bge-reranker-base` and
`Alibaba-NLP/gte-reranker-modernbert-base` (both several times larger),
`mixedbread-ai/mxbai-rerank-xsmall-v1` (three times larger, far less used) and
`jinaai/jina-reranker-v1-tiny-en` (needs custom model code). I picked the smallest,
most widely used one with a permissive licence.

## How I measured

I wrote 40 questions, each with the page or pages that answer it: 15 direct, 15
paraphrased so that they avoid the page's own terms, and 10 hard ones that span pages
or sit next to a confusable topic. They are split into 20 dev and 20 held-out
questions, balanced by type. I chose the pages from the page list, not from search
results.

A question counts as a hit at 5 if an expected page is among the pages of the top 5
chunks. MRR@10 uses the rank of the first expected page among the top 10 chunks.
Intervals are 95% bootstrap intervals. Latency is per query on my laptop, measured
warm, and includes embedding the question.

I tried eight hybrid settings on dev (heading weight, fusion constant, keyword
matching, length normalisation). None was clearly better than the default, so I kept
the default. Each method was then run once on held-out.

## Results

Dev (20 questions):

| Method | hit@1 | hit@5 (95% CI) | MRR@10 (95% CI) | p50 / p95 ms |
|---|---|---|---|---|
| Vector | 0.65 | 0.90 (0.75-1.00) | 0.77 (0.62-0.91) | 20 / 31 |
| Hybrid | 0.65 | 0.85 (0.70-1.00) | 0.75 (0.58-0.90) | 112 / 184 |
| Hybrid + reranker | 0.65 | 0.95 (0.85-1.00) | 0.79 (0.66-0.93) | 650 / 758 |

Held-out (20 questions):

| Method | hit@1 | hit@5 (95% CI) | MRR@10 (95% CI) | p50 / p95 ms |
|---|---|---|---|---|
| Vector | 0.55 | 0.80 (0.60-0.95) | 0.66 (0.47-0.84) | 21 / 33 |
| Hybrid | 0.50 | 0.65 (0.45-0.85) | 0.60 (0.41-0.78) | 113 / 187 |
| Hybrid + reranker | 0.35 | 0.75 (0.55-0.95) | 0.55 (0.39-0.72) | 658 / 752 |

On held-out, vector search found the right page in the top 5 for every direct and
hard question (12 of 12) and for half of the paraphrased ones (4 of 8). All four of
its misses are paraphrased questions; the right page was ranked between 12th and
85th. Hybrid and the reranker missed the same four.

The full runs, the settings I tried and the analysis of each miss are in
`evals/retrieval/results/`.

## Decision

I am using vector search as the agent's retriever.

The evidence does not show that any method is more accurate than another: every
interval overlaps. What it does show is that the two more complex methods did not
earn their cost here. Vector search had the best held-out numbers, is about 5 times
faster than hybrid and about 30 times faster than the reranker, and has the fewest
moving parts. With no measured accuracy gain to trade against, I am taking the
simplest option.

Hybrid and the reranker stay in the code and in the benchmark so I can re-run the
comparison when something changes.

I did not expect this result. My best explanations, which I have not tested, are:

- Postgres full-text ranking treats a common word like "payment" the same as a rare
  one, so for full-sentence questions the keyword list adds more noise than signal.
- The reranker was trained on web search passages. On held-out it pushed the right
  page out of first place more often than it pulled it in (hit@1 0.35 against 0.55).

## What would change this

- A larger test set (a few hundred questions) that shows a gap outside the intervals.
- Real agent queries that contain exact identifiers such as error codes or parameter
  names. My questions have few of these, and that is where keyword search should help.
- A keyword ranker that weighs rare words (BM25) in place of `ts_rank`.
- A reranker trained on technical documentation, or a larger embedding model, if the
  paraphrased questions stay at around half found.
- Having the agent rewrite a vague question into the product's terms before searching,
  which targets the paraphrased misses directly.

## Limitations

- I wrote the 40 questions for this project and I also built the system. They are not
  real user queries.
- 20 questions per split gives wide intervals, roughly 0.2 either side. A difference
  of one or two questions is noise.
- Scoring is at page level. A hit means the right page came back, not that the
  returned chunk contains the answer.
- 10 questions accept more than one page, which makes a hit easier.
- I chose the method after seeing the held-out numbers, so the vector held-out score
  is a slightly optimistic estimate of how it will do on new questions.
- One run, one machine, one snapshot of the docs taken on 2026-12-07. Latency on a
  server will differ.
- I did not tune chunk size or compare embedding models.
