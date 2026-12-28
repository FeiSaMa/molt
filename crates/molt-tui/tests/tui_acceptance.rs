//! Reproducible TUI version-workspace acceptance matrix against the real CLI
//! and kernel. Ordinary `cargo test` ignores this test; run it through
//! `scripts/tui_acceptance.py`, which builds a fault-injection kernel in a
//! temporary directory and provides all temporary workspace paths.

use std::env;
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde_json::Value;

use molt_tui::version_workspace::{FileRecoveryOutcome, LiveDiffStatus, VersionWorkspace};

const COMMAND_TIMEOUT: Duration = Duration::from_secs(20);
const KERNEL_READY_TIMEOUT: Duration = Duration::from_secs(15);
const MARKER_TIMEOUT: Duration = Duration::from_secs(15);

macro_rules! ensure {
    ($condition:expr, $($message:tt)*) => {
        if !$condition {
            return Err(ScenarioError::Failed(format!($($message)*)));
        }
    };
}

enum ScenarioError {
    Failed(String),
    Blocked(String),
}

impl From<String> for ScenarioError {
    fn from(message: String) -> Self {
        Self::Failed(message)
    }
}

impl From<anyhow::Error> for ScenarioError {
    fn from(error: anyhow::Error) -> Self {
        Self::Failed(format!("{error:#}"))
    }
}

type ScenarioResult = Result<String, ScenarioError>;

struct Ctx {
    root: PathBuf,
    molt: PathBuf,
    kernel: PathBuf,
    fault_kernel: Option<PathBuf>,
    owns_root: bool,
}

impl Ctx {
    fn from_env() -> Result<Self, String> {
        let molt = env::var_os("MOLT_BIN")
            .filter(|value| !value.is_empty())
            .map(PathBuf::from)
            .ok_or_else(|| "MOLT_BIN is not set".to_owned())?;
        require_executable(&molt, "MOLT_BIN")?;
        let kernel = env::var_os("MOLT_KERNEL_BIN")
            .filter(|value| !value.is_empty())
            .map(PathBuf::from)
            .ok_or_else(|| "MOLT_KERNEL_BIN is not set".to_owned())?;
        require_executable(&kernel, "MOLT_KERNEL_BIN")?;
        let fault_kernel = env::var_os("MOLT_FAULT_KERNEL_BIN")
            .filter(|value| !value.is_empty())
            .map(PathBuf::from);
        if let Some(path) = &fault_kernel {
            require_executable(path, "MOLT_FAULT_KERNEL_BIN")?;
        }
        let (root, owns_root) = match env::var_os("MOLT_ACCEPTANCE_TMP") {
            Some(path) if !path.is_empty() => {
                let root = PathBuf::from(path);
                fs::create_dir_all(&root)
                    .map_err(|error| format!("create {}: {error}", root.display()))?;
                (root, false)
            }
            _ => {
                let stamp = SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .map_err(|error| format!("clock: {error}"))?
                    .as_nanos();
                let root = env::temp_dir().join(format!(
                    "molt-tui-acceptance-{}-{stamp}",
                    std::process::id()
                ));
                fs::create_dir_all(&root)
                    .map_err(|error| format!("create {}: {error}", root.display()))?;
                (root, true)
            }
        };
        Ok(Self {
            root,
            molt,
            kernel,
            fault_kernel,
            owns_root,
        })
    }
}

impl Drop for Ctx {
    fn drop(&mut self) {
        if self.owns_root {
            cleanup_tree(&self.root);
        }
    }
}

fn require_executable(path: &Path, label: &str) -> Result<(), String> {
    let metadata = fs::metadata(path)
        .map_err(|error| format!("{label} {} is unavailable: {error}", path.display()))?;
    if !metadata.is_file() || metadata.permissions().mode() & 0o111 == 0 {
        return Err(format!(
            "{label} {} is not an executable file",
            path.display()
        ));
    }
    Ok(())
}

fn make_tree_writable(path: &Path) {
    let Ok(metadata) = fs::symlink_metadata(path) else {
        return;
    };
    if metadata.file_type().is_symlink() {
        return;
    }
    if metadata.is_dir() {
        let _ = fs::set_permissions(path, fs::Permissions::from_mode(0o700));
        if let Ok(entries) = fs::read_dir(path) {
            for entry in entries.flatten() {
                make_tree_writable(&entry.path());
            }
        }
    } else if metadata.is_file() {
        let _ = fs::set_permissions(path, fs::Permissions::from_mode(0o600));
    }
}

fn cleanup_tree(path: &Path) {
    make_tree_writable(path);
    let _ = fs::remove_dir_all(path);
}

fn run_command(mut command: Command, timeout: Duration) -> Result<Output, String> {
    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = command.spawn().map_err(|error| format!("spawn: {error}"))?;
    let mut stdout = child
        .stdout
        .take()
        .ok_or_else(|| "missing stdout pipe".to_owned())?;
    let mut stderr = child
        .stderr
        .take()
        .ok_or_else(|| "missing stderr pipe".to_owned())?;
    let started = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) => {
                if started.elapsed() > timeout {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(format!("command timed out after {timeout:?}"));
                }
                thread::sleep(Duration::from_millis(10));
            }
            Err(error) => return Err(format!("wait failed: {error}")),
        }
    };
    let mut out = Vec::new();
    stdout
        .read_to_end(&mut out)
        .map_err(|error| format!("read stdout: {error}"))?;
    let mut err = Vec::new();
    stderr
        .read_to_end(&mut err)
        .map_err(|error| format!("read stderr: {error}"))?;
    Ok(Output {
        status,
        stdout: out,
        stderr: err,
    })
}

fn cli_command(ctx: &Ctx, workspace: &Path, arguments: &[String]) -> Command {
    let mut command = Command::new(&ctx.molt);
    command
        .arg("version")
        .arg("--workspace")
        .arg(workspace)
        .args(arguments)
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("MOLT_NO_TUI", "1");
    command
}

fn cli_output(ctx: &Ctx, workspace: &Path, arguments: &[String]) -> Result<Output, String> {
    run_command(cli_command(ctx, workspace, arguments), COMMAND_TIMEOUT)
}

