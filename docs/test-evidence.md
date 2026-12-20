# Test evidence (NFR)

Measured on 20 December 2026. Windows 11 laptop, 12 CPU threads, on battery, with another WiseWatch running.

| Requirement | Result | How to repeat |
|---|---|---|
| Index 10 minutes of video at 1 fps in under 2 minutes | **Server 109.6 s, browser 74.3 s** | `python scripts/perf.py` (raw numbers: `perf-results.json`) |
| Tests run with one command, at least 60% covered | **255 passed, 1 skipped, 85% of `app/`** (see the note on the one timing test) | `test.bat` or `./test.sh` |
| Phase 2 browser logic is tested | 23 tests, each file at least 91% of lines | part of the same command |
| End-to-end test of the main flow | Passes in a real browser | `tests/test_browser_flow.py` |
| Three roles (operator, supervisor, admin), 403 for the wrong role | 70+ tests: every path and method against every role | `tests/test_auth.py`, `tests/test_roles_v3.py` |
| Passwords hashed (salted PBKDF2), no secret in answers or logs | Tests dump the auth object, the API answers and the audit log and find no password | `tests/test_roles_v3.py` |
| Audit log (user, time, action) readable only by admin; 429 on too many requests | Tests read it as each role and trip each limit | `tests/test_roles_v3.py` |
| Telugu and Hindi on every screen | `scripts/i18n_audit.py` finds 0 English texts without a translation; the same check runs in the tests | `tests/test_i18n.py` |
| Lighthouse accessibility at 360 px wide, signed in | **99** dashboard, **100** login page (Lighthouse 12, mobile, 360 x 740) | see the README |
| No sideways scrolling at 360 px | Checked on all 11 views in Hindi: page width equals 360 px on each | by hand, in the browser |
| One-command setup | `docker compose up` started healthy with empty volumes; sign-in works; the API answers 401 without a login | `docker compose up` |

Notes
- The CLIP tests need the 300 MB CLIP file, which the app downloads on its first start. Without it they are skipped, and
  `tests/test_phase2_logic.py` still covers that code.
- `test.bat` takes about 7 minutes in full on this laptop: one part runs the real model on real video.
- The server time is close to the limit because the laptop was busy. Close other programs for a faster run.
- The browser time was measured with WebGPU. WebAssembly (no GPU) was not measured; use `--backend wasm`.

Note on the one timing test
- `tests/test_phase2.py::test_ask_in_words_finds_the_right_things` asserts that a CLIP question is answered in under 2 s.
  It passed in the first run of this round (before any change). In the later runs two other
  WiseWatch servers (this folder and `wisewatch-r3-pr`) (one started during the work) were running YOLO on the same CPU, and it took 2.2 s, then 7.5 s. It has not been re-run on a quiet machine since. Close
  other WiseWatch windows before `test.bat` for a clean run.
