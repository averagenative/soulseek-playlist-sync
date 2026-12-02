#!/usr/bin/env python3
"""Refuse a commit whose staged changes contain secrets or private details.

Run as a Git pre-commit hook: `scripts/install-hooks.sh` sets it up. It checks three things:

1. Shapes of secrets: session cookies, bearer tokens, private keys, API keys in addresses.
2. Your own private words, one regular expression per line in `.git/info/private-patterns` (never committed).
3. The real values inside your local secret files, listed one path per line in `.git/info/secret-files`:
   any piece of 12 or more characters from those files that shows up in the staged changes blocks the commit.

It prints where a problem is and what kind, never the secret itself. To commit anyway, after checking by
hand: `git commit --no-verify`.
"""
import json
import os
import re
import subprocess
import sys

SHAPES = [
    ("Google session cookie", r"(?:__Secure-[13]P(?:SID|APISID|SIDTS|SIDCC)|\bS?APISID|\bSSID|\bHSID|\bLOGIN_INFO)=[\w./%-]{8,}"),
    ("SAPISIDHASH authorization", r"SAPISIDHASH\s+\d+_[0-9a-f]{20,}"),
    ("bearer or token authorization", r"(?i)\b(?:bearer|token)\s+[A-Za-z0-9._~+/-]{30,}"),
    ("private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("API key in an address", r"(?i)[?&](?:api_?key|access_token|client_secret|token)=[A-Za-z0-9._-]{16,}"),
    ("brand account page ID", r"(?i)x-goog-pageid[\"']?\s*[:=]\s*[\"']?\d{15,}"),
    ("JSON web token", r"\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}"),
    ("assigned secret", r"(?i)\b(?:password|passwd|secret|api_?key|token)\b[\"']?\s*[:=]\s*[\"'][A-Za-z0-9+/=_-]{24,}[\"']"),
]
SECRET_NAMES = re.compile(r"(^|/)(\.env(\..*)?|.*\.p8|.*-token(\.json)?|.*headers.*\.(json|txt)|session-key|.*\.db)$")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def lines_of(path: str) -> list[str]:
    try:
        return [l.strip() for l in open(path) if l.strip() and not l.startswith("#")]
    except OSError:
        return []


def secret_values(paths: list[str]) -> set[str]:
    """Pieces of the user's real secret files that must never appear in a commit."""
    out: set[str] = set()
    for p in paths:
        try:
            text = open(os.path.expanduser(p), errors="ignore").read()
        except OSError:
            continue
        for piece in re.split(r"[\s;,\"'=:{}]+", text):
            # Long, and mixed enough to be a value rather than a word or a header name.
            if len(piece) >= 12 and re.search(r"\d", piece) and re.search(r"[A-Za-z]", piece) \
                    and not re.match(r"(https?:|Mozilla|AppleWebKit|Safari|Chrome|Chromium|Gecko|Firefox|Edg|__(Secure|Host)-\w+$)", piece):
                out.add(piece)
    return out


def main() -> int:
    top = git("rev-parse", "--show-toplevel").strip()
    gitdir = git("rev-parse", "--git-dir").strip()
    gitdir = gitdir if os.path.isabs(gitdir) else os.path.join(top, gitdir)
    private = [(f"private pattern {i}", p) for i, p in enumerate(lines_of(os.path.join(gitdir, "info", "private-patterns")), 1)]
    values = secret_values(lines_of(os.path.join(gitdir, "info", "secret-files")))
    problems = []
    for name in git("diff", "--cached", "--name-only", "--diff-filter=ACMR").splitlines():
        if SECRET_NAMES.search(name) and not name.endswith(".env.example"):
            problems.append(f"{name}: this looks like a secrets file by its name")
    file, line_no = "", 0
    for line in git("diff", "--cached", "-U0", "--no-color").splitlines():
        if line.startswith("+++ "):
            file = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            line_no = int(m.group(1)) - 1 if m else 0
        elif line.startswith("+"):
            line_no += 1
            if file == "scripts/check-secrets.py":
                continue                    # its own patterns
            text = line[1:]
            for label, pattern in SHAPES + private:
                if re.search(pattern, text):
                    problems.append(f"{file}:{line_no}: {label}")
            if any(v in text for v in values):
                problems.append(f"{file}:{line_no}: a value from one of your local secret files")
    if problems:
        print("Commit blocked: the staged changes may expose secrets or private details.\n", file=sys.stderr)
        for p in dict.fromkeys(problems):
            print("  " + p, file=sys.stderr)
        print("\nFix or unstage those lines. To commit anyway after checking by hand: git commit --no-verify", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