fn cli_json(ctx: &Ctx, workspace: &Path, arguments: &[String]) -> Result<Value, String> {
    let output = cli_output(ctx, workspace, arguments)?;
    if !output.status.success() {
        return Err(format!(
            "molt version {} exited {:?}: {}",
            arguments.join(" "),
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }
    serde_json::from_slice(&output.stdout).map_err(|error| {
        format!(
            "parse molt version {} output: {error}; stdout {}",
            arguments.join(" "),
            String::from_utf8_lossy(&output.stdout).trim()
        )
    })
}

fn init_workspace(ctx: &Ctx, workspace: &Path, kernel: &Path) -> Result<(), String> {
    let arguments = vec![
        "init".to_owned(),
        "--synthetic".to_owned(),
        "--kernel".to_owned(),
        kernel.display().to_string(),
    ];
    let output = cli_output(ctx, workspace, &arguments)?;
    if !output.status.success() {
        return Err(format!(
            "init {} exited {:?}: {}",
            workspace.display(),
            output.status.code(),
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }
    Ok(())
}

struct Kernel {
    child: Option<Child>,
}

impl Kernel {
    fn stop(&mut self) {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

impl Drop for Kernel {
    fn drop(&mut self) {
        self.stop();
    }
}

fn record_pid(ctx: &Ctx, pid: u32) -> Result<(), String> {
    let path = ctx.root.join("kernel.pids");
    let mut file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&path)
        .map_err(|error| format!("open {}: {error}", path.display()))?;
    writeln!(file, "{pid}").map_err(|error| format!("write {}: {error}", path.display()))
}

fn start_kernel(
    ctx: &Ctx,
    workspace: &Path,
    kernel: &Path,
    extra_env: &[(&str, &str)],
    label: &str,
) -> Result<Kernel, String> {
    let log_path = ctx.root.join(format!("kernel-{label}.log"));
    let log = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&log_path)
        .map_err(|error| format!("open {}: {error}", log_path.display()))?;
    let log_err = log
        .try_clone()
        .map_err(|error| format!("clone {}: {error}", log_path.display()))?;
    let mut command = Command::new(&ctx.molt);
    command
        .arg("version")
        .arg("--workspace")
        .arg(workspace)
        .arg("serve")
        .arg("--kernel")
        .arg(kernel)
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("MOLT_NO_TUI", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::from(log))
        .stderr(Stdio::from(log_err));
    for (key, value) in extra_env {
        command.env(key, value);
    }
    let child = command
        .spawn()
        .map_err(|error| format!("start kernel {label}: {error}"))?;
    record_pid(ctx, child.id())?;
    let mut kernel_process = Kernel { child: Some(child) };
    wait_kernel_ready(ctx, workspace, &mut kernel_process).map_err(|error| {
        format!(
            "kernel {label} not ready: {error}; log {}",
            log_path.display()
        )
    })?;
    Ok(kernel_process)
}

fn wait_kernel_ready(ctx: &Ctx, workspace: &Path, kernel: &mut Kernel) -> Result<(), String> {
    let started = Instant::now();
    loop {
        if let Some(child) = kernel.child.as_mut() {
            match child.try_wait() {
                Ok(Some(status)) => {
                    return Err(format!("kernel exited early with status {status}"));
                }
                Ok(None) => {}
                Err(error) => return Err(format!("kernel wait failed: {error}")),
            }
        }
        let arguments = vec!["status".to_owned()];
        if let Ok(output) = run_command(
            cli_command(ctx, workspace, &arguments),
            Duration::from_secs(2),
        ) {
            if output.status.success() {
                return Ok(());
            }
        }
        if started.elapsed() > KERNEL_READY_TIMEOUT {
            return Err("timeout waiting for status".to_owned());
        }
        thread::sleep(Duration::from_millis(25));
    }
}

fn connect_tui(ctx: &Ctx, workspace: &Path) -> Result<VersionWorkspace, String> {
    VersionWorkspace::connect(ctx.molt.clone(), workspace).map_err(|error| format!("{error:#}"))
}

fn set_mode(path: &Path, mode: u32) -> Result<(), String> {
    fs::set_permissions(path, fs::Permissions::from_mode(mode))
        .map_err(|error| format!("set mode {mode:o} on {}: {error}", path.display()))
}

struct TempDirOverride {
    previous: Option<std::ffi::OsString>,
}

impl TempDirOverride {
    fn install(path: &Path) -> Self {
        let previous = env::var_os("TMPDIR");
        env::set_var("TMPDIR", path);
        Self { previous }
    }
}

impl Drop for TempDirOverride {
    fn drop(&mut self) {
        match self.previous.take() {
            Some(value) => env::set_var("TMPDIR", value),
            None => env::remove_var("TMPDIR"),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct WorkspaceBaseline {
    generation: u64,
    active: String,
    main_head: String,
    last_event: String,
    history_len: usize,
}

fn workspace_baseline(ctx: &Ctx, workspace: &Path) -> Result<WorkspaceBaseline, ScenarioError> {
    let status = cli_json(ctx, workspace, &["status".to_owned()])?;
    let history = cli_json(ctx, workspace, &["history".to_owned()])?;
    ensure!(
        status["pending_request"].is_null(),
        "baseline unexpectedly has a pending request: {status}"
    );
    Ok(WorkspaceBaseline {
        generation: pointer_u64(&status, "/generation")?,
        active: pointer_str(&status, "/active")?.to_owned(),
        main_head: pointer_str(&status, "/branches/main")?.to_owned(),
        last_event: pointer_str(&status, "/last_event")?.to_owned(),
        history_len: history.as_array().map(Vec::len).unwrap_or(0),
    })
}

fn assert_workspace_unchanged(
    ctx: &Ctx,
    workspace: &Path,
    expected: &WorkspaceBaseline,
    context: &str,
) -> Result<(), ScenarioError> {
    let status = cli_json(ctx, workspace, &["status".to_owned()])?;
    let history = cli_json(ctx, workspace, &["history".to_owned()])?;
    ensure!(
        status["pending_request"].is_null()
            && pointer_u64(&status, "/generation")? == expected.generation
            && pointer_str(&status, "/active")? == expected.active
            && pointer_str(&status, "/branches/main")? == expected.main_head
            && pointer_str(&status, "/last_event")? == expected.last_event
            && history.as_array().map(Vec::len).unwrap_or(0) == expected.history_len,
        "{context} changed workspace state: status {status} history {history}"
    );
    Ok(())
}

fn write_edit(root: &Path, name: &str, config: &str, tool: &str) -> Result<PathBuf, String> {
    let directory = root.join(name);
    fs::create_dir_all(&directory)
        .map_err(|error| format!("create {}: {error}", directory.display()))?;
    fs::write(directory.join("config.json"), config)
        .map_err(|error| format!("write config.json: {error}"))?;
    fs::write(directory.join("tool.json"), tool)
        .map_err(|error| format!("write tool.json: {error}"))?;
    fs::write(
        directory.join("manifest.json"),
        "[\"config.json\",\"tool.json\"]\n",
    )
    .map_err(|error| format!("write manifest.json: {error}"))?;
    Ok(directory)
}

fn commit_files_arguments(
    edit: &Path,
    expect_generation: u64,
    expect_head: Option<&str>,
    reason: &str,
) -> Vec<String> {
    let mut arguments = vec![
        "commit-files".to_owned(),
        "--root".to_owned(),
        edit.display().to_string(),
        "--manifest".to_owned(),
        edit.join("manifest.json").display().to_string(),
        "--branch".to_owned(),
        "main".to_owned(),
        "--expect-generation".to_owned(),
        expect_generation.to_string(),
        "--activate".to_owned(),
        "--reason".to_owned(),
        reason.to_owned(),
        "--reason-source".to_owned(),
        "local TUI acceptance operator".to_owned(),
        "--include-request-id".to_owned(),
    ];
    if let Some(head) = expect_head {
        arguments.push("--expect-head".to_owned());
        arguments.push(head.to_owned());
    }
    arguments
}

fn commit_files(
    ctx: &Ctx,
    workspace: &Path,
    edit: &Path,
    expect_generation: u64,
    expect_head: Option<&str>,
    reason: &str,
) -> Result<Value, String> {
    let arguments = commit_files_arguments(edit, expect_generation, expect_head, reason);
    let receipt = cli_json(ctx, workspace, &arguments)?;
    if receipt["changed"].as_bool() != Some(true) {
        return Err(format!(
            "commit-files did not report changed: true: {receipt}"
        ));
    }
    Ok(receipt)
}

fn pointer_str<'a>(value: &'a Value, pointer: &str) -> Result<&'a str, ScenarioError> {
    value
        .pointer(pointer)
        .and_then(Value::as_str)
        .ok_or_else(|| ScenarioError::Failed(format!("missing string field {pointer} in {value}")))
}

fn pointer_u64(value: &Value, pointer: &str) -> Result<u64, ScenarioError> {
    value
        .pointer(pointer)
        .and_then(Value::as_u64)
        .ok_or_else(|| ScenarioError::Failed(format!("missing integer field {pointer} in {value}")))
}

fn run_faulted_commit(
    command: Command,
    workspace: &Path,
    marker: &Path,
    kernel: &mut Kernel,
    label: &str,
) -> Result<(Output, String), String> {
    let mut command = command;
    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut child = command
        .spawn()
        .map_err(|error| format!("spawn faulted commit {label}: {error}"))?;
    let mut stdout = child
        .stdout
        .take()
        .ok_or_else(|| "missing stdout pipe".to_owned())?;
    let mut stderr = child
        .stderr
        .take()
        .ok_or_else(|| "missing stderr pipe".to_owned())?;
    let started = Instant::now();
    loop {
        if marker.exists() {
            break;
        }
        if let Some(status) = child
            .try_wait()
            .map_err(|error| format!("wait faulted commit {label}: {error}"))?
        {
            kernel.stop();
            let mut out = Vec::new();
            let _ = stdout.read_to_end(&mut out);
            let mut err = Vec::new();
            let _ = stderr.read_to_end(&mut err);
            return Err(format!(
                "commit {label} exited before pause marker: status {status}; stdout {}; stderr {}",
                String::from_utf8_lossy(&out).trim(),
                String::from_utf8_lossy(&err).trim()
            ));
        }
        if started.elapsed() > MARKER_TIMEOUT {
            let _ = child.kill();
            let _ = child.wait();
            kernel.stop();
            return Err(format!("timeout waiting for pause marker {label}"));
        }
        thread::sleep(Duration::from_millis(10));
    }
    kernel.stop();
    let wait_started = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) => {
                if wait_started.elapsed() > COMMAND_TIMEOUT {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(format!("commit {label} did not exit after kernel stop"));
                }
                thread::sleep(Duration::from_millis(10));
            }
            Err(error) => return Err(format!("wait faulted commit {label}: {error}")),
        }
    };
    let mut out = Vec::new();
    stdout
        .read_to_end(&mut out)
        .map_err(|error| format!("read faulted stdout: {error}"))?;
    let mut err = Vec::new();
    stderr
        .read_to_end(&mut err)
        .map_err(|error| format!("read faulted stderr: {error}"))?;
    let broker_path = workspace.join("broker.json");
    let broker_text = fs::read_to_string(&broker_path)
        .map_err(|error| format!("read {}: {error}", broker_path.display()))?;
    let broker: Value = serde_json::from_str(&broker_text)
        .map_err(|error| format!("parse {}: {error}", broker_path.display()))?;
    let request_id = broker
        .pointer("/pending/params/request_id")
        .and_then(Value::as_str)
        .ok_or_else(|| format!("broker.json omitted pending request ID: {broker}"))?
        .to_owned();
    Ok((
        Output {
            status,
            stdout: out,
            stderr: err,
        },
        request_id,
    ))
}

fn scenario_first_connect_status_handshake(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-first");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "first")?;
    let status = cli_json(ctx, &workspace, &["status".to_owned()])?;
    let state_id = pointer_str(&status, "/state_id")?.to_owned();
    let disk_id = fs::read_to_string(workspace.join("state").join("STATE_ID"))
        .map_err(|error| format!("read STATE_ID: {error}"))?;
    ensure!(
        state_id == disk_id.trim(),
        "status state_id {state_id} != STATE_ID {}",
        disk_id.trim()
    );
    ensure!(
        pointer_str(&status, "/provenance")? == "synthetic",
        "workspace provenance is not synthetic: {status}"
    );
    ensure!(
        pointer_u64(&status, "/generation")? == 0
            && status["current"].is_null()
            && status["active"].is_null()
            && status["pending_request"].is_null(),
        "fresh status is not empty generation zero: {status}"
    );
    let tui = connect_tui(ctx, &workspace)?;
    ensure!(
        tui.state_id == state_id,
        "TUI connect state_id {} != CLI state_id {state_id}",
        tui.state_id
    );
    ensure!(
        tui.generation == 0
            && tui.active_snapshot.is_none()
            && tui.last_event.is_none()
            && tui.pending_request.is_none(),
        "TUI connect did not start at empty generation zero"
    );
    ensure!(
        tui.detail
            .iter()
            .any(|line| line == &format!("state_id {state_id}")),
        "TUI detail omitted state_id: {:?}",
        tui.detail
    );
    kernel.stop();
    Ok(format!(
        "handshake state_id {state_id}; CLI status and TUI connect agree at generation 0"
    ))
}

fn scenario_state_id_mismatch_rejected(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-mismatch");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "mismatch")?;
    let mut tui = connect_tui(ctx, &workspace)?;
    let original_id = tui.state_id.clone();
    let broker_path = workspace.join("broker.json");
    let broker_text =
        fs::read_to_string(&broker_path).map_err(|error| format!("read broker.json: {error}"))?;
    let mut broker: Value = serde_json::from_str(&broker_text)
        .map_err(|error| format!("parse broker.json: {error}"))?;
    broker["state_id"] = Value::String(format!("sha256:{}", "0".repeat(64)));
    fs::write(
        &broker_path,
        serde_json::to_vec(&broker).map_err(|error| format!("encode broker.json: {error}"))?,
    )
    .map_err(|error| format!("write broker.json: {error}"))?;

    let status_attempt = cli_output(ctx, &workspace, &["status".to_owned()])?;
    let status_stderr = String::from_utf8_lossy(&status_attempt.stderr).to_string();
    ensure!(
        status_attempt.status.code() == Some(2),
        "mismatched status exited {:?} instead of 2: {status_stderr}",
        status_attempt.status.code()
    );
    ensure!(
        status_stderr.contains("state identity mismatch"),
        "status stderr omitted identity mismatch: {status_stderr}"
    );
    let report = tui.file_recovery();
    ensure!(
        report.outcome == FileRecoveryOutcome::Rejected,
        "mismatched TUI recovery outcome {:?}: {:?}",
        report.outcome,
        report.lines
    );
    ensure!(
        report
            .lines
            .iter()
            .any(|line| line.contains("state identity mismatch")),
        "mismatched TUI recovery did not report identity mismatch: {:?}",
        report.lines
    );
    let connect_error = match connect_tui(ctx, &workspace) {
        Ok(_) => {
            return Err(ScenarioError::Failed(
                "TUI connect accepted mismatched state".into(),
            ))
        }
        Err(error) => error,
    };
    ensure!(
        connect_error.contains("state identity mismatch"),
        "TUI connect error omitted identity mismatch: {connect_error}"
    );
    let missing = ctx.root.join("ws-missing");
    ensure!(
        connect_tui(ctx, &missing).is_err(),
        "TUI connect accepted a missing workspace"
    );
    kernel.stop();
    Ok(format!(
        "expected state_id {original_id} rejected replaced identity with exit 2 and no write; missing workspace refused"
    ))
}

fn scenario_commit_files_tui_save(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-commit");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "commit")?;
    let mut tui = connect_tui(ctx, &workspace)?;
    tui.draft = r#"{"reply_format":"plain","prefix":"acceptance-save: "}"#.to_owned();
    tui.commit_synthetic()?;
    let receipt = tui
        .last_save_receipt
        .as_ref()
        .ok_or_else(|| ScenarioError::Failed("TUI save omitted receipt".into()))?;
    ensure!(
        receipt.generation == 1,
        "save generation {}",
        receipt.generation
    );
    ensure!(
        !receipt.snapshot.is_empty() && !receipt.event.is_empty() && !receipt.request_id.is_empty(),
        "save receipt missing snapshot, event, or request ID"
    );
    let status = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status, "/generation")? == 1
            && pointer_str(&status, "/active")? == receipt.snapshot
            && pointer_str(&status, "/branches/main")? == receipt.snapshot
            && pointer_str(&status, "/last_event")? == receipt.event
            && status["pending_request"].is_null(),
        "CLI status does not match TUI save receipt: {status}"
    );
    ensure!(
        tui.generation == 1
            && tui.main_head.as_deref() == Some(receipt.snapshot.as_str())
            && tui.active_snapshot.as_deref() == Some(receipt.snapshot.as_str())
            && tui.last_event.as_deref() == Some(receipt.event.as_str()),
        "TUI cached status does not match save receipt"
    );
    let request_status = cli_json(
        ctx,
        &workspace,
        &["request-status".to_owned(), receipt.request_id.clone()],
    )?;
    ensure!(
        pointer_str(&request_status, "/status")? == "committed"
            && pointer_u64(&request_status, "/result/generation")? == 1,
        "request-status does not confirm save: {request_status}"
    );
    let audit = cli_json(
        ctx,
        &workspace,
        &["audit".to_owned(), receipt.event.clone()],
    )?;
    ensure!(
        pointer_str(&audit, "/evidence/reason/text")?
            == "Saved from the TUI synthetic Versions panel"
            && audit["projection"]["after"]["files"]["config.json"].is_object(),
        "audit did not record TUI save evidence: {audit}"
    );
    kernel.stop();
    Ok(format!(
        "TUI commit-files saved generation 1 snapshot {} event {} request {}",
        receipt.snapshot, receipt.event, receipt.request_id
    ))
}

