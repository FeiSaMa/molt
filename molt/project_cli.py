"""Project-level editing and pinned OpenCode jobs over the version broker."""

from __future__ import annotations

import argparse
import errno
import fcntl
import json
import os
import re
import stat
import sys
import tempfile
import unicodedata
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from molt import project_advise
from molt.core.fsutil import _reject_read_only_state
from molt.core.hash import canonical_json_bytes, sha256_bytes, sha256_text
from molt.project_state import (
    TREE_INDEX_FORMAT,
    TREE_META_FORMAT,
    TREE_ROLES,
    ProjectInventoryError,
    ProjectState,
    ProjectStateCorrupt,
    is_reserved_project_path,
    tree_inventory,
    tree_metadata_check,
    tree_missing_flags,
    validate_tree_index,
    validate_tree_meta,
)
from molt.version_files import capture, open_directory, publish_tree, validate_paths
from molt.versioning import RecoveryRequired, VersionConflict, VersionSandbox

WORKSPACE_READER_CONTRACT = "molt.workspace-reader/1"
_SESSION = "project-session.json"
_LOCK = "project-session.lock"

# Internal outcomes of _record_tree. Only the known outcome is reported.
TREE_INDEX_RECORDED = "recorded"
TREE_INDEX_METADATA_FAILED = "metadata-failed"
TREE_INDEX_SKIPPED = "skipped"
TREE_INDEX_UNCONFIRMED = "unconfirmed"

_TREE_INDEX_WARNINGS = {
    TREE_INDEX_METADATA_FAILED: (
        "warning: the tree is usable, but its metadata could not be written; "
        "the index append was not attempted and this tree will not be listed by `trees`; "
        "the tree index is best-effort"
    ),
    TREE_INDEX_SKIPPED: (
        "warning: the tree is usable, but it was not appended to the index this time "
        "(the index may be locked or at capacity); it will not be listed by `trees`; "
        "the tree index is best-effort"
    ),
    TREE_INDEX_UNCONFIRMED: (
        "warning: the tree is usable, but the index append could not be confirmed; "
        "it may or may not be listed by `trees`; the tree index is best-effort"
    ),
}


