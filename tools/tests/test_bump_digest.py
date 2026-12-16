import importlib.util
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "bump_digest", Path(__file__).resolve().parent.parent / "bump_digest.py"
)
bump = importlib.util.module_from_spec(_spec)
sys.modules["bump_digest"] = bump
_spec.loader.exec_module(bump)

OLD = "sha256:" + "0" * 64
NEW = "sha256:" + "a1" * 32

SAMPLE = f"""apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - deployment.yaml
images:
  # comment kept
  - name: ghcr.io/other/thing
    digest: sha256:{"f" * 64}
  - name: {bump.IMAGE}
    digest: {OLD}  # trailing comment kept
"""


def test_current_digest_reads_the_right_entry():
    assert bump.current_digest(SAMPLE) == OLD


def test_set_digest_changes_only_that_entry():
    out = bump.set_digest(SAMPLE, NEW)
    assert bump.current_digest(out) == NEW
    assert f"digest: sha256:{'f' * 64}" in out  # other image untouched
    assert "# comment kept" in out
    assert "# trailing comment kept" in out
    assert out.count("\n") == SAMPLE.count("\n")


def test_set_digest_keeps_crlf_line_endings():
    crlf = SAMPLE.replace("\n", "\r\n")
    out = bump.set_digest(crlf, NEW)
    assert "\r\n" in out and "\n" not in out.replace("\r\n", "")
    assert bump.current_digest(out) == NEW


@pytest.mark.parametrize("bad", [
    "", "latest", "sha256:abc", "sha256:" + "A" * 64, "sha512:" + "a" * 64,
    "ghcr.io/x@sha256:" + "a" * 64, "sha256:" + "a" * 63 + "g",
])
def test_rejects_malformed_digest(bad):
    with pytest.raises(bump.BumpError):
        bump.set_digest(SAMPLE, bad)


def test_missing_image_entry_is_an_error():
    with pytest.raises(bump.BumpError, match="no images entry"):
        bump.current_digest("images:\n  - name: other\n    digest: " + OLD + "\n")


def test_entry_without_digest_is_an_error():
    with pytest.raises(bump.BumpError, match="no digest line"):
        bump.set_digest(f"images:\n  - name: {bump.IMAGE}\n    newTag: v1\n", NEW)


def test_main_writes_file_and_is_idempotent(tmp_path, monkeypatch, capsys):
    f = tmp_path / "kustomization.yaml"
    f.write_text(SAMPLE, encoding="utf-8")
    monkeypatch.setattr(bump, "KUSTOMIZATION", f)
    monkeypatch.setattr(bump, "ROOT", tmp_path)

    assert bump.main([NEW]) == 0
    assert bump.current_digest(f.read_text(encoding="utf-8")) == NEW
    assert "git switch -c deploy-a1a1a1a1a1a1" in capsys.readouterr().out

    assert bump.main([NEW]) == 0
    assert "nothing to do" in capsys.readouterr().out

    assert bump.main(["--show"]) == 0
    assert capsys.readouterr().out.strip() == NEW


def test_main_rejects_bad_digest_without_writing(tmp_path, monkeypatch):
    f = tmp_path / "kustomization.yaml"
    f.write_text(SAMPLE, encoding="utf-8")
    monkeypatch.setattr(bump, "KUSTOMIZATION", f)
    assert bump.main(["sha256:nope"]) == 1
    assert f.read_text(encoding="utf-8") == SAMPLE


def test_repo_kustomization_is_parseable():
    text = bump.KUSTOMIZATION.read_text(encoding="utf-8")
    assert bump.DIGEST_RE.match(bump.current_digest(text))
