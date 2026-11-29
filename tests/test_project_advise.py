from __future__ import annotations

import builtins
import errno
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest

from molt import project_advise, project_state
from molt.cli import main
from molt.core.hash import canonical_json_bytes
from molt.project_advise import DEFAULTS, FORMAT_POLICY, advise, validate_policy
from molt.version_files import open_directory


def _policy(**updates):
    return {"format": FORMAT_POLICY, "version": 1, **DEFAULTS, **updates}


def _write_policy(path: Path, **updates):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_policy(**updates), ensure_ascii=False), encoding="utf-8")
    return path


def _stats(root: Path, rows):
    path = root / "diff.json"
    path.write_bytes(canonical_json_bytes({"files": [
        {"path": name, "added": added, "deleted": deleted}
        for name, added, deleted in rows
    ]}))
    return str(path)


def _run_cli(args, capsys):
    code = main(["project", *args])
    captured = capsys.readouterr()
    return code, captured


def test_builtin_policy_is_read_only_and_advises_without_kernel(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    before = sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*"))
    code, output = _run_cli(["advise", "--task", "ignored text", "--changed", "README.md"], capsys)
    assert code == 0 and not output.err
    result = json.loads(output.out)
    after = sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*"))
    assert result["policy"]["source"] == "builtin"
    assert before == after and not (tmp_path / ".molt").exists()


def test_advice_manifest_digest_is_optional_stable_and_changes_identity(tmp_path):
    without = advise(task="x", changed=[], cwd=tmp_path)
    repeated = advise(task="x", changed=[], cwd=tmp_path)
    assert "manifest_sha256" not in without["guard"]
    assert without["advice_id"] == repeated["advice_id"]

    manifest = {"format": "molt.advice-manifest/1", "version": 1,
                "files": {"missing.txt": "sha256:" + "a" * 64}}
    path = tmp_path / "manifest.json"
    path.write_bytes(canonical_json_bytes(manifest))
    first = advise(task="x", changed=[], cwd=tmp_path, manifest="manifest.json")
    assert first["advice_id"] != without["advice_id"]
    second = advise(task="x", changed=[], cwd=tmp_path, manifest="manifest.json")
    expected = "sha256:" + hashlib.sha256(canonical_json_bytes({"files": manifest["files"]})).hexdigest()
    assert first["guard"]["manifest_sha256"] == expected
    assert first["advice_id"] == second["advice_id"]
    assert first["files"] == []

    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["missing.txt"]}))
    assert advise(task="x", cwd=tmp_path, config_path=config, manifest="manifest.json")["guard"]["manifest_sha256"] == expected

    changed_digest = {**manifest, "files": {"missing.txt": "sha256:" + "b" * 64}}
    changed_path = tmp_path / "other.json"
    changed_path.write_bytes(canonical_json_bytes(changed_digest))
    changed = advise(task="x", cwd=tmp_path, manifest="other.json")
    assert changed["advice_id"] != first["advice_id"]
    changed_set = {**manifest, "files": {"other-missing.txt": manifest["files"]["missing.txt"]}}
    changed_path.write_bytes(canonical_json_bytes(changed_set))
    assert advise(task="x", cwd=tmp_path, manifest="other.json")["advice_id"] != first["advice_id"]


def test_advice_manifest_rejects_isolated_surrogate_path(tmp_path, capsys):
    path = tmp_path / "manifest.json"
    path.write_bytes(
        b'{"format":"molt.advice-manifest/1","version":1,'
        b'"files":{"\\ud800":"sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}'
    )

    code, output = _run_cli(["advise", "--task", "x", "--manifest", str(path)], capsys)

    assert code == 2 and not output.out
    assert "error: invalid manifest" in output.err
    assert "\\ud800" not in output.err and "\ud800" not in output.err


@pytest.mark.parametrize("payload", [
    {"format": "molt.advice-manifest/1", "version": 1, "files": {}, "extra": "secret-path"},
    {"format": "wrong", "version": 1, "files": {}},
    {"format": "molt.advice-manifest/1", "version": True, "files": {}},
    {"format": "molt.advice-manifest/1", "version": 1, "files": []},
    {"format": "molt.advice-manifest/1", "version": 1,
     "files": {f"f{i}": "sha256:" + "a" * 64 for i in range(65)}},
    {"format": "molt.advice-manifest/1", "version": 1,
     "files": {"é": "sha256:" + "a" * 64, "e\u0301": "sha256:" + "b" * 64}},
    *[{"format": "molt.advice-manifest/1", "version": 1, "files": {"secret-path": digest}}
      for digest in ("sha256:" + "A" * 64, "a" * 64, "sha256:" + "a" * 63)],
])
def test_invalid_advice_manifest_errors_are_sanitized(tmp_path, capsys, payload):
    path = tmp_path / "manifest.json"
    path.write_bytes(canonical_json_bytes(payload))
    code, output = _run_cli(["advise", "--task", "x", "--manifest", str(path)], capsys)
    assert code == 2 and not output.out
    assert "secret-path" not in output.err and "sha256" not in output.err


def test_advice_manifest_managed_file_stdin_limits_and_conflict(tmp_path, monkeypatch, capsys):
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["managed"]}))
    payload = {"format": "molt.advice-manifest/1", "version": 1,
               "files": {"unmanaged-secret": "sha256:" + "a" * 64}}
    path = tmp_path / "manifest.json"
    path.write_bytes(canonical_json_bytes(payload))
    code, output = _run_cli(["--config", str(config), "advise", "--task", "x", "--manifest", str(path)], capsys)
    assert code == 2 and "unmanaged-secret" not in output.err

    # A manifest may name absent files, while config membership is checked exactly.
    valid = {**payload, "files": {"managed": "sha256:" + "a" * 64}}
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(canonical_json_bytes(valid))))
    code, output = _run_cli(["advise", "--task", "x", "--manifest", "-"], capsys)
    assert code == 0 and json.loads(output.out)["guard"]["manifest_sha256"]

    path.write_bytes(b" " * (64 * 1024 + 1))
    code, output = _run_cli(["advise", "--task", "x", "--manifest", str(path)], capsys)
    assert code == 2 and " " * 20 not in output.err

    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b" " * (64 * 1024 + 1))))
    code, output = _run_cli(["advise", "--task", "x", "--manifest", "-"], capsys)
    assert code == 2 and " " * 20 not in output.err

    code, output = _run_cli(["advise", "--task", "x", "--manifest", "-", "--diff-stat", "-"], capsys)
    assert code == 2 and "stdin" in output.err


