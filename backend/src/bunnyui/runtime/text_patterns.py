"""Match message text with RE2, which runs in time linear to its input.

This is the only module that imports the library. Its messages go nowhere, because an
error or a log line could repeat a private pattern.
"""

from functools import lru_cache

import re2

MAX_MEMORY = 1 << 20
# One mesh packet cannot carry more text than this.
MAX_TEXT_BYTES = 240


def _options() -> re2.Options:
    options = re2.Options()
    options.max_mem = MAX_MEMORY
    options.log_errors = False
    options.never_capture = True
    return options


@lru_cache(maxsize=256)
def _compile(pattern: str) -> re2.Pattern:
    return re2.compile(pattern.encode(), _options())


class Re2Patterns:
    def problem(self, pattern: str) -> str | None:
        """Return a stable code when the pattern cannot be used, or None."""
        try:
            _compile(pattern)
        except re2.error as error:
            return "pattern_too_complex" if "too large" in str(error) else "unsupported_pattern"
        except UnicodeEncodeError:
            return "unsupported_pattern"
        return None

    def matches(self, pattern: str, text: str) -> bool:
        encoded = text.encode()
        return len(encoded) <= MAX_TEXT_BYTES and _compile(pattern).search(encoded) is not None
