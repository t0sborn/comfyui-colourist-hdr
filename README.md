# Colourist: SDR to 10-Bit HDR10 Saver & Grader (HEVC / AV1) (`comfyui-colourist-hdr`)

**Neural SDR-to-10-Bit HDR10 video converter, direct HEVC (`hvc1`) / AV1 (`av01`) video saver (`MP4` & `MKV`), and `-100..+100` color grader** — runs at **up to 400 FPS** on cloud GPUs with **0 local VRAM** (never evicts your 20 GB diffusion/video model from GPU memory). **No `Save Video` node needed** — previews inline right inside this node and saves finished 10-bit BT.2020 HDR10 `.mp4` / `.mkv` files straight to `ComfyUI/output/`.

**Live 10-Bit HDR10 Video Previews & Instant API Keys:** [https://colourist.dev/#pricing-packs](https://colourist.dev/#pricing-packs)

## Why Colourist?

- **0 Local VRAM — Never Evicts Your 20 GB Video Model:** All neural SDR-to-HDR highlight reconstruction and hardware 10-bit `HEVC (hvc1)` / `AV1 (av01)` encoding run at **up to 400 FPS** on zero-retention cloud GPUs — zero local VRAM overhead on Windows, macOS (Apple Silicon), Linux, and cloud ComfyUI.
- **Never Blows Out or Ruins Your Video:** Neural scene analysis with dedicated **Skin & Paper protection (`0–200%`)** keeps skin tones, diffuse whites, and captions natural instead of neon or clipped fake-HDR LUTs.
- **No `Save Video` Node Needed — Direct `HEVC` / `AV1` (`MP4` & `MKV`) Video Saver:** Connect any `VIDEO` wire (`Load Video` or any generative video node), `IMAGE` batch + `image_batch_fps`, local `video_path`, or **`video_url` (Cloud-to-Cloud `0-Byte` Local Upload)** straight into this node. It previews inline right inside the node and auto-saves 10-bit `HEVC (hvc1)` or royalty-free `AV1 (av01)` `.mp4` / `.mkv` files directly into `ComfyUI/output/` while preserving exact native FPS and multitrack audio.
- **Cloud-to-Cloud `video_url` (`0-Byte` Local Upload):** Paste or wire any public or presigned `https://...` video URL (from fal.ai, Replicate, Veo, Kling, Luma, S3, R2, or GCS) into `video_url` — `api.colourist.cloud` pulls the source clip directly data-center-to-data-center on cloud fiber without using your home upload bandwidth, then saves the finished 10-bit HDR10 `.mp4` / `.mkv` to `ComfyUI/output/`. URLs passed into `video` (string/dict/partner node object) or `video_path` are also auto-detected automatically.
- **Free 0-Credit Inline Ultra HDR Preview (`OUTPUT_NODE = True`):** Leave `api_key` blank and click **Run** to inspect a live ISO 21496-1 Ultra HDR split-wipe preview right inside the node at 0 credits (100% RAM-rendered, zero files stored on the server or in `ComfyUI/output/`).
- **Zero-Retention Privacy:** Source uploads are hard-deleted immediately on render completion or abort, and rendered outputs auto-purge immediately upon local save.

## 6 HDR10 Presets

| Preset | White Point | Look & Engine Physics |
|---|---|---|
| **`Brilliance`** *(default)* | `203 nits` | Everyday HDR — SDR-matched brightness on Macs, phones, browsers & social with true-to-source colors, open shadow detail & smooth filmic highlight roll-off. |
| **`Hollywood`** | `203 nits` | Cinema-color HDR — expands DCI-P3 wide-gamut color and deep crimson reds with open shadow detail, smooth filmic highlight roll-off & everyday screen brightness. |
| **`Studio`** | `100 nits` | Dark-room reference HDR — true-to-source colors, open shadow detail & smooth filmic highlight roll-off for dim home-theater displays. |
| **`Theatre`** | `100 nits` | Dark-room cinema HDR — expands DCI-P3 wide-gamut color and deep crimson reds with open shadow detail & smooth filmic highlight roll-off for dim home theaters. |
| **`Dark Studio`** | `100 nits` | Pitch-black OLED reference HDR — true-to-source colors, deep 2.4-gamma BT.1886 shadows & smooth filmic highlight roll-off. |
| **`Dark Theatre`** | `100 nits` | Pitch-black OLED cinema HDR — expands DCI-P3 wide-gamut color and deep crimson reds with deep 2.4-gamma BT.1886 shadows & smooth filmic highlight roll-off. |

## Controls & Features

- **5 Primary Grade Controls (`-100..+100` Direct Scale):** `shadows`, `midtones`, `highlights`, `saturation` (`-100` = pure monochrome B&W), and `skin_and_paper_%` (`0..200`, neutral `100`).
- **Direct Video Saver (`codec` & `container`):** 10-bit `HEVC (hvc1)` (universal Apple/TV/social playback) or royalty-free 10-bit `AV1 (av01)`, saved directly to `ComfyUI/output/` as `.mp4` or `.mkv`.
- **Framing, Debanding & Long-Form Resumable Uploads:** Single-pass `aspect` crop (`original`, `9:16`, `1:1`, `4:5`, `16:9`), optional `deband` (`off` default, `auto`, `strong`), `bitrate` (`Web Stream` or `100 Mbps (Master)` at zero surcharge), and automatic `32 MiB` resumable uploads up to `250 GB` / `12 hours` per file.

## Pricing (Prepaid Non-Expiring Credits)

| Tier | Rate | Included in `$20` Block (`2,000` Credits) |
|---|---|---|
| **Inline Ultra HDR Split-Wipe Preview** | **Free (`0 credits`)** | Unlimited — leave `api_key` blank |
| **Full 10-Bit HDR10 (`<= 1080p`)** | **`1¢ / sec`** (`1 cr/s`, `5 cr` min) | `2,000 seconds` (`33+ min`) |
| **Full 10-Bit HDR10 (`4K`)** | **`4¢ / sec`** (`4 cr/s`, `5 cr` min) | `500 seconds` (`8+ min`) |

Get an instant `sdr2hdr_key_...` API key (or preview live 10-bit HDR10 videos) at [https://colourist.dev/#pricing-packs](https://colourist.dev/#pricing-packs), or click **Get API Key ↗** inside the node.

## Installation

Install from **ComfyUI Manager** (`comfyui-colourist-hdr`), via CLI (`comfy node install comfyui-colourist-hdr`), or clone into `ComfyUI/custom_nodes/`:

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/t0sborn/comfyui-colourist-hdr.git
```

## License

Proprietary — Copyright (c) 2026 Thomas Osborn. All rights reserved. See [`LICENSE`](LICENSE).
