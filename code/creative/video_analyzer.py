"""Video creative inspection with configurable frame sampling, timestamp preservation, and safe fallback."""

from __future__ import annotations

import atexit
import base64
import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from PIL import Image

from creative.asset_cache import AssetCache
from creative.image_analyzer import _extract_pillow_features, _safe_resolve
from creative.ocr_engine import OCREngine
from creative.vision_client import VisionClient


def _mp4_duration_seconds(data: bytes) -> float | None:
    marker = data.find(b"mvhd")
    if marker < 0 or marker + 24 > len(data):
        return None
    version = data[marker + 4]
    if version == 0 and marker + 24 <= len(data):
        timescale, duration = struct.unpack(">II", data[marker + 16 : marker + 24])
    elif version == 1 and marker + 32 <= len(data):
        timescale = struct.unpack(">I", data[marker + 24 : marker + 28])[0]
        duration = struct.unpack(">Q", data[marker + 28 : marker + 36])[0]
    else:
        return None
    return round(duration / timescale, 2) if timescale else None


def _sample_frames_with_cv2(
    path: Path, timestamps_ms: list[int]
) -> list[tuple[int, bytes]]:
    import cv2  # type: ignore

    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise ValueError(f"OpenCV could not open video file: {path}")
    frames: list[tuple[int, bytes]] = []
    try:
        for ts_ms in timestamps_ms:
            capture.set(cv2.CAP_PROP_POS_MSEC, float(ts_ms))
            ok, frame = capture.read()
            if not ok:
                continue
            ok_enc, buf = cv2.imencode(".jpg", frame)
            if ok_enc:
                frames.append((int(ts_ms), bytes(buf)))
    finally:
        capture.release()
    return frames


def _sample_frames_with_ffmpeg(
    path: Path, timestamps_ms: list[int]
) -> list[tuple[int, bytes]]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return []
    frames: list[tuple[int, bytes]] = []
    with tempfile.TemporaryDirectory() as tmpdir:
        for index, ts_ms in enumerate(timestamps_ms):
            out_file = Path(tmpdir) / f"frame_{index}.jpg"
            seconds = ts_ms / 1000.0
            try:
                proc = subprocess.run(
                    [
                        ffmpeg,
                        "-y",
                        "-loglevel",
                        "error",
                        "-ss",
                        f"{seconds:.3f}",
                        "-i",
                        str(path),
                        "-frames:v",
                        "1",
                        str(out_file),
                    ],
                    capture_output=True,
                    check=False,
                    timeout=20,
                )
            except (subprocess.SubprocessError, OSError):
                continue
            if proc.returncode == 0 and out_file.is_file():
                frames.append((int(ts_ms), out_file.read_bytes()))
    return frames


_WINDOWS_MEDIA_WORKER_SCRIPT = r"""
Add-Type -AssemblyName PresentationCore,WindowsBase,System.Xaml
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line -or $line -eq '__EXIT__') { break }
    $parts = $line.Split('|')
    if ($parts.Length -lt 3) {
        Write-Output '{"ok":false,"error":"Invalid request"}'
        continue
    }
    $videoPath = $parts[0]
    $outDir = $parts[1]
    $timestampsCsv = $parts[2]
    $player = New-Object System.Windows.Media.MediaPlayer
    try {
        $player.ScrubbingEnabled = $true
        $player.Volume = 0
        $player.Open([Uri]::new($videoPath))
        $sw = [Diagnostics.Stopwatch]::StartNew()
        while (-not $player.HasVideo -and $sw.ElapsedMilliseconds -lt 2500) {
            [System.Windows.Threading.Dispatcher]::CurrentDispatcher.Invoke([Action]{}, [System.Windows.Threading.DispatcherPriority]::Background)
            Start-Sleep -Milliseconds 20
        }
        if (-not $player.HasVideo) {
            Write-Output '{"ok":false,"error":"Timed out opening video stream"}'
            continue
        }
        $w = [Math]::Max(320, [int]$player.NaturalVideoWidth)
        $h = [Math]::Max(180, [int]$player.NaturalVideoHeight)
        $player.Play()
        Start-Sleep -Milliseconds 80
        $player.Pause()
        $results = @()
        foreach ($rawTs in $timestampsCsv.Split(',')) {
            $ts = [int]$rawTs
            $player.Position = [TimeSpan]::FromMilliseconds($ts)
            Start-Sleep -Milliseconds 120
            $dv = New-Object System.Windows.Media.DrawingVisual
            $dc = $dv.RenderOpen()
            $dc.DrawVideo($player, (New-Object System.Windows.Rect(0, 0, $w, $h)))
            $dc.Close()
            $rtb = New-Object System.Windows.Media.Imaging.RenderTargetBitmap($w, $h, 96, 96, [System.Windows.Media.PixelFormats]::Pbgra32)
            $rtb.Render($dv)
            $enc = New-Object System.Windows.Media.Imaging.JpegBitmapEncoder
            $enc.QualityLevel = 80
            $enc.Frames.Add([System.Windows.Media.Imaging.BitmapFrame]::Create($rtb))
            $outPath = Join-Path $outDir ("frame_" + $ts + ".jpg")
            $fs = [System.IO.File]::Create($outPath)
            try { $enc.Save($fs) } finally { $fs.Dispose() }
            $results += @{ timestamp_ms = $ts; path = $outPath }
        }
        @{ ok = $true; width = $w; height = $h; frames = $results } | ConvertTo-Json -Compress -Depth 4
    } catch {
        @{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress
    } finally {
        $player.Close()
    }
}
"""