fn live_app(tui: VersionWorkspace) -> molt_tui::App {
    use molt_tui::{App, ColorMode, DataMode, Screen};
    let mut app = App::with_screen(ColorMode::Ansi256, Screen::Settings);
    app.mode = DataMode::Live;
    app.version_workspace = Some(tui);
    app.version_panel_open = true;
    app
}

fn press(app: &mut molt_tui::App, key: char) {
    use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
    app.handle_key(KeyEvent::new(KeyCode::Char(key), KeyModifiers::NONE));
}

fn screen(app: &molt_tui::App) -> String {
    let mut terminal = ratatui::Terminal::new(ratatui::backend::TestBackend::new(80, 24))
        .expect("infallible test backend");
    terminal
        .draw(|f| app.draw(f))
        .expect("infallible test backend");
    molt_tui::app::buffer_lines(terminal.backend().buffer()).join("\n")
}

fn scenario_fixed_reader(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-reader");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "reader")?;
    let edit_one = write_edit(
        &ctx.root,
        "e-reader-1",
        "{\"reply_format\":\"plain\",\"prefix\":\"reader-one: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let first = commit_files(ctx, &workspace, &edit_one, 0, None, "reader first commit")?;
    let snapshot_one = pointer_str(&first, "/snapshot")?.to_owned();
    let mut tui = connect_tui(ctx, &workspace)?;
    tui.pin_reader()?;
    ensure!(
        tui.pinned_reader.as_deref() == Some(snapshot_one.as_str()),
        "initial pin {} != {snapshot_one}",
        tui.pinned_reader.as_deref().unwrap_or("none")
    );
    tui.read_pinned()?;
    ensure!(
        tui.reader_snapshot.as_deref() == Some(snapshot_one.as_str())
            && tui.reader_preview.contains("reader-one")
            && !tui.reader_preview.contains("reader-two"),
        "initial reader did not read snapshot one: preview {:?}",
        tui.reader_preview
    );
    let edit_two = write_edit(
        &ctx.root,
        "e-reader-2",
        "{\"reply_format\":\"plain\",\"prefix\":\"reader-two: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let second = commit_files(
        ctx,
        &workspace,
        &edit_two,
        1,
        Some(&snapshot_one),
        "reader second commit",
    )?;
    let snapshot_two = pointer_str(&second, "/snapshot")?.to_owned();
    ensure!(
        snapshot_two != snapshot_one,
        "second commit kept snapshot one"
    );
    tui.refresh()?;
    ensure!(
        tui.generation == 2 && tui.main_head.as_deref() == Some(snapshot_two.as_str()),
        "TUI refresh did not advance to generation 2"
    );
    tui.read_pinned()?;
    ensure!(
        tui.reader_snapshot.as_deref() == Some(snapshot_one.as_str())
            && tui.reader_preview.contains("reader-one")
            && !tui.reader_preview.contains("reader-two"),
        "old reader changed after new commit: snapshot {:?} preview {:?}",
        tui.reader_snapshot,
        tui.reader_preview
    );
    tui.pin_reader()?;
    ensure!(
        tui.pinned_reader.as_deref() == Some(snapshot_two.as_str()),
        "new pin did not select active snapshot two"
    );
    tui.read_pinned()?;
    ensure!(
        tui.reader_snapshot.as_deref() == Some(snapshot_two.as_str())
            && tui.reader_preview.contains("reader-two"),
        "new reader did not read snapshot two: preview {:?}",
        tui.reader_preview
    );
    let mut app = live_app(tui);
    let mut stale = live_app(connect_tui(ctx, &workspace)?);
    press(&mut stale, 'z');
    press(&mut app, 'z');
    ensure!(
        screen(&app).contains("Confirm rollback"),
        "rollback confirmation missing"
    );
    press(&mut app, 'n');
    ensure!(
        cli_json(ctx, &workspace, &["status".into()])?["generation"] == 2,
        "cancel wrote state"
    );
    press(&mut app, 'z');
    press(&mut app, 'y');
    let ws = app.version_workspace.as_ref().unwrap();
    ensure!(
        ws.generation == 3
            && ws.active_snapshot.as_ref() == Some(&snapshot_one)
            && ws.main_head.as_ref() == Some(&snapshot_two)
            && ws.reader_preview.contains("reader-two")
            && ws.pinned_reader.as_ref() == Some(&snapshot_two),
        "rollback or fixed reader failed: {:?}",
        ws.detail
    );
    press(&mut stale, 'y');
    ensure!(
        screen(&stale).contains("stale target"),
        "stale confirmation not rejected"
    );
    press(&mut app, 'q');
    press(&mut app, 'g');
    let preview = screen(&app);
    ensure!(
        preview.contains("config.json · read-only")
            && preview.contains("g3")
            && preview.contains("reply_format plain")
            && !preview.contains("reader-one"),
        "unexpected Settings preview: {preview}"
    );
    app.version_panel_open = true;
    press(&mut app, 'x');
    ensure!(
        screen(&app).contains("Confirm switch"),
        "switch confirmation missing"
    );
    press(&mut app, 'y');
    let ws = app.version_workspace.as_ref().unwrap();
    ensure!(
        ws.generation == 4
            && ws.active_snapshot.as_ref() == Some(&snapshot_two)
            && ws.reader_snapshot.as_ref() == Some(&snapshot_two),
        "switch failed: {:?}",
        ws.detail
    );
    kernel.stop();
    Ok(format!(
        "old reader stayed on {} while new reader read {}",
        snapshot_one, snapshot_two
    ))
}

fn scenario_file_recovery(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-recover");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "recover")?;
    let edit_one = write_edit(
        &ctx.root,
        "e-recover-1",
        "{\"reply_format\":\"plain\",\"prefix\":\"recover-one: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let first = commit_files(ctx, &workspace, &edit_one, 0, None, "recovery first commit")?;
    let snapshot_one = pointer_str(&first, "/snapshot")?.to_owned();
    let edit_two = write_edit(
        &ctx.root,
        "e-recover-2",
        "{\"reply_format\":\"json\",\"prefix\":\"recover-two: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"json\"}\n",
    )?;
    let second = commit_files(
        ctx,
        &workspace,
        &edit_two,
        1,
        Some(&snapshot_one),
        "recovery second commit",
    )?;
    let snapshot_two = pointer_str(&second, "/snapshot")?.to_owned();
    let show_one = cli_json(ctx, &workspace, &["show".to_owned(), snapshot_one.clone()])?;
    let show_two = cli_json(ctx, &workspace, &["show".to_owned(), snapshot_two.clone()])?;
    let mut tui = connect_tui(ctx, &workspace)?;
    let report = tui.file_recovery();
    ensure!(
        report.outcome == FileRecoveryOutcome::Restored,
        "file recovery outcome {:?}: {:?}",
        report.outcome,
        report.lines
    );
    let request_id = report
        .request_id
        .clone()
        .ok_or_else(|| ScenarioError::Failed("restored report omitted request ID".into()))?;
    let status = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status, "/generation")? == 3,
        "file recovery generation {status}"
    );
    let restored = pointer_str(&status, "/branches/main")?.to_owned();
    let restored_event = pointer_str(&status, "/last_event")?.to_owned();
    ensure!(
        restored != snapshot_one && restored != snapshot_two,
        "restored snapshot is not a forward commit"
    );
    ensure!(
        pointer_str(&status, "/active")? == restored
            && tui.generation == 3
            && tui.main_head.as_deref() == Some(restored.as_str()),
        "TUI did not refresh to restored generation 3"
    );
    let show_restored = cli_json(ctx, &workspace, &["show".to_owned(), restored.clone()])?;
    ensure!(
        show_restored["files"] == show_one["files"],
        "restored tree did not match predecessor tree"
    );
    ensure!(
        show_restored["files"] != show_two["files"],
        "restored tree still matched the second tree"
    );
    ensure!(
        report
            .lines
            .iter()
            .any(|line| line.contains("generation 3"))
            && report.lines.iter().any(|line| line.contains("request ID")),
        "recovery report omitted generation or request ID: {:?}",
        report.lines
    );
    let request_status = cli_json(ctx, &workspace, &["request-status".to_owned(), request_id])?;
    ensure!(
        pointer_str(&request_status, "/status")? == "committed"
            && pointer_u64(&request_status, "/result/generation")? == 3,
        "recovery request was not committed at generation 3: {request_status}"
    );
    let audit = cli_json(ctx, &workspace, &["audit".to_owned(), restored_event])?;
    ensure!(
        pointer_str(&audit, "/evidence/reason/text")?
            == "TUI file recovery to the previous main tree",
        "recovery audit reason mismatch: {audit}"
    );
    kernel.stop();
    Ok(format!(
        "filled generation 3 as forward commit {restored} restoring predecessor {snapshot_one}"
    ))
}