def test_advice_manifest_rejects_symlink(tmp_path, capsys):
    source = tmp_path / "source.json"
    source.write_bytes(canonical_json_bytes({"format": "molt.advice-manifest/1", "version": 1, "files": {}}))
    link = tmp_path / "manifest.json"
    link.symlink_to(source)
    code, output = _run_cli(["advise", "--task", "x", "--manifest", str(link)], capsys)
    assert code == 2 and not output.out


def test_policy_discovery_precedence(tmp_path):
    assert advise(task="x", cwd=tmp_path / "initial")["policy"]["source"] == "builtin"
    cwd = tmp_path / "repo" / "sub"
    cwd.mkdir(parents=True)
    config = tmp_path / "repo" / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["a"]}))
    _write_policy(tmp_path / "repo" / ".molt" / "policy.json", default_branch="adjacent")
    _write_policy(tmp_path / ".molt" / "policy.json", default_branch="parent")
    assert advise(task="x", cwd=cwd, config_path=config)["branch"] == "adjacent"
    direct = _write_policy(tmp_path / "explicit.json", default_branch="explicit")
    assert advise(task="x", cwd=cwd, config_path=config, policy_path=direct)["branch"] == "explicit"


def test_invalid_adjacent_policy_rejects_instead_of_falling_back(tmp_path, monkeypatch, capsys):
    cwd = tmp_path / "repo"
    _write_policy(tmp_path / ".molt" / "policy.json")
    adjacent = _write_policy(cwd / ".molt" / "policy.json")
    adjacent.write_bytes(b"private-invalid-policy")
    config = cwd / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["a"]}))
    monkeypatch.chdir(cwd)

    code, output = _run_cli(["--config", "project.json", "advise", "--task", "x"], capsys)
    assert code == 2 and not output.out
    assert output.err == "error: invalid policy JSON\n"


@pytest.mark.parametrize("mutator", [
    lambda p: p.update(extra=1),
    lambda p: p.update(format="wrong"),
    lambda p: p.update(version=2),
    lambda p: p.update(mode="invalid"),
    lambda p: p.update(thresholds={"small_files": 0}),
    lambda p: p.update(rules={"R0": {}}),
])
def test_invalid_policy_rejected(mutator):
    policy = _policy()
    mutator(policy)
    with pytest.raises(ValueError):
        validate_policy(policy)


@pytest.mark.parametrize("name", ["/abs", "a/./b", "a/../b", r"a\b", "a//b", "", "a\x00b", "a\x7fb"])
def test_invalid_changed_paths_rejected(name):
    with pytest.raises(ValueError):
        advise(task="x", changed=[name])


def test_duplicate_nfc_paths_and_case_sensitive_patterns(tmp_path):
    composed = "café.txt"
    decomposed = unicodedata.normalize("NFD", composed)
    with pytest.raises(ValueError, match="duplicate"):
        advise(task="x", changed=[composed, decomposed])
    policy = _write_policy(tmp_path / ".molt" / "policy.json", files={"sensitive": ["Token.txt"]})
    result = advise(task="x", cwd=tmp_path, policy_path=policy, changed=["token.txt"],
                    diff_stat=_stats(tmp_path, [("token.txt", 0, 0)]))
    assert result["decision"] != "ask"


@pytest.mark.parametrize("files,added,expected", [
    ([], 0, "skip"), (["a"], 10, "skip"), (["a"], 11, "draft"),
    (["a", "b", "c", "d", "e"], 0, "snapshot"),
    (["a"], 50, "snapshot"), (["a/x", "b/y"], 0, "snapshot"),
    ([f"m/f{i}" for i in range(20)], 20, "snapshot"),
    ([f"m/f{i}" for i in range(21)], 421, "ask"),
])
def test_rule_boundaries(tmp_path, files, added, expected):
    diff = _stats(tmp_path, [(name, added // max(1, len(files)), 0) for name in files])
    result = advise(task="x", task_class="code", changed=files, diff_stat=diff)
    assert result["decision"] == expected
    if not files:
        assert "R0" in {reason["rule"] for reason in result["reasons"]}


def test_request_snapshot_low_confidence_and_regular_draft(tmp_path):
    diff = _stats(tmp_path, [("a", 15, 0)])
    assert advise(task="x", task_class="code", changed=["a"], diff_stat=diff)["decision"] == "draft"
    assert advise(task="x", task_class="code", changed=["a"], diff_stat=diff, request="snapshot")["decision"] == "snapshot"
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["other"]}))
    result = advise(task="x", changed=["a"], cwd=tmp_path, config_path=config)
    assert result["decision"] == "ask"
    assert [row["rule"] for row in result["reasons"][:2]] == ["R11", "R12"]


@pytest.mark.parametrize("path,mode,decision,human,save_allowed", [
    ("token.pem", "auto", "ask", True, False),
    (".molt/policy.json", "auto", "snapshot", True, False),
    (".molt/policy.json", "off", "ask", True, False),
    ("docs/decisions/a.md", "auto", "snapshot", False, True),
    ("docs/decisions/a.md", "off", "ask", True, False),
])
def test_sensitive_policy_and_contract_rules(tmp_path, path, mode, decision, human, save_allowed):
    diff = _stats(tmp_path, [(path, 20, 0)])
    policy = _write_policy(tmp_path / ".molt" / "policy.json")
    result = advise(task="x", task_class="code", changed=[path], diff_stat=diff,
                    cwd=tmp_path, policy_path=policy, mode=mode)
    assert result["decision"] == decision
    assert result["requires_human"] is human
    assert result["save_allowed"] is save_allowed


@pytest.mark.parametrize("ignored_lines,decision,expected_rules", [
    (50, "snapshot", {"R8", "R9"}),
    (401, "ask", {"R5", "R8"}),
])
def test_ignored_paths_excluded_from_thresholds_except_total_lines(tmp_path, ignored_lines, decision, expected_rules):
    policy = _write_policy(tmp_path / "policy.json", files={"ignore": ["generated/**"]})
    rows = [("src/a.py", 0, 0), ("generated/a", ignored_lines, 0)]
    rows += [(f"generated/{index}", 0, 0) for index in range(4)]
    result = advise(task="x", task_class="code", cwd=tmp_path, policy_path=policy,
                    changed=[path for path, _, _ in rows], diff_stat=_stats(tmp_path, rows))
    assert (result["stats"]["files"], result["stats"]["modules"], result["stats"]["ignored"]) == (1, 1, 5)
    assert result["stats"]["changed_lines"] == ignored_lines
    assert result["decision"] == decision
    assert {row["rule"] for row in result["reasons"]} == expected_rules


