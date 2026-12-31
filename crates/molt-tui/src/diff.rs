//! Diff view: two mock files, three hunks, unified/split layouts, and the
//! restore confirmation modal.

use std::cell::Cell;

use crossterm::event::{KeyCode, KeyEvent};
use ratatui::{
    layout::{Constraint, Direction, Layout, Rect},
    style::Modifier,
    text::{Line, Span},
    widgets::{Block, Borders, Clear, Paragraph},
    Frame,
};
use unicode_width::UnicodeWidthStr;

use crate::app::{fit, spans_line, styled_line, App, StatusLevel};
use crate::mock::{DiffKind, DiffLine};
use crate::theme::Theme;
use crate::version_workspace::{
    DiffFileStatus, LiveDiff, LiveDiffFileBody, LiveDiffOutcome, LiveDiffStatus,
};

#[derive(Debug, Clone, Default)]
pub struct DiffState {
    pub current: usize,
    pub split: bool,
    pub restore: bool,
    pub live: Option<LiveDiffOutcome>,
    // None anchors the next frame at the selected hunk. Otherwise the
    // viewport can move independently, including across summary-only files.
    pub(crate) live_top: Cell<Option<usize>>,
    live_height: Cell<usize>,
}

impl App {
    pub(crate) fn handle_diff_key(&mut self, key: KeyEvent) -> bool {
        if self.mode == crate::DataMode::Live {
            return self.handle_live_diff_key(key);
        }
        if self.diff.restore {
            match key.code {
                KeyCode::Enter => {
                    self.diff.restore = false;
                    self.set_status(
                        StatusLevel::Success,
                        "restored working tree from checkpoint (mock)",
                    );
                }
                KeyCode::Esc => {
                    self.diff.restore = false;
                    self.set_status(StatusLevel::Info, "restore cancelled");
                }
                _ => {}
            }
            return true;
        }
        let count = self.mock.hunk_count();
        match key.code {
            KeyCode::Char('n') => {
                if count > 0 {
                    self.diff.current = (self.diff.current + 1) % count;
                    self.announce_hunk();
                }
                true
            }
            KeyCode::Char('N') => {
                if count > 0 {
                    self.diff.current = (self.diff.current + count - 1) % count;
                    self.announce_hunk();
                }
                true
            }
            KeyCode::Char('s') => {
                let width = self.viewport.get().0;
                if width < 120 {
                    self.set_status(
                        StatusLevel::Warning,
                        format!("split needs a terminal ≥120 wide (current {width})"),
                    );
                } else {
                    self.diff.split = !self.diff.split;
                    self.set_status(
                        StatusLevel::Info,
                        if self.diff.split {
                            "layout: split"
                        } else {
                            "layout: unified"
                        },
                    );
                }
                true
            }
            KeyCode::Char('a') => {
                self.set_status(StatusLevel::Success, "patch applied to worktree (mock)");
                true
            }
            KeyCode::Char('r') => {
                self.diff.restore = true;
                true
            }
            KeyCode::Char('o') => {
                self.set_status(
                    StatusLevel::Info,
                    format!("opened {} in $PAGER (mock)", self.mock.large_file.path),
                );
                true
            }
            _ => false,
        }
    }

