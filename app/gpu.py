"""Keeps WiseWatch working when the graphics card fails.

After a serious error the card stays unusable for the rest of this run: every later call on it fails as well, whichever
model asks. So the models (YOLO, the wider object list, CLIP) run their work through run() below. If the card fails, the
model moves to the processor and the same picture is checked again. Slower, but the cameras keep being watched.
WiseWatch uses the card again after a restart.
"""
from __future__ import annotations

import logging

log = logging.getLogger("wisewatch.gpu")

_lost = ""      # why the card was given up, "" while it is fine


def lost() -> str:
    return _lost


def is_gpu_error(exc: BaseException) -> bool:
    if type(exc).__name__ in ("OutOfMemoryError", "AcceleratorError"):
        return True
    text = str(exc).lower()
    return isinstance(exc, RuntimeError) and any(w in text for w in ("cuda", "cudnn", "cublas"))


def works() -> bool:
    """One tiny sum on the card. After a serious error even this fails."""
    try:
        import torch
        torch.cuda.empty_cache()
        return float(torch.ones(8, device="cuda").sum()) == 8.0
    except Exception:
        return False


def run(model, work):
    """work() on the graphics card, or on the processor once the card has failed.

    `model` has .device and .to_cpu(). work() must read .device each time, as it may be called again.
    The caller holds the model's own lock."""
    global _lost
    if model.device != "cpu" and _lost:
        model.to_cpu()
    try:
        return work()
    except Exception as exc:
        if model.device == "cpu" or not is_gpu_error(exc):
            raise
        reason = str(exc).strip().split("\n")[0][:200]
    if works():
        # the card itself is fine, most often it was full for a moment: one more try
        try:
            return work()
        except Exception as exc:
            if not is_gpu_error(exc):
                raise
        log.warning("%s does not fit on the graphics card now (%s): it uses the processor", type(model).__name__, reason)
    else:
        if not _lost:
            log.error("The graphics card stopped working (%s). WiseWatch carries on with the processor. "
                      "Restart WiseWatch to use the card again.", reason)
        _lost = _lost or reason
    model.to_cpu()
    return work()