fn scenario_history_audit(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-history");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "history")?;
    let edit_one = write_edit(
        &ctx.root,
        "e-history-1",
        "{\"reply_format\":\"plain\",\"prefix\":\"history-one: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let first = commit_files(ctx, &workspace, &edit_one, 0, None, "history first commit")?;
    let first_snapshot = pointer_str(&first, "/snapshot")?.to_owned();
    let first_event = pointer_str(&first, "/event")?.to_owned();
    let edit_two = write_edit(
        &ctx.root,
        "e-history-2",
        "{\"reply_format\":\"plain\",\"prefix\":\"history-two: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let second = commit_files(
        ctx,
        &workspace,
        &edit_two,
        1,
        Some(&first_snapshot),
        "history second commit",
    )?;
    let second_event = pointer_str(&second, "/event")?.to_owned();
    let mut tui = connect_tui(ctx, &workspace)?;
    tui.history()?;
    ensure!(
        tui.detail.first().map(String::as_str) == Some("history 1-2 of 2")
            && tui.detail.iter().any(|line| line.contains("g2 commit"))
            && tui.detail.iter().any(|line| line.contains("g1 commit")),
        "TUI history page unexpected: {:?}",
        tui.detail
    );
    tui.audit_last()?;
    ensure!(
        tui.detail.first() == Some(&format!("event {second_event}"))
            && tui.detail.iter().any(|line| line == "action commit")
            && tui
                .detail
                .iter()
                .any(|line| line == "reason history second commit")
            && tui.detail.iter().any(|line| line == "digest pending")
            && tui
                .detail
                .iter()
                .any(|line| line.starts_with("after file config.json sha256:")),
        "TUI newest audit receipt unexpected: {:?}",
        tui.detail
    );
    tui.move_history_selection(1);
    tui.audit_last()?;
    ensure!(
        tui.detail.first() == Some(&format!("event {first_event}"))
            && tui
                .detail
                .iter()
                .any(|line| line == "reason history first commit"),
        "TUI older audit receipt unexpected: {:?}",
        tui.detail
    );
    let history = cli_json(ctx, &workspace, &["history".to_owned()])?;
    let events = history
        .as_array()
        .ok_or_else(|| ScenarioError::Failed("CLI history is not an array".into()))?;
    ensure!(
        events.len() == 2,
        "CLI history event count {}",
        events.len()
    );
    let audit = cli_json(ctx, &workspace, &["audit".to_owned(), first_event])?;
    ensure!(
        pointer_str(&audit, "/evidence/reason/text")? == "history first commit"
            && audit["projection"]["after"]["files"]["tool.json"]["sha256"].is_string()
            && pointer_str(&audit, "/digest_status")? == "pending",
        "raw CLI audit unexpected: {audit}"
    );
    kernel.stop();
    Ok(
        "history listed both events; audit showed reason, after-file hashes, and pending digest"
            .to_owned(),
    )
}

fn scenario_conflict_stale(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-stale");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "stale")?;
    let edit_one = write_edit(
        &ctx.root,
        "e-stale-1",
        "{\"reply_format\":\"plain\",\"prefix\":\"stale-one: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let first = commit_files(ctx, &workspace, &edit_one, 0, None, "stale first commit")?;
    let snapshot_one = pointer_str(&first, "/snapshot")?.to_owned();
    let edit_two = write_edit(
        &ctx.root,
        "e-stale-2",
        "{\"reply_format\":\"plain\",\"prefix\":\"stale-two: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let second = commit_files(
        ctx,
        &workspace,
        &edit_two,
        1,
        Some(&snapshot_one),
        "stale second commit",
    )?;
    let snapshot_two = pointer_str(&second, "/snapshot")?.to_owned();
    let mut tui = connect_tui(ctx, &workspace)?;
    ensure!(
        tui.generation == 2,
        "TUI baseline generation {}",
        tui.generation
    );
    let stale_edit = write_edit(
        &ctx.root,
        "e-stale-candidate",
        "{\"reply_format\":\"json\",\"prefix\":\"stale-candidate: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let candidate_before = fs::read_to_string(stale_edit.join("config.json"))
        .map_err(|error| format!("read stale candidate: {error}"))?;
    let stale_generation = cli_output(
        ctx,
        &workspace,
        &commit_files_arguments(&stale_edit, 1, Some(&snapshot_two), "stale generation"),
    )?;
    let stale_stderr = String::from_utf8_lossy(&stale_generation.stderr).to_string();
    ensure!(
        stale_generation.status.code() == Some(3)
            && stale_stderr.to_ascii_lowercase().contains("stale")
            && stale_stderr.contains("generation"),
        "stale generation exit {:?}: {stale_stderr}",
        stale_generation.status.code()
    );
    ensure!(
        fs::read_to_string(stale_edit.join("config.json"))
            .map_err(|error| format!("read stale candidate: {error}"))?
            == candidate_before,
        "stale generation changed candidate edit content"
    );
    let stale_head = cli_output(
        ctx,
        &workspace,
        &commit_files_arguments(&stale_edit, 2, Some(&snapshot_one), "stale head"),
    )?;
    let stale_head_stderr = String::from_utf8_lossy(&stale_head.stderr).to_string();
    ensure!(
        stale_head.status.code() == Some(3)
            && stale_head_stderr.to_ascii_lowercase().contains("stale"),
        "stale head exit {:?}: {stale_head_stderr}",
        stale_head.status.code()
    );
    ensure!(
        fs::read_to_string(stale_edit.join("config.json"))
            .map_err(|error| format!("read stale candidate: {error}"))?
            == candidate_before,
        "stale head changed candidate edit content"
    );
    let status = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status, "/generation")? == 2
            && pointer_str(&status, "/branches/main")? == snapshot_two,
        "stale conflicts changed workspace status: {status}"
    );
    let edit_three = write_edit(
        &ctx.root,
        "e-stale-3",
        "{\"reply_format\":\"plain\",\"prefix\":\"stale-three: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let third = commit_files(
        ctx,
        &workspace,
        &edit_three,
        2,
        Some(&snapshot_two),
        "external third commit",
    )?;
    ensure!(
        pointer_u64(&third, "/current/generation")? == 3,
        "external commit did not reach generation 3: {third}"
    );
    tui.draft = "kept editing draft".to_owned();
    tui.editing = true;
    let report = tui.file_recovery();
    ensure!(
        report.outcome == FileRecoveryOutcome::Rejected,
        "stale TUI baseline outcome {:?}: {:?}",
        report.outcome,
        report.lines
    );
    ensure!(
        report
            .lines
            .iter()
            .any(|line| line.contains("workspace changed since the last panel refresh")),
        "stale TUI baseline did not explain drift: {:?}",
        report.lines
    );
    ensure!(
        tui.draft == "kept editing draft" && tui.editing,
        "stale TUI baseline did not preserve the draft"
    );
    let status_after = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status_after, "/generation")? == 3
            && pointer_str(&status_after, "/branches/main")? == pointer_str(&third, "/snapshot")?,
        "stale TUI recovery wrote state: {status_after}"
    );
    let baseline_after_third = workspace_baseline(ctx, &workspace)?;
    let conflict_draft = "{\"reply_format\":\"plain\",\"prefix\":\"kept-draft: \"}".to_owned();
    tui.draft = conflict_draft.clone();
    tui.editing = true;
    let save_error = match tui.commit_synthetic() {
        Ok(()) => {
            return Err(ScenarioError::Failed(
                "stale TUI save unexpectedly committed".into(),
            ))
        }
        Err(error) => format!("{error:#}"),
    };
    ensure!(
        save_error.to_ascii_lowercase().contains("stale") && save_error.contains("generation"),
        "stale TUI save error did not show the conflict: {save_error}"
    );
    ensure!(
        tui.draft == conflict_draft && tui.editing && tui.last_save_receipt.is_none(),
        "stale TUI save did not preserve draft/editing or keep receipt empty"
    );
    assert_workspace_unchanged(ctx, &workspace, &baseline_after_third, "stale TUI save")?;
    tui.refresh()?;
    ensure!(
        tui.generation == baseline_after_third.generation
            && tui.draft == conflict_draft
            && tui.editing,
        "TUI refresh after conflict lost draft or baseline: gen {} editing {}",
        tui.generation,
        tui.editing
    );
    tui.commit_synthetic()?;
    let receipt = tui
        .last_save_receipt
        .as_ref()
        .ok_or_else(|| ScenarioError::Failed("retry save omitted receipt".into()))?;
    ensure!(
        receipt.generation == baseline_after_third.generation + 1
            && receipt.snapshot != snapshot_two
            && !receipt.event.is_empty()
            && !receipt.request_id.is_empty(),
        "retry save after conflict receipt unexpected: {:?}",
        receipt
    );
    let status_final = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status_final, "/generation")? == receipt.generation
            && pointer_str(&status_final, "/active")? == receipt.snapshot
            && pointer_str(&status_final, "/branches/main")? == receipt.snapshot
            && pointer_str(&status_final, "/last_event")? == receipt.event
            && status_final["pending_request"].is_null(),
        "retry save after conflict did not update workspace: {status_final}"
    );
    let history_after = cli_json(ctx, &workspace, &["history".to_owned()])?;
    let events = history_after
        .as_array()
        .ok_or_else(|| ScenarioError::Failed("conflict history is not an array".into()))?;
    ensure!(
        events.len() == baseline_after_third.history_len + 1
            && events.last().and_then(|event| event["event"].as_str())
                == Some(receipt.event.as_str()),
        "retry save after conflict did not append exactly one event: {history_after}"
    );
    kernel.stop();
    Ok("stale generation/head exited 3 with edits preserved; TUI baseline drift and stale save rejected before write, kept the draft, and committed once after refresh".to_owned())
}