    fn handle_live_diff_key(&mut self, key: KeyEvent) -> bool {
        match key.code {
            KeyCode::Char('j' | 'k')
            | KeyCode::Down
            | KeyCode::Up
            | KeyCode::PageDown
            | KeyCode::PageUp => {
                let step = match key.code {
                    KeyCode::PageDown | KeyCode::PageUp => self.diff.live_height.get().max(1),
                    _ => 1,
                };
                let top = self.diff.live_top.get().unwrap_or_default();
                let next = match key.code {
                    KeyCode::Char('k') | KeyCode::Up | KeyCode::PageUp => top.saturating_sub(step),
                    _ => top.saturating_add(step),
                };
                self.diff.live_top.set(Some(next));
                true
            }
            KeyCode::Char('n') => {
                let count = self.live_diff().map(LiveDiff::hunk_count).unwrap_or(0);
                if count > 0 {
                    self.diff.current = (self.diff.current + 1) % count;
                    self.announce_live_hunk();
                }
                true
            }
            KeyCode::Char('N') => {
                let count = self.live_diff().map(LiveDiff::hunk_count).unwrap_or(0);
                if count > 0 {
                    self.diff.current = (self.diff.current + count - 1) % count;
                    self.announce_live_hunk();
                }
                true
            }
            KeyCode::Char('s') => {
                let width = self.viewport.get().0;
                if width < 120 {
                    self.set_status(
                        StatusLevel::Warning,
                        format!("split needs a terminal ≥120 wide (current {width})"),
                    );
                } else {
                    self.diff.split = !self.diff.split;
                    self.set_status(
                        StatusLevel::Info,
                        if self.diff.split {
                            "layout: split"
                        } else {
                            "layout: unified"
                        },
                    );
                }
                true
            }
            KeyCode::Char('R') => {
                self.refresh_live_diff();
                true
            }
            KeyCode::Char('a') => {
                self.set_status(
                    StatusLevel::Warning,
                    "apply unavailable in live Diff · read-only snapshot diff",
                );
                true
            }
            KeyCode::Char('r') => {
                self.set_status(
                    StatusLevel::Warning,
                    "restore unavailable in live Diff · read-only snapshot diff",
                );
                true
            }
            KeyCode::Char('o') => {
                self.set_status(
                    StatusLevel::Warning,
                    "pager unavailable in live Diff · read-only snapshot diff",
                );
                true
            }
            _ => false,
        }
    }

    pub(crate) fn current_live_outcome(&self) -> Option<&LiveDiffOutcome> {
        self.diff
            .live
            .as_ref()
            .filter(|outcome| match &outcome.status {
                LiveDiffStatus::Ready(diff) => self.version_workspace.as_ref().is_some_and(|ws| {
                    diff.state_id == ws.state_id
                        && diff.generation == ws.generation
                        && Some(&diff.active) == ws.active_snapshot.as_ref()
                }),
                _ => true,
            })
    }

    fn live_diff(&self) -> Option<&LiveDiff> {
        match self.current_live_outcome().map(|outcome| &outcome.status) {
            Some(LiveDiffStatus::Ready(diff)) => Some(diff),
            _ => None,
        }
    }

    fn announce_live_hunk(&mut self) {
        self.diff.live_top.set(None);
        let message = {
            let Some(diff) = self.live_diff() else {
                return;
            };
            let indexes = diff.hunk_indexes();
            let count = indexes.len();
            indexes
                .get(self.diff.current.min(count.saturating_sub(1)))
                .map(|(file, _)| {
                    let path = diff
                        .files
                        .get(*file)
                        .map(|file| file.path.as_str())
                        .unwrap_or("?");
                    format!("hunk {}/{} · {path}", self.diff.current + 1, count)
                })
        };
        if let Some(message) = message {
            self.set_status(StatusLevel::Info, message);
        }
    }

    fn announce_hunk(&mut self) {
        let indexes = self.mock.hunk_indexes();
        let count = indexes.len();
        if let Some((file, _)) = indexes.get(self.diff.current.min(count.saturating_sub(1))) {
            let path = self
                .mock
                .diffs
                .get(*file)
                .map(|file| file.path.as_str())
                .unwrap_or("?");
            self.set_status(
                StatusLevel::Info,
                format!("hunk {}/{} · {path}", self.diff.current + 1, count),
            );
        }
    }

