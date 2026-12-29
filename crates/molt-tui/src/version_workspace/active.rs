use super::*;

#[derive(Debug)]
pub(crate) struct ActiveChoice {
    baseline: WorkspaceStatus,
    action: &'static str,
    targets: Vec<(String, String)>,
    index: usize,
}

impl ActiveChoice {
    pub fn step(&mut self, delta: isize) {
        self.index = self
            .index
            .saturating_add_signed(delta)
            .min(self.targets.len() - 1);
    }

    pub fn lines(&self) -> Vec<String> {
        let (label, target) = &self.targets[self.index];
        vec![
            format!(
                "Confirm {} · g{} · {}/{}",
                self.action,
                self.baseline.generation,
                self.index + 1,
                self.targets.len()
            ),
            "j/k choose · y confirm · Esc/n cancel".into(),
            format!("from {}", display_optional(self.baseline.active.as_deref())),
            label.clone(),
            format!("to {target}"),
            "Changes active only · branch heads and pinned readers stay fixed".into(),
        ]
    }
}

fn idle_status(raw: &Value) -> Result<WorkspaceStatus> {
    let status = WorkspaceStatus::parse(raw)?;
    if raw.get("pending_request") != Some(&Value::Null) {
        bail!("pending or unknown · u recover same request before writing");
    }
    Ok(status)
}

impl VersionWorkspace {
    pub(crate) fn active_choice(&self, switch: bool) -> Result<ActiveChoice> {
        let raw = self.call(&["status"])?;
        let baseline = idle_status(&raw)?;
        if self.pending_request.is_some() {
            bail!("pending · u recover or r refresh first");
        }
        if baseline.baseline_mismatch(&self.baseline()).is_some() {
            bail!("stale workspace · r refresh and review");
        }
        let mut targets = Vec::new();
        if switch {
            for (branch, head) in raw["branches"].as_object().context("missing branches")? {
                targets.push((
                    branch.clone(),
                    head.as_str().context("invalid branch head")?.to_owned(),
                ));
            }
        } else if baseline.generation > 0 {
            let history = self.history_records()?;
            validate_history(&history, &baseline).map_err(anyhow::Error::msg)?;
            let mut seen = std::collections::BTreeSet::new();
            for event in history.into_iter().rev() {
                if let Some(id) = event.to {
                    if seen.insert(id.clone()) {
                        targets.push((
                            format!("history g{} {}", event.generation, event.action),
                            id,
                        ));
                    }
                }
            }
        }
        targets.retain(|(_, id)| Some(id) != baseline.active.as_ref());
        if targets.is_empty() {
            bail!(
                "no alternative {} available",
                if switch { "branch head" } else { "snapshot" }
            );
        }
        if targets
            .iter()
            .any(|(_, id)| !valid_sha256(&format!("sha256:{id}")))
        {
            bail!("invalid target snapshot");
        }
        Ok(ActiveChoice {
            baseline,
            action: if switch { "switch" } else { "rollback" },
            targets,
            index: 0,
        })
    }

    pub(crate) fn activate(&mut self, choice: ActiveChoice) -> Result<()> {
        let (label, target) = &choice.targets[choice.index];
        let raw = self.call(&["status"])?;
        let now = idle_status(&raw)?;
        let switch = choice.action == "switch";
        if now.baseline_mismatch(&choice.baseline).is_some()
            || (switch && raw["branches"][label] != *target)
        {
            bail!("stale target · r refresh and review");
        }
        let generation = now.generation.to_string();
        let mut args = vec![
            choice.action,
            if switch {
                label.as_str()
            } else {
                target.as_str()
            },
            "--expect-generation",
            &generation,
        ];
        if switch {
            args.extend(["--expect-head", target]);
        }
        let output = self
            .execute(&args)
            .context("CLI outcome unknown · r status / u recover before retry")?;
        let receipt = activation_receipt(&output, target, now.generation);
        let refreshed = self.refresh();
        let event = receipt?;
        refreshed.context("committed · refresh failed · r status before further writes")?;
        if self.last_event.as_ref() != Some(&event)
            || self.active_snapshot.as_ref() != Some(target)
            || self.pending_request.is_some()
        {
            bail!("committed but workspace changed · r status / u recover pending");
        }
        self.detail.insert(
            0,
            format!("{} committed · pinned reader unchanged", choice.action),
        );
        Ok(())
    }

