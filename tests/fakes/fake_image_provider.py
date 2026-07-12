"""Deterministic image provider used by workflow contract tests."""

from __future__ import annotations

from pathlib import Path


class FakeImageProvider:
    def __init__(self, fixture: Path, *, fail_on: set[str] | None = None):
        self.fixture = Path(fixture)
        self.fail_on = set(fail_on or ())
        self.calls: list[str] = []

    def generate(self, asset_id: str) -> bytes:
        self.calls.append(asset_id)
        if asset_id in self.fail_on:
            raise RuntimeError("deterministic provider interruption")
        return self.fixture.read_bytes()