    pub(crate) fn render_diff(&self, frame: &mut Frame, area: Rect) {
        if area.width == 0 || area.height == 0 {
            return;
        }
        if self.mode == crate::DataMode::Live {
            self.render_live_diff(frame, area);
            return;
        }
        let rows = Layout::default()
            .direction(Direction::Vertical)
            .constraints([
                Constraint::Length(1),
                Constraint::Length(1),
                Constraint::Length(1),
                Constraint::Min(0),
            ])
            .split(area);
        let count = self.mock.hunk_count();
        let current = self.diff.current.min(count.saturating_sub(1));
        let split = self.diff.split && self.viewport.get().0 >= 120;
        let mode = if split { "split" } else { "unified" };
        frame.render_widget(
            Paragraph::new(styled_line(
                format!(
                    "{} files · {count} hunks · {mode} · hunk {}/{}",
                    self.mock.diffs.len(),
                    current + 1,
                    count
                ),
                area.width,
                self.theme.muted(),
            )),
            rows[0],
        );
        frame.render_widget(
            Paragraph::new(styled_line(
                format!("large {}", self.mock.large_file.path),
                area.width,
                self.theme.warning(),
            )),
            rows[1],
        );
        frame.render_widget(
            Paragraph::new(styled_line(
                format!(
                    "{} · 打开外部 $PAGER (o)",
                    self.mock.large_file.human_size()
                ),
                area.width,
                self.theme.muted(),
            )),
            rows[2],
        );
        let body = rows[3];
        if body.width == 0 || body.height == 0 {
            return;
        }
        let (lines, current_line) = self.diff_body_lines(body.width, current, split);
        let height = usize::from(body.height);
        let offset = current_line.saturating_sub(1);
        let offset = if offset + height <= lines.len() {
            offset
        } else {
            lines.len().saturating_sub(height)
        };
        frame.render_widget(
            Paragraph::new(lines)
                .style(self.theme.base())
                .scroll((offset.min(u16::MAX as usize) as u16, 0)),
            body,
        );
    }

    fn diff_body_lines(
        &self,
        width: u16,
        current: usize,
        split: bool,
    ) -> (Vec<Line<'static>>, usize) {
        let mut lines = Vec::new();
        let mut current_line = 0;
        let mut hunk_counter = 0;
        for file in &self.mock.diffs {
            lines.push(styled_line(
                format!("--- a/{}", file.path),
                width,
                self.theme.muted(),
            ));
            lines.push(styled_line(
                format!("+++ b/{}", file.path),
                width,
                self.theme.muted(),
            ));
            for hunk in &file.hunks {
                if hunk_counter == current {
                    current_line = lines.len();
                }
                lines.push(styled_line(
                    format!(
                        "{} {}",
                        if hunk_counter == current { "▶" } else { " " },
                        hunk.header
                    ),
                    width,
                    self.theme.info().add_modifier(Modifier::BOLD),
                ));
                if split {
                    for line in &hunk.lines {
                        lines.push(split_line(line, width, self.theme));
                    }
                } else {
                    for line in &hunk.lines {
                        lines.push(unified_line(line, width, self.theme));
                    }
                }
                hunk_counter += 1;
            }
        }
        (lines, current_line)
    }