def add_project_parser(commands) -> None:
    project = commands.add_parser("project", help="编辑和保存受管项目，固定 OpenCode 作业版本")
    project.add_argument("--config", type=Path)
    actions = project.add_subparsers(dest="project_command", required=True)
    mode = actions.add_parser("mode", help="查看或设置本地项目模式")
    mode_actions = mode.add_subparsers(dest="mode_command", required=True)
    show_mode = mode_actions.add_parser("show", help="解析当前项目模式")
    show_mode.add_argument("--mode", choices=("off", "draft", "auto", "on"))
    set_mode = mode_actions.add_parser("set", help="设置本地项目模式")
    set_mode.add_argument("mode", choices=("off", "draft", "auto", "on"))
    set_mode.add_argument("--actor", choices=("human", "agent"))
    clear_mode = mode_actions.add_parser("clear", help="清除本地项目模式")
    clear_mode.add_argument("--actor", choices=("human", "agent"))
    advise = actions.add_parser("advise", help="基于只读策略和变更统计生成确定性建议")
    advise.add_argument("--task", required=True)
    advise.add_argument("--task-class")
    advise.add_argument("--changed", action="append", default=[])
    advise.add_argument("--diff-stat")
    advise.add_argument("--manifest", help="调用方声明的只读内容摘要 JSON 文件，或 - 表示 stdin")
    advise.add_argument("--request", choices=("auto", "snapshot"), default="auto")
    advise.add_argument("--branch")
    advise.add_argument("--policy", type=Path)
    advise.add_argument("--mode", choices=("off", "draft", "auto", "on"))
    advise.add_argument("--json", action="store_true")
    begin = actions.add_parser("begin", help="从分支头创建新的编辑目录")
    begin.add_argument("--branch", default="main")
    begin.add_argument("--keep-old", action="store_true", help="保留旧编辑目录及其改动并开始新一轮")
    begin.add_argument("--label")
    begin.add_argument("--task")
    begin.add_argument("--session")
    actions.add_parser("preview", help="列出相对于编辑基线的路径变更")
    save = actions.add_parser("save", help="以编辑时的 generation 和分支头提交")
    save.add_argument("--reason", required=True)
    save.add_argument("--reason-source", default="local operator")
    save.add_argument("--mode", choices=("off", "draft", "auto", "on"))
    save.add_argument("--promote", action="store_true")
    save.add_argument("--advice")
    for command, help_text in (
        ("skip", "记录本轮跳过快照的理由"),
        ("draft", "在本地保存受管文件草稿"),
    ):
        action = actions.add_parser(command, help=help_text)
        action.add_argument("--reason", required=True)
        action.add_argument("--reason-source", default="local operator")
    actions.add_parser("drafts", help="列出本地草稿")
    why = actions.add_parser("why", help="查询本地项目记录")
    selector = why.add_mutually_exclusive_group(required=True)
    selector.add_argument("--last", action="store_true")
    selector.add_argument("--id")
    selector.add_argument("--event")
    promote = actions.add_parser("promote", help="按原基线提交本地草稿")
    promote.add_argument("--id", required=True)
    actions.add_parser("recover", help="查询或恢复原 request ID")
    actions.add_parser("switch", help="激活指定分支头").add_argument("branch")
    actions.add_parser("rollback", help="回退活动快照").add_argument("snapshot")
    read_tree = actions.add_parser("read-tree", help="固定活动快照并输出其只读目录")
    read_tree.add_argument("--label")
    read_tree.add_argument("--task")
    read_tree.add_argument("--session")
    trees = actions.add_parser(
        "trees",
        help="列出本地树元数据索引；--check-metadata 严格核对引用的 meta.json"
        "（默认不读取 meta 载荷，过滤不缩小检查范围）",
        formatter_class=lambda prog: argparse.HelpFormatter(prog, width=160),
    )
    trees.add_argument("--label")
    trees.add_argument("--role", choices=TREE_ROLES)
    trees.add_argument(
        "--check-metadata", action="store_true",
        help="核对索引引用的 meta.json；默认 trees 不读取 meta 载荷，过滤不缩小检查范围；"
        "输出开始前失败时 stdout 为空；输出写入失败以 1 退出且可能已写出前缀",
    )
    actions.add_parser("tree-inventory", help="只读盘点本地树槽与索引引用")
    opencode = actions.add_parser("opencode", help="在固定目录运行前台 OpenCode 作业")
    opencode.add_argument("--label")
    opencode.add_argument("--task")
    opencode.add_argument("--session")
    opencode.add_argument("arguments", nargs=argparse.REMAINDER)


def _write_stderr(data: bytes) -> int:
    """Unbuffered best-effort stderr write used by CLI warning paths."""
    return os.write(2, data)


def _fingerprints(contents: dict[str, bytes]) -> dict[str, str]:
    return {name: sha256_bytes(data) for name, data in contents.items()}


def _changes(before: dict, after: dict) -> list[dict]:
    return [
        {
            "path": name,
            "operation": "add" if name not in before else "delete" if name not in after else "modify",
        }
        for name in sorted(before.keys() | after.keys())
        if before.get(name) != after.get(name)
    ]


