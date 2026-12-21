"""Checksum- and model-version-keyed cache for creative asset analysis."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any


class AssetCache:
    """In-memory and optional JSON-backed cache keyed by checksum and model version."""

    def __init__(self, cache_path: Path | None = None) -> None:
        self.cache_path = cache_path
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self.hits = 0
        self.misses = 0
        if cache_path and cache_path.is_file():
            try:
                loaded = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._entries = loaded
            except (OSError, json.JSONDecodeError):
                self._entries = {}

    @staticmethod
    def make_key(sha256: str, model_version: str, analysis_kind: str) -> str:
        return f"{sha256}:{model_version}:{analysis_kind}"

    def get(
        self, sha256: str, model_version: str, analysis_kind: str
    ) -> dict[str, Any] | None:
        key = self.make_key(sha256, model_version, analysis_kind)
        with self._lock:
            value = self._entries.get(key)
            if value is not None:
                self.hits += 1
                return dict(value)
            self.misses += 1
            return None

    def set(
        self,
        sha256: str,
        model_version: str,
        analysis_kind: str,
        payload: dict[str, Any],
    ) -> None:
        key = self.make_key(sha256, model_version, analysis_kind)
        with self._lock:
            self._entries[key] = dict(payload)
            if self.cache_path is not None:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_text(
                    json.dumps(self._entries, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
