# Simha AI capacity worksheet

This calculator makes **zero network requests**. It accepts no API key and does not test chat in production. Its quotas, costs, and modeled latency are assumptions supplied by the operator, not NVIDIA limits or observed timings.

From the repository root:

```sh
python3 scripts/simha_capacity_check.py \
  --rpm 120 --tpm 100000 --daily-requests 6000 --daily-tokens 8000000 \
  --prompt-tokens 700 --completion-tokens 300 --calls-per-reply 1 \
  --max-retries 2 --concurrency 8 --attempt-seconds 2 --max-queue-seconds 30 \
  --target 1000 --burst 20 \
  --usd-per-million-input 0.2 --usd-per-million-output 0.5
python3 -m unittest scripts.test_simha_capacity_check
```

All numbers in this example are **hypothetical**. Under these assumptions, the model fits 1,000 logical replies, reserving 3,000 upstream calls and 3,000,000 tokens for up to two retries per call. The modeled completion p95 is 6 seconds, the longest modeled queue wait is 12 seconds, and the illustrative full-budget cost is USD 0.87. The daily request ceiling is the tightest modeled steady-state limit, at 2,000 logical replies; burst limits are tested separately. None of these numbers are claims about the live service. If the price is unknown, omit both price flags; the output will report cost as null.

## What the estimate does and does not cover

- A single aggregate quota pool, an initially empty 24-hour day, one initial rush of concurrent demand, then evenly spaced requests.
- Rolling 60-second request and token budgets, fixed daily budgets, and a configurable number of worker slots. Every reply reserves its full retry budget at admission and holds one slot while attempts run serially. Delays from real provider retry hints, backoff, network jitter and model warm-up are not replayed; the latency output is a scenario estimate only.
- Supply realistic prompt sizes including instructions, history and attached context, and completion token budgets including reasoning tokens where applicable. Do not use just the tokens visibly streamed to the user. Count any auxiliary model calls via `--calls-per-reply`. If multiple features use a shared quota pool, include their demand or subtract their reserved budget first.
- Use stress runs with different token and latency assumptions, realistic daytime burst sizes, no-retry scenarios, and largest supported request sizes. Do not add quotas of different models together unless the operator confirms they are independent.

## Evidence needed before publishing “1,000 requests/day”

1. Confirm model/account quota scope, minute limits, daily limits, reset rules, and potential cost in the provider account or contract. Record the date and source, not credentials.
2. Measure upstream calls per logical reply, actual input/output usage, stream completion, first-token and total p95, timeouts and 429s in controlled staging using synthetic inputs. Check which telemetry includes reasoning and retries.
3. Load-test the actual app stack with a fake provider and synthetic accounts. Verify chat, cancellation, limits and queue behavior under sustained and burst demand. Only run small live-provider smoke tests within authorized spend limits.
4. State separately what was simulated, what staging actually measured, and what provider quotas the account can verify. A passing simulation does not verify production throughput, spend caps, or service-level guarantees.
