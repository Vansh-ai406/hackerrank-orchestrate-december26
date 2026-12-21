"""Optional OpenAI-compatible vision client with token and cost accounting."""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from typing import Any


def _float_env(name: str) -> float | None:
    raw = os.getenv(name)
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


class VisionClient:
    """Calls a configured vision endpoint to extract structured creative observations."""

    def __init__(
        self,
        endpoint: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        provider: str | None = None,
        timeout_seconds: int = 45,
    ) -> None:
        self.endpoint = endpoint or os.getenv("CAMPAIGN_VISION_ENDPOINT") or os.getenv("CAMPAIGN_LLM_ENDPOINT")
        self.model = model or os.getenv("CAMPAIGN_VISION_MODEL") or os.getenv("CAMPAIGN_LLM_MODEL") or "vision-unavailable"
        self.api_key = api_key or os.getenv("CAMPAIGN_VISION_API_KEY") or os.getenv("CAMPAIGN_LLM_API_KEY")
        self.provider = provider or os.getenv("CAMPAIGN_VISION_PROVIDER") or os.getenv("CAMPAIGN_LLM_PROVIDER") or "none"
        self.timeout_seconds = timeout_seconds

    @property
    def is_configured(self) -> bool:
        return bool(self.endpoint and self.model and self.model != "vision-unavailable")

    @property
    def model_version(self) -> str:
        return f"{self.provider}:{self.model}" if self.is_configured else "deterministic-pillow-v1"

    def analyze_image(
        self,
        image_bytes: bytes,
        mime_type: str = "image/jpeg",
        campaign_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.is_configured:
            return {
                "status": "unavailable",
                "observations": [],
                "warnings": [
                    "Vision model endpoint is not configured; using deterministic local image checks only."
                ],
                "model_usage": {
                    "provider": "none",
                    "name": "deterministic-pillow-v1",
                    "calls": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "estimated_cost_usd": 0.0,
                },
            }

        encoded = base64.b64encode(image_bytes).decode("ascii")
        context_text = json.dumps(campaign_context or {}, ensure_ascii=False)
        payload = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Inspect the creative image objectively. Return JSON with keys: "
                        "observations (array of {type, value, confidence}), visible_text (array of strings), "
                        "offer_mismatch (boolean), warnings (array of strings). "
                        "Only report what is directly visible; never invent unobservable facts."
                    ),
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": f"Campaign context: {context_text}",
                        },
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{encoded}"},
                        },
                    ],
                },
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(
            self.endpoint or "",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                raw = json.loads(response.read().decode("utf-8"))
            content = raw["choices"][0]["message"]["content"]
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
            parsed = json.loads(content)
            usage = raw.get("usage") or {}
            input_tokens = int(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0)
            output_tokens = int(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0)
            in_rate = _float_env("CAMPAIGN_VISION_INPUT_COST_PER_MILLION") or _float_env("CAMPAIGN_LLM_INPUT_COST_PER_MILLION")
            out_rate = _float_env("CAMPAIGN_VISION_OUTPUT_COST_PER_MILLION") or _float_env("CAMPAIGN_LLM_OUTPUT_COST_PER_MILLION")
            cost = (
                round((input_tokens * in_rate + output_tokens * out_rate) / 1_000_000, 8)
                if in_rate is not None and out_rate is not None
                else None
            )
            return {
                "status": "completed",
                "observations": parsed.get("observations") or [],
                "visible_text": parsed.get("visible_text") or [],
                "offer_mismatch": bool(parsed.get("offer_mismatch", False)),
                "warnings": parsed.get("warnings") or [],
                "model_usage": {
                    "provider": self.provider,
                    "name": self.model,
                    "calls": 1,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "estimated_cost_usd": cost,
                },
            }
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, json.JSONDecodeError) as error:
            return {
                "status": "error",
                "observations": [],
                "warnings": [f"Vision endpoint failed cleanly; fell back to deterministic analysis ({error})."],
                "model_usage": {
                    "provider": self.provider,
                    "name": self.model,
                    "calls": 1,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "estimated_cost_usd": None,
                },
            }