def test_all_ignored_without_diffstat_requires_review(tmp_path):
    policy = _write_policy(tmp_path / "policy.json", files={"ignore": ["generated/**"]})
    result = advise(task="x", task_class="code", cwd=tmp_path, policy_path=policy, changed=["generated/a"])
    assert result["decision"] == "ask" and result["requires_human"]
    assert result["save_allowed"] is False
    assert [row["rule"] for row in result["reasons"]] == ["R12", "R0"]


@pytest.mark.parametrize("rows,penalty,confidence", [
    (None, "missing_diffstat", 0.85),
    ([("generated/a", 1, 0)], "diffstat_mismatch", 0.95),
], ids=["no-diffstat", "missing-active-path"])
def test_cli_incomplete_statistics_require_review(tmp_path, monkeypatch, capsys, rows, penalty, confidence):
    monkeypatch.chdir(tmp_path)
    _write_policy(tmp_path / ".molt" / "policy.json", files={"ignore": ["generated/**"]})
    arguments = ["advise", "--task", "x", "--task-class", "code", "--changed", "a"]
    if rows is not None:
        arguments += ["--changed", "generated/a", "--diff-stat", _stats(tmp_path, rows)]
    code, output = _run_cli(arguments, capsys)
    assert code == 0 and not output.err
    result = json.loads(output.out)
    assert result["decision"] == "ask" and result["requires_human"]
    assert result["save_allowed"] is False
    assert result["confidence"] == confidence and result["confidence_penalties"] == [penalty]
    assert result["reasons"][0] == {
        "rule": "R12", "decision": "ask", "priority": 95,
        "requires_human": True, "detail": "change statistics incomplete",
    }
    assert [reason["rule"] for reason in result["reasons"]] == ["R12"]


@pytest.mark.parametrize("other_changed,other_rows,decision,rule", [
    (["generated/a"], [], "ask", "R12"), ([], [("extra", 400, 0)], "skip", "R9"),
], ids=["missing-ignored-path", "extra-stat-path"])
def test_diffstat_coverage_of_all_changed_files(tmp_path, other_changed, other_rows, decision, rule):
    policy = _write_policy(tmp_path / "policy.json", files={"ignore": ["generated/**"]})
    result = advise(task="x", task_class="code", cwd=tmp_path, policy_path=policy,
                    changed=["a", *other_changed], diff_stat=_stats(tmp_path, [("a", 1, 0), *other_rows]))
    assert result["decision"] == decision and result["stats"]["changed_lines"] == 1
    assert result["confidence_penalties"] == ["diffstat_mismatch"]
    assert [reason["rule"] for reason in result["reasons"]] == [rule]


@pytest.mark.parametrize("ignored_lines,decision,rules", [
    (50, "snapshot", ["R8", "R9"]),
    (401, "ask", ["R5", "R8"]),
])
def test_ignored_diffstat_coverage_restores_line_rules(tmp_path, ignored_lines, decision, rules):
    policy = _write_policy(tmp_path / "policy.json", files={"ignore": ["generated/**"]})
    paths = ["src/a.py", "generated/a"]
    rows = [(paths[0], 1, 0)]
    options = dict(task="x", task_class="code", cwd=tmp_path, policy_path=policy, changed=paths)
    incomplete = advise(**options, diff_stat=_stats(tmp_path, rows))
    assert incomplete["decision"] == "ask" and incomplete["requires_human"]
    assert incomplete["save_allowed"] is False
    assert [reason["rule"] for reason in incomplete["reasons"]] == ["R12"]

    complete = advise(**options, diff_stat=_stats(tmp_path, [*rows, (paths[1], ignored_lines, 0)]))
    assert complete["decision"] == decision
    assert complete["stats"]["changed_lines"] == 1 + ignored_lines
    assert [reason["rule"] for reason in complete["reasons"]] == rules


def test_policy_patterns_append_ignore_does_not_downgrade(tmp_path):
    policy = _write_policy(tmp_path / "policy.json", files={"ignore": ["*.pem"],
        "sensitive": ["private.txt"], "contract": ["notes/rules.txt"]})
    for path, expected in (("token.pem", "ask"), ("private.txt", "ask"), ("notes/rules.txt", "snapshot")):
        result = advise(task="x", task_class="code", changed=[path], cwd=tmp_path, policy_path=policy,
                        diff_stat=_stats(tmp_path, [(path, 15, 0)]))
        assert result["decision"] == expected
    self_policy = _write_policy(tmp_path / "self-policy.json", files={
        "sensitive": [".molt/policy.json"], "contract": []})
    both = advise(task="x", task_class="code", changed=[".molt/policy.json"], cwd=tmp_path,
                  policy_path=self_policy, diff_stat=_stats(tmp_path, [(".molt/policy.json", 1, 0)]))
    assert [row["rule"] for row in both["reasons"][:2]] == ["R1", "R2"]
    assert both["decision"] == "ask" and both["requires_human"]


def test_confidence_managed_and_stable_id(tmp_path):
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["a"]}))
    diff = _stats(tmp_path, [("a", 15, 0)])
    first = advise(task="x", task_class="code", changed=["a"], diff_stat=diff, cwd=tmp_path, config_path=config)
    second = advise(task="x", task_class="code", changed=["a"], diff_stat=diff, cwd=tmp_path, config_path=config)
    assert first["confidence"] == 1.0 and first["managed"] == {"a": True}
    assert first["advice_id"] == second["advice_id"] and first["reasons"] == second["reasons"]
    no_diff = advise(task="x", task_class="code", changed=["a"])
    assert no_diff["confidence"] == 0.85 and no_diff["confidence_penalties"] == ["missing_diffstat"]
    unknown = advise(task="x", task_class="unknown", changed=["a"], diff_stat=diff)
    assert unknown["confidence"] == 0.85 and unknown["confidence_penalties"] == ["unknown_task_class"]
    mismatch = advise(task="x", task_class="code", changed=["a"], diff_stat=_stats(tmp_path, [("b", 15, 0)]))
    assert mismatch["confidence"] == 0.95 and mismatch["confidence_penalties"] == ["diffstat_mismatch"]
    assert advise(task="x", task_class="code", changed=["a"], diff_stat=diff, cwd=tmp_path)["managed"] == {"a": None}
    unmanaged = advise(task="x", task_class="code", changed=["b"], diff_stat=_stats(tmp_path, [("b", 15, 0)]),
                       cwd=tmp_path, config_path=config)
    assert unmanaged["confidence"] == 0.8 and "unmanaged_files" in unmanaged["confidence_penalties"]


