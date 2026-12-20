# Test evidence (NFR)

Measured on 20 December 2026. Windows 11 laptop, 12 CPU threads, on battery, with another WiseWatch running.

| Requirement | Result | How to repeat |
|---|---|---|
| Index 10 minutes of video at 1 fps in under 2 minutes | **Server 109.6 s, browser 74.3 s** | `python scripts/perf.py` (raw numbers: `perf-results.json`) |
| Tests run with one command, at least 60% covered | **260 passed, 0 failed, 87% of `app/`** (run in four groups) | `test.bat` or `./test.sh` |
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
- The first CLIP question used to be slow (the model warmed up on the wrong input size, and the search table was filled in
  during the question). Both are fixed in `app/phase2.py`; the under-2-seconds test passes with two other servers running.
- Docker, checked on 20 December 2026: the image builds, refuses the built-in password, starts with your own, and answers
  401 without a login and 403 for the wrong role.
