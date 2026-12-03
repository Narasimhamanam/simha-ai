#!/usr/bin/env python3
"""Offline, deterministic Simha provider-capacity estimate. Makes no network calls."""

import argparse
from collections import deque
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
import heapq
import json
import math


DAY = 86_400
MINUTE = 60


@dataclass(frozen=True)
class Capacity:
    rpm: int
    tpm: int
    daily_requests: int
    daily_tokens: int
    prompt_tokens: int
    completion_tokens: int
    attempts: int
    calls_per_reply: int
    concurrency: int
    attempt_seconds: float
    max_queue_seconds: float

    @property
    def request_cost(self):
        return self.attempts * self.calls_per_reply

    @property
    def token_cost(self):
        return self.request_cost * (self.prompt_tokens + self.completion_tokens)

    def ceilings(self):
        """Necessary ceilings, not a guarantee of operational provider capacity."""
        return {
            "provider_rpm": self.rpm * 1_440 // self.request_cost,
            "provider_tpm": self.tpm * 1_440 // self.token_cost,
            "provider_daily_requests": self.daily_requests // self.request_cost,
            "provider_daily_tokens": self.daily_tokens // self.token_cost,
            "concurrency": self.concurrency * math.floor(DAY / (self.request_cost * self.attempt_seconds)),
        }


def simulate(config: Capacity, target: int, burst: int) -> dict:
    """Simulate a conservative dispatch burst within one empty 24h window.

    Each logical reply reserves its worst-case calls/tokens at admission.
    Attempts within each reply run serially, holding a single worker slot.
    """
    if not 0 <= burst <= target:
        raise ValueError("burst must be between zero and target")
    request_cost = config.request_cost
    token_cost = config.token_cost
    window_capacity = min(config.rpm // request_cost, config.tpm // token_cost)
    daily_capacity = min(config.daily_requests // request_cost, config.daily_tokens // token_cost)
    runtime = config.request_cost * config.attempt_seconds
    service_slots = [0.0] * config.concurrency
    window = deque()
    time_cursor = 0.0
    waits = []
    dropped = {"minute_budget": 0, "daily_budget": 0, "queue_deadline": 0, "outside_day": 0}

    for i in range(target):
        # An immediate burst plus the remaining load spread over the same day.
        arrival = 0.0 if i < burst else (i - burst + 1) * DAY / (target - burst + 1)
        if not window_capacity:
            dropped["minute_budget"] += 1
            continue
        if len(waits) >= daily_capacity:
            dropped["daily_budget"] += 1
            continue
        start = max(arrival, time_cursor, service_slots[0])
        while window and window[0] + MINUTE <= start:
            window.popleft()
        if len(window) >= window_capacity:
            start = window[0] + MINUTE
        if start - arrival > config.max_queue_seconds:
            dropped["queue_deadline"] += 1
            continue
        if start + runtime > DAY:
            dropped["outside_day"] += 1
            continue
        while window and window[0] + MINUTE <= start:
            window.popleft()
        window.append(start)
        time_cursor = start
        heapq.heapreplace(service_slots, start + runtime)
        waits.append(start - arrival)

    ordered = sorted(waits)
    return {
        "target": target, "burst": burst, "completed_in_simulation": len(waits),
        "not_completed": dropped,
        "p95_modeled_completion_seconds": (
            round(ordered[math.ceil(len(ordered) * 0.95) - 1] + runtime, 3) if ordered else None
        ),
        "max_queue_seconds_observed": round(max(waits), 3) if waits else None,
        "attempts_reserved": len(waits) * request_cost,
        "tokens_reserved": len(waits) * token_cost,
    }


def estimate_cost(config: Capacity, count: int, input_price: Decimal, output_price: Decimal):
    """Estimate upper bound from user-supplied USD per million tokens."""
    return count * config.request_cost * (
        config.prompt_tokens * input_price + config.completion_tokens * output_price
    ) / Decimal(1_000_000)


def positive_int(value):
    result = int(value)
    if result < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return result


def non_negative_float(value):
    result = float(value)
    if not math.isfinite(result) or not 0 <= result <= DAY:
        raise argparse.ArgumentTypeError("must be finite and between 0 and 86400")
    return result


def price(value):
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("must be a decimal price") from exc
    if not result.is_finite() or result < 0:
        raise argparse.ArgumentTypeError("must be finite and nonnegative")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("rpm", "tpm", "daily-requests", "daily-tokens", "prompt-tokens", "completion-tokens"):
        parser.add_argument(f"--{name}", type=positive_int, required=True)
    parser.add_argument("--calls-per-reply", type=positive_int, default=1)
    parser.add_argument("--max-retries", type=int, default=2, help="budgeted per call; use zero to model a best case")
    parser.add_argument("--concurrency", type=positive_int, default=4)
    parser.add_argument("--attempt-seconds", type=non_negative_float, default=4.0)
    parser.add_argument("--max-queue-seconds", type=non_negative_float, default=30.0)
    parser.add_argument("--target", type=positive_int, default=1000)
    parser.add_argument("--burst", type=int, default=10, help="target requests arriving simultaneously at start")
    parser.add_argument("--usd-per-million-input", type=price)
    parser.add_argument("--usd-per-million-output", type=price)
    args = parser.parse_args()
    if args.target > 100_000 or args.concurrency > 10_000 or not 0 <= args.max_retries <= 20:
        parser.error("target <= 100000, concurrency <= 10000, and max retries 0–20 required")
    if not 0 <= args.burst <= args.target or args.attempt_seconds < 0.001:
        parser.error("burst must be between zero and target; attempt seconds must be at least 0.001")
    if (args.usd_per_million_input is None) != (args.usd_per_million_output is None):
        parser.error("supply both prices or neither")
    config = Capacity(
        args.rpm, args.tpm, args.daily_requests, args.daily_tokens, args.prompt_tokens,
        args.completion_tokens, 1 + args.max_retries, args.calls_per_reply,
        args.concurrency, args.attempt_seconds, args.max_queue_seconds,
    )
    outcome = simulate(config, args.target, args.burst)
    report = {
        "kind": "offline_simulation_not_provider_verified",
        "assumptions": asdict(config),
        "theoretical_daily_reply_ceilings": config.ceilings(),
        "simulation": outcome,
        "budgeted_target_upstream_calls": args.target * config.request_cost,
        "budgeted_target_upstream_tokens": args.target * config.token_cost,
        "estimated_target_cost_usd": (
            format(estimate_cost(config, args.target, args.usd_per_million_input,
                                 args.usd_per_million_output), "f")
            if args.usd_per_million_input is not None else None
        ),
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