    fn render_live_diff(&self, frame: &mut Frame, area: Rect) {
        let width = area.width;
        let Some(outcome) = self.current_live_outcome() else {
            self.render_live_diff_message(
                frame,
                area,
                "UNAVAILABLE",
                "no snapshot pair is loaded\npress R to read the active snapshot and its parent (read-only)",
                None,
                self.theme.warning(),
            );
            return;
        };
        let LiveDiffOutcome { status, cleanup } = outcome;
        match status {
            LiveDiffStatus::Unavailable(detail) => self.render_live_diff_message(
                frame,
                area,
                "UNAVAILABLE",
                &format!(
                    "{detail}\nstart with --version-workspace for the read-only snapshot Diff"
                ),
                cleanup.as_deref(),
                self.theme.warning(),
            ),
            LiveDiffStatus::Empty(detail) => self.render_live_diff_message(
                frame,
                area,
                "EMPTY",
                &format!("{detail}\nno committed snapshot pair exists; commit a version first"),
                cleanup.as_deref(),
                self.theme.muted(),
            ),
            LiveDiffStatus::Unsupported(detail) => self.render_live_diff_message(
                frame,
                area,
                "UNSUPPORTED",
                &format!(
                    "{detail}\nlive Diff supports managed snapshots with one descriptor parent"
                ),
                cleanup.as_deref(),
                self.theme.warning(),
            ),
            LiveDiffStatus::Error(detail) => self.render_live_diff_message(
                frame,
                area,
                "ERROR",
                &format!(
                    "{detail}\nno partial diff is shown; check the workspace and press R to retry"
                ),
                cleanup.as_deref(),
                self.theme.danger(),
            ),
            LiveDiffStatus::Ready(diff) => {
                let body_height = area.height.saturating_sub(4);
                if body_height == 0 {
                    return;
                }
                let rows = Layout::default()
                    .direction(Direction::Vertical)
                    .constraints([
                        Constraint::Length(1),
                        Constraint::Length(1),
                        Constraint::Length(1),
                        Constraint::Length(1),
                        Constraint::Min(0),
                    ])
                    .split(area);
                let count = diff.hunk_count();
                let current = if count == 0 {
                    0
                } else {
                    self.diff.current.min(count - 1)
                };
                let split = self.diff.split && self.viewport.get().0 >= 120;
                let mode = if split { "split" } else { "unified" };
                let hunk_label = if count == 0 {
                    "0/0".to_owned()
                } else {
                    format!("{}/{}", current + 1, count)
                };
                frame.render_widget(
                    Paragraph::new(styled_line(
                        format!(
                            "parent → active · {} changed · {} unchanged omitted · {count} hunks · {mode} · hunk {hunk_label}",
                            diff.files.len(),
                            diff.unchanged_omitted
                        ),
                        width,
                        self.theme.muted(),
                    )),
                    rows[0],
                );
                frame.render_widget(
                    Paragraph::new(styled_line(
                        format!("parent {}", diff.parent),
                        width,
                        self.theme.muted(),
                    )),
                    rows[1],
                );
                frame.render_widget(
                    Paragraph::new(styled_line(
                        format!("active {}", diff.active),
                        width,
                        self.theme.muted(),
                    )),
                    rows[2],
                );
                let cleanup_text = cleanup.as_deref().unwrap_or("not needed").to_owned();
                let cleanup_style = if cleanup_text.contains("failed") {
                    self.theme.warning()
                } else {
                    self.theme.muted()
                };
                frame.render_widget(
                    Paragraph::new(styled_line(
                        format!("cleanup {cleanup_text}"),
                        width,
                        cleanup_style,
                    )),
                    rows[3],
                );
                let body = rows[4];
                if body.width == 0 || body.height == 0 {
                    return;
                }
                let (lines, current_line) =
                    self.live_diff_body_lines(diff, body.width, current, split);
                let height = usize::from(body.height);
                let offset = self
                    .diff
                    .live_top
                    .get()
                    .unwrap_or_else(|| current_line.saturating_sub(1))
                    .min(lines.len().saturating_sub(height));
                self.diff.live_top.set(Some(offset));
                self.diff.live_height.set(height);
                let visible: Vec<_> = lines.into_iter().skip(offset).take(height).collect();
                frame.render_widget(Paragraph::new(visible).style(self.theme.base()), body);
            }
        }
    }

    fn render_live_diff_message(
        &self,
        frame: &mut Frame,
        area: Rect,
        label: &str,
        detail: &str,
        cleanup: Option<&str>,
        style: ratatui::style::Style,
    ) {
        if area.width == 0 || area.height == 0 {
            return;
        }
        let width = area.width;
        let mut lines = Vec::new();
        for line in crate::app::wrap_text(&format!("LIVE DIFF · {label}"), width) {
            lines.push(styled_line(line, width, style.add_modifier(Modifier::BOLD)));
        }
        for line in crate::app::wrap_text(detail, width) {
            lines.push(styled_line(line, width, self.theme.text()));
        }
        if let Some(cleanup) = cleanup {
            for line in crate::app::wrap_text(&format!("cleanup {cleanup}"), width) {
                lines.push(styled_line(line, width, self.theme.muted()));
            }
        }
        frame.render_widget(Paragraph::new(lines).style(self.theme.base()), area);
    }