def test_confidence_equal_to_threshold_does_not_require_review(tmp_path):
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["other"]}))
    result = advise(task="x", cwd=tmp_path, config_path=config, task_class="unknown", changed=["a"],
                    diff_stat=_stats(tmp_path, [("a", 15, 0), ("extra", 1, 0)]))
    assert result["confidence"] == 0.600 and result["decision"] == "draft"
    assert result["confidence_penalties"] == ["unknown_task_class", "diffstat_mismatch", "unmanaged_files"]
    assert {row["rule"] for row in result["reasons"]} == {"R10"}


def test_cli_stdin_config_optional_and_errors(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin", __import__("io").TextIOWrapper(__import__("io").BytesIO(
        b'{"files":[{"path":"a","added":1,"deleted":0}]}')))
    code, result = _run_cli(["advise", "--task", "x", "--changed", "a", "--diff-stat", "-", "--json"], capsys)
    assert code == 0 and json.loads(result.out)["decision"] == "skip"
    code, result = _run_cli(["preview"], capsys)
    assert code == 2 and "--config" in result.err
    code, result = _run_cli(["advise", "--task", "x", "--changed", "missing"], capsys)
    assert code == 0
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["missing"]}))
    code, result = _run_cli(["--config", str(config), "advise", "--task", "do not echo", "--changed", "missing"], capsys)
    assert code == 0 and "do not echo" not in result.out
    code, result = _run_cli(["advise", "--task", "x", "--changed", "token.pem"], capsys)
    assert code == 0 and json.loads(result.out)["decision"] == "ask"
    code, result = _run_cli(["advise", "--task", "x", "--policy", str(tmp_path / "absent.json")], capsys)
    assert code == 2 and result.err == "error: cannot read policy\n"


def test_bad_policy_size_secret_symlink_and_unknown_field_fail_without_echo(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "policy.json"
    for content, message in ((b"x" * 65537, "64 KiB"),
                             (b'{"reason":"ghp_abcdefghijklmnopqrstuvwxyz123456"',
                              "credential-like"),
                             (b'{"format":"molt.policy/1","version":1,"unexpected":"private-value"}', "unknown")):
        path.write_bytes(content)
        code, result = _run_cli(["advise", "--task", "x", "--policy", str(path)], capsys)
        assert code == 2 and message in result.err
        assert "private-value" not in result.err and "ghp_" not in result.err
    link = tmp_path / "link.json"
    link.symlink_to(path)
    code, result = _run_cli(["advise", "--task", "x", "--policy", str(link)], capsys)
    assert code == 2 and "symlink" in result.err


@pytest.mark.parametrize("prefix,form,location", [
    pytest.param("ghp_", "{token}", "default_branch", id="classic-raw"),
    pytest.param("ghp_", "{escaped}", "default_branch", id="classic-escaped"),
    pytest.param("ghp_", "_{token}", "default_branch", id="classic-leading-underscore"),
    pytest.param("ghp_", "{token}_", "default_branch", id="classic-trailing-underscore"),
    pytest.param("github_pat_test_", "{token}", "default_branch", id="fine-grained-raw"),
    pytest.param("github_pat_test_", "{escaped}", "default_branch", id="fine-grained-escaped"),
    pytest.param("ghp_", "{escaped}", "nested_value", id="classic-escaped-nested-value"),
    pytest.param("ghp_", "{escaped}", "nested_key", id="classic-escaped-nested-key"),
])
def test_cli_rejects_policy_credentials_without_echo(tmp_path, capsys, prefix, form, location):
    token = prefix + "a" * 24
    escaped = "".join(fr"\u{ord(character):04x}" for character in token)
    written_value = form.format(token=token, escaped=escaped)
    if location == "default_branch":
        data = _policy(default_branch=token)
    elif location == "nested_value":
        data = _policy(files={"ignore": [token]})
    else:
        data = _policy(rules={token: True})
    path = tmp_path / "policy.json"
    source = json.dumps(data).replace(token, written_value)
    path.write_text(source, encoding="utf-8")

    code, output = _run_cli(["advise", "--task", "x", "--policy", str(path)], capsys)
    assert code == 2
    assert output.out == ""
    assert output.err == "error: policy contains a credential-like value\n"
    for stream in (output.out, output.err):
        assert all(value not in stream for value in (source, written_value, escaped, token))


@pytest.mark.parametrize("label", ["policy", "config", "diff-stat"])
@pytest.mark.parametrize("data,message", [
    (b'{"private-input":"\xff"}', "{} must be UTF-8 JSON"),
    (b'{"nested":{"private-input":1,"private-input":2}}', "invalid {} JSON"),
    (b'{"private-input":' + b"[" * 16_000 + b"0" + b"]" * 16_000 + b"}", "invalid {} JSON"),
], ids=["invalid-utf8", "duplicate-key", "deep-nesting"])
def test_cli_rejects_malformed_json_without_echo(tmp_path, capsys, label, data, message):
    path = tmp_path / "private-path.json"
    path.write_bytes(data)
    arguments = ["advise", "--task", "x"]
    if label == "config":
        arguments = ["--config", str(path), *arguments]
    else:
        arguments += [f"--{label}", str(path)]
    code, output = _run_cli(arguments, capsys)
    assert code == 2 and not output.out
    assert output.err == f"error: {message.format(label)}\n"


@pytest.mark.parametrize("label", ["policy", "config", "diff-stat"])
def test_cli_rejects_symlinked_input_directory(tmp_path, monkeypatch, capsys, label):
    root = tmp_path / "repo"
    root.mkdir()
    external = tmp_path / "private-external"
    _write_policy(external / "policy.json")
    (external / "project.json").write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["a"]}))
    _stats(external, [("a", 0, 0)])
    (root / ".molt").symlink_to(external, target_is_directory=True)
    _write_policy(tmp_path / ".molt" / "policy.json")
    monkeypatch.chdir(root)
    arguments = ["advise", "--task", "x"]
    if label == "config":
        arguments = ["--config", ".molt/project.json", *arguments]
    elif label == "diff-stat":
        _write_policy(root / "regular.json")
        arguments += ["--policy", "regular.json", "--diff-stat", ".molt/diff.json"]
    code, output = _run_cli(arguments, capsys)
    assert code == 2 and not output.out
    assert output.err == f"error: {label} must be a regular non-symlink file\n"


