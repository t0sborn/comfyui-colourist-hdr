# Copyright (c) 2026 Thomas Osborn. All rights reserved.
"""ComfyUI custom node client for 10-bit BT.2020 HDR10 cloud mastering via api.colourist.cloud.

Thin zero-dependency HTTP client using Python's standard library (`urllib`).
All HDR10 colorimetry and encoding execute remotely on Colourist Cloud servers.

Install into ComfyUI:
    mkdir -p ComfyUI/custom_nodes/comfyui_colourist_hdr
    curl -fsSL https://colourist.dev/integrations/comfyui_colourist_hdr.py \
      -o ComfyUI/custom_nodes/comfyui_colourist_hdr/__init__.py
"""

from __future__ import annotations

import io
import json
import mimetypes
import os
import pathlib
import re
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from fractions import Fraction
from typing import Any, Callable, Dict, List, Optional, Tuple

DEFAULT_API_BASE = "https://api.colourist.cloud"
DEFAULT_PREVIEW_BASE = "https://colourist.cloud"
DIRECT_CONVERT_FALLBACK_MAX_BYTES = 10 * 1024 * 1024
RESUMABLE_UPLOAD_THRESHOLD_BYTES = 64 * 1024 * 1024
DEFAULT_RESUMABLE_CHUNK_BYTES = 32 * 1024 * 1024
RESUMABLE_MAX_RETRIES = 4
ALLOWED_MODES = (
    "Brilliance (203-nit Everyday & Social HDR)",
    "Hollywood (203-nit Cinema Color HDR)",
    "Studio (100-nit Dark-Room Reference HDR)",
    "Theatre (100-nit Dark-Room Cinema HDR)",
    "Dark Studio (100-nit Pitch-Black OLED Reference HDR)",
    "Dark Theatre (100-nit Pitch-Black OLED Cinema HDR)",
)
LEGACY_PREVIEW_MODES = (
    "Auto (Free Preview / Full HDR10 with Key)",
    "Free Preview Only (0 Credits)",
    "Full 10-Bit HDR10 Video (Requires Key)",
)
ALLOWED_PRESETS = ("brilliance", "hollywood", "studio", "exact", "theatre", "matched", "dark_studio", "dark_theatre")
ALLOWED_ASPECTS = ("original", "9:16", "1:1", "4:5", "16:9")
ALLOWED_DEBAND = ("off", "auto", "strong")
ALLOWED_BITRATE = ("Web Stream (20-50 Mbps 1080p · 45-95 Mbps 4K)", "100 Mbps (Master)")
ALLOWED_CODECS = ("HEVC (hvc1)", "AV1 (av01)")
ALLOWED_CONTAINERS = ("MP4", "MKV")
CODEC_TO_API = {
    "hevc (hvc1)": "hevc",
    "hevc": "hevc",
    "hvc1": "hevc",
    "h265": "hevc",
    "av1 (av01)": "av1",
    "av1": "av1",
    "av01": "av1",
}
CONTAINER_TO_API = {
    "mp4": "mp4",
    ".mp4": "mp4",
    "mkv": "mkv",
    ".mkv": "mkv",
}
ALLOWED_DELIVERY = ("stream", "mezzanine_100m")
BITRATE_TO_DELIVERY = {
    "web stream (20-50 mbps 1080p · 45-95 mbps 4k)": "stream",
    "web stream (20-50m 1080p · 45-95m 4k)": "stream",
    "20-50 mbps 1080p · 45-95m 4k (web)": "stream",
    "auto (web stream)": "stream",
    "stream": "stream",
    "auto": "stream",
    "100 mbps (master)": "mezzanine_100m",
    "mezzanine_100m": "mezzanine_100m",
    "master100": "mezzanine_100m",
    "100m": "mezzanine_100m",
}
LOCALHOST_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "testserver"})
USER_AGENT = "comfyui-colourist-hdr/1.3.2"
MAX_PREVIEW_URL_BYTES = 32 * 1024 * 1024
ALLOWED_REMOTE_VIDEO_EXTS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".ts", ".mxf"})


def validate_source_video_url(raw_url: str) -> str:
    """Validate an optional cloud-to-cloud source video URL (HTTPS only; http:// only for localhost tests)."""
    candidate = (raw_url or "").strip()
    if not candidate or len(candidate) > 4096:
        raise ValueError("video_url must be a valid non-empty URL (<= 4096 chars).")
    parsed = urllib.parse.urlparse(candidate)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or parsed.username or parsed.password:
        raise ValueError("video_url must contain a valid hostname without embedded credentials.")
    if scheme == "https":
        return candidate
    if scheme == "http" and host in LOCALHOST_HTTP_HOSTS:
        return candidate
    raise ValueError("video_url must use https:// (http:// is permitted only for localhost).")


def _looks_like_http_url(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    low = val.strip().lower()
    return low.startswith("https://") or low.startswith("http://")


def _extract_remote_url_from_video_obj(video: Any) -> str:
    """Auto-detect an http(s):// video URL carried by a partner node string/dict/object."""
    if video is None:
        return ""
    if isinstance(video, str):
        return video.strip() if _looks_like_http_url(video) else ""
    if isinstance(video, dict):
        for key in ("video_url", "url"):
            v = video.get(key)
            if isinstance(v, str) and _looks_like_http_url(v):
                return v.strip()
        return ""
    for attr in ("video_url", "url"):
        v = getattr(video, attr, None)
        if isinstance(v, str) and _looks_like_http_url(v):
            return v.strip()
    if hasattr(video, "get_stream_source"):
        try:
            src = video.get_stream_source()
            if isinstance(src, str) and _looks_like_http_url(src) and not pathlib.Path(src).is_file():
                return src.strip()
        except Exception:
            pass
    return ""


def _derive_remote_source_hints(url: str) -> Tuple[str, str]:
    """Derive clean `(source_filename_hint, source_stem_hint)` from a remote video URL path (ignoring query params)."""
    parsed = urllib.parse.urlparse(url)
    raw_name = urllib.parse.unquote(pathlib.PurePosixPath(parsed.path or "").name).strip()
    if raw_name:
        ext = pathlib.PurePosixPath(raw_name).suffix.lower()
        if ext in ALLOWED_REMOTE_VIDEO_EXTS:
            stem_raw = pathlib.PurePosixPath(raw_name).stem
            clean_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem_raw).strip("._-")
            if clean_stem:
                return f"{clean_stem}{ext}", clean_stem
    return "remote_clip.mp4", "remote_clip"


def validate_api_base(raw_base: Optional[str]) -> str:
    """Validate that api_base uses HTTPS (or localhost HTTP for local testing) without embedded credentials."""
    candidate = (raw_base or os.environ.get("COLOURIST_API_BASE") or os.environ.get("COLOURIST_BASE_URL") or DEFAULT_API_BASE).strip()
    if not candidate:
        candidate = DEFAULT_API_BASE
    parsed = urllib.parse.urlparse(candidate)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or parsed.username or parsed.password:
        raise ValueError("api_base must be a valid URL without embedded credentials.")
    if scheme == "https":
        return candidate.rstrip("/")
    if scheme == "http" and host in LOCALHOST_HTTP_HOSTS:
        return candidate.rstrip("/")
    raise ValueError("api_base must use https:// (http:// is permitted only for localhost).")


def _is_comfy_runtime() -> bool:
    if os.environ.get("COLOURIST_COMFY_UI_RETURN", "").strip() == "1":
        return True
    try:
        import folder_paths  # type: ignore[import-not-found]  # noqa: F401

        return True
    except Exception:
        return False


def _resolve_comfy_output_dir() -> pathlib.Path:
    override = os.environ.get("COLOURIST_COMFY_OUTPUT_DIR", "").strip()
    if override:
        out = pathlib.Path(override)
        out.mkdir(parents=True, exist_ok=True)
        return out
    try:
        import folder_paths  # type: ignore[import-not-found]

        out = pathlib.Path(folder_paths.get_output_directory())
        out.mkdir(parents=True, exist_ok=True)
        return out
    except Exception:
        out = pathlib.Path.cwd() / "output"
        out.mkdir(parents=True, exist_ok=True)
        return out


def _resolve_comfy_temp_dir() -> pathlib.Path:
    """Resolve ComfyUI's ephemeral temp directory (NEVER the user's persistent output/ directory)."""
    override = os.environ.get("COLOURIST_COMFY_TEMP_DIR", "").strip()
    if override:
        tmp = pathlib.Path(override)
        tmp.mkdir(parents=True, exist_ok=True)
        return tmp
    try:
        import folder_paths  # type: ignore[import-not-found]

        tmp = pathlib.Path(folder_paths.get_temp_directory())
        tmp.mkdir(parents=True, exist_ok=True)
        return tmp
    except Exception:
        tmp = pathlib.Path(tempfile.gettempdir()) / "colourist_comfy_preview"
        tmp.mkdir(parents=True, exist_ok=True)
        return tmp


def _compute_output_subfolder(out_path: pathlib.Path) -> str:
    try:
        import folder_paths  # type: ignore[import-not-found]

        base = pathlib.Path(folder_paths.get_output_directory()).resolve()
        rel = out_path.resolve().parent.relative_to(base)
        return "" if str(rel) == "." else rel.as_posix()
    except Exception:
        return ""