fn scenario_input_integrity_refusal(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-invalid");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "invalid")?;
    let edit_one = write_edit(
        &ctx.root,
        "e-invalid-1",
        "{\"reply_format\":\"plain\",\"prefix\":\"invalid-one: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let first = commit_files(ctx, &workspace, &edit_one, 0, None, "integrity base commit")?;
    let snapshot_one = pointer_str(&first, "/snapshot")?.to_owned();
    let bad_pair = write_edit(
        &ctx.root,
        "e-invalid-pair",
        "{\"reply_format\":\"json\",\"prefix\":\"bad: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"plain\"}\n",
    )?;
    let bad_output = cli_output(
        ctx,
        &workspace,
        &[
            "commit".to_owned(),
            "--config".to_owned(),
            bad_pair.join("config.json").display().to_string(),
            "--tool".to_owned(),
            bad_pair.join("tool.json").display().to_string(),
            "--branch".to_owned(),
            "main".to_owned(),
            "--expect-generation".to_owned(),
            "1".to_owned(),
            "--expect-head".to_owned(),
            snapshot_one.clone(),
            "--activate".to_owned(),
        ],
    )?;
    let bad_stderr = String::from_utf8_lossy(&bad_output.stderr).to_string();
    ensure!(
        bad_output.status.code() == Some(2) && bad_stderr.contains("incompatible"),
        "invalid echo commit exit {:?}: {bad_stderr}",
        bad_output.status.code()
    );
    let bad_root = ctx.root.join("e-invalid-path");
    fs::create_dir_all(&bad_root).map_err(|error| format!("create bad root: {error}"))?;
    fs::write(
        bad_root.join("config.json"),
        "{\"reply_format\":\"plain\"}\n",
    )
    .map_err(|error| format!("write bad config: {error}"))?;
    fs::write(
        bad_root.join("tool.json"),
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )
    .map_err(|error| format!("write bad tool: {error}"))?;
    fs::write(bad_root.join("manifest.json"), "[\"../escape.txt\"]\n")
        .map_err(|error| format!("write bad manifest: {error}"))?;
    let bad_path = cli_output(
        ctx,
        &workspace,
        &commit_files_arguments(&bad_root, 1, Some(&snapshot_one), "invalid path"),
    )?;
    let bad_path_stderr = String::from_utf8_lossy(&bad_path.stderr).to_string();
    ensure!(
        bad_path.status.code() == Some(2) && bad_path_stderr.contains("invalid managed path"),
        "invalid path exit {:?}: {bad_path_stderr}",
        bad_path.status.code()
    );
    let status = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status, "/generation")? == 1
            && pointer_str(&status, "/branches/main")? == snapshot_one,
        "invalid inputs changed workspace state: {status}"
    );
    kernel.stop();
    Ok("incompatible echo commit and traversal manifest refused with exit 2 without changing generation".to_owned())
}

fn scenario_state_permission_refusal(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-perm-state");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "perm-state")?;
    let tool = "{\"tool\":\"echo\",\"output_format\":\"config\"}\n";
    let edit_one = write_edit(
        &ctx.root,
        "e-perm-1",
        "{\"reply_format\":\"plain\",\"prefix\":\"perm-one: \"}\n",
        tool,
    )?;
    let first = commit_files(
        ctx,
        &workspace,
        &edit_one,
        0,
        None,
        "permission base commit",
    )?;
    let snapshot_one = pointer_str(&first, "/snapshot")?.to_owned();
    let baseline = workspace_baseline(ctx, &workspace)?;
    let mut tui = connect_tui(ctx, &workspace)?;
    let state_dir = workspace.join("state");
    let lock_path = workspace.join("broker.lock");

    // Read-only kernel state directory: TUI save and CLI commit are refused
    // before any state mutation and the TUI draft remains editable.
    set_mode(&state_dir, 0o500)?;
    let draft = "{\"reply_format\":\"plain\",\"prefix\":\"perm-draft: \"}".to_owned();
    tui.draft = draft.clone();
    tui.editing = true;
    let save_error = match tui.commit_synthetic() {
        Ok(()) => {
            return Err(ScenarioError::Failed(
                "TUI save succeeded with a read-only state directory".into(),
            ))
        }
        Err(error) => format!("{error:#}"),
    };
    ensure!(
        save_error.contains("permission_denied") && save_error.contains("Permission denied"),
        "read-only state TUI save error did not explain permission refusal: {save_error}"
    );
    ensure!(
        tui.draft == draft && tui.editing && tui.last_save_receipt.is_none(),
        "read-only state TUI save did not preserve draft/editing or clear receipt"
    );
    let blocked_state_edit = write_edit(
        &ctx.root,
        "e-perm-blocked-state",
        "{\"reply_format\":\"plain\",\"prefix\":\"perm-blocked-state: \"}\n",
        tool,
    )?;
    let blocked_state_before = fs::read_to_string(blocked_state_edit.join("config.json"))
        .map_err(|error| format!("read blocked candidate: {error}"))?;
    let blocked_state = cli_output(
        ctx,
        &workspace,
        &commit_files_arguments(
            &blocked_state_edit,
            1,
            Some(&snapshot_one),
            "blocked by read-only state",
        ),
    )?;
    let blocked_state_stderr = String::from_utf8_lossy(&blocked_state.stderr).to_string();
    ensure!(
        blocked_state.status.code() == Some(1)
            && blocked_state_stderr.contains("permission_denied")
            && blocked_state_stderr.contains("Permission denied"),
        "read-only state commit exit {:?}: {blocked_state_stderr}",
        blocked_state.status.code()
    );
    ensure!(
        fs::read_to_string(blocked_state_edit.join("config.json"))
            .map_err(|error| format!("read blocked candidate: {error}"))?
            == blocked_state_before,
        "read-only state refusal changed candidate edit content"
    );
    set_mode(&state_dir, 0o700)?;
    assert_workspace_unchanged(ctx, &workspace, &baseline, "read-only state")?;

    // Read-only workspace directory: broker persistence fails with EACCES and
    // leaves committed state unchanged.
    set_mode(&workspace, 0o500)?;
    let blocked_dir_edit = write_edit(
        &ctx.root,
        "e-perm-blocked-dir",
        "{\"reply_format\":\"plain\",\"prefix\":\"perm-blocked-dir: \"}\n",
        tool,
    )?;
    let blocked_dir_before = fs::read_to_string(blocked_dir_edit.join("config.json"))
        .map_err(|error| format!("read blocked candidate: {error}"))?;
    let blocked_dir = cli_output(
        ctx,
        &workspace,
        &commit_files_arguments(
            &blocked_dir_edit,
            1,
            Some(&snapshot_one),
            "blocked by read-only workspace",
        ),
    )?;
    let blocked_dir_stderr = String::from_utf8_lossy(&blocked_dir.stderr).to_string();
    ensure!(
        blocked_dir.status.code() == Some(1)
            && blocked_dir_stderr.contains("Permission denied")
            && blocked_dir_stderr.contains(".broker.json.tmp-"),
        "read-only workspace commit exit {:?}: {blocked_dir_stderr}",
        blocked_dir.status.code()
    );
    ensure!(
        fs::read_to_string(blocked_dir_edit.join("config.json"))
            .map_err(|error| format!("read blocked candidate: {error}"))?
            == blocked_dir_before,
        "read-only workspace refusal changed candidate edit content"
    );
    set_mode(&workspace, 0o700)?;
    assert_workspace_unchanged(ctx, &workspace, &baseline, "read-only workspace")?;

    // Unreadable broker lock: even read-only commands fail explicitly.
    set_mode(&lock_path, 0o400)?;
    let lock_status = cli_output(ctx, &workspace, &["status".to_owned()])?;
    let lock_stderr = String::from_utf8_lossy(&lock_status.stderr).to_string();
    ensure!(
        lock_status.status.code() == Some(1)
            && lock_stderr.contains("Permission denied")
            && lock_stderr.contains("broker.lock"),
        "unreadable broker lock status exit {:?}: {lock_stderr}",
        lock_status.status.code()
    );
    let connect_error = match connect_tui(ctx, &workspace) {
        Ok(_) => {
            return Err(ScenarioError::Failed(
                "TUI connect accepted an unreadable broker lock".into(),
            ))
        }
        Err(error) => error,
    };
    ensure!(
        connect_error.contains("Permission denied") && connect_error.contains("broker.lock"),
        "TUI connect error for unreadable broker lock unexpected: {connect_error}"
    );
    set_mode(&lock_path, 0o600)?;
    tui.refresh()?;
    ensure!(
        tui.generation == baseline.generation
            && tui.main_head.as_deref() == Some(baseline.main_head.as_str())
            && tui.draft == draft,
        "TUI state changed after permission refusals: gen {} main {:?}",
        tui.generation,
        tui.main_head
    );
    assert_workspace_unchanged(ctx, &workspace, &baseline, "permission refusal cleanup")?;
    kernel.stop();
    Ok("read-only state, read-only workspace, and unreadable broker lock refused with EACCES; draft and committed state unchanged".to_owned())
}

