import importlib.util
import json
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "redact", Path(__file__).resolve().parents[1] / "redact.py"
)
redact = importlib.util.module_from_spec(_spec)
sys.modules["redact"] = redact
_spec.loader.exec_module(redact)

# Built from pieces so that this file itself holds no 12-digit number, ARN or key for
# gitleaks to report.
ACCOUNT = "1234" + "5678" + "9012"
KEY_ID = "AKIA" + "IOSFODNN7EXAMPLE"


def masked(text: str) -> str:
    return redact.redact(text)[0]


@pytest.mark.parametrize(
    ("text", "want", "kind"),
    [
        (f"arn:aws:iam::{ACCOUNT}:role/project44-rl-operator is not authorized",
         "<arn> is not authorized", "arn"),
        (f"arn:aws:ssm:eu-north-1:{ACCOUNT}:document/x,next", "<arn>,next", "arn"),
        (f"key {KEY_ID} used", "key <aws-key-id> used", "aws-key-id"),
        ("ASIA" + "ABCDEFGHIJKLMNOP", "<aws-key-id>", "aws-key-id"),
        (f"account {ACCOUNT}.", "account <account-id>.", "account-id"),
        (f'"Account": "{ACCOUNT}"', '"Account": "<account-id>"', "account-id"),
        ("ghp_" + "a" * 36, "<token>", "token"),
        ("github_pat_" + "B" * 30, "<token>", "token"),
        ("password=hunter2hunter2", "password=<redacted>", "secret-value"),
        ('"client_secret": "abcdefgh"', '"client_secret": "<redacted>"', "secret-value"),
        ("Authorization: Bearer", "Authorization: <redacted>", "secret-value"),
        ("Authorization: Bearer eyJhbGciOi.eyJzdWIi.c2ln", "Authorization: <redacted> <redacted>", "secret-value"),
        ('"SessionToken": "abc"', '"SessionToken": "<redacted>"', "secret-value"),
        ("clientSecret=xyz accessToken: q", "clientSecret=<redacted> accessToken: <redacted>", "secret-value"),
        ("password: 12", "password: <redacted>", "secret-value"),
        ('password="two words" next', 'password="<redacted>" next', "secret-value"),
        ("account 1234-5678-9012 and 1234 5678 9012", "account <account-id> and <account-id>", "account-id"),
        ("client-key-data: LS0tLS1C", "client-key-data: <redacted>", "secret-value"),
        ("K10" + "ab" * 16 + "::server:" + "cd" * 8, "<token>", "token"),
        ("-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----", "<private-key>", "private-key"),
        (f"tfstate{ACCOUNT} bucket_{ACCOUNT}", "tfstate<account-id> bucket_<account-id>", "account-id"),
        (f"arn%3Aaws%3Aiam%3A%3A{ACCOUNT}%3Arole", "<arn>", "arn"),
        (f"x_{KEY_ID}", "x_<aws-key-id>", "aws-key-id"),
        ("ec2-13-48-1-2.eu-north-1.compute", "ec2-<public-ip>.eu-north-1.compute", "public-ip"),
        ("addr 013.048.001.002", "addr <public-ip>", "public-ip"),
        ("[::ffff:8.8.4.4]", "[::ffff:<public-ip>]", "public-ip"),
        ("mail someone@example.com now", "mail <email> now", "email"),
        ("instance i-0123456789abcdef0 running", "instance <instance-id> running", "instance-id"),
        ("instance i-01234567 old", "instance <instance-id> old", "instance-id"),
        ("ntp 203.0.113.7 reachable", "ntp <public-ip> reachable", "public-ip"),
        ("from 3.120.1.2:443", "from <public-ip>:443", "public-ip"),
        ("v6 2001:4860:4860::8888 up", "v6 <public-ip> up", "public-ip"),
    ],
)
def test_each_pattern_is_masked(text, want, kind):
    got, counts = redact.redact(text)
    assert got == want
    assert counts[kind] >= 1


@pytest.mark.parametrize(
    "text",
    [
        "pod 10.42.0.15:8080 and node 10.0.1.5",
        "172.16.0.1 172.31.255.255 192.168.1.1 100.64.0.10 169.254.169.123 127.0.0.1",
        "fe80::1 fd00::1 ::1",
        "2026-12-16T15:26:50.071Z event at 15:26:50",
        "image@sha256:" + "ab" * 32,
        "1073741824 bytes, 31457280000 bytes, 1734362400000 ms",
        "automountServiceAccountToken: false",
        "token: <redacted>",
        "app-7d9f8c6b5-x2k4p ip-10-42-1-17 kube v1.31.4",
    ],
)
def test_harmless_text_is_kept(text):
    assert masked(text) == text