def _check_session_file(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("项目会话文件和锁必须是当前用户拥有的普通文件")


def _open_session_file(workspace_fd: int, name: str, flags: int) -> int:
    try:
        fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=workspace_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("项目会话文件和锁必须保存在工作区内") from None
        raise
    try:
        _check_session_file(os.fstat(fd))
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextmanager
def _workspace_lock(workspace_fd: int):
    fd = _open_session_file(workspace_fd, _LOCK, os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


class Project:
    def __init__(self, config_path: Path, config: dict, *, allow_missing_roots: bool = False):
        if set(config) != {"workspace", "edits", "exports", "files"}:
            raise ValueError("项目配置需要 workspace、edits、exports 和 files")
        paths = []
        configured = {}
        for key in ("workspace", "edits", "exports"):
            if not isinstance(config[key], str) or not config[key]:
                raise ValueError(f"{key} 必须是目录路径")
            path = config_path.absolute().parent / config[key]
            if key == "workspace":
                paths.append(path)
            else:
                # Keep the configured spelling (including `..` or ancestor
                # aliases); the missing-root check resolves its parent strictly
                # and compares the final component with the canonical root.
                configured[key] = path.absolute()
                try:
                    resolved = path.resolve(strict=not allow_missing_roots)
                except RuntimeError:
                    raise ValueError(f"{key} 无法解析为稳定目录") from None
                except OSError:
                    if allow_missing_roots:
                        raise ValueError(f"{key} 无法解析为稳定目录") from None
                    raise
                paths.append(resolved)
        for i, path in enumerate(paths):
            if any(path.is_relative_to(other) or other.is_relative_to(path) for other in paths[:i]):
                raise ValueError("workspace、edits 和 exports 必须是互相独立的目录")
        self.workspace, self.edits, self.exports = paths
        self.configured_roots = configured
        self.files = config["files"]
        if not isinstance(self.files, list) or not self.files:
            raise ValueError("files 必须是非空相对路径数组")
        validate_paths(self.files)
        if any(is_reserved_project_path(path) for path in self.files):
            raise ValueError(
                "project-state, run-state, session-state and permission-state are reserved managed paths",
            )
        self.config = config
        self.config_path = config_path
        self.identity = sha256_bytes(canonical_json_bytes([str(self.edits), str(self.exports), sorted(self.files)]))
        self.tree_warnings: list[str] = []

    def _load(self) -> dict | None:
        try:
            fd = _open_session_file(self.workspace_fd, _SESSION, os.O_RDONLY)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as handle:
            session = json.load(handle)
        if session["project"] != self.identity:
            raise ValueError("项目配置与已有编辑会话不符，请恢复原配置")
        return session

    def _write(self, session: dict) -> None:
        workspace_fd = self.workspace_fd
        temporary = f".{_SESSION}.tmp-{uuid4()}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(temporary, flags, 0o600, dir_fd=workspace_fd)
        try:
            with os.fdopen(fd, "wb") as handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(canonical_json_bytes(session))
                handle.flush()
                os.fsync(handle.fileno())
            with suppress(FileNotFoundError):
                _check_session_file(os.stat(_SESSION, dir_fd=workspace_fd, follow_symlinks=False))
            os.rename(temporary, _SESSION, src_dir_fd=workspace_fd, dst_dir_fd=workspace_fd)
        except BaseException:
            with suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=workspace_fd)
            raise
        os.fsync(workspace_fd)

    def _capture(self, session: dict) -> dict[str, bytes]:
        return capture(Path(session["edit"]), self.files, allow_missing=True)

    def _check_edit(self, session: dict | None, *, keep_old: bool = False) -> None:
        if session and session.get("pending"):
            raise RecoveryRequired(f"请先恢复原请求 {session['pending']['request_id']}")
        if session and not keep_old and _fingerprints(self._capture(session)) != session["baseline"]:
            raise VersionConflict(f"编辑目录有未保存的改动：{session['edit']}")

    def _status(self) -> dict:
        status = self.box.workspace_status()
        if status["pending_request"]:
            raise RecoveryRequired(f"请先恢复原请求 {status['pending_request']}")
        return status

    def _policy(self) -> tuple[dict, dict, Path | None]:
        return project_advise.load_policy(
            Path.cwd(), self.config_path, None, config_data=self.config,
        )

    def _policy_summary(self) -> dict:
        policy, info, _ = self._policy()
        return {"source": info["source"], "sha256": info["sha256"], "mode": policy["mode"]}

    def _mode_policy(self) -> tuple[str, str]:
        policy, info, _ = self._policy()
        source = "policy" if info["source"] == "file" else "default"
        return policy["mode"], source

    @staticmethod
    def _mode_environment() -> str | None:
        value = os.environ.get("MOLT_PROJECT_MODE")
        if value is None or value == "":
            return None
        if value not in ("off", "draft", "auto", "on"):
            raise ValueError("invalid MOLT_PROJECT_MODE")
        return value

    def _show_mode(self, explicit: str | None, mode_record: dict | None,
                   policy_mode: str, policy_source: str, environment_mode: str | None) -> dict:
        if explicit is not None:
            mode, source = explicit, "cli"
        elif environment_mode is not None:
            mode, source = environment_mode, "env"
        elif mode_record is not None:
            mode, source = mode_record["mode"], "mode-file"
        else:
            mode, source = policy_mode, policy_source
        return {"mode": mode, "source": source, "policy_mode": policy_mode}

    def _resolve_mode(self, explicit: str | None) -> tuple[dict, dict, dict, dict, dict | None]:
        policy, info, _ = self._policy()
        policy_source = "policy" if info["source"] == "file" else "default"
        environment_mode = self._mode_environment()
        mode_record = self.project_state.read_mode()
        resolved = self._show_mode(explicit, mode_record, policy["mode"], policy_source, environment_mode)
        override = None
        if explicit is not None:
            underlying = (
                environment_mode if environment_mode is not None
                else mode_record["mode"] if mode_record is not None
                else policy["mode"]
            )
            override = {"from": underlying, "to": explicit}
        summary = {"source": info["source"], "sha256": info["sha256"], "mode": policy["mode"]}
        identity = {
            "source": info["source"], "sha256": info["sha256"],
            "path": info["path"], "version": policy["version"],
        }
        return resolved, policy, summary, identity, override

    def mode(self, args: argparse.Namespace) -> dict:
        if args.mode_command == "show":
            return self._resolve_mode(args.mode)[0]
        if args.mode_command == "set":
            actor = args.actor or "agent"
            if args.mode == "off" and actor != "human":
                raise ValueError("mode off requires --actor human")
            return self.project_state.set_mode(args.mode, actor)
        if args.actor != "human":
            raise ValueError("mode clear requires --actor human")
        policy_mode, policy_source = self._mode_policy()
        environment_mode = self._mode_environment()
        cleared = self.project_state.clear_mode()
        resolved = self._show_mode(None, None, policy_mode, policy_source, environment_mode)
        return {"cleared": cleared, **resolved}

    def skip(self, session: dict, reason: str, source: str) -> dict:
        self._check_edit(session, keep_old=True)
        policy = self._policy_summary()
        changes = _changes(session["baseline"], _fingerprints(self._capture(session)))
        return self.project_state.skip(policy, reason, source, [change["path"] for change in changes])

    def draft(self, session: dict, reason: str, source: str, policy_summary: dict | None = None,
              contents: dict[str, bytes] | None = None) -> dict:
        self._check_edit(session, keep_old=True)
        policy = policy_summary if policy_summary is not None else self._policy_summary()
        base = {key: session[key] for key in ("generation", "head", "branch")}
        captured = self._capture(session) if contents is None else contents
        return self.project_state.draft(policy, reason, source, base, captured)

    def promote(self, draft_id: str, policy_summary: dict | None = None) -> dict:
        def check_files(files: list[str]) -> None:
            if not set(files).issubset(self.files):
                raise ValueError("project-state draft includes paths outside the current managed files")

        def check_base(base: dict) -> None:
            status = self._status()
            if status["generation"] != base["generation"] or status["branches"].get(base["branch"]) != base["head"]:
                raise VersionConflict("stale generation or branch head; draft retained")

        return self.project_state.promote(
            draft_id,
            policy_summary if policy_summary is not None else self._policy_summary(),
            check_files=check_files, check_base=check_base,
            commit=self.box.commit_file_contents,
        )

    @staticmethod
    def _tree_fields(label: str | None, task: str | None, session_id: str | None) -> dict:
        for name, value, limit in (
            ("--label", label, 80), ("--session", session_id, 120),
        ):
            if value is not None and (
                not isinstance(value, str) or len(value) > limit
                or any(unicodedata.category(char) == "Cc" for char in value)
            ):
                raise ValueError(f"{name} 必须不超过 {limit} 个字符且不含控制字符")
        if task is not None and (not isinstance(task, str) or not task.strip()):
            raise ValueError("--task 不能为空")
        for name, value in (("--label", label), ("--session", session_id), ("--task", task)):
            if value is not None:
                try:
                    value.encode("utf-8")
                except UnicodeEncodeError:
                    raise ValueError(f"{name} 必须是有效的 UTF-8 文本") from None
        return {
            "label": label,
            "task_sha256": None if task is None else "sha256:" + sha256_text(task),
            "session": session_id,
        }

    def _tree_metadata(self, role: str, tree: str, *, snapshot: str | None, generation: int,
                       branch: str | None, label: str | None, task_sha256: str | None,
                       session: str | None) -> tuple[dict, dict]:
        meta_path = Path(tree).absolute().parent / "meta.json"
        if snapshot is not None and not snapshot.startswith("sha256:"):
            snapshot = "sha256:" + snapshot
        meta = {
            "format": TREE_META_FORMAT, "role": role, "snapshot": snapshot,
            "generation": generation, "branch": branch, "label": label,
            "task_sha256": task_sha256, "session": session,
            "created_at": datetime.now(UTC).isoformat(), "writer": self.box.provenance,
            "pinned": False, "retention_until": None,
        }
        index = {
            **meta, "format": TREE_INDEX_FORMAT,
            "tree": str(Path(tree).absolute()), "meta": str(meta_path),
        }
        validate_tree_meta(meta)
        validate_tree_index(index)
        return meta, index

    @staticmethod
    def _write_tree_meta(path: Path, record: dict) -> None:
        data = memoryview(canonical_json_bytes(record))
        temporary = f".meta-{uuid4()}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with open_directory(path.parent) as directory_fd:
            info = os.fstat(directory_fd)
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise OSError("tree slot must be owned by the current user with mode 0700")
            fd = os.open(temporary, flags, 0o600, dir_fd=directory_fd)
            try:
                try:
                    os.fchmod(fd, 0o600)
                    while data:
                        written = os.write(fd, data)
                        if not written:
                            raise OSError("cannot write tree metadata")
                        data = data[written:]
                    os.fsync(fd)
                except BaseException:
                    with suppress(BaseException):
                        os.close(fd)
                    raise
                else:
                    os.close(fd)
                try:
                    info = os.stat(path.name, dir_fd=directory_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    if (
                        not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                        or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                    ):
                        raise OSError("unsafe tree metadata target")
                os.replace(temporary, path.name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
                os.fsync(directory_fd)
            except BaseException:
                with suppress(OSError):
                    os.unlink(temporary, dir_fd=directory_fd)
                raise

    def _record_tree(self, role: str, tree: str, *, snapshot: str | None, generation: int,
                     branch: str | None, label: str | None, task_sha256: str | None,
                     session: str | None) -> str:
        """Best-effort tree metadata and index write; never blocks the command.

        Returns one of the TREE_INDEX_* outcomes so the CLI output boundary can
        report only what is known about this tree.
        """
        try:
            meta, index = self._tree_metadata(
                role, tree, snapshot=snapshot, generation=generation, branch=branch,
                label=label, task_sha256=task_sha256, session=session,
            )
            self._write_tree_meta(Path(index["meta"]), meta)
        except (OSError, ProjectStateCorrupt):
            return TREE_INDEX_METADATA_FAILED
        try:
            appended = self.project_state.append_tree(index)
        except (OSError, ProjectStateCorrupt):
            return TREE_INDEX_UNCONFIRMED
        return TREE_INDEX_RECORDED if appended is not None else TREE_INDEX_SKIPPED

    def _note_tree(self, outcome: str) -> None:
        warning = _TREE_INDEX_WARNINGS.get(outcome)
        if warning is not None:
            self.tree_warnings.append(warning)

    def emit_tree_warnings(self) -> None:
        """Write each queued warning once; a failing stderr never fails the command.

        This path is deliberately unbuffered: the process may exec a harness or
        exit immediately afterwards, so buffered stderr has no guaranteed flush.
        """
        warnings, self.tree_warnings = self.tree_warnings, []
        if sys.stderr is None:
            return
        for warning in warnings:
            data = memoryview((warning + "\n").encode("utf-8"))
            try:
                while data:
                    written = _write_stderr(bytes(data))
                    if written <= 0:
                        return
                    data = data[written:]
            except (OSError, ValueError):
                return

    def begin(self, session: dict | None, branch: str, *, keep_old: bool, tree_fields: dict) -> dict:
        self._check_edit(session, keep_old=keep_old)
        status = self._status()
        head = status["branches"].get(branch)
        if head is None and (status["generation"] or branch != "main"):
            raise ValueError(f"分支不存在：{branch}")
        if head is None:
            tree, baseline = str(publish_tree(self.edits, {}, writable=True)), {}
        else:
            version = self.box.show(head)
            if "files" not in version:
                raise ValueError("项目编辑需要受管文件快照")
            if version["files"].keys() - set(self.files):
                raise ValueError("项目清单遗漏分支头中的受管文件")
            baseline = {name: item["sha256"].removeprefix("sha256:") for name, item in version["files"].items()}
            tree = self.box.export_tree(self.edits, snapshot=head, writable=True)["tree"]
        current = {
            "project": self.identity, "edit": tree, "branch": branch, "head": head,
            "generation": status["generation"], "baseline": baseline,
        }
        self._write(current)
        self._note_tree(self._record_tree(
            "begin", tree, snapshot=head, generation=status["generation"],
            branch=branch, **tree_fields,
        ))
        return {
            "edit": tree, "branch": branch, "head": head, "generation": status["generation"],
            "previous_edit": session["edit"] if session else None,
        }

    def save(self, session: dict, reason: str, source: str, explicit_mode: str | None = None,
             promote_draft: bool = False, advice_path: str | None = None) -> dict:
        resolved, policy, policy_summary, policy_identity, override = self._resolve_mode(explicit_mode)
        if (resolved["mode"] == "off"
                or (override is not None and override["from"] == "off"
                    and (resolved["mode"] == "auto"
                         or (resolved["mode"] == "draft" and promote_draft)))):
            raise ValueError("project mode is off; use skip --reason or explicitly pass --mode on to save")
        if resolved["mode"] == "draft":
            if advice_path is not None:
                raise ValueError("--advice is invalid in draft mode")
            contents = None
            if promote_draft:
                self._status()
                self._check_edit(session, keep_old=True)
                contents = self._capture(session)
            draft = self.draft(session, reason, source, policy_summary, contents)
            if promote_draft:
                promoted = self.promote(draft["id"], policy_summary)
                self._settle(
                    session,
                    {"snapshot": promoted["snapshot"], "current": {"generation": promoted["generation"]}},
                    _fingerprints(contents),
                )
                return {**promoted, "mode": resolved["mode"], "source": resolved["source"]}
            return {**draft, "mode": resolved["mode"], "source": resolved["source"]}
        if promote_draft:
            raise ValueError("--promote requires draft mode")
        if session.get("pending"):
            raise RecoveryRequired(f"请先恢复原请求 {session['pending']['request_id']}")
        if policy["require_advice"] and advice_path is None:
            raise ValueError("project policy requires advice; save needs --advice")
        contents = self._capture(session)
        baseline = _fingerprints(contents)
        changed = [item["path"] for item in _changes(session["baseline"], baseline)]
        if advice_path is not None:
            advice = project_advise.load_advice(advice_path, Path.cwd())
            project_advise.validate_advice(
                advice, policy_identity=policy_identity, rules_sha256=project_advise.rules_sha256(policy),
                mode=resolved["mode"],
                mode_source=resolved["source"], branch=session["branch"], changed=changed,
                contents=contents,
            )
        if not contents and session["head"] is None:
            if self._status()["generation"] != session["generation"]:
                raise VersionConflict("stale generation; start a new edit")
            return {"changed": False, "snapshot": None, "event": None}

        def prepare(request_id, receipt):
            self._write({**session, "pending": {"request_id": request_id, "baseline": baseline, **receipt}})

        result = self.box.commit_file_contents(
            session["branch"], contents, expected=session["generation"], expected_head=session["head"],
            activate=True, reason=reason, source=source, prepare=prepare,
        )
        if result["changed"]:
            self._settle(session, result, baseline)
            if override is not None and override["from"] == "off" and resolved["mode"] == "on":
                try:
                    self.project_state.off_override(
                        policy_summary, reason, source, changed, resolved["mode"],
                    )
                except (OSError, ValueError):
                    raise RuntimeError(
                        "kernel commit succeeded but project-state off override audit failed"
                    ) from None
        return result

    def _settle(self, session: dict, result: dict, baseline: dict) -> None:
        settled = {key: value for key, value in session.items() if key != "pending"}
        self._write(settled | {
            "head": result["snapshot"], "generation": result["current"]["generation"], "baseline": baseline,
        })

    def recover(self, session: dict | None) -> dict:
        pending = session.get("pending") if session else None
        if pending is None:
            return {"current": self.box.recover()}
        request_id = pending["request_id"]
        current = self.box.recover(request_id=request_id)
        if current is None:
            self._write({key: value for key, value in session.items() if key != "pending"})
            return {"request_id": request_id, "status": "not_found"}
        result = {"current": current, "snapshot": pending["snapshot"], "event": pending["event"]}
        self._settle(session, result, pending["baseline"])
        return {"request_id": request_id, "status": "committed", **result}

    def dispatch(self, args: argparse.Namespace, session: dict | None, *, tree_fields: dict) -> dict | list[dict]:
        match args.project_command:
            case "mode":
                return self.mode(args)
            case "begin":
                return self.begin(session, args.branch, keep_old=args.keep_old, tree_fields=tree_fields)
            case "trees":
                records = self.project_state.trees()
                # Validate every record before any filter is applied, and never
                # emit a partial result for an index with a bad line.
                flags = tree_missing_flags(records, roots={
                    "edits": (self.edits, self.configured_roots["edits"]),
                    "exports": (self.exports, self.configured_roots["exports"]),
                })
                return [
                    {**record, "missing": missing}
                    for record, missing in zip(records, flags, strict=True)
                    if (args.label is None or record["label"] == args.label)
                    and (args.role is None or record["role"] == args.role)
                ]
            case "preview" | "save" | "skip" | "draft":
                if session is None:
                    raise ValueError("请先运行 project begin")
                if args.project_command == "save":
                    return self.save(session, args.reason, args.reason_source, args.mode, args.promote, args.advice)
                if args.project_command == "skip":
                    return self.skip(session, args.reason, args.reason_source)
                if args.project_command == "draft":
                    return self.draft(session, args.reason, args.reason_source)
                return {
                    "edit": session["edit"], "branch": session["branch"], "head": session["head"],
                    "generation": session["generation"], "pending": session.get("pending", {}).get("request_id"),
                    "changes": _changes(session["baseline"], _fingerprints(self._capture(session))),
                }
            case "drafts":
                return self.project_state.drafts()
            case "why":
                return self.project_state.why(last=args.last, record_id=args.id, event=args.event)
            case "promote":
                return self.promote(args.id)
            case "recover":
                return self.recover(session)
            case "switch" | "rollback":
                self._check_edit(session)
                status = self._status()
                if args.project_command == "rollback":
                    return self.box.rollback(args.snapshot, expected=status["generation"])
                head = status["branches"].get(args.branch)
                if head is None:
                    raise ValueError(f"分支不存在：{args.branch}")
                return self.box.switch(args.branch, expected=status["generation"], expected_head=head)
            case "read-tree":
                result = self.box.export_tree_with_generation(self.exports)
                self._note_tree(self._record_tree(
                    "read-tree", result["tree"], snapshot=result["snapshot"],
                    generation=result["generation"], branch=None, **tree_fields,
                ))
                return {"contract": WORKSPACE_READER_CONTRACT, "snapshot": result["snapshot"], "tree": result["tree"]}
            case "opencode":
                result = self.box.export_tree_with_generation(self.exports)
                self._note_tree(self._record_tree(
                    "opencode", result["tree"], snapshot=result["snapshot"],
                    generation=result["generation"], branch=None, **tree_fields,
                ))
                return {"snapshot": result["snapshot"], "tree": result["tree"]}
        raise AssertionError(f"unexpected project command {args.project_command}")

    def inventory(self) -> list[dict]:
        """Observe tree slots without a broker, session, lock or sidecar write."""
        workspace = (self.config_path.absolute().parent / self.config["workspace"]).absolute()
        with ExitStack() as stack:
            try:
                workspace_fd = stack.enter_context(open_directory(workspace))
            except (OSError, ValueError) as exc:
                raise ProjectInventoryError(
                    f"cannot open workspace: {exc}", category="state",
                ) from None
            info = os.fstat(workspace_fd)
            if (
                not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise ProjectInventoryError(
                    "workspace must be private and owned by the current user",
                    category="state",
                )
            return tree_inventory(
                workspace_fd,
                workspace=workspace,
                roots={
                    "edits": (self.edits, self.configured_roots["edits"]),
                    "exports": (self.exports, self.configured_roots["exports"]),
                },
            )

    def metadata_check(self, *, label: str | None = None, role: str | None = None) -> list[dict]:
        """Check every index line against referenced metadata without a lock.

        Filtering only selects rows from a fully checked index; it never
        narrows which index lines, roots or slots are observed.
        """
        workspace = (self.config_path.absolute().parent / self.config["workspace"]).absolute()
        with ExitStack() as stack:
            try:
                workspace_fd = stack.enter_context(open_directory(workspace))
            except (OSError, ValueError) as exc:
                raise ProjectInventoryError(
                    f"cannot open workspace: {exc}", category="state",
                ) from None
            info = os.fstat(workspace_fd)
            if (
                not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise ProjectInventoryError(
                    "workspace must be private and owned by the current user",
                    category="state",
                )
            records = tree_metadata_check(
                workspace_fd,
                workspace=workspace,
                roots={
                    "edits": (self.edits, self.configured_roots["edits"]),
                    "exports": (self.exports, self.configured_roots["exports"]),
                },
            )
        return [
            record for record in records
            if (label is None or record["label"] == label)
            and (role is None or record["role"] == role)
        ]

    def execute(self, args: argparse.Namespace) -> dict | list[dict]:
        if args.project_command == "tree-inventory":
            return self.inventory()
        self.tree_warnings = []
        with open_directory(self.workspace) as workspace_fd:
            box = VersionSandbox(Path(f"/proc/self/fd/{workspace_fd}"))
            _reject_read_only_state(box.directory)
            tree_fields = {}
            if args.project_command in TREE_ROLES:
                tree_fields = self._tree_fields(args.label, args.task, args.session)
            # trees takes only the shared lock on an existing tree index.
            lock = nullcontext() if args.project_command == "trees" else _workspace_lock(workspace_fd)
            with lock:
                self.workspace_fd = workspace_fd
                self.box = box
                self.project_state = ProjectState(workspace_fd, box.provenance)
                try:
                    session = None if args.project_command in {
                        "mode", "drafts", "why", "promote", "trees",
                    } else self._load()
                    result = self.dispatch(args, session, tree_fields=tree_fields)
                    if args.project_command == "begin":
                        try:
                            if self._resolve_mode(None)[0]["mode"] == "off":
                                print(
                                    "warning: project mode is off; save is blocked until mode changes or --mode on is used",
                                    file=sys.stderr,
                                )
                        except (ValueError, OSError):
                            pass
                    return result
                finally:
                    del self.workspace_fd, self.box, self.project_state


def opencode_arguments(arguments: list[str]) -> list[str]:
    if arguments[:1] == ["--"]:
        arguments = arguments[1:]
    if arguments[:2] in (["debug", "config"], ["debug", "agents"]) and len(arguments) == 2:
        return arguments
    if arguments[:1] != ["run"]:
        raise ValueError("请指定 -- run …、-- debug config 或 -- debug agents")
    forbidden = {"--server", "--attach", "--dir", "--cwd", "--worktree", "--continue", "--session", "--fork"}
    for argument in arguments[1:]:
        if argument == "--":
            break
        if argument.split("=", 1)[0] in forbidden or re.fullmatch(r"-[wcs].*", argument):
            raise ValueError(f"固定版本的新作业不支持该选项：{argument}")
    return arguments


def run_opencode(tree: Path, arguments: list[str]) -> None:
    home = Path(tempfile.mkdtemp(prefix="opencode-", dir=tree.parent))
    env = {key: value for key, value in os.environ.items() if not key.startswith("OPENCODE_")}
    env.update({
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"), "XDG_DATA_HOME": str(home / "data"),
        "XDG_CACHE_HOME": str(home / "cache"), "XDG_STATE_HOME": str(home / "state"),
        "OPENCODE_DISABLE_AUTOUPDATE": "true", "OPENCODE_DISABLE_MODELS_FETCH": "true",
    })
    os.chdir(tree)
    os.execvpe("opencode", ["opencode", "--standalone", *arguments], env)