    pub(crate) fn config_preview(&mut self) -> Result<String> {
        let status = idle_status(&self.call(&["status"])?)?;
        if status.state_id != self.state_id {
            bail!("workspace changed");
        }
        let id = status.active.as_deref().context("no active snapshot")?;
        let files =
            parse_managed_tree(&self.call(&["show", id])?, id).map_err(anyhow::Error::msg)?;
        let size = files.get("config.json").context("no config")?.size;
        if size > DIFF_PREVIEW_LIMIT_BYTES {
            bail!("config too large");
        }
        let parent = create_private_parent("config")?;
        let result = (|| -> Result<_> {
            require_outside_workspace(&parent, &self.workspace)?;
            let tree = export_diff_tree(self, &parent, id, &files)?;
            let bytes = read_diff_bytes(&tree.join("config.json"), size)?;
            let summary = config_summary(&bytes)?;
            if idle_status(&self.call(&["status"])?)? != status {
                bail!("workspace changed");
            }
            Ok(format!(
                "g{} {} · {summary}",
                status.generation,
                short_snapshot(id)
            ))
        })();
        if remove_reader_parent(&parent).is_err() {
            self.retired_reader_parents.push(parent);
            bail!("cleanup failed");
        }
        result
    }
}

fn activation_receipt(output: &Output, target: &str, generation: u64) -> Result<String> {
    match output.status.code() {
        Some(3) => bail!("conflict or busy · r refresh and review"),
        Some(2) => bail!("target rejected · r refresh and review"),
        Some(4) => bail!("pending · u recover same request before writing"),
        Some(0) => {
            if let Ok(value) = serde_json::from_slice::<Value>(&output.stdout) {
                if value["snapshot"] == target
                    && value["current"]["generation"].as_u64() == generation.checked_add(1)
                {
                    if let Some(event) = value["event"].as_str().filter(|s| valid_sha256(s)) {
                        return Ok(event.to_owned());
                    }
                }
            }
        }
        _ => {}
    }
    bail!("unknown · do not retry · r status / u recover same request")
}

// Never echo arbitrary keys, values, CLI diagnostics or parser errors to Settings.
fn config_summary(bytes: &[u8]) -> Result<String> {
    let value: Value = serde_json::from_slice(bytes)?;
    if !value.is_object() {
        bail!("expected object");
    }
    let format = match value["reply_format"].as_str() {
        Some("plain") => "plain",
        Some("json") => "json",
        _ => "unavailable",
    };
    Ok(format!("reply_format {format} · other fields redacted"))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_known_formats_are_visible() {
        assert_eq!(
            config_summary(
                br#"{"reply_format":"json","prefix":"secret","token":{"key":"secret"}}"#
            )
            .unwrap(),
            "reply_format json · other fields redacted"
        );
        assert!(!config_summary(br#"{"reply_format":"secret"}"#)
            .unwrap()
            .contains("secret"));
        assert!(config_summary(b"invalid").is_err());
    }
    #[cfg(unix)]
    #[test]
    fn ambiguous_receipt_never_reports_success() {
        use std::os::unix::process::ExitStatusExt;
        for (code, reason) in [
            (0, "unknown"),
            (1, "unknown"),
            (3, "conflict"),
            (4, "recover"),
        ] {
            let output = Output {
                status: std::process::ExitStatus::from_raw(code << 8),
                stdout: b"{}".to_vec(),
                stderr: vec![],
            };
            assert!(activation_receipt(&output, "target", 1)
                .unwrap_err()
                .to_string()
                .contains(reason));
        }
    }
}