class _WindowsMediaWorker:
    """Persistent STA PowerShell MediaPlayer worker for fast MP4 frame extraction."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        atexit.register(self.close)

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                [
                    "powershell",
                    "-STA",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    _WINDOWS_MEDIA_WORKER_SCRIPT,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
            )
        return self._proc

    def extract(self, video_path: str, out_dir: str, timestamps_csv: str) -> dict[str, Any]:
        with self._lock:
            proc = self._ensure_started()
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(f"{video_path}|{out_dir}|{timestamps_csv}\n")
            proc.stdin.flush()
            raw = proc.stdout.readline()
            if not raw:
                raise RuntimeError("Windows MediaPlayer worker returned empty output.")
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


_WINDOWS_MEDIA_WORKER = _WindowsMediaWorker()


def _sample_frames_with_windows_media(
    path: Path, timestamps_ms: list[int]
) -> list[tuple[int, bytes]]:
    if sys.platform != "win32" or not timestamps_ms:
        return []
    with tempfile.TemporaryDirectory() as tmpdir:
        try:
            payload = _WINDOWS_MEDIA_WORKER.extract(
                str(path.resolve()),
                tmpdir,
                ",".join(str(ts) for ts in timestamps_ms),
            )
        except Exception:
            return []
        if not payload.get("ok"):
            return []
        frames: list[tuple[int, bytes]] = []
        for item in payload.get("frames") or []:
            frame_file = Path(str(item.get("path") or ""))
            if frame_file.is_file():
                frames.append((int(item["timestamp_ms"]), frame_file.read_bytes()))
        return frames


def _thumbnail_data_url(frame_bytes: bytes, max_width: int = 180) -> str | None:
    try:
        with Image.open(io.BytesIO(frame_bytes)) as src:
            img = src.convert("RGB")
            ratio = max_width / max(img.width, 1)
            if ratio < 1.0:
                img = img.resize((max_width, max(1, int(img.height * ratio))))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=72)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except (OSError, ValueError):
        return None


def analyze_video_asset(
    path: Path,
    asset_id: str,
    dataset_root: Path | None = None,
    cache: AssetCache | None = None,
    ocr_engine: OCREngine | None = None,
    vision_client: VisionClient | None = None,
    sample_timestamps_ms: list[int] | None = None,
    segment_metrics: list[dict[str, Any]] | None = None,
    max_frames: int = 4,
    campaign_context: dict[str, Any] | None = None,
    extract_frames: bool = True,
) -> dict[str, Any]:
    """Extract metadata, sample representative frames when decoders exist, and preserve timestamps."""
    try:
        safe_path = _safe_resolve(path, dataset_root)
    except ValueError as error:
        return {
            "asset_id": asset_id,
            "path": str(path),
            "analysis_status": "invalid_path",
            "sha256": None,
            "frames": [],
            "ocr_text": [],
            "warnings": [str(error)],
            "review_required": True,
            "review_reasons": ["Video asset path failed security boundary validation."],
        }

    if not safe_path.is_file():
        return {
            "asset_id": asset_id,
            "path": str(path),
            "analysis_status": "missing",
            "sha256": None,
            "frames": [],
            "ocr_text": [],
            "warnings": [f"Creative video file not found: {safe_path}"],
            "review_required": True,
            "review_reasons": ["Referenced creative video file is missing."],
        }

    data = safe_path.read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    display_path = (
        safe_path.relative_to(dataset_root.resolve()).as_posix()
        if dataset_root is not None
        else str(path)
    )
    duration_seconds = _mp4_duration_seconds(data)
    if duration_seconds is None:
        return {
            "asset_id": asset_id,
            "path": display_path,
            "sha256": sha256,
            "frames": [],
            "ocr_text": [],
            "warnings": ["Video file lacks valid MP4 mvhd timing metadata."],
            "review_required": True,
            "review_reasons": ["Video container metadata could not be verified."],
        }

    segment_summaries = [
        {
            "segment_report_id": row.get("segment_report_id"),
            "segment_start_ms": int(row.get("segment_start_ms") or 0),
            "segment_end_ms": int(row.get("segment_end_ms") or 0),
            "playbacks_at_start": int(row.get("playbacks_at_start") or 0),
            "cta_clicks": int(row.get("cta_clicks") or 0),
        }
        for row in (segment_metrics or [])
    ]

    client = vision_client or VisionClient()
    if cache is not None and sample_timestamps_ms is None and ocr_engine is None:
        full_cached = cache.get(sha256, client.model_version, "video_full_v1")
        if full_cached is not None:
            return {
                **full_cached,
                "asset_id": asset_id,
                "path": display_path,
                "segment_metrics": segment_summaries,
            }

    duration_ms = int(duration_seconds * 1000)
    if sample_timestamps_ms is None:
        raw_points = [0, min(1000, duration_ms // 4), duration_ms // 2, max(0, duration_ms - 1000)]
    else:
        raw_points = list(sample_timestamps_ms)
    timestamps = sorted({max(0, min(duration_ms, int(ts))) for ts in raw_points})[: max(1, max_frames)]

    warnings: list[str] = []
    sampled_frames: list[tuple[int, bytes]] = []
    decoder_used = "none"
    if extract_frames:
        try:
            sampled_frames = _sample_frames_with_cv2(safe_path, timestamps)
            decoder_used = "opencv"
        except ImportError:
            sampled_frames = _sample_frames_with_ffmpeg(safe_path, timestamps)
            if sampled_frames:
                decoder_used = "ffmpeg"
            else:
                sampled_frames = _sample_frames_with_windows_media(safe_path, timestamps)
                if sampled_frames:
                    decoder_used = "windows_media"
        except Exception as error:
            warnings.append(f"Video frame extraction failed cleanly: {error}")

    frame_results: list[dict[str, Any]] = []
    all_ocr_texts: list[str] = []
    ocr = ocr_engine or OCREngine()
    last_ocr_engine = "none"
    last_ocr_status = "unavailable"

    for ts_ms, frame_bytes in sampled_frames:
        frame_sha = hashlib.sha256(frame_bytes).hexdigest()
        ocr_res = ocr.extract_from_image_bytes(frame_bytes).to_dict()
        last_ocr_engine = str(ocr_res.get("engine") or last_ocr_engine)
        last_ocr_status = str(ocr_res.get("status") or last_ocr_status)
        all_ocr_texts.extend(ocr_res.get("texts") or [])
        frame_obs: list[dict[str, Any]] = []
        try:
            pstats = _extract_pillow_features(frame_bytes)
            frame_obs.append(
                {
                    "type": "foreground_tone",
                    "value": pstats["tone"],
                    "confidence": round(max(pstats["dark_share"], pstats["light_share"]), 3),
                }
            )
        except (OSError, ValueError):
            pass

        vision_res = (
            cache.get(frame_sha, client.model_version, "video_frame_vision")
            if cache
            else None
        )
        if vision_res is None:
            vision_res = client.analyze_image(
                frame_bytes, mime_type="image/jpeg", campaign_context=campaign_context
            )
            if cache and vision_res.get("status") == "completed":
                cache.set(frame_sha, client.model_version, "video_frame_vision", vision_res)
        frame_obs.extend(vision_res.get("observations") or [])
        frame_results.append(
            {
                "timestamp_ms": ts_ms,
                "is_opening_scene": ts_ms == 0,
                "ocr_text": ocr_res.get("texts") or [],
                "observations": frame_obs,
                "vision_status": vision_res.get("status", "unavailable"),
                "thumbnail_data_url": _thumbnail_data_url(frame_bytes),
            }
        )

    if not frame_results:
        warnings.append(
            "Video frame decoding is not available in this environment; review the video preview directly for opening-scene and visual verification."
        )

    result = {
        "asset_id": asset_id,
        "path": display_path,
        "sha256": sha256,
        "bytes_read": len(data),
        "duration_seconds": duration_seconds,
        "analysis_status": "completed" if frame_results else "metadata_only",
        "decoder": decoder_used,
        "sampled_timestamps_ms": timestamps,
        "frames": frame_results,
        "segment_metrics": segment_summaries,
        "ocr_text": sorted(set(all_ocr_texts)),
        "ocr_details": {
            "engine": last_ocr_engine,
            "status": last_ocr_status,
            "texts": sorted(set(all_ocr_texts)),
        },
        "warnings": warnings,
        "review_required": not bool(frame_results),
        "review_reasons": (
            ["Video opening scene and on-screen visuals require human playback review."]
            if not frame_results
            else []
        ),
    }
    if cache is not None and sample_timestamps_ms is None and ocr_engine is None and frame_results:
        cache.set(sha256, client.model_version, "video_full_v1", result)
    return result