fn scenario_export_permission_refusal(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-perm-export");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "perm-export")?;
    let tool = "{\"tool\":\"echo\",\"output_format\":\"config\"}\n";
    let edit_one = write_edit(
        &ctx.root,
        "e-perm-export-1",
        "{\"reply_format\":\"plain\",\"prefix\":\"perm-export-one: \"}\n",
        tool,
    )?;
    let first = commit_files(
        ctx,
        &workspace,
        &edit_one,
        0,
        None,
        "export permission first commit",
    )?;
    let snapshot_one = pointer_str(&first, "/snapshot")?.to_owned();
    let edit_two = write_edit(
        &ctx.root,
        "e-perm-export-2",
        "{\"reply_format\":\"plain\",\"prefix\":\"perm-export-two: \"}\n",
        tool,
    )?;
    let second = commit_files(
        ctx,
        &workspace,
        &edit_two,
        1,
        Some(&snapshot_one),
        "export permission second commit",
    )?;
    let snapshot_two = pointer_str(&second, "/snapshot")?.to_owned();
    let baseline = workspace_baseline(ctx, &workspace)?;
    let mut tui = connect_tui(ctx, &workspace)?;

    // Direct CLI export refuses a non-private destination and creates nothing.
    let ro_parent = ctx.root.join("perm-export-ro");
    fs::create_dir(&ro_parent)
        .map_err(|error| format!("create {}: {error}", ro_parent.display()))?;
    set_mode(&ro_parent, 0o500)?;
    let export = cli_output(
        ctx,
        &workspace,
        &[
            "export".to_owned(),
            snapshot_two.clone(),
            "--into".to_owned(),
            ro_parent.display().to_string(),
        ],
    )?;
    let export_stderr = String::from_utf8_lossy(&export.stderr).to_string();
    ensure!(
        export.status.code() == Some(2)
            && export_stderr.contains("export parent must be a private directory with mode 0700"),
        "read-only export parent exit {:?}: {export_stderr}",
        export.status.code()
    );
    ensure!(
        fs::read_dir(&ro_parent)
            .map_err(|error| format!("read {}: {error}", ro_parent.display()))?
            .count()
            == 0,
        "refused export left files in {}",
        ro_parent.display()
    );
    set_mode(&ro_parent, 0o700)?;
    assert_workspace_unchanged(ctx, &workspace, &baseline, "refused CLI export")?;

    // TUI private export fails with EACCES when its temporary parent root is
    // read-only; diff, reader, and recovery all refuse without writing.
    let ro_tmp = ctx.root.join("perm-export-tmp");
    fs::create_dir(&ro_tmp).map_err(|error| format!("create {}: {error}", ro_tmp.display()))?;
    set_mode(&ro_tmp, 0o500)?;
    tui.pin_reader()?;
    ensure!(
        tui.pinned_reader.as_deref() == Some(snapshot_two.as_str()),
        "reader pin did not record active snapshot"
    );
    {
        let _guard = TempDirOverride::install(&ro_tmp);
        let diff = tui.load_diff();
        match diff.status {
            LiveDiffStatus::Error(detail) => ensure!(
                detail.contains("prepare private export")
                    && detail.to_ascii_lowercase().contains("permission denied"),
                "TUI diff did not report export EACCES: {detail}"
            ),
            other => {
                return Err(ScenarioError::Failed(format!(
                    "TUI diff with read-only temp root returned {other:?}"
                )))
            }
        }
        ensure!(
            diff.cleanup.is_none(),
            "failed diff export reported cleanup: {:?}",
            diff.cleanup
        );
        let read_error = match tui.read_pinned() {
            Ok(()) => {
                return Err(ScenarioError::Failed(
                    "TUI reader export succeeded with read-only temp root".into(),
                ))
            }
            Err(error) => format!("{error:#}"),
        };
        ensure!(
            read_error
                .to_ascii_lowercase()
                .contains("permission denied"),
            "TUI reader export error did not report permission refusal: {read_error}"
        );
        ensure!(
            tui.reader_parent.is_none()
                && tui.reader_snapshot.is_none()
                && tui.reader_files.is_empty(),
            "failed TUI reader export left reader state: parent {:?} snapshot {:?}",
            tui.reader_parent,
            tui.reader_snapshot
        );
        let report = tui.file_recovery();
        ensure!(
            report.outcome == FileRecoveryOutcome::Rejected
                && report.request_id.is_none()
                && report
                    .lines
                    .iter()
                    .any(|line| line == "stage prepare export")
                && report
                    .lines
                    .iter()
                    .any(|line| line.to_ascii_lowercase().contains("permission denied")),
            "TUI recovery with read-only temp root unexpected: {:?} {:?}",
            report.outcome,
            report.lines
        );
    }
    set_mode(&ro_tmp, 0o700)?;
    assert_workspace_unchanged(ctx, &workspace, &baseline, "refused TUI exports")?;

    // Once the temporary root is writable again, reader and diff exports work
    // and clean up without changing workspace state.
    tui.read_pinned()?;
    ensure!(
        tui.reader_snapshot.as_deref() == Some(snapshot_two.as_str())
            && tui.reader_preview.contains("perm-export-two"),
        "TUI reader did not recover after permission restore: snapshot {:?} preview {:?}",
        tui.reader_snapshot,
        tui.reader_preview
    );
    let diff = tui.load_diff();
    ensure!(
        diff.cleanup.as_deref() == Some("private export removed")
            && tui.retired_reader_parents.is_empty(),
        "successful TUI diff export cleanup unexpected: {:?} retired {:?}",
        diff.cleanup,
        tui.retired_reader_parents
    );
    match diff.status {
        LiveDiffStatus::Ready(diff) => ensure!(
            diff.parent == snapshot_one
                && diff.active == snapshot_two
                && diff.files.len() == 1
                && diff.files[0].path == "config.json"
                && diff.hunk_count() >= 1,
            "TUI diff after permission restore unexpected: {diff:?}"
        ),
        other => {
            return Err(ScenarioError::Failed(format!(
                "TUI diff after permission restore returned {other:?}"
            )))
        }
    }
    assert_workspace_unchanged(
        ctx,
        &workspace,
        &baseline,
        "successful read-only TUI exports",
    )?;
    kernel.stop();
    Ok("CLI export to non-private parent and TUI exports under read-only temp root refused clearly; read/diff recovered without mutating workspace".to_owned())
}

fn scenario_audit_digest_fallback(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-audit-digest");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "audit-digest")?;
    let tool = "{\"tool\":\"echo\",\"output_format\":\"config\"}\n";
    let edit = write_edit(
        &ctx.root,
        "e-audit-digest",
        "{\"reply_format\":\"plain\",\"prefix\":\"audit-digest: \"}\n",
        tool,
    )?;
    let first = commit_files(
        ctx,
        &workspace,
        &edit,
        0,
        None,
        "digest fallback base commit",
    )?;
    let event = pointer_str(&first, "/event")?.to_owned();
    let snapshot = pointer_str(&first, "/snapshot")?.to_owned();
    let baseline = workspace_baseline(ctx, &workspace)?;
    let pending = cli_json(ctx, &workspace, &["audit".to_owned(), event.clone()])?;
    ensure!(
        pointer_str(&pending, "/digest_status")? == "pending"
            && pending["digests"].as_array().map(Vec::len) == Some(0)
            && pointer_str(&pending, "/evidence/reason/text")? == "digest fallback base commit"
            && pending["projection"]["after"]["files"]["config.json"]["sha256"].is_string(),
        "pending audit did not keep raw evidence readable: {pending}"
    );
    let mut tui = connect_tui(ctx, &workspace)?;
    tui.audit_last()?;
    ensure!(
        tui.detail.iter().any(|line| line == "digest pending")
            && tui
                .detail
                .iter()
                .any(|line| line == "reason digest fallback base commit")
            && tui
                .detail
                .iter()
                .any(|line| line.starts_with("after file config.json sha256:")),
        "TUI pending audit did not show fallback evidence: {:?}",
        tui.detail
    );

    let bad_model = ctx.root.join("not-a-model.bin");
    fs::write(&bad_model, b"not a gguf model")
        .map_err(|error| format!("write bad model: {error}"))?;
    let failed = cli_output(
        ctx,
        &workspace,
        &[
            "digest".to_owned(),
            event.clone(),
            "--model".to_owned(),
            bad_model.display().to_string(),
            "--model-id".to_owned(),
            "bad-model".to_owned(),
        ],
    )?;
    let failed_stderr = String::from_utf8_lossy(&failed.stderr).to_string();
    ensure!(
        failed.status.code() == Some(2) && failed_stderr.contains("GGUF"),
        "failed digest exit {:?}: {failed_stderr}",
        failed.status.code()
    );
    let failed_audit = cli_json(ctx, &workspace, &["audit".to_owned(), event.clone()])?;
    ensure!(
        pointer_str(&failed_audit, "/digest_status")? == "pending"
            && failed_audit["digests"].as_array().map(Vec::len) == Some(0)
            && pointer_str(&failed_audit, "/evidence/reason/text")?
                == "digest fallback base commit",
        "failed digest did not leave pending audit readable: {failed_audit}"
    );
    assert_workspace_unchanged(ctx, &workspace, &baseline, "failed digest worker")?;
    tui.audit_last()?;
    ensure!(
        tui.detail.iter().any(|line| line == "digest pending")
            && tui
                .detail
                .iter()
                .any(|line| line == "reason digest fallback base commit"),
        "TUI audit after failed digest did not stay pending: {:?}",
        tui.detail
    );

    let digest = cli_json(ctx, &workspace, &["digest".to_owned(), event.clone()])?;
    ensure!(
        pointer_str(&digest, "/digest/generator")? == "deterministic"
            && pointer_str(&digest, "/digest/model")? == "none"
            && pointer_str(&digest, "/digest/inputs/0")? == event
            && pointer_u64(&digest, "/current/generation")? == baseline.generation + 1,
        "deterministic digest response unexpected: {digest}"
    );
    let available = cli_json(ctx, &workspace, &["audit".to_owned(), event.clone()])?;
    let digests = available["digests"]
        .as_array()
        .ok_or_else(|| ScenarioError::Failed("available audit omitted digests array".into()))?;
    ensure!(
        pointer_str(&available, "/digest_status")? == "available"
            && digests.len() == 1
            && pointer_str(&digests[0], "/generator")? == "deterministic"
            && digests[0]["inputs"][0].as_str() == Some(event.as_str())
            && pointer_str(&available, "/evidence/reason/text")? == "digest fallback base commit"
            && available["projection"]["after"]["files"]["config.json"]["sha256"].is_string(),
        "available audit lost raw evidence or digest detail: {available}"
    );
    let status = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status, "/generation")? == baseline.generation + 1
            && pointer_str(&status, "/active")? == snapshot
            && pointer_str(&status, "/branches/main")? == snapshot
            && pointer_str(&status, "/last_event")? == event
            && status["pending_request"].is_null(),
        "digest publish changed pointers or event unexpectedly: {status}"
    );
    let history = cli_json(ctx, &workspace, &["history".to_owned()])?;
    ensure!(
        history.as_array().map(Vec::len) == Some(1),
        "digest publish unexpectedly added history event: {history}"
    );
    tui.refresh()?;
    tui.audit_last()?;
    ensure!(
        tui.generation == baseline.generation + 1
            && tui.detail.iter().any(|line| line == "digest available")
            && tui
                .detail
                .iter()
                .any(|line| line == "reason digest fallback base commit")
            && tui
                .detail
                .iter()
                .any(|line| line.starts_with("after file config.json sha256:")),
        "TUI audit did not show available digest with raw evidence: {:?}",
        tui.detail
    );
    kernel.stop();
    Ok(format!(
        "audit stayed readable as digest pending when unavailable/failed and showed deterministic digest available while keeping raw event evidence (generation {})",
        baseline.generation + 1
    ))
}

