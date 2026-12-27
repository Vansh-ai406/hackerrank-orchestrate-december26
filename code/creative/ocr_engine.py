"""OCR extraction with optional PaddleOCR/Tesseract backends and safe fallback."""

from __future__ import annotations

import atexit
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from typing import Any

from PIL import Image


REGULATED_OR_RISKY_CLAIM_PATTERNS = (
    r"\b100%\s+(?:guaranteed|free|safe|effective)\b",
    r"\bguaranteed\b",
    r"\bcure[sd]?\b",
    r"\bapr\b",
    r"\bfda[- ]approved\b",
    r"\bclinically\s+proven\b",
    r"\bno\s+risk\b",
)

CTA_PHRASES = (
    "shop now",
    "order now",
    "learn more",
    "sign up",
    "install now",
    "download",
    "get quote",
    "get directions",
    "apply now",
    "start trial",
    "book now",
)


@dataclass
class OCRResult:
    texts: list[str] = field(default_factory=list)
    regions: list[dict[str, Any]] = field(default_factory=list)
    language_or_script: str | None = None
    cta_candidates: list[str] = field(default_factory=list)
    offer_candidates: list[str] = field(default_factory=list)
    promotional_claims: list[str] = field(default_factory=list)
    engine: str = "none"
    status: str = "unavailable"
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "texts": list(self.texts),
            "regions": list(self.regions),
            "language_or_script": self.language_or_script,
            "cta_candidates": list(self.cta_candidates),
            "offer_candidates": list(self.offer_candidates),
            "promotional_claims": list(self.promotional_claims),
            "engine": self.engine,
            "status": self.status,
            "warnings": list(self.warnings),
        }


def classify_extracted_texts(texts: list[str]) -> dict[str, Any]:
    joined = " ".join(texts)
    lowered = joined.casefold()
    ctas = [phrase for phrase in CTA_PHRASES if phrase in lowered]
    offers = re.findall(
        r"(?:\$\s*\d+(?:\.\d+)?\s*(?:off|bonus|credit)?|\d+%\s*off|free\s+[a-z]+)",
        joined,
        re.I,
    )
    claims = []
    for pattern in REGULATED_OR_RISKY_CLAIM_PATTERNS:
        claims.extend(re.findall(pattern, joined, re.I))
    script = None
    if re.search(r"[áéíóúñ¿¡]", joined, re.I):
        script = "latin_spanish_or_accented"
    elif re.search(r"[a-zA-Z]", joined):
        script = "latin"
    return {
        "language_or_script": script,
        "cta_candidates": sorted(set(ctas)),
        "offer_candidates": sorted({item.strip() for item in offers if item.strip()}),
        "promotional_claims": sorted({item.strip() for item in claims if item.strip()}),
    }