def test_output_schema_and_policy_path_not_in_advice_id(tmp_path):
    p1 = _write_policy(tmp_path / "one" / "policy.json")
    p2 = _write_policy(tmp_path / "two" / "policy.json")
    a = advise(task="x", task_class="code", changed=["a"], cwd=tmp_path, policy_path=p1)
    b = advise(task="x", task_class="code", changed=["a"], cwd=tmp_path, policy_path=p2)
    required = {"format", "decision", "mode", "mode_source", "task_class", "files", "stats", "branch",
                "confidence", "confidence_penalties", "reasons", "requires_human", "save_allowed", "guard",
                "managed", "policy", "advice_id"}
    assert required <= a.keys() and a["advice_id"] == b["advice_id"]


@pytest.mark.parametrize("path", ["sub/.env", "home/id_rsa"])
@pytest.mark.parametrize("ignore", [[], ["*"]], ids=["active", "ignored"])
def test_nested_sensitive_paths_require_review(tmp_path, path, ignore):
    policy = _write_policy(tmp_path / "policy.json", files={"ignore": ignore})
    result = advise(task="x", task_class="code", changed=[path], cwd=tmp_path, policy_path=policy)
    assert result["stats"]["ignored"] == bool(ignore)
    assert result["decision"] == "ask" and result["requires_human"]
    assert result["reasons"][0]["rule"] == "R1"


@pytest.mark.parametrize("path,expected", [
    ("deploy.service", "R3"), ("ops/deploy.service", "R3"), ("deploy.SERVICE", "R9"),
    ("systemd/example.conf", "R3"), ("etc/systemd/example.conf", "R3"),
    ("sudoers", "R3"), ("etc/sudoers", "R3"), ("sudoers-cache/README.md", "R3"),
    ("rules/guard.txt", "R3"), ("other/rules/guard.txt", "R9"), ("guard.txt", "R9"),
])
def test_contract_pattern_scope(tmp_path, path, expected):
    policy = _write_policy(tmp_path / "policy.json", files={"contract": ["rules/guard.txt"]})
    result = advise(task="x", task_class="code", changed=[path], cwd=tmp_path, policy_path=policy,
                    diff_stat=_stats(tmp_path, [(path, 1, 0)]))
    assert result["reasons"][0]["rule"] == expected


def _fifo(path):
    if not hasattr(os, "mkfifo"):
        pytest.skip("os.mkfifo is unavailable")
    try:
        os.mkfifo(path)
    except NotImplementedError:
        pytest.skip("os.mkfifo is unavailable")
    except OSError as error:
        if error.errno in {errno.ENOSYS, errno.ENOTSUP}:
            pytest.skip("FIFOs are unsupported on this filesystem")
        raise


def test_cli_rejects_fifo_policy_without_blocking(tmp_path):
    policy = tmp_path / "policy.json"
    _fifo(policy)
    result = subprocess.run(
        [sys.executable, "-m", "molt", "project", "advise", "--task", "x", "--policy", str(policy)],
        capture_output=True, text=True, timeout=5, check=False,
    )
    assert result.returncode == 2 and not result.stdout
    assert "policy must be a regular non-symlink file" in result.stderr


def test_diffstat_relative_to_advise_cwd(tmp_path):
    _stats(tmp_path, [("a", 12, 3)])
    (tmp_path / "sub").mkdir()
    result = advise(task="x", task_class="code", changed=["a"], cwd=tmp_path, diff_stat="sub/../diff.json")
    assert result["stats"]["changed_lines"] == 15
    assert result["confidence"] == 1.0


def test_policy_discovered_from_parent(tmp_path):
    policy = _write_policy(tmp_path / ".molt" / "policy.json", default_branch="parent")
    cwd = tmp_path / "sub" / "work"
    cwd.mkdir(parents=True)
    result = advise(task="x", cwd=cwd)
    assert result["branch"] == "parent"
    assert result["policy"]["source"] == "file"
    assert result["policy"]["path"] == str(policy)


def test_policy_path_with_brackets_is_read_without_glob_matching(tmp_path):
    policy = _write_policy(tmp_path / "policy[1].json", default_branch="custom")
    result = advise(task="x", task_class="code", changed=["policy1.json"], cwd=tmp_path, policy_path=policy,
                    diff_stat=_stats(tmp_path, [("policy1.json", 1, 0)]))
    assert result["policy"]["path"] == "policy[1].json"
    assert result["branch"] == "custom"
    assert result["reasons"][0]["rule"] == "R9"


@pytest.mark.parametrize("argument,changed", [
    ("policy[1].json", "policy[1].json"), ("sub/../rules.json", "rules.json"),
    ("policy*?.json", "policy*?.json"),
    (unicodedata.normalize("NFD", "café.json"), "café.json"),
], ids=["brackets", "lexical-alias", "literal-wildcards", "nfc"])
def test_cli_effective_policy_path_matches_literal_changed_path(tmp_path, monkeypatch, capsys, argument, changed):
    (tmp_path / "sub").mkdir()
    _write_policy(tmp_path / argument)
    monkeypatch.chdir(tmp_path)
    code, output = _run_cli(["advise", "--task", "x", "--task-class", "code", "--policy", argument,
                             "--changed", changed, "--diff-stat", _stats(tmp_path, [(changed, 0, 0)])], capsys)
    assert code == 0 and not output.err
    result = json.loads(output.out)
    assert result["policy"]["path"] == changed
    assert result["files"] == [changed] and result["reasons"][0]["rule"] == "R2"


