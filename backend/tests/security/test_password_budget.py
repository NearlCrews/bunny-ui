"""Concurrent password verification stays within the process memory budget."""

from concurrent.futures import ThreadPoolExecutor
from threading import Condition, Event
from unittest.mock import patch

from argon2 import PasswordHasher
from bunnyui.security.passwords import Argon2Passwords


def test_parallel_password_operations_are_bounded_across_adapter_instances() -> None:
    condition, release = Condition(), Event()
    active = peak = 0

    def verify(_self: PasswordHasher, _encoded: str, _password: str) -> bool:
        nonlocal active, peak
        with condition:
            active += 1
            peak = max(peak, active)
            condition.notify_all()
        try:
            assert release.wait(5)
            return True
        finally:
            with condition:
                active -= 1

    with (
        patch.object(PasswordHasher, "verify", new=verify),
        ThreadPoolExecutor(max_workers=8) as pool,
    ):
        futures = [
            pool.submit(Argon2Passwords().verify, "synthetic", "synthetic") for _ in range(8)
        ]
        try:
            with condition:
                assert condition.wait_for(lambda: active >= 2, timeout=3)
                assert not condition.wait_for(lambda: active > 2, timeout=0.1)
        finally:
            release.set()
        assert all(future.result(timeout=3) for future in futures)
        assert peak == 2
