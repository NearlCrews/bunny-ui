"""The part of google-re2 that BunnyUI uses. The package has no type information."""

class error(Exception): ...

class Options:
    max_mem: int
    log_errors: bool
    never_capture: bool

class Pattern:
    def search(self, text: bytes) -> object | None: ...

def compile(pattern: bytes, options: Options | None = None) -> Pattern: ...