def _resolve_preview_url(resolved_api_base: str) -> str:
    """Route free preview frames to the CPU web tier (colourist.cloud) so render GPUs stay idle."""
    parsed = urllib.parse.urlparse(resolved_api_base)
    host = (parsed.hostname or "").lower().rstrip(".")
    if host in {"api.colourist.cloud", "colourist.cloud", "www.colourist.cloud"}:
        return f"{DEFAULT_PREVIEW_BASE}/v1/preview-frame"
    return f"{resolved_api_base}/v1/preview-frame"


def _encode_rgb_array_to_jpeg(rgb_u8: Any) -> bytes:
    """Encode an (H, W, 3) uint8 numpy array to <=1280px RGB JPEG bytes in RAM using Pillow."""
    try:
        from PIL import Image  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("Pillow (`PIL`) is required to encode a preview frame.") from exc

    im = Image.fromarray(rgb_u8, mode="RGB")
    w, h = im.size
    long_edge = max(w, h)
    if long_edge > 1280:
        scale = 1280.0 / float(long_edge)
        im = im.resize((max(2, int(round(w * scale))), max(2, int(round(h * scale)))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _is_attached_pic_stream(stream: Any) -> bool:
    disp = getattr(stream, "disposition", None)
    if disp is None:
        return False
    if getattr(disp, "attached_pic", False):
        return True
    if isinstance(disp, dict):
        return bool(disp.get("attached_pic"))
    try:
        if int(disp) & 0x0400:
            return True
    except Exception:
        pass
    try:
        if "attached_pic" in disp:
            return True
    except Exception:
        pass
    return False


def _extract_frame_from_media_file(media_source: Any) -> bytes:
    """Extract the middle representative frame from a file path, URL, or BytesIO via PyAV (in RAM)."""
    try:
        import av  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("PyAV (`av`) is required to decode video frames for free preview.") from exc

    if hasattr(media_source, "seek"):
        try:
            media_source.seek(0)
        except Exception:
            pass
    with av.open(media_source, mode="r") as container:
        vstream = next(
            (
                s
                for s in container.streams
                if getattr(s, "type", None) == "video" and not _is_attached_pic_stream(s)
            ),
            None,
        )
        if vstream is None:
            raise ValueError("No video stream found in input media.")
        dur_sec = 0.0
        if container.duration is not None and container.duration > 0:
            dur_sec = float(container.duration) / float(av.time_base)
        elif vstream.duration is not None and vstream.time_base is not None:
            dur_sec = float(vstream.duration * vstream.time_base)
        if dur_sec > 0.2:
            try:
                container.seek(int((dur_sec * 0.5) * av.time_base), any_frame=False, backward=True)
            except Exception:
                pass
        frame_rgb = None
        for frm in container.decode(vstream):
            frame_rgb = frm.to_ndarray(format="rgb24")
            break
        if frame_rgb is None:
            # Retry from start if seek landed past final keyframe
            container.seek(0)
            for frm in container.decode(vstream):
                frame_rgb = frm.to_ndarray(format="rgb24")
                break
        if frame_rgb is not None:
            return _encode_rgb_array_to_jpeg(frame_rgb)
    raise RuntimeError("Could not extract a representative frame from the input video for free preview.")


def _extract_frame_from_remote_url(
    clean_video_url: str,
    opener: Optional[Callable[..., Any]] = None,
) -> bytes:
    """Extract 1 representative JPEG frame from an HTTPS video URL for 0-credit inline preview."""
    use_direct_demux = opener is None or opener is urllib.request.urlopen
    if use_direct_demux:
        try:
            return _extract_frame_from_media_file(clean_video_url)
        except Exception:
            pass

    # Fallback (and always used when a custom opener is injected in tests):
    # stream up to MAX_PREVIEW_URL_BYTES via opener with Range header.
    fetch_fn = opener or urllib.request.urlopen
    req = urllib.request.Request(
        clean_video_url,
        headers={
            "User-Agent": USER_AGENT,
            "Range": f"bytes=0-{16 * 1024 * 1024 - 1}",
        },
        method="GET",
    )
    chunks: List[bytes] = []
    total = 0
    with fetch_fn(req, timeout=60.0) as resp:
        while total < MAX_PREVIEW_URL_BYTES:
            chunk = resp.read(min(1024 * 1024, MAX_PREVIEW_URL_BYTES - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
    raw = b"".join(chunks)
    if not raw:
        raise RuntimeError("Remote video_url returned an empty stream during free preview.")

    # Direct JPEG/PNG shortcut if remote endpoint returned a frame image in tests
    if raw.startswith(b"\xff\xd8"):
        return raw

    buf = io.BytesIO(raw)
    try:
        return _extract_frame_from_media_file(buf)
    except Exception:
        pass

    # Write ephemeral temp clip inside ComfyUI temp dir, extract 1 frame, and immediately unlink
    temp_dir = _resolve_comfy_temp_dir()
    src_name, _ = _derive_remote_source_hints(clean_video_url)
    ext = pathlib.PurePosixPath(src_name).suffix or ".mp4"
    tmp_clip = temp_dir / f".colourist_url_prev_{uuid.uuid4().hex[:8]}{ext}"
    try:
        tmp_clip.write_bytes(raw)
        return _extract_frame_from_media_file(str(tmp_clip))
    finally:
        try:
            tmp_clip.unlink(missing_ok=True)
        except Exception:
            pass


def _extract_representative_frame_jpeg(
    video: Any,
    clean_video_path: str,
    images: Any,
    clean_video_url: str = "",
    opener: Optional[Callable[..., Any]] = None,
) -> bytes:
    """Extract a single representative SDR frame as JPEG bytes completely in RAM (no persistent files)."""
    if clean_video_url:
        return _extract_frame_from_remote_url(clean_video_url, opener=opener)

    if video is not None:
        if isinstance(video, (str, os.PathLike)):
            return _extract_frame_from_media_file(str(video))
        if hasattr(video, "get_stream_source"):
            try:
                src = video.get_stream_source()
                if isinstance(src, (str, os.PathLike)) and pathlib.Path(src).is_file():
                    return _extract_frame_from_media_file(str(src))
                if hasattr(src, "read"):
                    return _extract_frame_from_media_file(src)
            except Exception:
                pass
        if hasattr(video, "get_components"):
            comps = video.get_components()
            return _extract_representative_frame_jpeg(None, "", comps.images)
        if hasattr(video, "save_to"):
            buf = io.BytesIO()
            video.save_to(buf)
            buf.seek(0)
            return _extract_frame_from_media_file(buf)

    if clean_video_path:
        p = pathlib.Path(clean_video_path)
        if not p.is_file():
            raise FileNotFoundError(f"Input video_path not found: {p}")
        return _extract_frame_from_media_file(str(p))

    if images is not None:
        arr: Any = images
        if hasattr(arr, "detach"):
            arr = arr.detach()
        if hasattr(arr, "cpu"):
            arr = arr.cpu()
        if hasattr(arr, "numpy"):
            arr = arr.numpy()
        import numpy as np

        np_arr = np.asarray(arr, dtype=np.float32)
        if np_arr.ndim == 3:
            np_arr = np_arr[np.newaxis, ...]
        if np_arr.ndim != 4 or np_arr.shape[0] <= 0 or np_arr.shape[-1] < 3:
            raise ValueError(f"Expected IMAGE tensor [N, H, W, 3], got {np_arr.shape}")
        mid_idx = int(np_arr.shape[0] // 2)
        mid_rgb = np.clip(np_arr[mid_idx, ..., :3] * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
        return _encode_rgb_array_to_jpeg(mid_rgb)

    raise ValueError(
        "Connect a `video` (VIDEO) or `images` (IMAGE) input, or provide `video_path` or `video_url` to ColouristHDR10Master."
    )


def _encode_multipart_preview_frame(jpeg_bytes: bytes, fields: Dict[str, Any]) -> Tuple[bytes, str]:
    boundary = f"----ColouristPrev{uuid.uuid4().hex}"
    parts: List[bytes] = []
    for key, val in fields.items():
        if val is None or val == "":
            continue
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
            f"{val}\r\n".encode("utf-8")
        )
    parts.append(f"--{boundary}\r\n".encode("utf-8"))
    parts.append(
        b'Content-Disposition: form-data; name="image"; filename="frame.jpg"\r\n'
        b"Content-Type: image/jpeg\r\n\r\n"
    )
    parts.append(jpeg_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _make_comfy_progress_bar(total: int = 100) -> Any:
    try:
        from comfy.utils import ProgressBar  # type: ignore[import-not-found]

        return ProgressBar(total)
    except Exception:
        return None


def _update_progress_bar(pbar: Any, current_pct: float, prev_step: int) -> int:
    target = max(prev_step, min(100, int(round(current_pct))))
    delta = target - prev_step
    if pbar is not None and delta > 0:
        try:
            if hasattr(pbar, "update_absolute"):
                pbar.update_absolute(target, 100)
            else:
                pbar.update(delta)
        except Exception:
            pass
    return target


def _images_batch_to_rgb24_bytes(images: Any) -> Tuple[int, int, int, bytes]:
    """Convert a ComfyUI IMAGE batch `[N, H, W, 3]` float32 `0..1` to raw 8-bit RGB24 source bytes for transport."""
    arr: Any = images
    if hasattr(arr, "detach"):
        arr = arr.detach()
    if hasattr(arr, "cpu"):
        arr = arr.cpu()
    if hasattr(arr, "numpy"):
        arr = arr.numpy()

    import numpy as np

    np_arr = np.asarray(arr, dtype=np.float32)
    if np_arr.ndim == 3:
        np_arr = np_arr[np.newaxis, ...]
    if np_arr.ndim != 4 or np_arr.shape[-1] < 3:
        raise ValueError(f"Expected ComfyUI IMAGE tensor of shape [N, H, W, 3], got {np_arr.shape}")

    rgb = np.clip(np_arr[..., :3] * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
    n_frames, height, width, _ = rgb.shape
    if n_frames <= 0 or height < 2 or width < 2:
        raise ValueError(f"Invalid IMAGE batch dimensions: {rgb.shape}")

    even_h = height & ~1
    even_w = width & ~1
    if even_h != height or even_w != width:
        rgb = rgb[:, :even_h, :even_w, :]
        height, width = even_h, even_w
    return int(n_frames), int(width), int(height), rgb.tobytes()


def encode_images_to_temp_mp4(images: Any, fps: float, dst_mp4: pathlib.Path) -> pathlib.Path:
    """Package a ComfyUI `[N, H, W, 3]` SDR frame batch into an intermediate H.264 MP4 in-process via PyAV."""
    try:
        import av  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("PyAV (`av`) is required to encode ComfyUI IMAGE batches for upload.") from exc

    import numpy as np

    n_frames, width, height, raw_rgb = _images_batch_to_rgb24_bytes(images)
    rgb_frames = np.frombuffer(raw_rgb, dtype=np.uint8).reshape((n_frames, height, width, 3))
    safe_fps = max(1.0, min(120.0, float(fps or 24.0)))
    fps_frac = Fraction(safe_fps).limit_denominator(1001)

    codec_name = "libx264"
    try:
        av.codec.Codec(codec_name, "w")
    except Exception:
        codec_name = "h264"

    with av.open(str(dst_mp4), mode="w", options={"movflags": "+faststart"}) as container:
        stream = container.add_stream(codec_name, rate=fps_frac)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        if codec_name == "libx264":
            stream.options = {"crf": "14", "preset": "veryfast"}
        for idx in range(n_frames):
            frame = av.VideoFrame.from_ndarray(rgb_frames[idx], format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)

    if not dst_mp4.exists() or dst_mp4.stat().st_size == 0:
        raise RuntimeError("PyAV failed to encode ComfyUI IMAGE batch into a non-empty MP4.")
    return dst_mp4


def _sanitize_multipart_field_name(key: str) -> str:
    k_str = str(key)
    if any(ch in k_str for ch in ("\r", "\n", "\x00", '"', "\\")):
        raise ValueError(f"Invalid characters in multipart field name: {k_str!r}")
    return k_str


def _sanitize_multipart_filename(name: str) -> str:
    clean = re.sub(r'[\r\n\x00"\\]', "_", str(name or ""))
    return clean or "clip.mp4"


class _MultipartFileStream(io.RawIOBase):
    """Streaming multipart/form-data reader avoiding full-file RAM buffering."""

    def __init__(self, prefix: bytes, file_path: pathlib.Path, suffix: bytes) -> None:
        super().__init__()
        self._prefix = prefix
        self._suffix = suffix
        self._fh = file_path.open("rb")
        self._stage = 0
        self._stage_off = 0

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        view = memoryview(b).cast("B")
        total = 0
        want = len(view)
        while total < want and self._stage < 3:
            if self._stage == 0:
                rem = len(self._prefix) - self._stage_off
                if rem <= 0:
                    self._stage = 1
                    self._stage_off = 0
                    continue
                n = min(want - total, rem)
                view[total : total + n] = self._prefix[self._stage_off : self._stage_off + n]
                self._stage_off += n
                total += n
            elif self._stage == 1:
                chunk = self._fh.read(want - total)
                if not chunk:
                    self._stage = 2
                    self._stage_off = 0
                    continue
                n = len(chunk)
                view[total : total + n] = chunk
                total += n
            else:
                rem = len(self._suffix) - self._stage_off
                if rem <= 0:
                    self._stage = 3
                    break
                n = min(want - total, rem)
                view[total : total + n] = self._suffix[self._stage_off : self._stage_off + n]
                self._stage_off += n
                total += n
        return total

    def close(self) -> None:
        try:
            self._fh.close()
        finally:
            super().close()


def _build_multipart_framing(
    fields: Dict[str, Any],
    file_path: Optional[pathlib.Path] = None,
    content_type: str = "application/octet-stream",
) -> Tuple[bytes, bytes, str]:
    boundary = f"----ComfyColourist{uuid.uuid4().hex}"
    ct_clean = re.sub(r"[\r\n\x00]", "", str(content_type or "application/octet-stream"))
    prefix_parts: List[bytes] = []
    for key, val in fields.items():
        if val is None:
            continue
        k_str = _sanitize_multipart_field_name(key)
        v_str = str(val)
        if "\x00" in v_str:
            raise ValueError(f"Invalid NUL byte in multipart field '{k_str}'")
        prefix_parts.append(f"--{boundary}\r\n".encode("utf-8"))
        prefix_parts.append(f'Content-Disposition: form-data; name="{k_str}"\r\n\r\n{v_str}\r\n'.encode("utf-8"))
    if file_path is not None:
        safe_name = _sanitize_multipart_filename(file_path.name)
        prefix_parts.append(f"--{boundary}\r\n".encode("utf-8"))
        prefix_parts.append(
            f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n'
            f"Content-Type: {ct_clean}\r\n\r\n".encode("utf-8")
        )
        suffix = f"\r\n--{boundary}--\r\n".encode("utf-8")
    else:
        suffix = f"--{boundary}--\r\n".encode("utf-8")
    return b"".join(prefix_parts), suffix, f"multipart/form-data; boundary={boundary}"


def _encode_multipart(
    fields: Dict[str, Any],
    file_path: Optional[pathlib.Path] = None,
    content_type: str = "application/octet-stream",
) -> Tuple[bytes, str]:
    prefix, suffix, ct_hdr = _build_multipart_framing(fields, file_path, content_type)
    if file_path is None:
        return prefix + suffix, ct_hdr
    with io.BufferedReader(_MultipartFileStream(prefix, file_path, suffix), buffer_size=65536) as stream:
        return stream.read(), ct_hdr


def _open_multipart_payload(
    fields: Dict[str, Any],
    file_path: Optional[pathlib.Path] = None,
    content_type: str = "application/octet-stream",
) -> Tuple[Any, str, int, Optional[io.BufferedReader]]:
    prefix, suffix, ct_hdr = _build_multipart_framing(fields, file_path, content_type)
    if file_path is None:
        body = prefix + suffix
        return body, ct_hdr, len(body), None
    file_size = file_path.stat().st_size
    raw_stream = _MultipartFileStream(prefix, file_path, suffix)
    buffered = io.BufferedReader(raw_stream, buffer_size=65536)
    total_len = len(prefix) + file_size + len(suffix)
    return buffered, ct_hdr, total_len, buffered


def _extract_http_error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        err_raw = exc.read().decode("utf-8", errors="replace")
        parsed = json.loads(err_raw)
        if isinstance(parsed, dict) and parsed.get("detail"):
            return str(parsed["detail"])
        return err_raw.strip() or str(exc)
    except Exception:
        return str(exc)


def _parse_committed_range_offset(range_header: Optional[str], total_bytes: int) -> Optional[int]:
    if not range_header:
        return None
    match = re.search(r"bytes\s*=\s*\d+\s*-\s*(\d+)", str(range_header), flags=re.IGNORECASE)
    if not match:
        return None
    return max(0, min(total_bytes, int(match.group(1)) + 1))


def _resolve_comfy_video_input(video: Any, temp_dir: pathlib.Path) -> Tuple[pathlib.Path, bool]:
    """Resolve a ComfyUI VIDEO input (VideoFromFile / VideoInput / path) to a local file path.

    Returns `(path, is_original_disk_file)` where `is_original_disk_file` is True when the
    path points directly at an existing source file on disk (preserving its original filename stem).
    """
    if isinstance(video, (str, os.PathLike)):
        p = pathlib.Path(video)
        if not p.is_file():
            raise FileNotFoundError(f"Input video file not found: {p}")
        return p, True

    has_trim = False
    if hasattr(video, "get_active_trim_window"):
        try:
            st, dur = video.get_active_trim_window()
            has_trim = bool((st and float(st) != 0.0) or (dur and float(dur) != 0.0))
        except Exception:
            has_trim = False

    has_crop = False
    if hasattr(video, "get_active_crop_rect"):
        try:
            has_crop = video.get_active_crop_rect() is not None
        except Exception:
            has_crop = False

    if not has_trim and not has_crop and hasattr(video, "get_stream_source"):
        src = video.get_stream_source()
        if isinstance(src, (str, os.PathLike)):
            p = pathlib.Path(src)
            if p.is_file():
                return p, True
        elif hasattr(src, "read"):
            if hasattr(src, "seek"):
                try:
                    src.seek(0)
                except Exception:
                    pass
            dst = temp_dir / "comfy_input_video.mp4"
            with dst.open("wb") as fh:
                while True:
                    chunk = src.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
            if not dst.is_file() or dst.stat().st_size == 0:
                raise ValueError("Connected ComfyUI VIDEO stream was empty.")
            return dst, False

    if hasattr(video, "save_to"):
        dst = temp_dir / "comfy_input_video.mp4"
        video.save_to(str(dst))
        if not dst.is_file() or dst.stat().st_size == 0:
            raise ValueError("Connected ComfyUI VIDEO input failed to save a non-empty file.")
        return dst, False

    if hasattr(video, "get_components"):
        comps = video.get_components()
        native_fps = float(getattr(comps, "frame_rate", 24.0) or 24.0)
        dst = encode_images_to_temp_mp4(comps.images, fps=native_fps, dst_mp4=temp_dir / "comfy_input_video.mp4")
        return dst, False

    raise TypeError(
        "Unsupported ComfyUI VIDEO input object: expected VideoInput/VideoFromFile with get_stream_source() or save_to()."
    )


def _wrap_comfy_video_output(out_path: pathlib.Path) -> Any:
    """Wrap an exported HDR10 MP4 path in ComfyUI's native VideoFromFile when running inside ComfyUI."""
    try:
        from comfy_api.input_impl import VideoFromFile  # type: ignore[import-not-found]
    except ImportError:
        try:
            from comfy_api.latest._input_impl.video_types import VideoFromFile  # type: ignore[import-not-found]
        except ImportError:
            VideoFromFile = None
    if VideoFromFile is not None:
        return VideoFromFile(str(out_path))
    return str(out_path)


class ColouristHDR10Master:
    """Convert any SDR video or IMAGE batch into true 10-bit BT.2020 HDR10 (PQ/HLG) via zero-retention cloud GPU mastering."""

    CATEGORY = "video/colourist"
    DESCRIPTION = (
        "Turn any video or image batch into true 10-bit HDR10 (HEVC/AV1, MP4 or MKV) with 0 local VRAM.\n"
        "No Save Video node needed — previews inline and saves straight to ComfyUI/output/.\n"
        "Leave api_key blank for a free HDR preview. Export: $20 = ~33 min 1080p or ~8 min 4K (never expires).\n"
        "API keys & previews: https://colourist.dev/#pricing-packs"
    )
    FUNCTION = "master_hdr10"
    RETURN_TYPES = ("VIDEO", "STRING", "STRING")
    RETURN_NAMES = ("hdr10_video", "hdr10_mp4_path", "job_telemetry_json")
    OUTPUT_NODE = True

    @classmethod
    def INPUT_TYPES(cls) -> Dict[str, Any]:
        return {
            "required": {
                "mode": (
                    list(ALLOWED_MODES),
                    {
                        "default": "Brilliance (203-nit Everyday & Social HDR)",
                        "tooltip": "Pick brightness & look: Brilliance/Hollywood (203n) for everyday screens, Studio/Theatre (100n) for dim rooms, Dark Studio/Dark Theatre (100n) for pitch-black OLEDs. 0 local VRAM; leave api_key blank for a free inline preview.",
                    },
                ),
                "shadows": ("INT", {"default": 0, "min": -100, "max": 100, "step": 1, "tooltip": "Shadows (-100 to +100, 0 studio reference)"}),
                "midtones": ("INT", {"default": 0, "min": -100, "max": 100, "step": 1, "tooltip": "Midtones (-100 to +100, 0 studio reference)"}),
                "highlights": ("INT", {"default": 0, "min": -100, "max": 100, "step": 1, "tooltip": "Highlights (-100 to +100, 0 studio reference)"}),
                "saturation": ("INT", {"default": 0, "min": -100, "max": 100, "step": 1, "tooltip": "Saturation (-100 to +100, 0 studio reference, -100 = pure monochrome B&W)"}),
                "skin_and_paper_%": (
                    "INT",
                    {
                        "default": 100,
                        "min": 0,
                        "max": 200,
                        "step": 1,
                        "display_name": "skin_and_paper (%)",
                        "tooltip": "Skin & Paper protection % (0 to 200, 100 default)",
                    },
                ),
                "aspect": (list(ALLOWED_ASPECTS), {"default": "original"}),
                "deband": (list(ALLOWED_DEBAND), {"default": "off"}),
                "bitrate": (
                    list(ALLOWED_BITRATE),
                    {
                        "default": "Web Stream (20-50 Mbps 1080p · 45-95 Mbps 4K)",
                        "tooltip": "Web Stream uses resolution + FPS quality floors (20-50 Mbps 1080p, 45-95 Mbps 4K, 1.35x at 60fps); 100 Mbps (Master) encodes an editing master at zero extra credit cost.",
                    },
                ),
                "codec": (
                    list(ALLOWED_CODECS),
                    {
                        "default": "HEVC (hvc1)",
                        "tooltip": "10-bit HDR10 video codec: HEVC (hvc1, universal Apple/TV/social playback) or AV1 (av01, royalty-free 10-bit HDR10). No Save Video node or local ffmpeg needed.",
                    },
                ),
                "container": (
                    list(ALLOWED_CONTAINERS),
                    {
                        "default": "MP4",
                        "tooltip": "Output container saved directly to ComfyUI/output/: MP4 (plays inline & everywhere) or MKV (multitrack audio & subtitle archival).",
                    },
                ),
            },
            "optional": {
                "video": ("VIDEO",),
                "images": ("IMAGE",),
                "video_path": ("STRING", {"default": "", "multiline": False}),
                "video_url": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": False,
                        "placeholder": "https://... (Optional cloud-to-cloud video URL — 0-byte local upload)",
                        "tooltip": "Optional https:// video URL (fal.ai, Replicate, S3, R2, GCS). Pulled cloud-to-cloud (0-byte local upload) and saved to ComfyUI/output/.",
                    },
                ),
                "api_key": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": False,
                        "placeholder": "Optional for free preview · Paste sdr2hdr_key_... for full HDR10 export",
                        "tooltip": "Leave blank for a free inline HDR preview. Paste sdr2hdr_key_... ($20 = ~33 min 1080p / ~8 min 4K) to auto-save 10-bit HDR10 to ComfyUI/output/.",
                    },
                ),
                "preset_token_optional": (
                    "STRING",
                    {
                        "default": "",
                        "multiline": False,
                        "tooltip": "Optional encrypted Colourist preset token (sdr2hdr_look_v1_...). Leave blank to grade directly with the controls above.",
                    },
                ),
                "api_base": ("STRING", {"default": DEFAULT_API_BASE, "multiline": False}),
                "image_batch_fps": (
                    "FLOAT",
                    {
                        "default": 24.0,
                        "min": 1.0,
                        "max": 120.0,
                        "step": 0.01,
                        "tooltip": "Frame rate ONLY for raw headerless IMAGE tensor batches. Ignored for VIDEO wires and video_path, which always preserve the video's exact native FPS.",
                    },
                ),
            },
        }

    def __init__(
        self,
        opener: Optional[Callable[..., Any]] = None,
        base_url: Optional[str] = None,
        retry_backoff_sec: float = 0.25,
    ) -> None:
        self._urlopen = opener or urllib.request.urlopen
        self._default_base_url = validate_api_base(base_url) if base_url else None
        self._retry_backoff_sec = max(0.0, float(retry_backoff_sec))

    def _request_json(
        self,
        method: str,
        base_url: str,
        path_or_url: str,
        api_key: str,
        body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 180.0,
    ) -> Dict[str, Any]:
        url = path_or_url if path_or_url.startswith(("http://", "https://")) else f"{base_url}{path_or_url}"
        hdrs = {
            "Authorization": f"Bearer {api_key}",
            "User-Agent": USER_AGENT,
        }
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        try:
            with self._urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Colourist Cloud API HTTP {exc.code}: {_extract_http_error_detail(exc)}") from exc

    def _send_resumable_put(
        self,
        req: urllib.request.Request,
        timeout: float = 600.0,
    ) -> Tuple[int, Dict[str, str]]:
        try:
            with self._urlopen(req, timeout=timeout) as resp:
                status = int(
                    getattr(resp, "status", None)
                    or (resp.getcode() if hasattr(resp, "getcode") else 200)
                )
                raw_hdrs = getattr(resp, "headers", None)
                hdrs = (
                    {str(k).lower(): str(v) for k, v in raw_hdrs.items()}
                    if (raw_hdrs is not None and hasattr(raw_hdrs, "items"))
                    else {}
                )
                return status, hdrs
        except urllib.error.HTTPError as exc:
            hdrs = (
                {str(k).lower(): str(v) for k, v in exc.headers.items()}
                if (exc.headers is not None and hasattr(exc.headers, "items"))
                else {}
            )
            try:
                exc.close()
            except Exception:
                pass
            if exc.code == 308:
                return 308, hdrs
            raise

    def _put_resumable_file(
        self,
        resumable_url: str,
        src_file: pathlib.Path,
        content_type: str,
        total_bytes: int,
        chunk_size_bytes: int = DEFAULT_RESUMABLE_CHUNK_BYTES,
        max_retries: int = RESUMABLE_MAX_RETRIES,
        pbar: Any = None,
        prog_step: int = 3,
    ) -> int:
        """Stream file from disk in 32 MiB slices with HTTP 308 Range auto-recovery."""
        chunk_bytes = max(256 * 1024, int(chunk_size_bytes or DEFAULT_RESUMABLE_CHUNK_BYTES))
        offset = 0
        max_confirmed_offset = 0
        retries = 0

        with src_file.open("rb") as fh:
            while offset < total_bytes:
                to_read = min(chunk_bytes, total_bytes - offset)
                fh.seek(offset)
                chunk_data = fh.read(to_read)
                if not chunk_data:
                    raise RuntimeError(
                        f"Unexpected EOF at byte {offset}/{total_bytes} while uploading {src_file.name}"
                    )
                end = offset + len(chunk_data)
                req = urllib.request.Request(
                    resumable_url,
                    data=chunk_data,
                    headers={
                        "Content-Type": content_type,
                        "Content-Length": str(len(chunk_data)),
                        "Content-Range": f"bytes {offset}-{end - 1}/{total_bytes}",
                        "User-Agent": USER_AGENT,
                    },
                    method="PUT",
                )
                try:
                    status, resp_hdrs = self._send_resumable_put(req, timeout=600.0)
                    if 200 <= status < 300:
                        offset = end
                        if offset > max_confirmed_offset:
                            max_confirmed_offset = offset
                            retries = 0
                        prog_step = _update_progress_bar(pbar, 3.0 + 12.0 * (offset / total_bytes), prog_step)
                        if offset >= total_bytes:
                            return prog_step
                        continue
                    if status == 308:
                        acked = _parse_committed_range_offset(resp_hdrs.get("range"), total_bytes)
                        offset = acked if (acked is not None and acked > offset) else end
                        if offset > max_confirmed_offset:
                            max_confirmed_offset = offset
                            retries = 0
                        prog_step = _update_progress_bar(pbar, 3.0 + 12.0 * (offset / total_bytes), prog_step)
                        continue
                    if status not in {408, 429} and status < 500:
                        raise RuntimeError(f"Colourist Cloud resumable upload HTTP {status}")
                    last_err_label = f"HTTP {status}"
                except urllib.error.HTTPError as exc:
                    if exc.code not in {408, 429} and exc.code < 500:
                        raise RuntimeError(
                            f"Colourist Cloud resumable upload HTTP {exc.code}: {_extract_http_error_detail(exc)}"
                        ) from exc
                    last_err_label = f"HTTP {exc.code}"
                except (urllib.error.URLError, TimeoutError, OSError) as exc:
                    last_err_label = str(exc)

                while True:
                    if retries >= max_retries:
                        raise RuntimeError(
                            f"Colourist Cloud resumable upload failed after {max_retries} retries ({last_err_label})"
                        )
                    retries += 1
                    if self._retry_backoff_sec > 0:
                        time.sleep(min(2.0, self._retry_backoff_sec * (2 ** (retries - 1))))

                    probe_req = urllib.request.Request(
                        resumable_url,
                        data=b"",
                        headers={
                            "Content-Length": "0",
                            "Content-Range": f"bytes */{total_bytes}",
                            "User-Agent": USER_AGENT,
                        },
                        method="PUT",
                    )
                    try:
                        p_status, p_hdrs = self._send_resumable_put(probe_req, timeout=600.0)
                    except urllib.error.HTTPError as p_exc:
                        if p_exc.code not in {408, 429} and p_exc.code < 500:
                            raise RuntimeError(
                                f"Colourist Cloud resumable status HTTP {p_exc.code}: {_extract_http_error_detail(p_exc)}"
                            ) from p_exc
                        last_err_label = f"HTTP {p_exc.code}"
                        continue
                    except (urllib.error.URLError, TimeoutError, OSError) as p_exc:
                        last_err_label = str(p_exc)
                        continue

                    if 200 <= p_status < 300:
                        return _update_progress_bar(pbar, 15.0, prog_step)
                    if p_status == 308:
                        committed = _parse_committed_range_offset(p_hdrs.get("range"), total_bytes)
                        offset = committed if committed is not None else 0
                        if offset > max_confirmed_offset:
                            max_confirmed_offset = offset
                            retries = 0
                        prog_step = _update_progress_bar(pbar, 3.0 + 12.0 * (offset / total_bytes), prog_step)
                        break
                    if p_status not in {408, 429} and p_status < 500:
                        raise RuntimeError(f"Colourist Cloud resumable status HTTP {p_status}")
                    last_err_label = f"HTTP {p_status}"
        return prog_step

    def _fallback_direct_convert(
        self,
        base_url: str,
        api_key: str,
        params: Dict[str, Any],
        src_file: Optional[pathlib.Path],
        content_type: str,
        out_dir: pathlib.Path,
        source_stem_hint: Optional[str] = None,
    ) -> Tuple[pathlib.Path, Dict[str, Any]]:
        mp_body, mp_ct, mp_len, mp_closer = _open_multipart_payload(params, src_file, content_type)
        req = urllib.request.Request(
            f"{base_url}/v1/convert",
            data=mp_body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": mp_ct,
                "Content-Length": str(mp_len),
                "User-Agent": USER_AGENT,
            },
            method="POST",
        )
        short_id = uuid.uuid4().hex[:8]
        sh_i = int(round(float(params.get("dial_shadows", 0) or 0)))
        mid_i = int(round(float(params.get("dial_midtones", 0) or 0)))
        hi_i = int(round(float(params.get("dial_glow", 0) or 0)))
        sat_i = int(round(float(params.get("dial_color", 0) or 0)))
        shd_i = int(round(float(params.get("dial_shield", 100) if params.get("dial_shield") is not None else 100)))
        _p_raw = str(params.get("preset") or "brilliance").strip().lower()
        if _p_raw in {"exact", "studio"}:
            mode_tag = "Studio"
        elif _p_raw == "hollywood":
            mode_tag = "Hollywood"
        elif _p_raw in {"theatre", "theater", "matched"}:
            mode_tag = "Theatre"
        elif _p_raw in {"dark_studio", "dark-studio", "darkstudio", "studio_dark", "studio-dark"}:
            mode_tag = "DarkStudio"
        elif _p_raw in {"dark_theatre", "dark-theatre", "darktheatre", "dark_theater", "dark-theater", "theatre_dark", "theatre-dark"}:
            mode_tag = "DarkTheatre"
        else:
            mode_tag = "Brilliance"
        if sh_i == 0 and mid_i == 0 and hi_i == 0 and sat_i == 0 and shd_i == 100:
            recipe_tag = f"Colourist_HDR10_{mode_tag}"
        else:
            _f = lambda v: f"+{v}" if v > 0 else str(v)
            parts = [_f(sh_i), _f(mid_i), _f(hi_i), _f(sat_i)]
            if shd_i != 100:
                parts.append(str(shd_i))
            recipe_tag = f"Colourist_HDR10_{mode_tag}_{','.join(parts)}"
        raw_stem = source_stem_hint or (src_file.stem if src_file is not None else "")
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_stem).strip("._-") if raw_stem else f"clip_{short_id}"
        ext = str(params.get("container") or "mp4").strip().lower().lstrip(".")
        if ext not in {"mp4", "mkv"}:
            ext = "mp4"
        out_path = out_dir / f"{stem or 'clip'}_{recipe_tag}.{ext}"
        part_path = out_dir / f".{out_path.name}.part"
        resp_headers: Dict[str, str] = {}
        try:
            try:
                with self._urlopen(req, timeout=600.0) as resp, part_path.open("wb") as out_fh:
                    raw_hdrs = getattr(resp, "headers", None)
                    if raw_hdrs is not None and hasattr(raw_hdrs, "items"):
                        resp_headers = {str(k).lower(): str(v) for k, v in raw_hdrs.items()}
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        out_fh.write(chunk)
                if not part_path.exists() or part_path.stat().st_size == 0:
                    raise RuntimeError("Direct /v1/convert response from Colourist Cloud was empty.")
                part_path.replace(out_path)
            except urllib.error.HTTPError as exc:
                part_path.unlink(missing_ok=True)
                raise RuntimeError(f"Colourist Cloud API HTTP {exc.code}: {_extract_http_error_detail(exc)}") from exc
            except Exception:
                part_path.unlink(missing_ok=True)
                raise
        finally:
            if mp_closer is not None:
                mp_closer.close()

        telemetry: Dict[str, Any] = {
            "mode": "direct_convert",
            "preset": params.get("preset"),
            "output_video_path": str(out_path),
            "output_size_bytes": out_path.stat().st_size,
        }
        if params.get("source_url"):
            telemetry["transfer_mode"] = "cloud_to_cloud"
        if "x-sdr2hdr-max-cll" in resp_headers:
            telemetry["max_cll"] = int(float(resp_headers["x-sdr2hdr-max-cll"]))
        if "x-sdr2hdr-max-fall" in resp_headers:
            telemetry["max_fall"] = int(float(resp_headers["x-sdr2hdr-max-fall"]))
        if "x-sdr2hdr-credits-used" in resp_headers:
            telemetry["credits_used"] = int(float(resp_headers["x-sdr2hdr-credits-used"]))
        if "x-sdr2hdr-credits-remaining" in resp_headers:
            telemetry["credits_remaining"] = int(float(resp_headers["x-sdr2hdr-credits-remaining"]))
        return out_path, telemetry

    def _run_free_hdr_preview(
        self,
        *,
        resolved_base: str,
        video: Any,
        clean_video_path: str,
        images: Any,
        clean_video_url: str = "",
        preset: str,
        shadows: int,
        midtones: int,
        highlights: int,
        saturation: int,
        skin_and_paper: int,
        aspect_clean: str,
    ) -> Any:
        """Render a $0-GPU ISO 21496-1 Ultra HDR Gain-Map split preview inline in the ComfyUI node.

        Zero files are ever persisted on the server or in ComfyUI/output/; only a single
        ephemeral preview file is kept in ComfyUI's auto-wiped temp/ directory (prior preview
        files are deleted automatically before writing the latest one).
        """
        pbar = _make_comfy_progress_bar(100)
        prog_step = _update_progress_bar(pbar, 15.0, 0)

        frame_jpeg = _extract_representative_frame_jpeg(
            video,
            clean_video_path,
            images,
            clean_video_url=clean_video_url,
            opener=self._urlopen,
        )
        prog_step = _update_progress_bar(pbar, 45.0, prog_step)

        mp_body, mp_ct = _encode_multipart_preview_frame(
            frame_jpeg,
            {
                "preset": preset,
                "shadows": int(round(float(shadows))),
                "midtones": int(round(float(midtones))),
                "highlights": int(round(float(highlights))),
                "saturation": int(round(float(saturation))),
                "skin_and_paper": int(round(float(skin_and_paper))),
                "aspect": aspect_clean,
            },
        )
        preview_url = _resolve_preview_url(resolved_base)
        req = urllib.request.Request(
            preview_url,
            data=mp_body,
            headers={
                "Content-Type": mp_ct,
                "User-Agent": USER_AGENT,
            },
            method="POST",
        )
        resp_headers: Dict[str, str] = {}
        try:
            with self._urlopen(req, timeout=60.0) as resp:
                raw_hdrs = getattr(resp, "headers", None)
                if raw_hdrs is not None and hasattr(raw_hdrs, "items"):
                    resp_headers = {str(k).lower(): str(v) for k, v in raw_hdrs.items()}
                preview_bytes = resp.read()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Colourist Cloud Free Preview HTTP {exc.code}: {_extract_http_error_detail(exc)}") from exc

        if not preview_bytes or not preview_bytes.startswith(b"\xff\xd8"):
            raise RuntimeError("Colourist Cloud Free Preview returned an invalid JPEG response.")

        # Write strictly to ComfyUI's ephemeral temp/ directory (NEVER output/), pruning prior previews
        temp_dir = _resolve_comfy_temp_dir()
        for old_prev in temp_dir.glob("colourist_preview_*.jpg"):
            try:
                old_prev.unlink(missing_ok=True)
            except Exception:
                pass
        preview_name = f"colourist_preview_{uuid.uuid4().hex[:8]}.jpg"
        preview_path = temp_dir / preview_name
        preview_path.write_bytes(preview_bytes)

        _update_progress_bar(pbar, 100.0, prog_step)

        telemetry: Dict[str, Any] = {
            "mode": "free_preview",
            "preset": preset,
            "credits_used": 0,
            "preview_temp_path": str(preview_path),
            "upgrade_url": "https://colourist.cloud",
            "notice": "Free 0-credit HDR preview. Paste an API key from https://colourist.cloud to export full 10-bit HDR10 MP4.",
        }
        if "x-colourist-peak-nits" in resp_headers:
            try:
                telemetry["peak_nits"] = int(float(resp_headers["x-colourist-peak-nits"]))
            except Exception:
                pass
        if "x-colourist-headroom-ev" in resp_headers:
            try:
                telemetry["headroom_ev"] = float(resp_headers["x-colourist-headroom-ev"])
            except Exception:
                pass

        pass_video = video if video is not None else (
            _wrap_comfy_video_output(pathlib.Path(clean_video_path))
            if (clean_video_path and pathlib.Path(clean_video_path).is_file())
            else ""
        )
        result_tuple: Tuple[Any, str, str] = (pass_video, "", json.dumps(telemetry))
        if _is_comfy_runtime():
            return {
                "ui": {
                    "images": [
                        {
                            "filename": preview_name,
                            "subfolder": "",
                            "type": "temp",
                        }
                    ]
                },
                "result": result_tuple,
            }
        return result_tuple

    def _package_video_output(self, out_path: pathlib.Path, telemetry: Dict[str, Any]) -> Any:
        result_tuple: Tuple[Any, str, str] = (_wrap_comfy_video_output(out_path), str(out_path), json.dumps(telemetry))
        if _is_comfy_runtime():
            return {
                "ui": {
                    "images": [
                        {
                            "filename": out_path.name,
                            "subfolder": _compute_output_subfolder(out_path),
                            "type": "output",
                        }
                    ],
                    "animated": (True,),
                },
                "result": result_tuple,
            }
        return result_tuple

    def master_hdr10(
        self,
        mode: str = "Brilliance (203-nit Everyday & Social HDR)",
        shadows: int = 0,
        midtones: int = 0,
        highlights: int = 0,
        saturation: int = 0,
        skin_and_paper: int = 100,
        aspect: str = "original",
        deband: str = "off",
        bitrate: str = "Web Stream (20-50 Mbps 1080p · 45-95 Mbps 4K)",
        codec: str = "HEVC (hvc1)",
        container: str = "MP4",
        video: Any = None,
        images: Any = None,
        video_path: str = "",
        video_url: str = "",
        api_key: str = "",
        preset_token_optional: str = "",
        api_base: str = DEFAULT_API_BASE,
        image_batch_fps: float = 24.0,
        poll_interval_sec: float = 0.8,
        preset: str = "",
        **legacy_kwargs: Any,
    ) -> Any:
        if legacy_kwargs.get("dial_shadows") is not None:
            shadows = legacy_kwargs["dial_shadows"]
        if legacy_kwargs.get("dial_midtones") is not None:
            midtones = legacy_kwargs["dial_midtones"]
        if legacy_kwargs.get("dial_glow") is not None:
            highlights = legacy_kwargs["dial_glow"]
        if legacy_kwargs.get("dial_color") is not None:
            saturation = legacy_kwargs["dial_color"]
        if legacy_kwargs.get("skin_and_paper_%") is not None:
            skin_and_paper = legacy_kwargs["skin_and_paper_%"]
        if legacy_kwargs.get("dial_shield") is not None:
            skin_and_paper = legacy_kwargs["dial_shield"]
        if legacy_kwargs.get("delivery") is not None:
            bitrate = str(legacy_kwargs["delivery"])
        if legacy_kwargs.get("fps") is not None:
            image_batch_fps = float(legacy_kwargs["fps"])
        if legacy_kwargs.get("look_token") is not None and not (preset_token_optional or "").strip():
            preset_token_optional = str(legacy_kwargs["look_token"])
        if legacy_kwargs.get("source_url") is not None and not (video_url or "").strip():
            video_url = str(legacy_kwargs["source_url"])
        resolved_base = (
            self._default_base_url
            if (self._default_base_url and (not api_base or api_base == DEFAULT_API_BASE))
            else validate_api_base(api_base)
        )
        resolved_key = (api_key or os.environ.get("COLOURIST_API_KEY") or "").strip()

        mode_clean = str(mode or "Brilliance (203-nit Everyday & Social HDR)").strip()
        mode_low = mode_clean.lower()
        preset_low = str(preset or "").strip().lower()

        def _preset_override(p_raw: str) -> str:
            if p_raw in {"dark_studio", "dark-studio", "darkstudio", "studio_dark", "studio-dark", "studiodark"}:
                return "dark_studio"
            if p_raw in {"dark_theatre", "dark-theatre", "darktheatre", "dark_theater", "dark-theater", "darktheater", "theatre_dark", "theatre-dark", "theatredark", "theater_dark", "theater-dark", "theaterdark"}:
                return "dark_theatre"
            if p_raw in {"hollywood", "hollywood-203", "hollywood_203", "hollywood203", "matched-203", "matched_203", "matched203"}:
                return "hollywood"
            if p_raw in {"theatre", "theater", "matched", "cinema-matched", "cinema_matched", "cinemamatched"}:
                return "theatre"
            if p_raw in {"studio", "exact", "studio-exact", "cinema", "100n"}:
                return "exact"
            return "brilliance"

        if mode_clean == "Brilliance (203-nit Everyday & Social HDR)" or mode_low in {"brilliance", "brilliance-203", "brilliance_203", "brilliance203", "hdr203", "203n"}:
            resolved_preset = "brilliance"
            run_free_preview = not bool(resolved_key)
        elif mode_clean == "Hollywood (203-nit Cinema Color HDR)" or mode_low in {"hollywood", "hollywood-203", "hollywood_203", "hollywood203", "matched-203", "matched_203", "matched203"}:
            resolved_preset = "hollywood"
            run_free_preview = not bool(resolved_key)
        elif mode_clean in {"Studio (100-nit Dark-Room Reference HDR)", "Studio (100-nit Dark-Room Cinema)"} or mode_low in {"studio", "exact", "studio-exact", "100n", "cinema"}:
            resolved_preset = "exact"
            run_free_preview = not bool(resolved_key)
        elif mode_clean == "Theatre (100-nit Dark-Room Cinema HDR)" or mode_low in {"theatre", "theater", "matched", "cinema-matched", "cinema_matched", "cinemamatched"}:
            resolved_preset = "theatre"
            run_free_preview = not bool(resolved_key)
        elif mode_clean == "Dark Studio (100-nit Pitch-Black OLED Reference HDR)" or mode_low in {"dark_studio", "dark-studio", "darkstudio", "studio_dark", "studio-dark", "studiodark"}:
            resolved_preset = "dark_studio"
            run_free_preview = not bool(resolved_key)
        elif mode_clean == "Dark Theatre (100-nit Pitch-Black OLED Cinema HDR)" or mode_low in {"dark_theatre", "dark-theatre", "darktheatre", "dark_theater", "dark-theater", "darktheater", "theatre_dark", "theatre-dark", "theatredark", "theater_dark", "theater-dark", "theaterdark"}:
            resolved_preset = "dark_theatre"
            run_free_preview = not bool(resolved_key)
        elif mode_clean == "Free Preview Only (0 Credits)" or mode_low in {"free_preview", "preview"}:
            resolved_preset = _preset_override(preset_low)
            run_free_preview = True
        elif mode_clean == "Full 10-Bit HDR10 Video (Requires Key)" or mode_low == "full":
            resolved_preset = _preset_override(preset_low)
            run_free_preview = False
        elif mode_clean == "Auto (Free Preview / Full HDR10 with Key)" or mode_low == "auto":
            resolved_preset = _preset_override(preset_low)
            run_free_preview = not bool(resolved_key)
        else:
            raise ValueError(f"Unsupported mode '{mode}'. Allowed: {list(ALLOWED_MODES)}")

        aspect_clean = str(aspect or "original").strip().lower()
        if aspect_clean not in ALLOWED_ASPECTS:
            raise ValueError(f"Unsupported aspect '{aspect}'. Allowed: {list(ALLOWED_ASPECTS)}")
        deband_clean = str(deband or "off").strip().lower()
        if deband_clean not in ALLOWED_DEBAND:
            raise ValueError(f"Unsupported deband '{deband}'. Allowed: {list(ALLOWED_DEBAND)}")
        bitrate_key = str(bitrate or "Web Stream (20-50 Mbps 1080p · 45-95 Mbps 4K)").strip().lower()
        delivery_clean = BITRATE_TO_DELIVERY.get(bitrate_key, "")
        if delivery_clean not in ALLOWED_DELIVERY:
            raise ValueError(f"Unsupported bitrate '{bitrate}'. Allowed: {list(ALLOWED_BITRATE)}")
        codec_key = str(codec or "HEVC (hvc1)").strip().lower()
        codec_clean = CODEC_TO_API.get(codec_key, "")
        if codec_clean not in {"hevc", "av1"}:
            raise ValueError(f"Unsupported codec '{codec}'. Allowed: {list(ALLOWED_CODECS)}")
        container_key = str(container or "MP4").strip().lower()
        container_clean = CONTAINER_TO_API.get(container_key, "")
        if container_clean not in {"mp4", "mkv"}:
            raise ValueError(f"Unsupported container '{container}'. Allowed: {list(ALLOWED_CONTAINERS)}")

        clean_video_path = (video_path or "").strip()
        explicit_video_url = (video_url or "").strip()

        has_local_input = (
            video is not None
            or images is not None
            or (bool(clean_video_path) and not _looks_like_http_url(clean_video_path))
        )
        if explicit_video_url and has_local_input:
            raise ValueError("Provide only one video input (`video`, `images`, `video_path`, or `video_url`).")

        resolved_video_url = ""
        if explicit_video_url:
            resolved_video_url = validate_source_video_url(explicit_video_url)
        else:
            if _looks_like_http_url(clean_video_path):
                resolved_video_url = validate_source_video_url(clean_video_path)
                clean_video_path = ""
            else:
                detected_url = _extract_remote_url_from_video_obj(video)
                if detected_url:
                    resolved_video_url = validate_source_video_url(detected_url)
                    video = None

        if video is None and not clean_video_path and images is None and not resolved_video_url:
            raise ValueError(
                "Connect a `video` (VIDEO) or `images` (IMAGE) input, or provide `video_path` or `video_url` to ColouristHDR10Master."
            )

        if run_free_preview:
            return self._run_free_hdr_preview(
                resolved_base=resolved_base,
                video=video,
                clean_video_path=clean_video_path,
                images=images,
                clean_video_url=resolved_video_url,
                preset=resolved_preset,
                shadows=shadows,
                midtones=midtones,
                highlights=highlights,
                saturation=saturation,
                skin_and_paper=skin_and_paper,
                aspect_clean=aspect_clean,
            )

        if not resolved_key:
            raise ValueError(
                "Missing Colourist Cloud API key. Provide `sdr2hdr_key_...` in api_key or set COLOURIST_API_KEY (or leave api_key blank in Brilliance/Studio mode for a 0-credit preview)."
            )

        temp_dir: Optional[pathlib.Path] = None
        source_stem_hint: Optional[str] = None
        try:
            params: Dict[str, Any] = {
                "preset": resolved_preset,
                "codec": codec_clean,
                "transfer": "pq",
                "container": container_clean,
                "dial_shadows": int(round(float(shadows))),
                "dial_midtones": int(round(float(midtones))),
                "dial_glow": int(round(float(highlights))),
                "dial_color": int(round(float(saturation))),
                "dial_shield": int(round(float(skin_and_paper))),
                "aspect": aspect_clean,
                "deband": deband_clean,
            }
            if delivery_clean == "mezzanine_100m":
                params["bitrate_mbps"] = 100.0
            clean_token = (preset_token_optional or "").strip()
            if clean_token:
                params["recipe"] = clean_token

            out_dir = _resolve_comfy_output_dir()
            pbar = _make_comfy_progress_bar(100)
            prog_step = _update_progress_bar(pbar, 3.0, 0)

            created: Dict[str, Any] = {}
            if resolved_video_url:
                # Cloud-to-cloud 0-byte local upload: api.colourist.cloud pulls source_url directly on cloud fiber.
                source_filename_hint, source_stem_hint = _derive_remote_source_hints(resolved_video_url)
                job_payload = dict(params)
                job_payload["source_url"] = resolved_video_url
                job_payload["source_filename"] = source_filename_hint
                try:
                    created = self._request_json(
                        "POST",
                        resolved_base,
                        "/v1/jobs",
                        api_key=resolved_key,
                        body=json.dumps(job_payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )
                    prog_step = _update_progress_bar(pbar, 15.0, prog_step)
                except RuntimeError as jobs_err:
                    err_s = str(jobs_err)
                    if any(code in err_s for code in ("HTTP 400", "HTTP 401", "HTTP 402", "HTTP 403", "HTTP 413", "HTTP 422")):
                        raise
                    out_path, telemetry = self._fallback_direct_convert(
                        base_url=resolved_base,
                        api_key=resolved_key,
                        params=job_payload,
                        src_file=None,
                        content_type="application/octet-stream",
                        out_dir=out_dir,
                        source_stem_hint=source_stem_hint,
                    )
                    _update_progress_bar(pbar, 100.0, prog_step)
                    return self._package_video_output(out_path, telemetry)
            else:
                if video is not None:
                    temp_dir = pathlib.Path(tempfile.mkdtemp(prefix="comfy_colourist_"))
                    src_file, is_orig_file = _resolve_comfy_video_input(video, temp_dir)
                    if is_orig_file:
                        source_stem_hint = src_file.stem
                elif clean_video_path:
                    src_file = pathlib.Path(clean_video_path)
                    if not src_file.is_file():
                        raise FileNotFoundError(f"Input video_path not found: {src_file}")
                    source_stem_hint = src_file.stem
                else:
                    temp_dir = pathlib.Path(tempfile.mkdtemp(prefix="comfy_colourist_"))
                    src_file = encode_images_to_temp_mp4(images, fps=image_batch_fps, dst_mp4=temp_dir / "comfy_batch_sdr.mp4")

                size_bytes = src_file.stat().st_size
                if size_bytes <= 0:
                    raise ValueError(f"Input video file is empty: {src_file}")
                guessed_ct, _ = mimetypes.guess_type(str(src_file))
                content_type = (
                    "video/mp4"
                    if src_file.suffix.lower() in {".mp4", ".m4v"}
                    else (guessed_ct or "application/octet-stream")
                )

                use_resumable = size_bytes >= RESUMABLE_UPLOAD_THRESHOLD_BYTES
                presign: Optional[Dict[str, Any]] = None
                try:
                    presign = self._request_json(
                        "POST",
                        resolved_base,
                        "/v1/uploads/presign",
                        api_key=resolved_key,
                        body=json.dumps(
                            {
                                "filename": src_file.name,
                                "size_bytes": size_bytes,
                                "content_type": content_type,
                                "resumable": use_resumable,
                            }
                        ).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )
                except RuntimeError as presign_err:
                    if "HTTP 401" in str(presign_err) or "HTTP 402" in str(presign_err) or "HTTP 403" in str(presign_err):
                        raise
                    if size_bytes < DIRECT_CONVERT_FALLBACK_MAX_BYTES:
                        out_path, telemetry = self._fallback_direct_convert(
                            base_url=resolved_base,
                            api_key=resolved_key,
                            params=params,
                            src_file=src_file,
                            content_type=content_type,
                            out_dir=out_dir,
                            source_stem_hint=source_stem_hint,
                        )
                        _update_progress_bar(pbar, 100.0, prog_step)
                        return self._package_video_output(out_path, telemetry)
                    raise

                if (
                    presign
                    and presign.get("mode") == "gcs"
                    and presign.get("object_name")
                    and (presign.get("upload_url") or presign.get("resumable_upload_url"))
                ):
                    put_ct = str(presign.get("content_type") or content_type)
                    resumable_url = str(presign.get("resumable_upload_url") or "").strip()
                    hb_stop = threading.Event()
                    hb_payload = json.dumps(
                        {
                            "object_name": presign.get("object_name"),
                            "session_uri": resumable_url if (use_resumable and resumable_url) else None,
                        }
                    ).encode("utf-8")

                    def _upload_hb_loop() -> None:
                        while not hb_stop.wait(20.0):
                            try:
                                self._request_json(
                                    "POST",
                                    resolved_base,
                                    "/v1/uploads/heartbeat",
                                    api_key=resolved_key,
                                    body=hb_payload,
                                    headers={"Content-Type": "application/json"},
                                    timeout=5.0,
                                )
                            except Exception:
                                pass

                    hb_thread = threading.Thread(target=_upload_hb_loop)
                    hb_thread.start()
                    try:
                        if use_resumable and resumable_url:
                            prog_step = self._put_resumable_file(
                                resumable_url=resumable_url,
                                src_file=src_file,
                                content_type=put_ct,
                                total_bytes=size_bytes,
                                chunk_size_bytes=int(presign.get("chunk_size_bytes") or DEFAULT_RESUMABLE_CHUNK_BYTES),
                                pbar=pbar,
                                prog_step=prog_step,
                            )
                        else:
                            with src_file.open("rb") as fh:
                                put_req = urllib.request.Request(
                                    str(presign["upload_url"]),
                                    data=fh,
                                    headers={
                                        "Content-Type": put_ct,
                                        "Content-Length": str(size_bytes),
                                        "User-Agent": USER_AGENT,
                                    },
                                    method="PUT",
                                )
                                with self._urlopen(put_req, timeout=600.0):
                                    pass
                        prog_step = _update_progress_bar(pbar, 15.0, prog_step)
                        job_payload = dict(params)
                        job_payload["gcs_object"] = presign["object_name"]
                        job_payload["source_filename"] = src_file.name
                        created = self._request_json(
                            "POST",
                            resolved_base,
                            "/v1/jobs",
                            api_key=resolved_key,
                            body=json.dumps(job_payload).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                        )
                        # Notify web tier that upload ownership transferred to the active render job
                        try:
                            self._request_json(
                                "POST",
                                resolved_base,
                                "/v1/uploads/heartbeat",
                                api_key=resolved_key,
                                body=json.dumps(
                                    {"object_name": presign.get("object_name"), "submitted": True}
                                ).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                                timeout=3.0,
                            )
                        except Exception:
                            pass
                    except BaseException:
                        hb_stop.set()
                        try:
                            self._request_json(
                                "POST",
                                resolved_base,
                                "/v1/uploads/abort",
                                api_key=resolved_key,
                                body=hb_payload,
                                headers={"Content-Type": "application/json"},
                                timeout=3.0,
                            )
                        except Exception:
                            pass
                        raise
                    finally:
                        hb_stop.set()
                        hb_thread.join(timeout=1.0)
                else:
                    try:
                        mp_body, mp_ct, mp_len, mp_closer = _open_multipart_payload(params, src_file, content_type)
                        try:
                            created = self._request_json(
                                "POST",
                                resolved_base,
                                "/v1/jobs",
                                api_key=resolved_key,
                                body=mp_body,
                                headers={"Content-Type": mp_ct, "Content-Length": str(mp_len)},
                                timeout=600.0,
                            )
                        finally:
                            if mp_closer is not None:
                                mp_closer.close()
                        prog_step = _update_progress_bar(pbar, 15.0, prog_step)
                    except RuntimeError as jobs_err:
                        if "HTTP 401" in str(jobs_err) or "HTTP 402" in str(jobs_err) or "HTTP 403" in str(jobs_err):
                            raise
                        if size_bytes < DIRECT_CONVERT_FALLBACK_MAX_BYTES:
                            out_path, telemetry = self._fallback_direct_convert(
                                base_url=resolved_base,
                                api_key=resolved_key,
                                params=params,
                                src_file=src_file,
                                content_type=content_type,
                                out_dir=out_dir,
                                source_stem_hint=source_stem_hint,
                            )
                            _update_progress_bar(pbar, 100.0, prog_step)
                            return self._package_video_output(out_path, telemetry)
                        raise

            job_id = str(created.get("job_id") or "").strip()
            if not job_id:
                raise RuntimeError(f"Missing job_id from Colourist Cloud API: {created}")

            deadline = time.monotonic() + 43200.0
            final_status: Dict[str, Any] = {}
            while True:
                st_data = self._request_json("GET", resolved_base, f"/v1/jobs/{job_id}", api_key=resolved_key)
                job_pct = float(st_data.get("percent") or 0.0)
                prog_step = _update_progress_bar(pbar, 15.0 + 0.80 * job_pct, prog_step)
                state = str(st_data.get("status") or "").lower()
                if state == "completed":
                    final_status = st_data
                    break
                if state == "failed":
                    raise RuntimeError(f"Colourist HDR10 job failed: {st_data.get('error') or 'unknown error'}")
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"Colourist HDR10 job {job_id} timed out.")
                time.sleep(max(0.05, float(poll_interval_sec)))

            sh_i, mid_i, hi_i, sat_i, shd_i = int(round(float(shadows))), int(round(float(midtones))), int(round(float(highlights))), int(round(float(saturation))), int(round(float(skin_and_paper)))
            if resolved_preset == "exact":
                mode_tag = "Studio"
            elif resolved_preset == "hollywood":
                mode_tag = "Hollywood"
            elif resolved_preset in {"theatre", "matched"}:
                mode_tag = "Theatre"
            elif resolved_preset == "dark_studio":
                mode_tag = "DarkStudio"
            elif resolved_preset == "dark_theatre":
                mode_tag = "DarkTheatre"
            else:
                mode_tag = "Brilliance"
            if sh_i == 0 and mid_i == 0 and hi_i == 0 and sat_i == 0 and shd_i == 100:
                recipe_tag = f"Colourist_HDR10_{mode_tag}"
            else:
                _f = lambda v: f"+{v}" if v > 0 else str(v)
                parts = [_f(sh_i), _f(mid_i), _f(hi_i), _f(sat_i)]
                if shd_i != 100:
                    parts.append(str(shd_i))
                recipe_tag = f"Colourist_HDR10_{mode_tag}_{','.join(parts)}"
            stem = re.sub(r"[^A-Za-z0-9._-]+", "_", source_stem_hint).strip("._-") if source_stem_hint else f"clip_{job_id[:8]}"
            out_path = out_dir / f"{stem or 'clip'}_{recipe_tag}.{container_clean}"
            part_path = out_dir / f".{out_path.name}.part"

            dl_target = str(
                final_status.get("download_url")
                or final_status.get("download_path")
                or f"/v1/jobs/{job_id}/download"
            )
            full_dl = dl_target if dl_target.startswith(("http://", "https://")) else f"{resolved_base}{dl_target}"
            dl_headers = {"User-Agent": USER_AGENT}
            if full_dl.startswith(resolved_base):
                dl_headers["Authorization"] = f"Bearer {resolved_key}"

            dl_hb_stop = threading.Event()

            def _download_hb_loop() -> None:
                while not dl_hb_stop.wait(20.0):
                    try:
                        self._request_json(
                            "POST",
                            resolved_base,
                            f"/v1/jobs/{job_id}/heartbeat",
                            api_key=resolved_key,
                            body=b"{}",
                            headers={"Content-Type": "application/json"},
                            timeout=5.0,
                        )
                    except Exception:
                        pass

            dl_hb_thread = threading.Thread(target=_download_hb_loop)
            dl_hb_thread.start()
            try:
                dl_req = urllib.request.Request(full_dl, headers=dl_headers, method="GET")
                with self._urlopen(dl_req, timeout=600.0) as resp, part_path.open("wb") as out_fh:
                    while True:
                        chunk = resp.read(1024 * 1024)
                        if not chunk:
                            break
                        out_fh.write(chunk)
                if not part_path.exists() or part_path.stat().st_size == 0:
                    raise RuntimeError("Downloaded HDR10 MP4 from Colourist Cloud was empty.")
                part_path.replace(out_path)
            except BaseException:
                part_path.unlink(missing_ok=True)
                raise
            finally:
                dl_hb_stop.set()
                dl_hb_thread.join(timeout=1.0)

            # Best-effort immediate server-side purge of rendered output blob once saved locally
            try:
                self._request_json("POST", resolved_base, f"/v1/jobs/{job_id}/ack", api_key=resolved_key, body=b"", timeout=5.0)
            except Exception:
                pass

            _update_progress_bar(pbar, 100.0, prog_step)

            telemetry = dict(final_status.get("result") or {})
            telemetry["job_id"] = job_id
            telemetry["preset"] = resolved_preset
            telemetry["codec"] = codec_clean
            telemetry["container"] = container_clean
            telemetry["delivery"] = delivery_clean
            telemetry["hdr10_mp4_path"] = str(out_path)
            if resolved_video_url:
                telemetry["transfer_mode"] = "cloud_to_cloud"
            return self._package_video_output(out_path, telemetry)
        finally:
            if temp_dir is not None and temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)

    execute = master_hdr10


NODE_CLASS_MAPPINGS = {
    "ColouristHDR10Master": ColouristHDR10Master,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "ColouristHDR10Master": "Colourist: SDR to 10-Bit HDR10 Saver & Grader (HEVC / AV1)",
}

__all__ = [
    "ColouristHDR10Master",
    "NODE_CLASS_MAPPINGS",
    "NODE_DISPLAY_NAME_MAPPINGS",
]
