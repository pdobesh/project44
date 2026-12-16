#!/usr/bin/env python3
"""Write a new image digest into deploy/app/kustomization.yaml.

Usage:
    python tools/bump_digest.py sha256:<64 hex>            # write the digest
    python tools/bump_digest.py sha256:<64 hex> --verify   # first run gh attestation verify
    python tools/bump_digest.py --show                     # print the current digest

The owner then commits on a branch and opens a normal pull request; Flux deploys
the digest once it is merged to main. A rollback is `git revert` of that commit.

Standard library only, and the file is edited line by line, so comments and
formatting in kustomization.yaml survive.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KUSTOMIZATION = ROOT / "deploy" / "app" / "kustomization.yaml"
IMAGE = "ghcr.io/pdobesh/project44"
REPO = "pdobesh/project44"

DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
NAME_RE = re.compile(r"^\s*-\s*name:\s*['\"]?(?P<name>[^'\"\s#]+)")
DIGEST_LINE_RE = re.compile(r"^(?P<indent>\s*)digest:\s*['\"]?(?P<digest>[^'\"\s#]*)['\"]?(?P<rest>.*)$")


class BumpError(Exception):
    pass


def _image_block(lines: list[str], image: str) -> tuple[int, int]:
    """Return (start, end) line indexes of the images entry for `image`."""
    for i, line in enumerate(lines):
        m = NAME_RE.match(line)
        if m and m.group("name") == image:
            indent = len(line) - len(line.lstrip())
            end = i + 1
            while end < len(lines):
                nxt = lines[end]
                if nxt.strip() and (len(nxt) - len(nxt.lstrip()) <= indent):
                    break
                end += 1
            return i, end
    raise BumpError(f"no images entry named {image} in {KUSTOMIZATION.name}")


def current_digest(text: str, image: str = IMAGE) -> str:
    lines = text.splitlines()
    start, end = _image_block(lines, image)
    for line in lines[start:end]:
        m = DIGEST_LINE_RE.match(line)
        if m:
            return m.group("digest")
    raise BumpError(f"images entry {image} has no digest line")


def set_digest(text: str, digest: str, image: str = IMAGE) -> str:
    if not DIGEST_RE.match(digest):
        raise BumpError(f"not a sha256 digest: {digest!r} (expected sha256:<64 lowercase hex>)")
    lines = text.splitlines(keepends=True)
    start, end = _image_block([l.rstrip("\r\n") for l in lines], image)
    for i in range(start, end):
        m = DIGEST_LINE_RE.match(lines[i].rstrip("\r\n"))
        if m:
            newline = lines[i][len(lines[i].rstrip("\r\n")):]
            lines[i] = f"{m.group('indent')}digest: {digest}{m.group('rest')}{newline}"
            return "".join(lines)
    raise BumpError(f"images entry {image} has no digest line")


def verify(digest: str) -> None:
    """Fail unless the digest carries provenance and SBOM attestations from this repo."""
    ref = f"oci://{IMAGE}@{digest}"
    for predicate in ("https://slsa.dev/provenance/v1", "https://cyclonedx.org/bom"):
        cmd = ["gh", "attestation", "verify", ref, "--repo", REPO,
               "--signer-workflow", f"{REPO}/.github/workflows/app.yml",
               "--source-ref", "refs/heads/main", "--predicate-type", predicate]
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise BumpError(f"attestation check failed ({predicate}):\n{result.stderr.strip()}")
        print(f"verified: {predicate}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("digest", nargs="?", help="sha256:<64 hex> from the publish job summary")
    p.add_argument("--verify", action="store_true", help="run gh attestation verify first")
    p.add_argument("--show", action="store_true", help="print the current digest and exit")
    args = p.parse_args(argv)

    try:
        text = KUSTOMIZATION.read_text(encoding="utf-8")
        old = current_digest(text)
        if args.show:
            print(old)
            return 0
        if not args.digest:
            p.error("digest is required (or use --show)")
        new = args.digest.strip()
        if args.verify:
            verify(new)
        updated = set_digest(text, new)
    except BumpError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if new == old:
        print(f"already at {new}, nothing to do")
        return 0
    KUSTOMIZATION.write_text(updated, encoding="utf-8", newline="")
    short = new.split(":")[1][:12]
    print(f"{KUSTOMIZATION.relative_to(ROOT).as_posix()}: {old} -> {new}")
    print()
    print("Next (owner):")
    print(f"  git switch -c deploy-{short}")
    print(f"  git commit -am \"Deploy {short}\"")
    print(f"  git push -u origin deploy-{short}")
    print(f"  gh pr create --fill")
    return 0


if __name__ == "__main__":
    sys.exit(main())