fn scenario_rollback_fixed_reads(ctx: &Ctx) -> ScenarioResult {
    let workspace = ctx.root.join("ws-rollback");
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "rollback")?;
    let edit_one = write_edit(
        &ctx.root,
        "e-rollback-1",
        "{\"reply_format\":\"plain\",\"prefix\":\"rollback-one: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let first = cli_json(
        ctx,
        &workspace,
        &[
            "commit".to_owned(),
            "--config".to_owned(),
            edit_one.join("config.json").display().to_string(),
            "--tool".to_owned(),
            edit_one.join("tool.json").display().to_string(),
            "--branch".to_owned(),
            "main".to_owned(),
            "--expect-generation".to_owned(),
            "0".to_owned(),
            "--activate".to_owned(),
        ],
    )?;
    let snapshot_one = pointer_str(&first, "/snapshot")?.to_owned();
    let pin_one_path = ctx.root.join("pin-rollback-one.json");
    let pin_one = cli_output(ctx, &workspace, &["pin".to_owned()])?;
    ensure!(pin_one.status.success(), "pin one failed");
    fs::write(&pin_one_path, &pin_one.stdout).map_err(|error| format!("write pin one: {error}"))?;
    let run_one = cli_json(
        ctx,
        &workspace,
        &[
            "run".to_owned(),
            "hello".to_owned(),
            "--pin".to_owned(),
            pin_one_path.display().to_string(),
        ],
    )?;
    ensure!(
        pointer_str(&run_one, "/output")? == "rollback-one: hello",
        "pin one run output {run_one}"
    );
    let edit_two = write_edit(
        &ctx.root,
        "e-rollback-2",
        "{\"reply_format\":\"plain\",\"prefix\":\"rollback-two: \"}\n",
        "{\"tool\":\"echo\",\"output_format\":\"config\"}\n",
    )?;
    let second = cli_json(
        ctx,
        &workspace,
        &[
            "commit".to_owned(),
            "--config".to_owned(),
            edit_two.join("config.json").display().to_string(),
            "--tool".to_owned(),
            edit_two.join("tool.json").display().to_string(),
            "--branch".to_owned(),
            "main".to_owned(),
            "--expect-generation".to_owned(),
            "1".to_owned(),
            "--expect-head".to_owned(),
            snapshot_one.clone(),
            "--activate".to_owned(),
        ],
    )?;
    let snapshot_two = pointer_str(&second, "/snapshot")?.to_owned();
    let pin_two_path = ctx.root.join("pin-rollback-two.json");
    let pin_two = cli_output(ctx, &workspace, &["pin".to_owned()])?;
    ensure!(pin_two.status.success(), "pin two failed");
    fs::write(&pin_two_path, &pin_two.stdout).map_err(|error| format!("write pin two: {error}"))?;
    let run_two = cli_json(
        ctx,
        &workspace,
        &[
            "run".to_owned(),
            "hello".to_owned(),
            "--pin".to_owned(),
            pin_two_path.display().to_string(),
        ],
    )?;
    ensure!(
        pointer_str(&run_two, "/output")? == "rollback-two: hello",
        "pin two run output {run_two}"
    );
    let rollback = cli_json(
        ctx,
        &workspace,
        &[
            "rollback".to_owned(),
            snapshot_one.clone(),
            "--expect-generation".to_owned(),
            "2".to_owned(),
        ],
    )?;
    ensure!(
        pointer_str(&rollback, "/snapshot")? == snapshot_one,
        "rollback result snapshot mismatch: {rollback}"
    );
    let status = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status, "/generation")? == 3
            && pointer_str(&status, "/active")? == snapshot_one
            && pointer_str(&status, "/branches/main")? == snapshot_two,
        "rollback changed branch head or active pointer incorrectly: {status}"
    );
    let pin_current_path = ctx.root.join("pin-rollback-current.json");
    let pin_current = cli_output(ctx, &workspace, &["pin".to_owned()])?;
    ensure!(
        pin_current.status.success(),
        "current pin after rollback failed"
    );
    fs::write(&pin_current_path, &pin_current.stdout)
        .map_err(|error| format!("write current pin: {error}"))?;
    let run_current = cli_json(
        ctx,
        &workspace,
        &[
            "run".to_owned(),
            "hello".to_owned(),
            "--pin".to_owned(),
            pin_current_path.display().to_string(),
        ],
    )?;
    ensure!(
        pointer_str(&run_current, "/output")? == "rollback-one: hello",
        "post-rollback current pin output {run_current}"
    );
    let run_old_two = cli_json(
        ctx,
        &workspace,
        &[
            "run".to_owned(),
            "hello".to_owned(),
            "--pin".to_owned(),
            pin_two_path.display().to_string(),
        ],
    )?;
    ensure!(
        pointer_str(&run_old_two, "/output")? == "rollback-two: hello",
        "old pin changed after rollback: {run_old_two}"
    );
    let tui = connect_tui(ctx, &workspace)?;
    ensure!(
        tui.generation == 3
            && tui.active_snapshot.as_deref() == Some(snapshot_one.as_str())
            && tui.main_head.as_deref() == Some(snapshot_two.as_str()),
        "TUI status after rollback unexpected: gen {} active {:?} main {:?}",
        tui.generation,
        tui.active_snapshot,
        tui.main_head
    );
    let history = cli_json(ctx, &workspace, &["history".to_owned()])?;
    let events = history
        .as_array()
        .ok_or_else(|| ScenarioError::Failed("rollback history is not an array".into()))?;
    ensure!(
        events.last().and_then(|event| event["action"].as_str()) == Some("rollback"),
        "last history event is not rollback: {history}"
    );
    kernel.stop();
    Ok("rollback moved active to snapshot one while old and new pins kept reading their committed trees".to_owned())
}

#[allow(clippy::too_many_arguments)]
fn trigger_faulted_pending(
    ctx: &Ctx,
    workspace_name: &str,
    marker_name: &str,
    pause_at: &str,
    config_one: &str,
    config_two: &str,
    tool: &str,
    reason: &str,
    fault_kernel: &Path,
) -> Result<(PathBuf, Output, String, VersionWorkspace), ScenarioError> {
    let workspace = ctx.root.join(workspace_name);
    init_workspace(ctx, &workspace, &ctx.kernel)?;
    let mut kernel = start_kernel(
        ctx,
        &workspace,
        &ctx.kernel,
        &[],
        &format!("{workspace_name}-init"),
    )?;
    let edit_one = write_edit(&ctx.root, &format!("{workspace_name}-e1"), config_one, tool)?;
    let first = commit_files(ctx, &workspace, &edit_one, 0, None, "pending base commit")?;
    let snapshot_one = pointer_str(&first, "/snapshot")?.to_owned();
    let tui = connect_tui(ctx, &workspace)?;
    kernel.stop();
    let marker = ctx.root.join(marker_name);
    let marker_text = marker
        .to_str()
        .ok_or_else(|| ScenarioError::Failed("marker path is not UTF-8".into()))?;
    let mut fault_kernel_process = start_kernel(
        ctx,
        &workspace,
        fault_kernel,
        &[
            ("MOLT_KERNEL_PAUSE_AT", pause_at),
            ("MOLT_KERNEL_PAUSE_MARKER", marker_text),
        ],
        &format!("{workspace_name}-fault"),
    )?;
    let edit_two = write_edit(&ctx.root, &format!("{workspace_name}-e2"), config_two, tool)?;
    let arguments = commit_files_arguments(&edit_two, 1, Some(&snapshot_one), reason);
    let command = cli_command(ctx, &workspace, &arguments);
    let (output, request_id) = run_faulted_commit(
        command,
        &workspace,
        &marker,
        &mut fault_kernel_process,
        workspace_name,
    )?;
    Ok((workspace, output, request_id, tui))
}