    fn live_diff_body_lines(
        &self,
        diff: &LiveDiff,
        width: u16,
        current: usize,
        split: bool,
    ) -> (Vec<Line<'static>>, usize) {
        let mut lines = Vec::new();
        let mut current_line = 0usize;
        let mut hunk_counter = 0usize;
        if diff.files.is_empty() {
            lines.push(styled_line(
                "no changed managed files between parent and active snapshot (unchanged paths omitted)",
                width,
                self.theme.muted(),
            ));
            return (lines, current_line);
        }
        for file in &diff.files {
            let color = match file.status {
                DiffFileStatus::Added => self.theme.diff_add(),
                DiffFileStatus::Deleted => self.theme.diff_del(),
                DiffFileStatus::Modified => self.theme.warning(),
            };
            lines.push(styled_line(
                format!(
                    "{} {} · {}",
                    file.status.marker(),
                    file.path,
                    file.status.label()
                ),
                width,
                color.add_modifier(Modifier::BOLD),
            ));
            match &file.body {
                LiveDiffFileBody::Hunks(hunks) => {
                    if hunks.is_empty() {
                        lines.push(styled_line(
                            format!("  no text hunks for {}", file.path),
                            width,
                            self.theme.muted(),
                        ));
                    }
                    let old_label = match file.status {
                        DiffFileStatus::Added => "/dev/null".to_owned(),
                        _ => format!("a/{}", file.path),
                    };
                    let new_label = match file.status {
                        DiffFileStatus::Deleted => "/dev/null".to_owned(),
                        _ => format!("b/{}", file.path),
                    };
                    lines.push(styled_line(
                        format!("--- {old_label}"),
                        width,
                        self.theme.muted(),
                    ));
                    lines.push(styled_line(
                        format!("+++ {new_label}"),
                        width,
                        self.theme.muted(),
                    ));
                    for hunk in hunks {
                        if hunk_counter == current {
                            current_line = lines.len();
                        }
                        lines.push(styled_line(
                            format!(
                                "{} {}",
                                if hunk_counter == current { "▶" } else { " " },
                                hunk.header
                            ),
                            width,
                            self.theme.info().add_modifier(Modifier::BOLD),
                        ));
                        if split {
                            for line in &hunk.lines {
                                lines.push(split_line(line, width, self.theme));
                            }
                        } else {
                            for line in &hunk.lines {
                                lines.push(unified_line(line, width, self.theme));
                            }
                        }
                        hunk_counter += 1;
                    }
                }
                LiveDiffFileBody::Binary {
                    old_bytes,
                    new_bytes,
                } => {
                    lines.push(styled_line(
                        format!(
                            "  binary · no text hunks · old {} · new {}",
                            byte_label(*old_bytes),
                            byte_label(*new_bytes)
                        ),
                        width,
                        self.theme.warning(),
                    ));
                }
                LiveDiffFileBody::NonText {
                    old_bytes,
                    new_bytes,
                } => {
                    lines.push(styled_line(
                        format!(
                            "  non-text (not UTF-8) · no text hunks · old {} · new {}",
                            byte_label(*old_bytes),
                            byte_label(*new_bytes)
                        ),
                        width,
                        self.theme.warning(),
                    ));
                }
                LiveDiffFileBody::Oversized {
                    old_bytes,
                    new_bytes,
                    detail,
                } => {
                    lines.push(styled_line(
                        format!(
                            "  oversized summary · {detail} · old {} · new {} · no text hunks",
                            byte_label(*old_bytes),
                            byte_label(*new_bytes)
                        ),
                        width,
                        self.theme.warning(),
                    ));
                }
                LiveDiffFileBody::Summary {
                    old_bytes,
                    new_bytes,
                    detail,
                } => {
                    lines.push(styled_line(
                        format!(
                            "  summary · {detail} · old {} · new {}",
                            byte_label(*old_bytes),
                            byte_label(*new_bytes)
                        ),
                        width,
                        self.theme.muted(),
                    ));
                }
            }
        }
        (lines, current_line)
    }