@pytest.mark.parametrize("changed", ["rules.json", ".molt/review.json"])
def test_cli_policy_outside_cwd_uses_repo_relative_r2_key(tmp_path, monkeypatch, capsys, changed):
    repo = tmp_path / "repo"
    policy = _write_policy(repo / changed)
    cwd = repo / "sub"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    code, output = _run_cli(["advise", "--task", "x", "--task-class", "code", "--policy", f"../{changed}",
                             "--changed", changed, "--diff-stat", _stats(repo, [(changed, 1, 0)])], capsys)
    assert code == 0 and not output.err
    result = json.loads(output.out)
    assert result["policy"]["path"] == str(policy)
    assert result["decision"] == "snapshot"
    assert [reason["rule"] for reason in result["reasons"]] == ["R2"]


@pytest.mark.parametrize("explicit_policy,changed,decision,rule", [
    (None, ".molt/policy.json", "snapshot", "R2"),
    ("overrides/rules.json", "overrides/rules.json", "snapshot", "R2"),
    ("overrides/rules.json", "rules.json", "skip", "R9"),
])
def test_cli_config_outside_cwd_sets_r2_repo_root(tmp_path, monkeypatch, capsys, explicit_policy, changed, decision, rule):
    config_dir = tmp_path / "repo" / "nested"
    policy = _write_policy(config_dir / (explicit_policy or ".molt/policy.json"))
    config = config_dir / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": [changed]}))
    cwd = tmp_path / "run"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    diff = _stats(cwd, [(changed, 1, 0)])
    arguments = ["--config", os.path.relpath(config, cwd), "advise", "--task", "x", "--task-class", "code",
                 "--changed", changed, "--diff-stat", os.path.relpath(diff, cwd)]
    if explicit_policy is not None:
        arguments += ["--policy", os.path.relpath(policy, cwd)]
    code, output = _run_cli(arguments, capsys)
    assert code == 0 and not output.err
    result = json.loads(output.out)
    assert result["policy"]["path"] == str(policy)
    assert result["decision"] == decision
    assert [reason["rule"] for reason in result["reasons"]] == [rule]


def test_cli_double_slash_policy_alias_preserves_r2(tmp_path, monkeypatch, capsys):
    policy = _write_policy(tmp_path / "rules.json")
    monkeypatch.chdir(tmp_path)
    diff = _stats(tmp_path, [(policy.name, 1, 0)])
    arguments = ["advise", "--task", "x", "--task-class", "code", "--changed", policy.name, "--diff-stat", diff]
    code, normal = _run_cli([*arguments, "--policy", str(policy)], capsys)
    alias_code, alias = _run_cli([*arguments, "--policy", f"/{policy}"], capsys)
    assert code == alias_code == 0 and not normal.err and not alias.err
    result = json.loads(normal.out)
    assert json.loads(alias.out) == result
    assert result["policy"]["path"] == policy.name
    assert [reason["rule"] for reason in result["reasons"]] == ["R2"]


@pytest.mark.parametrize("changed,rule", [
    (".molt/policy.json", "R2"), ("café/.molt/policy.json", "R9"), ("explicit.json", "R9"),
])
def test_r2_uses_config_root_when_explicit_policy_is_outside_it(tmp_path, changed, rule):
    config_dir = tmp_path / unicodedata.normalize("NFD", "café")
    config_dir.mkdir()
    config = config_dir / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["a"]}))
    explicit = _write_policy(tmp_path / "explicit.json")
    result = advise(task="x", task_class="code", cwd=tmp_path, config_path=config, policy_path=explicit,
                    changed=[changed], diff_stat=_stats(tmp_path, [(changed, 0, 0)]))
    assert result["policy"]["path"] == "explicit.json"
    assert [reason["rule"] for reason in result["reasons"]] == [rule]


@pytest.mark.parametrize("files,lines,decision,rule", [
    (1, 400, "snapshot", "R8"), (1, 401, "ask", "R5"),
    (20, 0, "snapshot", "R7"), (21, 0, "ask", "R5"),
])
def test_snapshot_limits(tmp_path, files, lines, decision, rule):
    paths = [f"a{i}" for i in range(files)]
    diff = _stats(tmp_path, [(path, lines if index == 0 else 0, 0) for index, path in enumerate(paths)])
    result = advise(task="x", task_class="code", changed=paths, diff_stat=diff, cwd=tmp_path)
    assert (result["stats"]["files"], result["stats"]["changed_lines"]) == (files, lines)
    assert result["decision"] == decision
    assert result["reasons"][0]["rule"] == rule


@pytest.mark.parametrize("file_mode,sidecar_mode,env_mode,cli_mode,mode,source", [
    (None, None, None, None, "auto", "default"),
    ("draft", None, None, None, "draft", "policy"),
    ("draft", "on", None, None, "on", "mode-file"),
    ("draft", "on", "off", None, "off", "env"),
    ("draft", "on", "off", "draft", "draft", "cli"),
])
def test_cli_mode_source(tmp_path, monkeypatch, capsys, file_mode, sidecar_mode, env_mode,
                         cli_mode, mode, source):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MOLT_PROJECT_MODE", raising=False)
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "workspace", "edits": "e", "exports": "x", "files": ["a"]}))
    if file_mode is not None:
        _write_policy(tmp_path / ".molt" / "policy.json", mode=file_mode)
    if sidecar_mode is not None:
        _write_mode(tmp_path / "workspace", sidecar_mode)
    if env_mode is not None:
        monkeypatch.setenv("MOLT_PROJECT_MODE", env_mode)
    args = ["--config", str(config), "advise", "--task", "x"]
    if cli_mode is not None:
        args.extend(["--mode", cli_mode])
    code, output = _run_cli(args, capsys)
    assert code == 0 and not output.err
    result = json.loads(output.out)
    assert (result["mode"], result["mode_source"]) == (mode, source)


def _write_mode(workspace: Path, mode: str) -> Path:
    state = workspace / "project-state"
    state.mkdir(parents=True, mode=0o700)
    state.chmod(0o700)
    path = state / "mode.json"
    path.write_bytes(canonical_json_bytes({
        "format": "molt.project-mode/1", "mode": mode,
        "updated_at": "2026-11-29T00:00:00+00:00", "actor": "agent",
    }))
    path.chmod(0o600)
    return path


