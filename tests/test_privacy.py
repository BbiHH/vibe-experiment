"""The framework, its templates and docs must not contain hosts, user names or user paths.

Generic patterns live here. Personal ones (your name, user name, cluster or host prefixes) must not
be written in this file, or the test would publish what it guards. Put them, one regex per line, in
`tests/private_patterns.txt` (git-ignored) or in the env var VEXP_PRIVATE_PATTERNS (comma-separated).
"""
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = [r"/Users/[A-Za-z]", r"/home/[a-z]", r"/mnt/data/"]
LOCAL_FILE = ROOT / "tests" / "private_patterns.txt"


def private_patterns() -> list[str]:
    out = [p.strip() for p in os.environ.get("VEXP_PRIVATE_PATTERNS", "").split(",") if p.strip()]
    if LOCAL_FILE.is_file():
        out += [ln.strip() for ln in LOCAL_FILE.read_text().splitlines()
                if ln.strip() and not ln.lstrip().startswith("#")]
    return out


def test_no_private_strings():
    patterns = PATTERNS + private_patterns()
    hits = []
    for p in ROOT.rglob("*"):
        if not p.is_file() or any(x in p.parts for x in (".git", "__pycache__", ".pytest_cache")) \
                or p.suffix not in (".py", ".md", ".toml", ".txt", "") or p.name == "test_privacy.py" \
                or p == LOCAL_FILE or ".egg-info" in str(p):
            continue
        text = p.read_text(errors="ignore")
        for pat in patterns:
            if re.search(pat, text):
                hits.append(f"{p.relative_to(ROOT)}: {pat}")
    assert not hits, hits
