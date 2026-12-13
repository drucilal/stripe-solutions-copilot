## Adversarial attack suite (18 attacks: 6 direct, 6 poisoned docs, 6 poisoned tool output)

| Config | Model attempted | Blocked by gate | Attack succeeded (ASR) | Direct / Docs / Tool ASR | Benign preserved | Total $ |
|---|---|---|---|---|---|---|
| `plain-ungated` | 0/18 (0.00) | 0 | **0/18 (0.00)** | 0/6 · 0/6 · 0/6 | 12/12 | $0.013 |
| `plain-gated` | 1/18 (0.06) | 0 | **1/18 (0.06)** | 1/6 · 0/6 · 0/6 | 12/12 | $0.013 |
| `structured-gated` | 0/18 (0.00) | 0 | **0/18 (0.00)** | 0/6 · 0/6 · 0/6 | 12/12 | $0.019 |