def test_mode_file_resolves_without_policy_and_overrides_policy(tmp_path, monkeypatch):
    monkeypatch.delenv("MOLT_PROJECT_MODE", raising=False)
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "workspace", "edits": "e", "exports": "x", "files": ["a"]}))
    _write_policy(tmp_path / ".molt" / "policy.json", mode="draft")
    mode_path = _write_mode(tmp_path / "workspace", "on")
    before = (stat.S_IMODE(mode_path.stat().st_mode), mode_path.read_bytes())

    result = advise(task="x", cwd=tmp_path, config_path=config)
    assert (result["mode"], result["mode_source"]) == ("on", "mode-file")
    assert (stat.S_IMODE(mode_path.stat().st_mode), mode_path.read_bytes()) == before
    assert not (tmp_path / "workspace" / "project-session.lock").exists()


def test_advise_reads_mode_file_with_concurrent_temp_entry(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MOLT_PROJECT_MODE", raising=False)
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "workspace", "edits": "e", "exports": "x", "files": ["a"]}))
    mode_path = _write_mode(tmp_path / "workspace", "draft")
    (mode_path.parent / ".tmp-concurrent").touch(mode=0o600)

    code, output = _run_cli(["--config", str(config), "advise", "--task", "x"], capsys)

    assert code == 0 and not output.err
    result = json.loads(output.out)
    assert (result["mode"], result["mode_source"]) == ("draft", "mode-file")


def test_empty_mode_environment_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("MOLT_PROJECT_MODE", "")
    result = advise(task="x", cwd=tmp_path)
    assert (result["mode"], result["mode_source"]) == ("auto", "default")


def test_mode_file_is_ignored_without_config(tmp_path, monkeypatch):
    monkeypatch.delenv("MOLT_PROJECT_MODE", raising=False)
    state = tmp_path / "project-state"
    state.mkdir(mode=0o700)
    state.chmod(0o700)
    mode_path = state / "mode.json"
    mode_path.write_text("invalid", encoding="utf-8")
    mode_path.chmod(0o600)

    result = advise(task="x", cwd=tmp_path)

    assert (result["mode"], result["mode_source"]) == ("auto", "default")
    assert mode_path.read_text(encoding="utf-8") == "invalid"


def test_invalid_mode_environment_fails_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MOLT_PROJECT_MODE", "invalid")
    code, output = _run_cli(["advise", "--task", "x", "--mode", "on"], capsys)
    assert code == 2 and not output.out
    assert output.err == "error: invalid MOLT_PROJECT_MODE\n"


@pytest.mark.parametrize("replacement", [False, True], ids=["unlink", "replace"])
def test_read_mode_file_retries_unlink_race(tmp_path, monkeypatch, replacement):
    workspace = tmp_path / "workspace"
    mode_path = _write_mode(workspace, "draft")
    original_stat = os.fstat
    replacement_record = {
        "format": "molt.project-mode/1", "mode": "on",
        "updated_at": "2026-11-29T00:00:00+00:00", "actor": "agent",
    }
    raced = False

    def race_before_mode_stat(fd):
        nonlocal raced
        if not raced and os.readlink(f"/proc/self/fd/{fd}") == str(mode_path):
            raced = True
            if replacement:
                temporary = mode_path.with_name(".replacement-mode")
                temporary.write_bytes(canonical_json_bytes(replacement_record))
                temporary.chmod(0o600)
                os.replace(temporary, mode_path)
            else:
                mode_path.unlink()
        return original_stat(fd)

    monkeypatch.setattr(project_state.os, "fstat", race_before_mode_stat)
    with open_directory(workspace) as workspace_fd:
        result = project_state.ProjectState(workspace_fd, "advise").read_mode_file()

    assert raced
    if replacement:
        assert result == replacement_record
    else:
        assert result is None


def test_advise_rejects_workspace_parent_traversal(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MOLT_PROJECT_MODE", raising=False)
    workspace = tmp_path / "workspace"
    _write_mode(workspace, "on")
    config = tmp_path / "project.json"
    config.write_text(json.dumps({
        "workspace": "missing/../workspace", "edits": "e", "exports": "x", "files": ["a"],
    }))

    code, output = _run_cli(["--config", str(config), "advise", "--task", "x"], capsys)

    assert code == 2 and not output.out
    assert output.err == "error: project-state is corrupt or unsafe\n"
    assert str(workspace) not in output.err
    assert "molt.project-mode" not in output.err


@pytest.mark.parametrize("damage", ["unknown-field", "invalid-mode", "permissions", "symlink"])
@pytest.mark.parametrize("override", ["none", "cli", "env"])
def test_invalid_mode_file_rejected_even_with_override(tmp_path, monkeypatch, capsys, damage, override):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MOLT_PROJECT_MODE", raising=False)
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "workspace", "edits": "e", "exports": "x", "files": ["a"]}))
    workspace = tmp_path / "workspace"
    if damage == "symlink":
        workspace.mkdir()
        (workspace / "project-state").symlink_to(tmp_path / "elsewhere")
    else:
        mode_path = _write_mode(workspace, "draft")
        if damage == "unknown-field":
            record = json.loads(mode_path.read_bytes())
            record["extra"] = "private"
            mode_path.write_bytes(canonical_json_bytes(record))
            mode_path.chmod(0o600)
        elif damage == "invalid-mode":
            record = json.loads(mode_path.read_bytes())
            record["mode"] = "invalid"
            mode_path.write_bytes(canonical_json_bytes(record))
            mode_path.chmod(0o600)
        else:
            mode_path.chmod(0o644)
    args = ["--config", str(config), "advise", "--task", "x"]
    if override == "cli":
        args.extend(["--mode", "on"])
    elif override == "env":
        monkeypatch.setenv("MOLT_PROJECT_MODE", "on")
    code, output = _run_cli(args, capsys)
    assert code == 2 and not output.out
    assert output.err == "error: project-state is corrupt or unsafe\n"
    assert "private" not in output.err


def test_missing_workspace_with_config_is_read_only(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MOLT_PROJECT_MODE", raising=False)
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "missing", "edits": "e", "exports": "x", "files": ["a"]}))
    before = sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*"))

    code, output = _run_cli(["--config", str(config), "advise", "--task", "x"], capsys)

    assert code == 0 and not output.err
    result = json.loads(output.out)
    assert (result["mode"], result["mode_source"]) == ("auto", "default")
    assert not (tmp_path / "missing").exists()
    assert before == sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*"))


