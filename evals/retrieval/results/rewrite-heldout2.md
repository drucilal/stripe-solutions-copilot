# Query rewriting on heldout2: vector search before and after

- Date: 2026-12-07
- Commit: 8ceccd3
- Rewrite model: claude-haiku-5-5
- Embedding model: BAAI/bge-small-en-v1.5

Intervals are 95% bootstrap intervals over questions; the change column is paired.

| Questions | n | hit@5 before | hit@5 after | change | MRR@10 before | MRR@10 after | change |
|---|---|---|---|---|---|---|---|
| all | 20 | 0.55 (0.35-0.75) | 0.80 (0.60-0.95) | +0.25 (-0.05 to +0.55) | 0.53 (0.33-0.73) | 0.62 (0.47-0.78) | +0.10 (-0.19 to +0.38) |
| hard | 8 | 0.75 (0.38-1.00) | 0.88 (0.62-1.00) | +0.12 (-0.25 to +0.50) | 0.77 (0.46-1.00) | 0.65 (0.46-0.83) | -0.12 (-0.46 to +0.29) |
| paraphrased | 12 | 0.42 (0.17-0.75) | 0.75 (0.50-1.00) | +0.33 (-0.08 to +0.75) | 0.36 (0.14-0.62) | 0.61 (0.36-0.85) | +0.25 (-0.15 to +0.62) |

| Per query | before | after |
|---|---|---|
| latency p50 ms | 40 | 1160 |
| latency p95 ms | 110 | 1991 |
| model cost USD | 0 | 0.000061 |

Rewrite call per query: 126 input, 64 cache write, 1208 cache read, 57 output tokens; model latency p50 1010 ms, p95 1778 ms. Total for the run: $0.0012.

## Questions whose result changed

- **q41** (paraphrased): reciprocal rank 0.00 -> 1.00; queries: ["pause collection subscriptions", "subscription schedules resume billing automatically", "Stripe Billing subscription pause and resume"]
- **q42** (paraphrased): reciprocal rank 0.00 -> 1.00; queries: ["card verification code check result CVC check", "address verification postal code check AVS Radar"]
- **q43** (paraphrased): reciprocal rank 0.00 -> 1.00; queries: ["Checkout Session upsell one-click add-on line item", "Checkout Session optional line items", "Stripe Checkout add items to order before payment"]
- **q44** (paraphrased): reciprocal rank 0.00 -> 0.50; queries: ["Connect embedded components for connected account balances and payouts", "Connect Express dashboard for connected accounts to view balance and payouts", "Connect connected account payout schedule and balance transactions"]
- **q45** (paraphrased): reciprocal rank 1.00 -> 0.33; queries: ["Terminal receipts email printed receipt", "Terminal reader collect payment and print receipt", "Stripe receipts for payments emailed to customer"]
- **q46** (paraphrased): reciprocal rank 0.00 -> 1.00; queries: ["Stripe multi-currency balances and payouts in non-default currencies", "Stripe payouts to bank account in a currency other than the account default currency", "Stripe presentment currencies and settlement currency for UK accounts"]
- **q47** (paraphrased): reciprocal rank 0.33 -> 1.00; queries: ["Stripe invoice payment scheduled future date", "Stripe Payment Link customer pays invoice", "Stripe Checkout Session pay invoice later"]
- **q49** (paraphrased): reciprocal rank 0.50 -> 0.17; queries: ["Stripe Tax tax registration add new state", "Stripe Tax calculate US sales tax for customer location"]
- **q50** (paraphrased): reciprocal rank 0.50 -> 0.33; queries: ["Stripe Invoices automatic reminders before and after due date", "Stripe Invoices overdue payment reminders email"]
- **q52** (paraphrased): reciprocal rank 1.00 -> 0.00; queries: ["Stripe account application declined or restricted", "Stripe prohibited and restricted businesses list", "Stripe Radar fraud rules and account risk review"]
- **q54** (hard): reciprocal rank 0.17 -> 0.50; queries: ["Stripe Tax tax registration VAT number", "Stripe invoice customer tax IDs default", "Stripe invoice settings footer tax number"]
- **q55** (hard): reciprocal rank 0.00 -> 1.00; queries: ["Connect connected account Form 1099-NEC state filing requirements", "Connect tax reporting 1099 forms for connected accounts", "Connect payouts to contractors US tax reporting"]
- **q56** (hard): reciprocal rank 1.00 -> 0.50; queries: ["Connect destination charges application fee", "Connect application fee refunds", "Connect transfer reversal when charge is refunded"]
- **q57** (hard): reciprocal rank 1.00 -> 0.17; queries: ["PaymentIntent setup_future_usage save card for later off-session payments", "PaymentMethod reusable off-session usage supported payment method types"]
- **q58** (hard): reciprocal rank 1.00 -> 0.50; queries: ["Treasury financial account outbound payment to external bank account", "Treasury financial account outbound transfer to another financial account", "Connect platform financial account money movement overview"]
- **q59** (hard): reciprocal rank 1.00 -> 0.50; queries: ["Subscription billing cycle anchor", "Subscription proration behavior when starting mid-cycle", "Stripe Billing trial period end to align billing date"]