fn scenario_unknown_pending_precommit(ctx: &Ctx) -> ScenarioResult {
    let fault_kernel = match ctx.fault_kernel.as_deref() {
        Some(path) => path,
        None => {
            return Err(ScenarioError::Blocked(
                "fault-injection kernel not provided (set MOLT_FAULT_KERNEL_BIN)".into(),
            ))
        }
    };
    let tool = "{\"tool\":\"echo\",\"output_format\":\"config\"}\n";
    let (workspace, output, request_id, tui) = trigger_faulted_pending(
        ctx,
        "ws-pre",
        "marker-pre",
        "journal.persisted",
        "{\"reply_format\":\"plain\",\"prefix\":\"pending-pre-one: \"}\n",
        "{\"reply_format\":\"plain\",\"prefix\":\"pending-pre-two: \"}\n",
        tool,
        "precommit disconnect",
        fault_kernel,
    )?;
    let stderr = String::from_utf8_lossy(&output.stderr).to_string();
    ensure!(
        output.status.code() == Some(4) && stderr.contains("needs recovery"),
        "faulted commit exit {:?}: {stderr}",
        output.status.code()
    );
    ensure!(
        stderr.contains(&request_id),
        "faulted commit stderr omitted request ID {request_id}: {stderr}"
    );
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "pre-restart")?;
    let status = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status, "/generation")? == 1
            && pointer_str(&status, "/pending_request")? == request_id,
        "precommit restart status unexpected: {status}"
    );
    let request_status = cli_json(
        ctx,
        &workspace,
        &["request-status".to_owned(), request_id.clone()],
    )?;
    ensure!(
        pointer_str(&request_status, "/status")? == "not_found"
            && request_status["retry_with_same_request_id"].as_bool() == Some(true),
        "precommit request-status unexpected: {request_status}"
    );
    let blocked_edit = write_edit(
        &ctx.root,
        "ws-pre-e3",
        "{\"reply_format\":\"plain\",\"prefix\":\"pending-pre-three: \"}\n",
        tool,
    )?;
    let blocked = cli_output(
        ctx,
        &workspace,
        &commit_files_arguments(&blocked_edit, 1, None, "blocked while pending"),
    )?;
    let blocked_stderr = String::from_utf8_lossy(&blocked.stderr).to_string();
    ensure!(
        blocked.status.code() == Some(4)
            && blocked_stderr.contains("pending request")
            && blocked_stderr.contains(&request_id),
        "pending rejection exit {:?}: {blocked_stderr}",
        blocked.status.code()
    );
    ensure!(
        fs::read_to_string(blocked_edit.join("config.json"))
            .map_err(|error| format!("read blocked edit: {error}"))?
            .contains("pending-pre-three"),
        "pending rejection changed candidate edit"
    );
    let status_after_block = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status_after_block, "/generation")? == 1
            && pointer_str(&status_after_block, "/pending_request")? == request_id,
        "pending rejection changed workspace: {status_after_block}"
    );
    let mut blocked = live_app(tui);
    press(&mut blocked, 'z');
    ensure!(
        screen(&blocked).contains("u recover same request"),
        "missing pending guidance"
    );
    let mut tui = blocked.version_workspace.take().unwrap();
    let report = tui.file_recovery();
    ensure!(
        report.outcome == FileRecoveryOutcome::Rejected
            && report
                .lines
                .iter()
                .any(|line| line.contains("another request is pending")),
        "TUI recovery during pending unexpected: {:?} {:?}",
        report.outcome,
        report.lines
    );
    tui.recover()?;
    tui.refresh()?;
    ensure!(
        tui.generation == 2 && tui.pending_request.is_none(),
        "TUI recover did not resolve pending state: gen {} pending {:?}",
        tui.generation,
        tui.pending_request
    );
    let status_recovered = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status_recovered, "/generation")? == 2
            && status_recovered["pending_request"].is_null(),
        "precommit recovery status unexpected: {status_recovered}"
    );
    let committed_id = cli_json(
        ctx,
        &workspace,
        &["request-status".to_owned(), request_id.clone()],
    )?;
    ensure!(
        pointer_str(&committed_id, "/status")? == "committed"
            && pointer_u64(&committed_id, "/result/generation")? == 2,
        "precommit request did not commit with original ID: {committed_id}"
    );
    let event = pointer_str(&status_recovered, "/last_event")?.to_owned();
    let audit = cli_json(ctx, &workspace, &["audit".to_owned(), event])?;
    ensure!(
        pointer_str(&audit, "/evidence/reason/text")? == "precommit disconnect",
        "precommit recovery did not apply original intent: {audit}"
    );
    let repeat = cli_json(ctx, &workspace, &["recover".to_owned()])?;
    ensure!(
        pointer_u64(&repeat, "/generation")? == 2,
        "repeat precommit recover changed generation: {repeat}"
    );
    let status_final = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status_final, "/generation")? == 2
            && status_final["pending_request"].is_null(),
        "repeat precommit recover changed status: {status_final}"
    );
    let tui = connect_tui(ctx, &workspace)?;
    ensure!(
        tui.generation == 2 && tui.pending_request.is_none(),
        "TUI connect after precommit recovery unexpected: gen {} pending {:?}",
        tui.generation,
        tui.pending_request
    );
    kernel.stop();
    Ok(format!(
        "precommit disconnect kept pending request {}; CLI refused a new commit; recover committed generation 2 once",
        request_id
    ))
}

fn scenario_unknown_pending_postcommit(ctx: &Ctx) -> ScenarioResult {
    let fault_kernel = match ctx.fault_kernel.as_deref() {
        Some(path) => path,
        None => {
            return Err(ScenarioError::Blocked(
                "fault-injection kernel not provided (set MOLT_FAULT_KERNEL_BIN)".into(),
            ))
        }
    };
    let tool = "{\"tool\":\"echo\",\"output_format\":\"config\"}\n";
    let (workspace, output, request_id, _tui) = trigger_faulted_pending(
        ctx,
        "ws-post",
        "marker-post",
        "head.renamed",
        "{\"reply_format\":\"plain\",\"prefix\":\"pending-post-one: \"}\n",
        "{\"reply_format\":\"plain\",\"prefix\":\"pending-post-two: \"}\n",
        tool,
        "postcommit response loss",
        fault_kernel,
    )?;
    let stderr = String::from_utf8_lossy(&output.stderr).to_string();
    ensure!(
        output.status.code() == Some(4) && stderr.contains("needs recovery"),
        "faulted commit exit {:?}: {stderr}",
        output.status.code()
    );
    ensure!(
        stderr.contains(&request_id),
        "faulted commit stderr omitted request ID {request_id}: {stderr}"
    );
    let mut kernel = start_kernel(ctx, &workspace, &ctx.kernel, &[], "post-restart")?;
    let status = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status, "/generation")? == 2
            && pointer_str(&status, "/pending_request")? == request_id,
        "postcommit restart status unexpected: {status}"
    );
    let committed = cli_json(
        ctx,
        &workspace,
        &["request-status".to_owned(), request_id.clone()],
    )?;
    ensure!(
        pointer_str(&committed, "/status")? == "committed"
            && pointer_u64(&committed, "/result/generation")? == 2,
        "postcommit request was not already committed: {committed}"
    );
    let main_head = pointer_str(&status, "/branches/main")?.to_owned();
    // TUI connect runs the broker `recover` path before `status`; for a
    // committed kernel result it only completes the broker receipt.
    let tui = connect_tui(ctx, &workspace)?;
    ensure!(
        tui.generation == 2 && tui.pending_request.is_none(),
        "TUI connect after postcommit recovery unexpected: gen {} pending {:?}",
        tui.generation,
        tui.pending_request
    );
    let status_recovered = cli_json(ctx, &workspace, &["status".to_owned()])?;
    ensure!(
        pointer_u64(&status_recovered, "/generation")? == 2
            && status_recovered["pending_request"].is_null()
            && pointer_str(&status_recovered, "/branches/main")? == main_head,
        "postcommit recovery status unexpected: {status_recovered}"
    );
    let event = pointer_str(&status_recovered, "/last_event")?.to_owned();
    let audit = cli_json(ctx, &workspace, &["audit".to_owned(), event])?;
    ensure!(
        pointer_str(&audit, "/evidence/reason/text")? == "postcommit response loss",
        "postcommit recovery evidence unexpected: {audit}"
    );
    let repeat = cli_json(ctx, &workspace, &["recover".to_owned()])?;
    ensure!(
        pointer_u64(&repeat, "/generation")? == 2,
        "repeat postcommit recover changed generation: {repeat}"
    );
    kernel.stop();
    Ok(format!(
        "postcommit lost response recovered committed request {} at generation 2 without an extra generation",
        request_id
    ))
}

#[test]
#[ignore = "requires real molt CLI and fault-injection kernel; run scripts/tui_acceptance.py"]
#[allow(clippy::type_complexity)]
fn tui_version_acceptance_matrix() {
    let ctx = match Ctx::from_env() {
        Ok(ctx) => ctx,
        Err(error) => {
            println!("BLOCKED environment: {error}");
            panic!("TUI acceptance prerequisites missing: {error}");
        }
    };
    let scenarios: Vec<(&str, fn(&Ctx) -> ScenarioResult)> = vec![
        (
            "first_connect_status_handshake",
            scenario_first_connect_status_handshake,
        ),
        (
            "state_id_mismatch_rejected",
            scenario_state_id_mismatch_rejected,
        ),
        ("commit_files_tui_save", scenario_commit_files_tui_save),
        ("fixed_reader", scenario_fixed_reader),
        ("file_recovery", scenario_file_recovery),
        ("history_audit", scenario_history_audit),
        ("conflict_stale", scenario_conflict_stale),
        ("input_integrity_refusal", scenario_input_integrity_refusal),
        (
            "state_permission_refusal",
            scenario_state_permission_refusal,
        ),
        (
            "export_permission_refusal",
            scenario_export_permission_refusal,
        ),
        ("audit_digest_fallback", scenario_audit_digest_fallback),
        ("rollback_fixed_reads", scenario_rollback_fixed_reads),
        (
            "unknown_pending_precommit",
            scenario_unknown_pending_precommit,
        ),
        (
            "unknown_pending_postcommit",
            scenario_unknown_pending_postcommit,
        ),
    ];
    let mut passed = 0usize;
    let mut failed = 0usize;
    let mut blocked = 0usize;
    for (name, scenario) in scenarios {
        match scenario(&ctx) {
            Ok(detail) => {
                passed += 1;
                println!("PASS {name}: {detail}");
            }
            Err(ScenarioError::Failed(detail)) => {
                failed += 1;
                println!("FAIL {name}: {detail}");
            }
            Err(ScenarioError::Blocked(reason)) => {
                blocked += 1;
                println!("BLOCKED {name}: {reason}");
            }
        }
    }
    println!("SUMMARY pass={passed} fail={failed} blocked={blocked}");
    if failed > 0 || blocked > 0 {
        panic!("TUI acceptance matrix has {failed} failed and {blocked} blocked scenarios");
    }
}