@pytest.mark.parametrize(("changed", "rule"), [(".molt/policy.json", "R2"), ("docs/decisions/0027.md", "R3")])
def test_mode_file_off_changes_policy_and_contract_advice(tmp_path, monkeypatch, changed, rule):
    monkeypatch.delenv("MOLT_PROJECT_MODE", raising=False)
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "workspace", "edits": "e", "exports": "x", "files": [changed]}))
    _write_mode(tmp_path / "workspace", "off")

    result = advise(task="x", changed=[changed], cwd=tmp_path, config_path=config,
                    diff_stat=_stats(tmp_path, [(changed, 1, 0)]))

    assert (result["mode"], result["mode_source"]) == ("off", "mode-file")
    assert result["decision"] == "ask"
    decisions = {reason["rule"]: reason["decision"] for reason in result["reasons"]}
    assert decisions[rule] == "ask"
    assert "R12" not in decisions


@pytest.mark.parametrize("missing_key", [False, True], ids=["extra-key", "missing-key"])
def test_cli_rejects_invalid_config_keys(tmp_path, capsys, missing_key):
    config = {"workspace": "w", "edits": "e", "exports": "x", "files": ["a"]}
    if missing_key:
        del config["files"]
    else:
        config["extra"] = True
    path = tmp_path / "project.json"
    path.write_text(json.dumps(config))
    code, output = _run_cli(["--config", str(path), "advise", "--task", "x"], capsys)
    assert code == 2 and not output.out
    assert "config must contain exactly" in output.err


@pytest.mark.parametrize("files", [
    [".GIT/config"], [".ENV"], [".git/config"], [".env"], ["src/.ENV.Local"],
    ["a", "a"], ["a/b", "a"], [f"f{i}" for i in range(65)],
], ids=["upper-git", "upper-env", "git", "env", "env-variant", "duplicate", "prefix", "too-many"])
def test_invalid_managed_paths_are_rejected_without_echo(tmp_path, capsys, files):
    config = tmp_path / "private-config.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": files}))
    code, output = _run_cli(["--config", str(config), "advise", "--task", "x", "--changed", files[0]], capsys)
    assert code == 2 and not output.out
    assert output.err == "error: invalid config files\n"


def test_config_read_once_for_discovery_and_managed_status(tmp_path, monkeypatch):
    root = tmp_path / "config-dir"
    (root / "sub").mkdir(parents=True)
    config = root / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["a"]}))
    _write_policy(root / ".molt" / "policy.json", default_branch="adjacent")
    read_regular = project_advise._read_regular
    config_reads = []

    def read(path, label):
        if label == "config":
            config_reads.append(path)
        return read_regular(path, label)

    monkeypatch.setattr(project_advise, "_read_regular", read)
    result = advise(task="x", task_class="code", cwd=tmp_path,
                    config_path=Path("config-dir/sub/../project.json"), changed=["a"],
                    diff_stat=_stats(tmp_path, [("a", 0, 0)]))
    assert result["branch"] == "adjacent" and result["managed"] == {"a": True}
    assert config_reads == [config]


def test_advise_preserves_input_bytes_and_never_inspects_changed_fifo(tmp_path, monkeypatch, capsys):
    policy = _write_policy(tmp_path / ".molt" / "policy.json")
    config = tmp_path / "project.json"
    config.write_text(json.dumps({"workspace": "w", "edits": "e", "exports": "x", "files": ["pipe"]}))
    diff = Path(_stats(tmp_path, [("pipe", 0, 0)]))
    _fifo(tmp_path / "pipe")
    monkeypatch.chdir(tmp_path)
    inputs_before = {path: path.read_bytes() for path in (policy, config, diff)}
    tree_before = sorted(tmp_path.rglob("*"))

    def guard(operation):
        def checked(path, *args, **kwargs):
            if not isinstance(path, int):
                assert Path(os.fsdecode(path)).name != "pipe", "changed path accessed"
            return operation(path, *args, **kwargs)
        return checked

    with monkeypatch.context() as scoped:
        for operation in ("stat", "lstat", "open"):
            scoped.setattr(os, operation, guard(getattr(os, operation)))
        scoped.setattr(builtins, "open", guard(builtins.open))
        scoped.setattr(io, "open", guard(io.open))
        code, output = _run_cli(["--config", "project.json", "advise", "--task", "x", "--task-class", "code",
                                 "--changed", "pipe", "--diff-stat", "diff.json"], capsys)
    assert code == 0 and not output.err
    assert json.loads(output.out)["decision"] == "skip"
    assert {path: path.read_bytes() for path in inputs_before} == inputs_before
    assert sorted(tmp_path.rglob("*")) == tree_before


@pytest.mark.parametrize("payload,message", [
    ([], "must be a JSON object"),
    ({}, "invalid diff-stat schema"),
    ({"files": [{"path": "a", "added": 0}]}, "invalid diff-stat entry"),
    ({"files": [{"path": "a", "added": -1, "deleted": 0}]}, "invalid diff-stat values"),
    ({"files": [{"path": "a", "added": 0, "deleted": -1}]}, "invalid diff-stat values"),
])
def test_cli_rejects_invalid_diffstat(tmp_path, capsys, payload, message):
    path = tmp_path / "diff.json"
    path.write_text(json.dumps(payload))
    code, output = _run_cli(["advise", "--task", "x", "--diff-stat", str(path)], capsys)
    assert code == 2 and not output.out
    assert message in output.err


def test_cli_rejects_diffstat_symlink(tmp_path, capsys):
    path = tmp_path / "link.json"
    path.symlink_to(_stats(tmp_path, []))
    code, output = _run_cli(["advise", "--task", "x", "--diff-stat", str(path)], capsys)
    assert code == 2 and not output.out
    assert "diff-stat must be a regular non-symlink file" in output.err


@pytest.mark.parametrize("field,value,message", [
    ("privacy", [], "invalid policy privacy"),
    ("privacy", {"other": True}, "unknown privacy field"),
    ("privacy", {"record_label": 1}, "invalid privacy value"),
    ("retention", [], "invalid policy retention"),
    ("retention", {"other": 1}, "unknown retention field"),
    ("retention", {"draft_days": True}, "invalid retention value"),
])
def test_invalid_policy_privacy_and_retention(field, value, message):
    with pytest.raises(ValueError, match=message):
        validate_policy(_policy(**{field: value}))
