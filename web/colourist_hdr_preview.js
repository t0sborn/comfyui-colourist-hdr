// Copyright (c) 2026 Thomas Osborn. All rights reserved.
import { app } from "../../scripts/app.js";

const TARGET_CLASS = "ColouristHDR10Master";
const API_KEY_URL = "https://colourist.dev/#pricing-packs";

function isVideoOutput(output) {
  if (!output || typeof output !== "object") return false;
  if (Array.isArray(output.animated) && output.animated[0]) return true;
  const first = Array.isArray(output.images) ? output.images[0] : null;
  const fn = String(first?.filename || "").toLowerCase();
  return /\.(mp4|mkv|mov|webm)$/i.test(fn);
}

app.registerExtension({
  name: "Colourist.HDR10Preview",
  nodeCreated(node) {
    if (!node) return;
    if (node.comfyClass !== TARGET_CLASS && node.type !== TARGET_CLASS) return;

    // ComfyUI's GraphView classifies nodes with a VIDEO input socket as 'video' when
    // previewMediaType is unset, hiding free .jpg inline previews. Default to 'image'
    // and dynamically flip between 'image' and 'video' on each execution result.
    node.previewMediaType = "image";

    if (!node.__colouristOnExecutedWrapped) {
      node.__colouristOnExecutedWrapped = true;
      const origOnExecuted = node.onExecuted;
      node.onExecuted = function (output) {
        if (output && Array.isArray(output.images) && output.images.length > 0) {
          this.previewMediaType = isVideoOutput(output) ? "video" : "image";
        }
        const res = typeof origOnExecuted === "function" ? origOnExecuted.apply(this, arguments) : undefined;
        if (output && Array.isArray(output.images) && output.images.length > 0) {
          this.previewMediaType = isVideoOutput(output) ? "video" : "image";
        }
        if (typeof this.setDirtyCanvas === "function") {
          this.setDirtyCanvas(true, true);
        }
        return res;
      };
    }

    const hasBtn = Array.isArray(node.widgets) && node.widgets.some((w) => w && w.name === "colourist_get_api_key");
    if (!hasBtn && typeof node.addWidget === "function") {
      const btn = node.addWidget(
        "button",
        "colourist_get_api_key",
        "Get API Key ↗",
        () => {
          window.open(API_KEY_URL, "_blank", "noopener,noreferrer");
        },
        { serialize: false }
      );
      if (btn) btn.serialize = false;
    }
  },
});
