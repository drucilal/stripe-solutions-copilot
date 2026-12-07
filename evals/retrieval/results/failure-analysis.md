# Held-out misses for vector search

Vector search missed 4 of the 20 held-out questions at 5. All four are paraphrased
questions. "Rank" is the position of the first chunk from an expected page in the vector
ranking; scores are cosine similarity.

| id | Question | Expected page | Top results instead | Rank of expected | Cause |
|---|---|---|---|---|---|
| q18 | How can my server be told automatically when something happens in my account, such as a charge going through? | `webhooks`, `events/set-up-events` | `invoicing/automatic-charging`, `invoicing/integration/workflow-transitions`, `invoicing/send-email` | 12 (0.69 vs 0.77 at the top) | The question says "automatically" and "charge" but never "webhook" or "event", so it lands on the invoicing pages about automatic charging. |
| q20 | I run a platform and want to decide myself when each seller's earnings are sent to their bank, rather than having it happen on a timer. | `connect/manual-payouts`, `connect/manage-connected-account-payouts` | `capital/reporting`, `radar/rules/reference`, `treasury/connect/build-an-integration` | 25 (0.68 vs 0.74) | "Platform" and "earnings" match a Capital reporting section word for word; the question avoids "payout", which is the term the right pages use. |
| q26 | When will the money from today's sales actually reach my bank account? | `payouts` | `treasury/connect/money-movement/timelines`, `revenue-recognition/methodology`, `treasury/connect/moving-money/fund-a-financial-account` | 85 (0.64 vs 0.69) | A generic question about money reaching a bank matches the Treasury timing pages; the payouts page is long (164 chunks) and none of its chunks is about the question as a whole. |
| q30 | Before I debit a customer's bank account, can I check that they have enough money in it? | `financial-connections/balances` | `financial-connections/use-cases`, `payments/bank-debits`, `financial-connections/ach-direct-debit-payments` | 17 (0.69 vs 0.72) | "Debit" and "bank account" pull in the bank debit pages. The top result is the right product, and its use-cases page may be a fair answer that the test set does not list. |

## What the misses have in common

- Each question avoids the product's own term (webhook, payout, balance), and the embedding
  model does not bridge that gap. The right page is ranked 12th to 85th, not absent.
- The scores are close together: the expected chunk is 0.04 to 0.08 below the top result.
- Hybrid search does not fix these, because the keyword half needs the same missing terms.
  The reranker did not fix them either: it missed q18, q20, q26 and q30 as well.
