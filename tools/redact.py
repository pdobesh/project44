#!/usr/bin/env python3
"""Mask what must not reach the public repository in drill evidence.

Usage:
    python tools/redact.py <file|dir> [...] --out <dir>   # write redacted copies
    python tools/redact.py --check <file|dir> [...]       # exit 1 if anything is left

Masked, each with a fixed placeholder:
    private key blocks                              <private-key>
    AWS ARNs (also URL-encoded)                     <arn>
    AWS access key IDs (AKIA..., ASIA..., ...)      <aws-key-id>
    GitHub tokens, k3s join tokens                  <token>
    the value of any key containing secret, token, password or authorization (also
    camelCase), the word after Bearer/Basic, kubeconfig *-data values   <redacted>
    12-digit numbers (AWS account IDs)              <account-id>
    e-mail addresses                                <email>
    EC2 instance IDs                                <instance-id>
    public IPv4 (also dashed, as in ec2-1-2-3-4) and IPv6   <public-ip>
    every value in RL_REDACT_LITERALS               <redacted-literal>

RL_REDACT_LITERALS is a comma-separated list kept only in the owner's shell (the
account ID, the state bucket's name, ...), never in the repository: each value is
masked wherever it appears, whatever surrounds it.

Kept: private and special addresses (10/8, 172.16/12, 192.168/16, 100.64/10,
169.254/16, 127/8, IPv6 link-local, unique-local and loopback), timestamps, digests.

Evidence is JSON lines whose strings hold multi-line command output, so a value can
follow a "\\n" escape. A line that is JSON is decoded, every string in it is masked,
and the line is written again (compact, as jq -c writes it) if anything was masked.
Other lines are masked as text.

--check lists file, line and kind, never the text: the pre-commit hook and the drills
workflow run it over results/.

Standard library only.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
SECRET_KEY = r"[A-Za-z0-9_-]*(?:secret|token|password|passwd|authorization)[A-Za-z0-9_-]*"
# Start of a word, also right after a \n, \t or \r escape inside nested JSON text.
B = r"(?:(?<=\\[ntr])|(?<![0-9A-Za-z]))"


def _secret(m: re.Match[str]) -> str:
    value = m.group(2)
    quote = value[0] if value[0] in "\"'" else ""
    return f"{m.group(1)}{quote}<redacted>{quote}"


# Order matters: ARNs before the account IDs inside them, specific tokens before the
# generic key/value rule.
PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("private-key", PRIVATE_KEY, "<private-key>"),
    ("arn", re.compile(r"arn(?::|%3[Aa])aws[a-z-]*(?::|%3[Aa])[^\s\"'`,;<>]*"), "<arn>"),
    ("aws-key-id", re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA|AIPA)[A-Z0-9]{16}(?![A-Z0-9])"),
     "<aws-key-id>"),
    ("token", re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|K10[0-9a-f]{20,}::[^\s\"',;]+)"),
     "<token>"),
    ("secret-value", re.compile(r"(?i)" + B + r"(bearer|basic)\s+(?!<)[A-Za-z0-9._~+/=-]+"), r"\1 <redacted>"),
    ("secret-value", re.compile(r"(?i)((?:client-key|client-certificate|certificate-authority)-data[\"']?\s*:\s*[\"']?)"
                                r"(?!<)[^\s\"',;]+"), r"\1<redacted>"),
    ("secret-value", re.compile(r"(?i)(" + SECRET_KEY + r"[\"']?\s*[:=]\s*)"
                                r"(\"(?!<)[^\"\n]+\"|'(?!<)[^'\n]+'"
                                r"|(?!<)(?!(?:true|false|null)(?![A-Za-z0-9]))[^\s\"',;{}\[\]]+)"), _secret),
    ("account-id", re.compile(r"(?<![0-9])[0-9]{4}[- ][0-9]{4}[- ][0-9]{4}(?![0-9])"), "<account-id>"),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<email>"),
    ("instance-id", re.compile(B + r"i-[0-9a-f]{8}(?:[0-9a-f]{9})?(?![0-9A-Za-z])"), "<instance-id>"),
]

ACCOUNT = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")
HEX_RUN = re.compile(r"[0-9A-Fa-f]+")
IPV4 = re.compile(r"(?<![0-9.])([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})(?![0-9.])")
IPV4_DASHED = re.compile(r"(?<![0-9])([0-9]{1,3})-([0-9]{1,3})-([0-9]{1,3})-([0-9]{1,3})(?![0-9]|-[0-9])")
# Candidates only; ipaddress decides. Times such as 15:26:50 are not valid IPv6.
IPV6 = re.compile(r"(?:(?<=\\[ntr])|(?<![0-9A-Za-z:]))[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}(?![0-9A-Za-z:])")

KEEP_V4 = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
    "169.254.0.0/16", "127.0.0.0/8", "0.0.0.0/8",
)]


def _public_v4(parts: tuple[str, ...]) -> bool:
    """Leading zeros are read as decimal (010 = 10)."""
    nums = [int(p) for p in parts]
    if any(n > 255 for n in nums):
        return False
    addr = ipaddress.IPv4Address(".".join(map(str, nums)))
    return not any(addr in net for net in KEEP_V4)


def _public_v6(text: str) -> bool:
    if text.count(":") < 2:
        return False
    try:
        addr = ipaddress.IPv6Address(text)
    except ValueError:
        return False
    if addr.ipv4_mapped:
        return _public_v4(tuple(str(addr.ipv4_mapped).split(".")))
    return not (addr.is_link_local or addr.is_private or addr.is_loopback
                or addr.is_unspecified or addr.is_multicast)


def _in_digest(text: str, m: re.Match[str]) -> bool:
    """12 digits inside a hex digest (32+ hex characters with letters) are not an account."""
    for run in HEX_RUN.finditer(text, max(0, m.start() - 64), m.end() + 64):
        if run.start() <= m.start() and m.end() <= run.end():
            word = run.group(0)
            return len(word) >= 32 and not word.isdigit()
    return False


def literals() -> list[str]:
    return [v.strip() for v in os.environ.get("RL_REDACT_LITERALS", "").split(",") if len(v.strip()) >= 4]


def redact_text(text: str, counts: Counter) -> str:
    """Mask one string; add what was masked to counts."""
    for value in literals():
        if value in text:
            counts["literal"] += text.count(value)
            text = text.replace(value, "<redacted-literal>")
    for name, pattern, repl in PATTERNS:
        text, n = pattern.subn(repl, text)
        if n:
            counts[name] += n

    def account(m: re.Match[str]) -> str:
        if _in_digest(text, m):
            return m.group(0)
        counts["account-id"] += 1
        return "<account-id>"

    text = ACCOUNT.sub(account, text)

    def ip(m: re.Match[str], public: bool) -> str:
        if public:
            counts["public-ip"] += 1
            return "<public-ip>"
        return m.group(0)

    text = IPV4.sub(lambda m: ip(m, _public_v4(m.groups())), text)
    text = IPV4_DASHED.sub(lambda m: ip(m, _public_v4(m.groups())), text)
    text = IPV6.sub(lambda m: ip(m, _public_v6(m.group(0))), text)
    return text


def _walk(value, counts: Counter):
    if isinstance(value, str):
        return redact_text(value, counts)
    if isinstance(value, list):
        return [_walk(v, counts) for v in value]
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if (isinstance(k, str) and re.fullmatch("(?i)" + SECRET_KEY, k) and v not in (None, True, False, "")
                    and not (isinstance(v, str) and v.startswith("<"))):
                counts["secret-value"] += 1
                out[_walk(k, counts)] = "<redacted>"
            else:
                out[_walk(k, counts)] = _walk(v, counts)
        return out
    return value


def redact_line(line: str, counts: Counter) -> str:
    """A JSON line is masked string by string (escapes decoded); any other line as text."""
    if line.lstrip()[:1] in ("{", "["):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            pass
        else:
            mine: Counter = Counter()
            masked = _walk(data, mine)
            if not mine:
                return line
            counts.update(mine)
            return json.dumps(masked, ensure_ascii=False, separators=(",", ":"))
        # Not valid JSON (cut short, edited): read \uXXXX escapes as the characters.
        line = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), line)
    return redact_text(line, counts)


def redact(text: str) -> tuple[str, Counter]:
    """Return the masked text and how many of each kind were masked."""
    counts: Counter = Counter()
    text, n = PRIVATE_KEY.subn("<private-key>", text)  # a key block spans lines
    if n:
        counts["private-key"] += n
    return "\n".join(redact_line(line, counts) for line in text.split("\n")), counts


def iter_files(paths: list[str]):
    for p in map(Path, paths):
        if p.is_dir():
            yield from sorted(f for f in p.rglob("*") if f.is_file())
        elif p.is_file():
            yield p


def check(paths: list[str]) -> list[str]:
    """Every line in these files that redact() would change, as 'file:line: kinds'."""
    problems = []
    for f in iter_files(paths):
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            problems.append(f"{f}: not UTF-8 text")
            continue
        if PRIVATE_KEY.search(text):
            problems.append(f"{f}: private-key")
        for i, line in enumerate(text.splitlines(), 1):
            counts: Counter = Counter()
            redact_line(line, counts)
            if counts:
                problems.append(f"{f}:{i}: {', '.join(sorted(counts))}")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--out", help="directory for the redacted copies")
    ap.add_argument("--check", action="store_true", help="only report what would be masked")
    args = ap.parse_args(argv)

    if args.check:
        problems = check(args.paths)
        for p in problems:
            print(p)
        if problems:
            print(f"{len(problems)} line(s) would be redacted: run tools/redact.py on them", file=sys.stderr)
        return 1 if problems else 0

    if not args.out:
        ap.error("--out is required unless --check")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    total: Counter = Counter()
    for f in iter_files(args.paths):
        text, counts = redact(f.read_text(encoding="utf-8"))
        (out / f.name).write_text(text, encoding="utf-8", newline="\n")
        total += counts
    print("masked: " + (", ".join(f"{k} {v}" for k, v in sorted(total.items())) or "nothing"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
