# Test evidence (NFR)

Measured on 20 December 2026. Windows 11 laptop, 12 CPU threads, on battery, with another WiseWatch running.

| Requirement | Result | How to repeat |
|---|---|---|
| Index 10 minutes of video at 1 fps in under 2 minutes | **Server 109.6 s, browser 74.3 s** | `python scripts/perf.py` (raw numbers: `perf-results.json`) |
| Tests run with one command, at least 60% covered | **170 passed, 0 failed, 86% of `app/`** | `test.bat` or `./test.sh` |
| Phase 2 browser logic is tested | 23 tests, each file at least 91% of lines | part of the same command |
| End-to-end test of the main flow | Passes in a real browser | `tests/test_browser_flow.py` |
| One-command setup | `docker compose up` started healthy with empty volumes; sign-in works; the API answers 401 without a login | `docker compose up` |

Notes
- The CLIP tests need the 300 MB CLIP file, which the app downloads on its first start. Without it they are skipped, and
  `tests/test_phase2_logic.py` still covers that code.
- `test.bat` takes about 7 minutes in full on this laptop: one part runs the real model on real video.
- The server time is close to the limit because the laptop was busy. Close other programs for a faster run.
- The browser time was measured with WebGPU. WebAssembly (no GPU) was not measured; use `--backend wasm`.
