"""Inspect the pinned SDK without importing native 2.8 protobuf definitions."""

from __future__ import annotations

import ast
import hashlib
import json
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
TAG = "2.7.11"
FILES = ("stream_interface.py", "mesh_interface.py")


def main() -> None:
    evidence: list[dict[str, object]] = []
    for filename in FILES:
        url = f"https://raw.githubusercontent.com/meshtastic/python/{TAG}/meshtastic/{filename}"
        with urllib.request.urlopen(url, timeout=15) as response:
            raw = response.read()
        tree = ast.parse(raw)
        methods = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
        interesting = [
            {"name": node.name, "line": node.lineno, "end_line": node.end_lineno}
            for node in methods
            if node.name
            in {"__reader", "_handleFromRadio", "_sendToRadioImpl", "_readBytes", "_writeBytes"}
        ]
        evidence.append(
            {
                "file": filename,
                "url": url,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "methods": interesting,
            }
        )
    checked = datetime.now(UTC).date().isoformat()
    print(json.dumps({"sdk_tag": TAG, "checked": checked, "evidence": evidence}, indent=2))


if __name__ == "__main__":
    main()