    pub(crate) fn render_restore(&self, frame: &mut Frame, area: Rect) {
        if !self.diff.restore || self.mode == crate::DataMode::Live {
            return;
        }
        if area.width < 32 || area.height < 8 {
            return;
        }
        let width = area.width.saturating_sub(4).min(56);
        let height = 7;
        let rect = Rect::new(
            area.x + (area.width - width) / 2,
            area.y + (area.height - height) / 2,
            width,
            height,
        );
        frame.render_widget(Clear, rect);
        let block = Block::default()
            .borders(Borders::ALL)
            .border_style(self.theme.danger())
            .style(self.theme.panel())
            .title(Line::from(" RESTORE "));
        let inner = block.inner(rect);
        frame.render_widget(block, rect);
        if inner.width == 0 || inner.height == 0 {
            return;
        }
        let lines = vec![
            styled_line(
                "Restore the mock working tree from checkpoint?",
                inner.width,
                self.theme.text(),
            ),
            styled_line(
                "the applied patch is discarded (mock)",
                inner.width,
                self.theme.muted(),
            ),
            styled_line(
                "Enter confirm · Esc cancel",
                inner.width,
                self.theme.warning(),
            ),
        ];
        frame.render_widget(Paragraph::new(lines).style(self.theme.panel()), inner);
    }
}

fn byte_label(value: Option<u64>) -> String {
    match value {
        Some(bytes) => format!("{bytes} bytes"),
        None => "none".to_owned(),
    }
}

fn unified_line(line: &DiffLine, width: u16, theme: Theme) -> Line<'static> {
    let old = line
        .old
        .map(|number| format!("{number:>4}"))
        .unwrap_or_else(|| "    ".to_owned());
    let new = line
        .new
        .map(|number| format!("{number:>4}"))
        .unwrap_or_else(|| "    ".to_owned());
    let prefix = format!("{old} {new} │ ");
    let prefix_width = UnicodeWidthStr::width(prefix.as_str()) as u16;
    if width <= prefix_width {
        return styled_line("", width, theme.text());
    }
    let (sign, style) = match line.kind {
        DiffKind::Add => ("+", theme.diff_add()),
        DiffKind::Del => ("-", theme.diff_del()),
        DiffKind::Context => (" ", theme.text()),
    };
    let content = fit(
        &format!("{sign}{}", line.text),
        width.saturating_sub(prefix_width),
    );
    spans_line(
        vec![
            Span::styled(prefix, theme.muted()),
            Span::styled(content, style),
        ],
        width,
    )
}

fn split_line(line: &DiffLine, width: u16, theme: Theme) -> Line<'static> {
    let half = width.saturating_sub(13) / 2;
    if half == 0 {
        return styled_line("", width, theme.text());
    }
    let (style, left_text, right_text) = match line.kind {
        DiffKind::Context => (theme.text(), line.text.clone(), line.text.clone()),
        DiffKind::Del => (theme.diff_del(), line.text.clone(), String::new()),
        DiffKind::Add => (theme.diff_add(), String::new(), line.text.clone()),
    };
    let left_number = line
        .old
        .map(|number| format!("{number:>4}"))
        .unwrap_or_else(|| "    ".to_owned());
    let right_number = line
        .new
        .map(|number| format!("{number:>4}"))
        .unwrap_or_else(|| "    ".to_owned());
    spans_line(
        vec![
            Span::styled(format!("{left_number} "), theme.muted()),
            Span::styled(fit(&left_text, half), style),
            Span::styled(" │ ", theme.muted()),
            Span::styled(format!("{right_number} "), theme.muted()),
            Span::styled(fit(&right_text, half), style),
        ],
        width,
    )
}
