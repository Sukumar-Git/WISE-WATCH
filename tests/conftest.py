"""Test settings. The real password hash is deliberately slow; tests use a cheap one so the suite stays fast.
(The production default, 600,000 rounds, is checked in tests/test_security.py.)"""
import os

os.environ.setdefault("WISEWATCH_PBKDF2_ROUNDS", "1000")