_WINRT_OCR_SCRIPT = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
$ocrEngine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq '__EXIT__') { break }
    $path = $line.Trim()
    try {
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        try {
            $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $res = Await ($ocrEngine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            $lines = @($res.Lines | ForEach-Object { $_.Text })
            @{ ok = $true; text = $res.Text; lines = $lines } | ConvertTo-Json -Compress
        } finally {
            $stream.Dispose()
        }
    } catch {
        @{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
    }
}
"""


class _WinRTOCRWorker:
    """Persistent Windows.Media.Ocr worker process to avoid repeated PowerShell startup."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        atexit.register(self.close)

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", _WINRT_OCR_SCRIPT],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
            )
        return self._proc

    def recognize(self, image_path: str) -> dict[str, Any]:
        with self._lock:
            proc = self._ensure_started()
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(image_path + "\n")
            proc.stdin.flush()
            raw = proc.stdout.readline()
            if not raw:
                raise RuntimeError("Windows OCR worker returned empty output.")
            return json.loads(raw)

    def close(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    if self._proc.stdin:
                        self._proc.stdin.write("__EXIT__\n")
                        self._proc.stdin.flush()
                    self._proc.wait(timeout=2)
                except Exception:
                    self._proc.kill()
                finally:
                    self._proc = None


_WINRT_WORKER = _WinRTOCRWorker()


class OCREngine:
    """Runs OCR on image bytes using PaddleOCR, Tesseract, Windows WinRT OCR, or fallback."""

    def __init__(self, preferred_backend: str = "auto") -> None:
        self.preferred_backend = preferred_backend
        self._paddle_instance: Any = None

    def available_backend(self) -> str | None:
        if self.preferred_backend == "none":
            return None
        if self.preferred_backend in {"auto", "paddleocr"}:
            try:
                import paddleocr  # noqa: F401

                return "paddleocr"
            except ImportError:
                if self.preferred_backend == "paddleocr":
                    return None
        if self.preferred_backend in {"auto", "pytesseract"}:
            try:
                import pytesseract  # noqa: F401

                tesseract_cmd = getattr(pytesseract.pytesseract, "tesseract_cmd", "tesseract")
                if shutil.which(tesseract_cmd) or os.path.isfile(tesseract_cmd):
                    return "pytesseract"
            except ImportError:
                pass
            if self.preferred_backend == "pytesseract":
                return None
        if self.preferred_backend in {"auto", "windows_winrt"} and sys.platform == "win32":
            return "windows_winrt"
        return None

    def extract_from_image_bytes(self, data: bytes) -> OCRResult:
        try:
            with Image.open(io.BytesIO(data)) as source:
                image = source.convert("RGB")
                width, height = image.size
        except (OSError, ValueError) as error:
            return OCRResult(
                engine="none",
                status="error",
                warnings=[f"Unable to decode image for OCR: {error}"],
            )

        backend = self.available_backend()
        if backend == "paddleocr":
            try:
                import numpy as np
                from paddleocr import PaddleOCR

                if self._paddle_instance is None:
                    self._paddle_instance = PaddleOCR(use_angle_cls=True, lang="en")
                raw = self._paddle_instance.ocr(np.array(image), cls=True)
                texts: list[str] = []
                regions: list[dict[str, Any]] = []
                for block in raw or []:
                    for item in block or []:
                        box, (text, conf) = item[0], item[1]
                        cleaned = str(text).strip()
                        if cleaned:
                            texts.append(cleaned)
                            regions.append(
                                {
                                    "text": cleaned,
                                    "confidence": round(float(conf), 4),
                                    "bbox": box,
                                }
                            )
                classified = classify_extracted_texts(texts)
                return OCRResult(
                    texts=texts,
                    regions=regions,
                    language_or_script=classified["language_or_script"],
                    cta_candidates=classified["cta_candidates"],
                    offer_candidates=classified["offer_candidates"],
                    promotional_claims=classified["promotional_claims"],
                    engine="paddleocr",
                    status="completed",
                )
            except Exception as error:
                return OCRResult(
                    engine="paddleocr",
                    status="error",
                    warnings=[f"PaddleOCR failed cleanly: {error}"],
                )

        if backend == "pytesseract":
            try:
                import pytesseract

                data_dict = pytesseract.image_to_data(
                    image, output_type=pytesseract.Output.DICT
                )
                texts = []
                regions = []
                for index, word in enumerate(data_dict.get("text", [])):
                    cleaned = str(word).strip()
                    if not cleaned:
                        continue
                    conf_raw = float(data_dict.get("conf", [-1])[index])
                    texts.append(cleaned)
                    regions.append(
                        {
                            "text": cleaned,
                            "confidence": round(max(0.0, conf_raw / 100.0), 4),
                            "bbox": [
                                int(data_dict["left"][index]),
                                int(data_dict["top"][index]),
                                int(data_dict["width"][index]),
                                int(data_dict["height"][index]),
                            ],
                            "image_size": [width, height],
                        }
                    )
                classified = classify_extracted_texts(texts)
                return OCRResult(
                    texts=texts,
                    regions=regions,
                    language_or_script=classified["language_or_script"],
                    cta_candidates=classified["cta_candidates"],
                    offer_candidates=classified["offer_candidates"],
                    promotional_claims=classified["promotional_claims"],
                    engine="pytesseract",
                    status="completed",
                )
            except Exception as error:
                return OCRResult(
                    engine="pytesseract",
                    status="error",
                    warnings=[f"Tesseract OCR failed cleanly: {error}"],
                )

        if backend == "windows_winrt":
            tmp_path: str | None = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                    tmp_path = tmp.name
                    image.save(tmp, format="PNG")
                payload = _WINRT_WORKER.recognize(os.path.abspath(tmp_path))
                if not payload.get("ok"):
                    raise RuntimeError(payload.get("error") or "WinRT OCR failure")
                raw_lines = [str(line).strip() for line in (payload.get("lines") or []) if str(line).strip()]
                if not raw_lines and str(payload.get("text") or "").strip():
                    raw_lines = [str(payload["text"]).strip()]
                classified = classify_extracted_texts(raw_lines)
                return OCRResult(
                    texts=raw_lines,
                    regions=[{"text": line, "confidence": None, "bbox": None} for line in raw_lines],
                    language_or_script=classified["language_or_script"],
                    cta_candidates=classified["cta_candidates"],
                    offer_candidates=classified["offer_candidates"],
                    promotional_claims=classified["promotional_claims"],
                    engine="windows_winrt",
                    status="completed",
                )
            except Exception as error:
                return OCRResult(
                    engine="windows_winrt",
                    status="error",
                    warnings=[f"Windows OCR failed cleanly: {error}"],
                )
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass

        return OCRResult(
            engine="none",
            status="unavailable",
            warnings=[
                "No local OCR engine (paddleocr/pytesseract/windows_winrt) is available; OCR text could not be extracted from pixels."
            ],
        )
