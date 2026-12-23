# Colourist: SDR to 10-Bit HDR10 Saver & Grader (HEVC / AV1) (`comfyui-colourist-hdr`)

Turn any standard video or frame batch into true **10-bit HDR10** (`HEVC` or `AV1`, `.mp4` or `.mkv`) — with **0 local VRAM**.

Preview HDR inline for free (leave `api_key` blank). No `Save Video` node needed — finished files save straight to `ComfyUI/output/`.

Pay as you go: **$20 = ~33 min of 1080p** (or **~8 min of 4K**). No subscription. Credits never expire.

**Live HDR Previews & Instant API Keys:** [https://colourist.dev/#pricing-packs](https://colourist.dev/#pricing-packs)

---

## Why Colourist?

- **0 Local VRAM:** Runs on cloud GPUs at up to 400 FPS. Your video generation model stays loaded in GPU memory.
- **No `Save Video` Node Needed:** Previews inline inside the node and saves 10-bit `HEVC (hvc1)` or `AV1 (av01)` `.mp4` / `.mkv` files straight to `ComfyUI/output/`.
- **Natural Skin & Clean Highlights:** Skin & Paper protection (`0–200%`) keeps faces, whites, and text natural instead of clipped or neon.
- **4 Ways to Feed Video:** Wire `VIDEO`, connect an `IMAGE` batch + FPS, pass a local `video_path`, or paste a cloud `video_url` (`https://...`) for **0-byte local upload**.
- **Free Inline HDR Preview:** Leave `api_key` blank and click **Run** for a 0-credit Ultra HDR split preview in RAM.
- **Zero-Retention Privacy:** Source uploads delete right after render, and exports delete right after download.

---

## 6 HDR10 Presets

| Preset | Brightness | Best For |
|---|---|---|
| **`Brilliance`** *(default)* | `203 nits` | Everyday HDR with natural colors for Macs, phones, browsers, and social. |
| **`Hollywood`** | `203 nits` | Everyday HDR brightness with richer cinema color and deeper reds. |
| **`Studio`** | `100 nits` | Dim-room reference HDR with natural colors and open shadows. |
| **`Theatre`** | `100 nits` | Dim-room HDR with richer cinema color for dark home theaters. |
| **`Dark Studio`** | `100 nits` | Pitch-black OLED HDR with natural colors and deep 2.4-gamma shadows. |
| **`Dark Theatre`** | `100 nits` | Pitch-black OLED HDR with richer cinema color and deep shadows. |

---

## Controls & Output

- **5 Primary Grade Controls:** `shadows`, `midtones`, `highlights`, `saturation` (`-100..+100`), and `skin_and_paper_%` (`0..200`, default `100`).
- **Format & Bitrate:** Choose `HEVC (hvc1)` or `AV1 (av01)`, `.mp4` or `.mkv`, `Web Stream` or `100 Mbps (Master)` (same price).
- **Framing & Large Files:** Built-in aspect crop (`original`, `9:16`, `1:1`, `4:5`, `16:9`), optional `deband`, and resumable uploads up to `250 GB` / `12 hours`.

---

## Pricing (Pay As You Go · Never Expires)

| Option | Rate | Included in `$20` Block (`2,000` Credits) |
|---|---|---|
| **Inline HDR Preview** | **Free (`0 credits`)** | Unlimited — leave `api_key` blank |
| **1080p & Below** | **`1¢ / sec`** (`5¢` min) | **~33 min** (`2,000 sec`) |
| **4K** | **`4¢ / sec`** (`5¢` min) | **~8 min** (`500 sec`) |

Get your `sdr2hdr_key_...` key at [https://colourist.dev/#pricing-packs](https://colourist.dev/#pricing-packs), or click **Get API Key ↗** inside the node.

---

## Install

Install **Colourist** from **ComfyUI Manager** (`comfyui-colourist-hdr`), via CLI:

```bash
comfy node install comfyui-colourist-hdr
```

Or clone directly into `ComfyUI/custom_nodes/`:

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/t0sborn/comfyui-colourist-hdr.git
```

## License

Proprietary — Copyright (c) 2026 Thomas Osborn. All rights reserved. See [`LICENSE`](LICENSE).