def test_every_address_is_masked_even_noreply():
    assert masked("by 1+x@users.noreply.github.com") == "by <email>"


def test_redacted_output_is_stable():
    once = masked(f"arn:aws:iam::{ACCOUNT}:user/x {ACCOUNT} 8.8.8.8 a@example.org")
    assert masked(once) == once
    assert redact.redact(once)[1] == {}


def test_check_reports_lines_and_kinds(tmp_path):
    (tmp_path / "ok.jsonl").write_text('{"ts":"2026-12-16T10:00:00.000Z"}\n', encoding="utf-8")
    sub = tmp_path / "run"
    sub.mkdir()
    (sub / "bad.jsonl").write_text(f"fine\nacct {ACCOUNT} at 8.8.8.8\n", encoding="utf-8")
    problems = redact.check([str(tmp_path)])
    assert problems == [f"{sub / 'bad.jsonl'}:2: account-id, public-ip"]
    assert redact.main(["--check", str(tmp_path)]) == 1
    assert redact.main(["--check", str(tmp_path / "ok.jsonl")]) == 0


def test_main_writes_redacted_copies(tmp_path, capsys):
    src = tmp_path / "raw.jsonl"
    src.write_text(f"{ACCOUNT} {KEY_ID}\n", encoding="utf-8")
    out = tmp_path / "out"
    assert redact.main([str(src), "--out", str(out)]) == 0
    assert (out / "raw.jsonl").read_text(encoding="utf-8") == "<account-id> <aws-key-id>\n"
    assert "account-id 1" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        (ACCOUNT, "account-id"),
        (KEY_ID, "aws-key-id"),
        ("i-0123456789abcdef0", "instance-id"),
        ("2a05:d016::1", "public-ip"),
        ("password=hunter2", "secret-value"),
    ],
)
def test_values_after_json_escapes_are_masked(value, kind):
    """Evidence holds multi-line output inside one JSON string: values follow a \\n."""
    for sep in ("\n", "\t"):
        line = json.dumps({"event": "section", "text": f"first line{sep}{value}{sep}last"})
        got, counts = redact.redact(line)
        assert value not in json.loads(got)["text"] and counts[kind] >= 1


def test_json_lines_stay_valid_json(tmp_path):
    line = json.dumps({"ts": "2026-12-16T10:00:00.000Z", "text": f"node\n{ACCOUNT}"})
    got = masked(line)
    assert json.loads(got)["text"] == "node\n<account-id>"
    (tmp_path / "e.jsonl").write_text(line + "\n", encoding="utf-8")
    assert redact.check([str(tmp_path)]) == [f"{tmp_path / 'e.jsonl'}:1: account-id"]


def test_unchanged_json_lines_keep_their_bytes():
    line = '{"ts": "2026-12-16T10:00:00.000Z", "text": "ok"}'
    assert masked(line) == line


def test_literals_from_the_environment(monkeypatch):
    monkeypatch.setenv("RL_REDACT_LITERALS", "my-state-bucket-x1, 9876")
    got, counts = redact.redact("s3://my-state-bucket-x1/key a9876b")
    assert got == "s3://<redacted-literal>/key a<redacted-literal>b" and counts["literal"] == 2


def test_digits_inside_digests_are_kept():
    digest = "sha256:" + "a" + "1" * 12 + "b" * 51
    assert masked(digest) == digest


@pytest.mark.parametrize("value", ["i-0123456789abcdef0", "2a05:d016::1", "Bearer abc.def.ghi"])
def test_values_after_nested_escapes_are_masked(value):
    """A pod log line that is itself JSON keeps a literal \\n after one decode."""
    line = json.dumps({"event": "section", "text": json.dumps({"log": "a\n" + value})})
    got, counts = redact.redact(line)
    assert value not in got and counts


def test_secret_keys_in_json_objects():
    got, counts = redact.redact('{"password":"x","a":{"SessionToken":"y"},"automountServiceAccountToken":false}')
    assert json.loads(got) == {"password": "<redacted>", "a": {"SessionToken": "<redacted>"},
                               "automountServiceAccountToken": False}
    assert counts["secret-value"] == 2


def test_unparsable_json_lines_are_decoded_first():
    digits = "".join(f"\\u{ord(c):04x}" for c in ACCOUNT)
    assert ACCOUNT not in masked('{"text": "cut ' + digits)
    assert "<account-id>" in masked('{"text": "cut ' + digits)
