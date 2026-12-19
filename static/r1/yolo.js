// Pure YOLO helpers shared by the browser and the Node test scripts.
// Model: YOLO11n exported to ONNX (input 1x3x640x640, output 1x84x8400: cx,cy,w,h + 80 COCO scores).

export const COCO = ["person","bicycle","car","motorcycle","airplane","bus","train","truck","boat","traffic light",
  "fire hydrant","stop sign","parking meter","bench","bird","cat","dog","horse","sheep","cow","elephant","bear",
  "zebra","giraffe","backpack","umbrella","handbag","tie","suitcase","frisbee","skis","snowboard","sports ball","kite",
  "baseball bat","baseball glove","skateboard","surfboard","tennis racket","bottle","wine glass","cup","fork","knife",
  "spoon","bowl","banana","apple","sandwich","orange","broccoli","carrot","hot dog","pizza","donut","cake","chair",
  "couch","potted plant","bed","dining table","toilet","tv","laptop","mouse","remote","keyboard","cell phone",
  "microwave","oven","toaster","sink","refrigerator","book","clock","vase","scissors","teddy bear","hair drier","toothbrush"];

export const VEHICLES = new Set([1, 2, 3, 5, 7]); // bicycle, car, motorcycle, bus, truck

export function letterbox(srcW, srcH, size = 640) {
  const r = Math.min(size / srcW, size / srcH);
  const nw = Math.round(srcW * r), nh = Math.round(srcH * r);
  return { r, nw, nh, px: Math.floor((size - nw) / 2), py: Math.floor((size - nh) / 2), size };
}

// RGBA bytes (size x size, already letterboxed) -> Float32 CHW in 0..1
export function rgbaToTensor(rgba, size = 640) {
  const n = size * size, out = new Float32Array(3 * n);
  for (let i = 0, p = 0; i < n; i++, p += 4) {
    out[i] = rgba[p] / 255; out[i + n] = rgba[p + 1] / 255; out[i + 2 * n] = rgba[p + 2] / 255;
  }
  return out;
}

function iou(a, b) {
  const x1 = Math.max(a.x, b.x), y1 = Math.max(a.y, b.y);
  const x2 = Math.min(a.x + a.w, b.x + b.w), y2 = Math.min(a.y + a.h, b.y + b.h);
  const inter = Math.max(0, x2 - x1) * Math.max(0, y2 - y1);
  return inter / (a.w * a.h + b.w * b.h - inter + 1e-9);
}

// output: Float32Array of 84 x A (channel-major). Returns boxes normalised to the source frame (0..1).
export function decode(output, anchors, lb, srcW, srcH, { conf = 0.35, iouThr = 0.45, classes = null } = {}) {
  const nc = output.length / anchors - 4;
  const cand = [];
  for (let a = 0; a < anchors; a++) {
    let best = -1, bs = conf;
    for (let c = 0; c < nc; c++) {
      if (classes && !classes.has(c)) continue;
      const s = output[(4 + c) * anchors + a];
      if (s > bs) { bs = s; best = c; }
    }
    if (best < 0) continue;
    const cx = output[a], cy = output[anchors + a], w = output[2 * anchors + a], h = output[3 * anchors + a];
    const x = ((cx - w / 2) - lb.px) / lb.r, y = ((cy - h / 2) - lb.py) / lb.r;
    const bw = w / lb.r, bh = h / lb.r;
    const x0 = Math.max(0, x), y0 = Math.max(0, y);
    const x1 = Math.min(srcW, x + bw), y1 = Math.min(srcH, y + bh);
    if (x1 <= x0 || y1 <= y0) continue;
    cand.push({ cls: best, conf: bs, x: x0 / srcW, y: y0 / srcH, w: (x1 - x0) / srcW, h: (y1 - y0) / srcH });
  }
  cand.sort((p, q) => q.conf - p.conf);
  const keep = [];
  for (const d of cand) {
    if (keep.every(k => k.cls !== d.cls || iou(k, d) < iouThr)) keep.push(d);
    if (keep.length >= 100) break;
  }
  return keep;
}

export { iou };
