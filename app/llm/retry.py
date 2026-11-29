"""Trying again when the AI company says "too many requests, slow down".

What it does: free tiers allow only a few requests per minute. When we go
over, the company answers "429 Too Many Requests", often with a header
saying how many seconds to wait. Servers also sometimes fail for a moment
(errors 500-599, or the network drops). In all these cases this file waits a
little and tries again: 1 second, then 2, then 4... up to a limit.

Some errors are not worth retrying, for example a wrong API key. Those stop
at once with a clear message (ProviderError).

Example: Groq's free tier allows about 30 requests a minute. If the demo
sends 35 quickly, the last few get a 429 with "retry-after: 2". We wait two
seconds and they go through.
"""
import random
import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


class ProviderError(RuntimeError):
    """The AI company refused or failed, and trying again will not help."""


class RetryableError(RuntimeError):
    """A failure that may go away if we wait (rate limit, busy server, network blip)."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        # Seconds the company asked us to wait, if it said.
        self.retry_after = retry_after


def call_with_retries(
    fn: Callable[[], T],
    *,
    max_retries: int,
    base_delay: float,
    max_wait: float,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Run fn(); if it raises RetryableError, wait and try again, up to max_retries more times."""
    attempt = 0
    while True:
        try:
            return fn()
        except RetryableError as err:
            # Step 1: out of tries? Give up with a clear message.
            if attempt >= max_retries:
                raise ProviderError(f"{err} (gave up after {attempt + 1} tries)") from err
            # Step 2: work out how long to wait. Use the company's number if it
            # gave one, otherwise double each time (1s, 2s, 4s...) plus a little
            # randomness so many workers do not all retry at the same moment.
            wait = err.retry_after if err.retry_after is not None else base_delay * (2 ** attempt)
            wait += random.uniform(0, base_delay / 2)
            # Step 3: a very long wait usually means the DAILY free limit is used
            # up. Do not freeze the app for an hour; stop and say so.
            if wait > max_wait:
                raise ProviderError(
                    f"{err}. The company asked us to wait {wait:.0f} seconds, which is longer than "
                    f"GAT_MODEL_RETRY_MAX_WAIT_SECONDS ({max_wait:.0f}). The free limit for today may be "
                    "used up: wait, or switch model or provider."
                ) from err
            # Step 4: wait, then loop round and try again.
            sleep(wait)
            attempt += 1
