//! W-09 interaction tests: tree/settings/approval/diff keys and state frames.

use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
use molt_tui::{app, App, ColorMode, DataMode, Screen};
use ratatui::{backend::TestBackend, Terminal};
use unicode_width::UnicodeWidthStr;

fn press(application: &mut App, code: KeyCode) {
    application.handle_key(KeyEvent::new(code, KeyModifiers::NONE));
}

fn press_shift(application: &mut App, character: char) {
    application.handle_key(KeyEvent::new(KeyCode::Char(character), KeyModifiers::SHIFT));
}

fn render(application: &App, width: u16, height: u16) -> Vec<String> {
    let backend = TestBackend::new(width, height);
    let mut terminal = Terminal::new(backend).expect("test backend is infallible");
    terminal
        .draw(|frame| application.draw(frame))
        .expect("test backend is infallible");
    let buffer = terminal.backend().buffer();
    assert!(
        app::buffer_overflow(buffer).is_none(),
        "{} frame at {width}x{height} drew past the right edge",
        application.screen.title()
    );
    app::buffer_lines(buffer)
}

fn assert_rows_fit(lines: &[String], width: u16) {
    for (row, line) in lines.iter().enumerate() {
        let cells = UnicodeWidthStr::width(line.as_str());
        assert!(
            cells <= usize::from(width),
            "row {row} is {cells} cells: {line:?}"
        );
    }
}

/// A Live app whose non-Chat panels have no real backend attached.
fn live(screen: Screen) -> App {
    let mut application = App::with_screen(ColorMode::Ansi256, screen);
    application.mode = DataMode::Live;
    application
}

#[test]
fn tree_j_k_moves_the_selection() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    let start = application.tree.selected;
    press(&mut application, KeyCode::Char('j'));
    assert_eq!(application.tree.selected, start + 1);
    press(&mut application, KeyCode::Char('j'));
    assert_eq!(application.tree.selected, start + 2);
    press(&mut application, KeyCode::Char('k'));
    assert_eq!(application.tree.selected, start + 1);
}

#[test]
fn tree_f_fork_creates_a_mock_session() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    let before = application.mock.sessions.len();
    press(&mut application, KeyCode::Char('f'));
    assert_eq!(application.mock.sessions.len(), before + 1);
    let forked = application.mock.sessions.last().unwrap();
    assert_eq!(forked.parent.as_deref(), Some("demo-6"));
    assert_eq!(forked.kind, molt_tui::mock::SessionKind::Fork);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("forked")));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("(mock)")));
}

#[test]
fn tree_r_opens_the_rollback_modal_with_compaction_warning() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    press(&mut application, KeyCode::Char('r'));
    assert!(application.tree.rollback.is_some());
    assert!(application.modal());
    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("ROLLBACK"), "{text}");
    assert!(text.contains("回退后只能看到摘要"), "{text}");
    assert!(text.contains("backup"), "{text}");
}

#[test]
fn tree_rollback_files_are_disabled_without_a_checkpoint() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    application.select_tree_node(2, 1);
    press(&mut application, KeyCode::Char('r'));
    let state = application.tree.rollback.as_ref().unwrap();
    assert!(!state.files_available);
    assert!(!state.files_on);
    press(&mut application, KeyCode::Char('j'));
    press(&mut application, KeyCode::Char('j'));
    press(&mut application, KeyCode::Char(' '));
    assert!(!application.tree.rollback.as_ref().unwrap().files_on);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("cannot_restore_files")));
    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("cannot_restore_files"), "{text}");
}

#[test]
fn tree_space_marks_nodes_and_counts_them() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    press(&mut application, KeyCode::Char(' '));
    assert_eq!(application.tree.marks.len(), 1);
    press(&mut application, KeyCode::Char('j'));
    press(&mut application, KeyCode::Char(' '));
    assert_eq!(application.tree.marks.len(), 2);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("2 marked")));
    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("2 marked"), "{text}");
}

#[test]
fn tree_rollback_confirm_updates_leaf_and_config() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    application.select_tree_node(0, 3);
    press(&mut application, KeyCode::Char('r'));
    press(&mut application, KeyCode::Char('j'));
    press(&mut application, KeyCode::Char('j'));
    press(&mut application, KeyCode::Char(' '));
    assert!(application.tree.rollback.as_ref().unwrap().files_on);
    press(&mut application, KeyCode::Enter);
    assert!(application.tree.rollback.is_some());
    assert!(application.tree.rollback.as_ref().unwrap().confirm_stage);
    assert_eq!(application.mock.sessions[0].leaf, "n5");
    assert_eq!(application.mock.active_config, "fast-edit");
    press(&mut application, KeyCode::Enter);
    assert!(application.tree.rollback.is_none());
    assert_eq!(application.mock.sessions[0].leaf, "n4");
    assert_eq!(application.mock.active_config, "low/full");
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("simulated rollback (mock) (files=3)")));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("summary only")));
}

#[test]
fn tree_rollback_first_enter_stages_and_second_enter_applies() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    application.select_tree_node(0, 3);
    press(&mut application, KeyCode::Char('r'));
    press(&mut application, KeyCode::Char('j'));
    press(&mut application, KeyCode::Char('j'));
    press(&mut application, KeyCode::Char(' '));
    assert!(application.tree.rollback.as_ref().unwrap().files_on);
    press(&mut application, KeyCode::Enter);
    let state = application.tree.rollback.as_ref().unwrap();
    assert!(state.confirm_stage);
    assert_eq!(state.checkpoint_id.as_deref(), Some("n3"));
    assert_eq!(state.files, 3);
    assert!(!application.quit);
    assert_eq!(application.mock.sessions[0].leaf, "n5");
    assert_eq!(application.mock.active_config, "fast-edit");
    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("press Enter/y again to apply"), "{text}");
    assert!(text.contains("backup"), "{text}");

    press(&mut application, KeyCode::Esc);
    assert!(!application.tree.rollback.as_ref().unwrap().confirm_stage);
    assert_eq!(application.mock.sessions[0].leaf, "n5");

    press(&mut application, KeyCode::Enter);
    press(&mut application, KeyCode::Char('y'));
    assert!(application.tree.rollback.is_none());
    assert_eq!(application.mock.sessions[0].leaf, "n4");
}

#[test]
fn tree_rollback_session_only_applies_on_first_enter() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    application.select_tree_node(0, 3);
    press(&mut application, KeyCode::Char('r'));
    press(&mut application, KeyCode::Char('j'));
    press(&mut application, KeyCode::Char(' '));
    let state = application.tree.rollback.as_ref().unwrap();
    assert!(state.session_on && !state.config_on && !state.files_on);
    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("Enter apply"), "{text}");

    press(&mut application, KeyCode::Enter);
    assert!(application.tree.rollback.is_none());
    assert_eq!(application.mock.sessions[0].leaf, "n4");
    assert_eq!(application.mock.active_config, "fast-edit");
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("simulated rollback (mock) (files=0)")));
}

#[test]
fn tree_rollback_config_only_applies_on_first_enter() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    application.select_tree_node(0, 3);
    press(&mut application, KeyCode::Char('r'));
    press(&mut application, KeyCode::Char(' '));
    let state = application.tree.rollback.as_ref().unwrap();
    assert!(!state.session_on && state.config_on && !state.files_on);

    press(&mut application, KeyCode::Enter);
    assert!(application.tree.rollback.is_none());
    assert_eq!(application.mock.sessions[0].leaf, "n5");
    assert_eq!(application.mock.active_config, "low/full");
}

#[test]
fn tree_rollback_reports_a_missing_mock_config() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    application.select_tree_node(0, 3);
    press(&mut application, KeyCode::Char('r'));
    application
        .mock
        .configs
        .retain(|config| config.id != "low/full");

    press(&mut application, KeyCode::Enter);
    assert!(application.tree.rollback.is_none());
    assert_eq!(application.mock.sessions[0].leaf, "n4");
    assert_eq!(application.mock.active_config, "fast-edit");
    assert_eq!(
        application.status.as_ref().unwrap().level,
        app::StatusLevel::Warning
    );
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("config not found (mock)")));
}

#[test]
fn tree_rollback_rejects_zero_targets() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    application.select_tree_node(0, 3);
    press(&mut application, KeyCode::Char('r'));
    press(&mut application, KeyCode::Char(' '));
    press(&mut application, KeyCode::Char('j'));
    press(&mut application, KeyCode::Char(' '));
    let state = application.tree.rollback.as_ref().unwrap();
    assert!(!state.session_on && !state.config_on && !state.files_on);

    press(&mut application, KeyCode::Enter);
    let state = application.tree.rollback.as_ref().unwrap();
    assert!(!state.confirm_stage);
    assert_eq!(application.mock.sessions[0].leaf, "n5");
    assert_eq!(application.mock.active_config, "fast-edit");
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("select at least one target")));
}

#[test]
fn settings_a_applies_the_selected_config() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Settings);
    application.select_config(1);
    press(&mut application, KeyCode::Char('a'));
    assert_eq!(application.mock.active_config, "low/full");
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("applied low/full")));
}

#[test]
fn settings_r_cycles_suggest_auto_off() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Settings);
    assert_eq!(application.settings.routing.label(), "suggest");
    press(&mut application, KeyCode::Char('r'));
    assert_eq!(application.settings.routing.label(), "auto");
    press(&mut application, KeyCode::Char('r'));
    assert_eq!(application.settings.routing.label(), "off");
    press(&mut application, KeyCode::Char('r'));
    assert_eq!(application.settings.routing.label(), "suggest");
}

#[test]
fn settings_rejects_a_scenario_version_mismatch() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Settings);
    application.select_config(3);
    let active = application.mock.active_config.clone();
    press(&mut application, KeyCode::Char('a'));
    assert_eq!(application.mock.active_config, active);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("scenario_mismatch")));
    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("scenario_mismatch"), "{text}");
}

#[test]
fn approval_y_once_removes_the_pending_item() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Approval);
    assert_eq!(application.mock.pending_approvals().count(), 1);
    press(&mut application, KeyCode::Char('y'));
    assert_eq!(application.mock.pending_approvals().count(), 0);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("once (approved)")));
}

#[test]
fn approval_shift_a_saves_a_session_rule_for_24h() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Approval);
    press_shift(&mut application, 'A');
    assert_eq!(application.mock.pending_approvals().count(), 0);
    assert_eq!(application.approvals.saved_rules.len(), 1);
    assert!(application.approvals.saved_rules[0].contains("scope=session"));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("24h")));
}

#[test]
fn approval_x_rejects_and_removes_the_pending_item() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Approval);
    press(&mut application, KeyCode::Char('x'));
    assert_eq!(application.mock.pending_approvals().count(), 0);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("rejected")));
}

#[test]
fn diff_n_and_shift_n_walk_the_three_hunks() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Diff);
    assert_eq!(application.diff.current, 0);
    press(&mut application, KeyCode::Char('n'));
    assert_eq!(application.diff.current, 1);
    press(&mut application, KeyCode::Char('n'));
    assert_eq!(application.diff.current, 2);
    press(&mut application, KeyCode::Char('n'));
    assert_eq!(application.diff.current, 0);
    press_shift(&mut application, 'N');
    assert_eq!(application.diff.current, 2);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("hunk 3/3")));
}

#[test]
fn diff_split_is_rejected_at_80_columns_and_allowed_at_120() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Diff);
    let _ = render(&application, 80, 24);
    press(&mut application, KeyCode::Char('s'));
    assert!(!application.diff.split);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("120")));

    let _ = render(&application, 120, 40);
    press(&mut application, KeyCode::Char('s'));
    assert!(application.diff.split);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("layout: split")));
}

#[test]
fn new_states_fit_80x24() {
    let mut tree = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    tree.select_tree_node(0, 3);
    let mut rollback = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    rollback.select_tree_node(0, 3);
    press(&mut rollback, KeyCode::Char('r'));
    let mut disabled = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    disabled.select_tree_node(2, 1);
    press(&mut disabled, KeyCode::Char('r'));
    let mut confirm = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    confirm.select_tree_node(0, 3);
    press(&mut confirm, KeyCode::Char('r'));
    press(&mut confirm, KeyCode::Char('j'));
    press(&mut confirm, KeyCode::Char('j'));
    press(&mut confirm, KeyCode::Char(' '));
    press(&mut confirm, KeyCode::Enter);
    let mut settings = App::with_screen(ColorMode::Ansi256, Screen::Settings);
    settings.select_config(1);
    let mut detail = App::with_screen(ColorMode::Ansi256, Screen::Settings);
    detail.select_config(1);
    press(&mut detail, KeyCode::Enter);
    let mut approval = App::with_screen(ColorMode::Ansi256, Screen::Approval);
    press_shift(&mut approval, 'A');
    let mut diff = App::with_screen(ColorMode::Ansi256, Screen::Diff);
    let _ = render(&diff, 120, 40);
    press(&mut diff, KeyCode::Char('s'));

    for (name, application) in [
        ("tree-detail", &tree),
        ("rollback", &rollback),
        ("rollback-confirm", &confirm),
        ("rollback-disabled", &disabled),
        ("settings-diff", &settings),
        ("settings-detail", &detail),
        ("approval-saved-rule", &approval),
        ("diff-split", &diff),
    ] {
        for (width, height) in [(80, 24), (120, 40)] {
            let lines = render(application, width, height);
            assert_eq!(lines.len(), usize::from(height), "{name}");
            assert_rows_fit(&lines, width);
        }
    }
}

#[test]
fn composer_is_editable_in_chat_only() {
    let mut chat = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    assert!(chat.composer_focused);
    for character in "hello q".chars() {
        press(&mut chat, KeyCode::Char(character));
    }
    let text = render(&chat, 120, 40).join("\n");
    assert!(text.contains("> hello q_"), "{text}");
    assert!(!text.contains("COMPOSER · disabled"), "{text}");

    let help = {
        let mut application = App::with_screen(ColorMode::Ansi256, Screen::Chat);
        application.show_help = true;
        application
    };
    let text = render(&help, 120, 40).join("\n");
    assert!(text.contains("COMPOSER · disabled"), "{text}");

    let approval = App::with_screen(ColorMode::Ansi256, Screen::Approval);
    let text = render(&approval, 120, 40).join("\n");
    assert!(text.contains("COMPOSER · disabled"), "{text}");
}

#[test]
fn chat_composer_hint_replaces_the_old_q_quits_footer() {
    let chat = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    let text = render(&chat, 120, 40).join("\n");
    assert!(!text.contains("q quits"), "{text}");
    assert!(text.contains("Ctrl+Q quit"), "{text}");
    assert!(text.contains("Enter send"), "{text}");
}

#[test]
fn tree_search_filters_nodes_and_esc_clears() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    press(&mut application, KeyCode::Char('/'));
    assert!(application.tree.search_input);
    for character in "compaction".chars() {
        press(&mut application, KeyCode::Char(character));
    }
    assert_eq!(application.tree.query, "compaction");
    let rows = application.tree_rows();
    let nodes: Vec<_> = rows.iter().filter(|row| row.node.is_some()).collect();
    assert!(!nodes.is_empty());
    for row in nodes {
        let node = &application.mock.sessions[row.session].nodes[row.node.unwrap()];
        assert!(
            node.kind.label() == "compaction" || node.summary.contains("compaction"),
            "unexpected filtered node {node:?}"
        );
    }
    press(&mut application, KeyCode::Esc);
    assert!(!application.tree.search_input);
    assert!(application.tree.query.is_empty());
}

#[test]
fn tree_p_pins_and_unpins_the_selected_node() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    press(&mut application, KeyCode::Char('p'));
    assert_eq!(application.tree.pinned.len(), 1);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("pinned")));
    press(&mut application, KeyCode::Char('p'));
    assert!(application.tree.pinned.is_empty());
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("unpinned")));
}

#[test]
fn approval_q_does_not_quit_but_ctrl_q_does() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Approval);
    press(&mut application, KeyCode::Char('q'));
    assert!(!application.quit);
    application.handle_key(KeyEvent::new(KeyCode::Char('q'), KeyModifiers::CONTROL));
    assert!(application.quit);
}

#[test]
fn ctrl_c_cancels_the_stream_without_quitting() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    application.start_mock_stream();
    assert!(application.streaming);
    application.handle_key(KeyEvent::new(KeyCode::Char('c'), KeyModifiers::CONTROL));
    assert!(!application.quit);
    assert!(!application.streaming);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("turn cancelled")));
}

#[test]
fn ctrl_c_twice_quits_and_disarms_after_three_seconds() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    let interrupt = || KeyEvent::new(KeyCode::Char('c'), KeyModifiers::CONTROL);
    application.handle_key(interrupt());
    assert!(!application.quit);
    assert!(application.quit_armed);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("press Ctrl+C again to quit")));

    application.handle_key(interrupt());
    assert!(application.quit);

    let mut expired = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    expired.handle_key(interrupt());
    assert!(expired.quit_armed);
    expired.tick(expired.now + std::time::Duration::from_secs(4));
    assert!(!expired.quit_armed);
    assert!(!expired.quit);
}

#[test]
fn ctrl_c_cancel_resets_the_quit_arm() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    let interrupt = || KeyEvent::new(KeyCode::Char('c'), KeyModifiers::CONTROL);

    application.handle_key(interrupt());
    assert!(application.quit_armed);
    application.start_mock_stream();
    assert!(application.streaming);

    application.handle_key(interrupt());
    assert!(!application.quit);
    assert!(!application.streaming);
    assert!(!application.quit_armed);
    assert!(application.quit_armed_until.is_none());

    // A third Ctrl+C is a fresh arm, not an immediate quit.
    application.handle_key(interrupt());
    assert!(!application.quit);
    assert!(application.quit_armed);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("press Ctrl+C again to quit")));
}

#[test]
fn tree_f_fork_records_boundary_parent_and_origin() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    application.select_tree_node(0, 3);
    press(&mut application, KeyCode::Char('f'));
    let forked = application.mock.sessions.last().unwrap();
    assert_eq!(forked.nodes[0].kind, molt_tui::mock::NodeKind::Fork);
    assert_eq!(forked.nodes[0].origin_node_id.as_deref(), Some("n4"));
    assert_eq!(forked.nodes[0].parent_id, None);
    assert_eq!(forked.nodes[1].parent_id.as_deref(), Some("n1"));
    assert_eq!(forked.nodes[1].origin_node_id, None);

    let forked_index = application.mock.sessions.len() - 1;
    application.select_tree_node(forked_index, 0);
    let boundary = render(&application, 120, 40).join("\n");
    assert!(boundary.contains("[boundary]"), "{boundary}");
    application.select_tree_node(forked_index, 1);
    let leaf = render(&application, 120, 40).join("\n");
    assert!(leaf.contains("[leaf]"), "{leaf}");
}

#[test]
fn diff_split_falls_back_to_unified_when_the_terminal_shrinks() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Diff);
    let _ = render(&application, 120, 40);
    press(&mut application, KeyCode::Char('s'));
    assert!(application.diff.split);
    let lines = render(&application, 80, 24);
    let text = lines.join("\n");
    assert!(text.contains("3 hunks · unified"), "{text}");
}

#[test]
fn all_screens_survive_tiny_terminals() {
    for screen in Screen::ALL {
        for (width, height) in [(40, 10), (20, 5), (10, 3)] {
            let application = App::with_screen(ColorMode::Ansi16, screen);
            let _ = render(&application, width, height);
        }
    }
}

#[test]
fn status_messages_expire_after_three_seconds() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Settings);
    application.select_config(1);
    press(&mut application, KeyCode::Char('a'));
    assert!(application.status_text().is_some());
    application.tick(application.now + std::time::Duration::from_secs(4));
    assert!(application.status_text().is_none());
}

#[test]
fn live_tree_without_a_workspace_hides_demo_nodes_and_blocks_mock_actions() {
    let mut application = live(Screen::Tree);
    assert_eq!(application.unavailable_panel(), Some(Screen::Tree));
    let sessions = application.mock.sessions.len();
    let selected = application.tree.selected;

    for key in ['j', 'f', 'r', 'p', ' ', '/'] {
        press(&mut application, KeyCode::Char(key));
    }

    assert_eq!(application.mock.sessions.len(), sessions);
    assert_eq!(application.tree.selected, selected);
    assert!(application.tree.marks.is_empty());
    assert!(application.tree.pinned.is_empty());
    assert!(application.tree.rollback.is_none());
    assert!(!application.tree.search_input);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("unavailable")
            && status.contains("no real session-tree store is connected")));

    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("TREE · unavailable"), "{text}");
    assert!(
        text.contains("no real session-tree store is connected"),
        "{text}"
    );
    assert!(!text.contains("demo-6"), "{text}");
    assert!(!text.contains("NODE n"), "{text}");
    assert!(!text.contains("f fork"), "{text}");
}

fn temp_session_store(label: &str) -> (std::path::PathBuf, molt_tui::session::SessionStore) {
    let directory = std::env::temp_dir().join(format!(
        "molt-tui-live-tree-{label}-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .expect("time after epoch")
            .as_nanos()
    ));
    std::fs::create_dir_all(&directory).expect("create temp session root");
    let store = molt_tui::session::SessionStore::new(directory.join("sessions"));
    (directory, store)
}

fn append_message(
    store: &molt_tui::session::SessionStore,
    session: &molt_tui::session::Session,
    role: &str,
    content: &str,
) {
    store
        .append(
            session,
            &molt_tui::provider::ChatMessage {
                role: role.to_owned(),
                content: content.to_owned(),
            },
        )
        .expect("append session message");
}

fn live_tree_app(store: molt_tui::session::SessionStore) -> App {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    application.mode = DataMode::Live;
    application.store = Some(store);
    application.refresh_live_tree();
    application
}

#[test]
fn live_tree_shows_real_jsonl_sessions_and_events_without_mock_content() {
    let (directory, store) = temp_session_store("real");
    let session_a = store.new_session().expect("session a");
    append_message(&store, &session_a, "user", "alpha prompt");
    append_message(&store, &session_a, "assistant", "alpha answer");
    let session_b = store.new_session().expect("session b");
    append_message(&store, &session_b, "user", "beta prompt");

    let summaries = store.list().expect("list sessions");
    assert_eq!(summaries.len(), 2);
    let newest_id = summaries[0].id.clone();
    let newest_preview = summaries[0].preview.clone();
    let newest_content = if newest_id == session_a.id {
        "alpha prompt"
    } else {
        "beta prompt"
    };
    let newest_events = store.load_events(&newest_id).expect("load newest events");
    let first_time = newest_events.events[0].created_at.clone();
    let expected_rows = 2 + newest_events.events.len();

    let mut application = live_tree_app(store.clone());
    assert!(application.unavailable_panel().is_none());
    assert_eq!(application.live_tree_rows().len(), expected_rows);

    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("live · session tree read-only"), "{text}");
    assert!(text.contains("LIVE JSONL · 2 sessions"), "{text}");
    assert!(text.contains("TREE · live JSONL · 2 sessions"), "{text}");
    assert!(text.contains(&session_a.id), "{text}");
    assert!(text.contains(&session_b.id), "{text}");
    assert!(text.contains(newest_preview.as_str()), "{text}");
    assert!(text.contains(newest_content), "{text}");
    for mock_marker in ["demo-6", "auto/config-B", "NODE n", "fork from"] {
        assert!(!text.contains(mock_marker), "{text}");
    }
    let narrow = render(&application, 80, 24).join("\n");
    assert!(narrow.contains("live · session tree read-only"), "{narrow}");
    assert!(narrow.contains("LIVE JSONL · 2 sessions"), "{narrow}");

    // j moves from the session header to its first real JSONL event.
    press(&mut application, KeyCode::Char('j'));
    let event_text = render(&application, 120, 40).join("\n");
    assert!(event_text.contains("EVENT #1 · user"), "{event_text}");
    assert!(event_text.contains(newest_content), "{event_text}");
    assert!(event_text.contains(&first_time), "{event_text}");
    assert!(
        event_text.contains("read-only · JSONL event"),
        "{event_text}"
    );

    // Local view-only marks work on real events without touching mock state.
    let mock_sessions = application.mock.sessions.len();
    press(&mut application, KeyCode::Char('p'));
    assert_eq!(application.tree.pinned.len(), 1);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("pinned")));
    press(&mut application, KeyCode::Char(' '));
    assert_eq!(application.tree.marks.len(), 1);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("marked")));
    let marked = render(&application, 120, 40).join("\n");
    assert!(marked.contains("*pin"), "{marked}");
    assert!(marked.contains('✓'), "{marked}");

    // Fork and rollback are real-backend gaps and must not mutate mock state.
    press(&mut application, KeyCode::Char('r'));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("rollback unavailable")));
    press(&mut application, KeyCode::Char('f'));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("fork unavailable")));
    assert_eq!(application.mock.sessions.len(), mock_sessions);
    assert!(application.tree.rollback.is_none());

    // Search filters real sessions/events and Esc restores the full tree.
    press(&mut application, KeyCode::Char('/'));
    assert!(application.tree.live.search_input);
    for character in "alpha answer".chars() {
        press(&mut application, KeyCode::Char(character));
    }
    let filtered = application.live_tree_rows();
    assert!(!filtered.is_empty(), "search should match a real event");
    for row in &filtered {
        let session = &application.tree.live.sessions[row.session];
        assert_eq!(session.id, session_a.id);
    }
    let filtered_text = render(&application, 80, 24).join("\n");
    assert!(
        filtered_text.contains("search: alpha answer"),
        "{filtered_text}"
    );
    press(&mut application, KeyCode::Esc);
    assert!(!application.tree.live.search_input);
    assert!(application.tree.live.query.is_empty());

    // h/l folds preserve selection and reload real events on expand.
    press(&mut application, KeyCode::Char('k'));
    press(&mut application, KeyCode::Char('k'));
    press(&mut application, KeyCode::Char('h'));
    assert_eq!(application.live_tree_rows().len(), 2);
    press(&mut application, KeyCode::Char('l'));
    assert_eq!(application.live_tree_rows().len(), expected_rows);

    // R re-reads disk rather than serving stale in-memory events.
    let newest_session = if newest_id == session_a.id {
        &session_a
    } else {
        &session_b
    };
    append_message(&store, newest_session, "assistant", "fresh disk answer");
    press(&mut application, KeyCode::Char('R'));
    let reloaded = render(&application, 120, 40).join("\n");
    assert!(reloaded.contains("fresh disk answer"), "{reloaded}");
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("refreshed live JSONL")));

    let _ = std::fs::remove_dir_all(directory);
}

#[test]
fn live_tree_reports_session_store_errors_without_showing_mock_data() {
    let (directory, _store) = temp_session_store("error");
    let bad_root = directory.join("not-a-directory");
    std::fs::write(&bad_root, "file").expect("write file as store root");
    let broken = molt_tui::session::SessionStore::new(&bad_root);

    let application = live_tree_app(broken);
    assert!(application.unavailable_panel().is_none());
    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("live · session tree read-only"), "{text}");
    assert!(text.contains("SESSION STORE ERROR"), "{text}");
    assert!(text.contains("read session directory"), "{text}");
    assert!(!text.contains("demo-6"), "{text}");
    assert!(!text.contains("NODE n"), "{text}");

    let _ = std::fs::remove_dir_all(directory);
}

fn live_settings_with_provider() -> App {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Settings);
    application.mode = DataMode::Live;
    application.provider = Some(molt_tui::provider::ProviderConfig {
        base_url: "https://api.deepseek.com/v1".to_string(),
        model: "deepseek-flash".to_string(),
        api_key: "sk-test-provider-secret".to_string(),
    });
    application
}

#[test]
fn live_settings_renders_provider_data_and_hides_the_mock_config_dag() {
    let application = live_settings_with_provider();
    assert_eq!(application.unavailable_panel(), None);

    // Keep the sidebar out of the frame so this checks the Settings pane itself.
    let text = render(&application, 60, 40).join("\n");
    for marker in [
        "SETTINGS · deepseek-flash",
        "PROVIDER · read-only",
        "status     configured",
        "model      deepseek-flash",
        "endpoint   api.deepseek.com",
        "credential configured · value redacted",
        "WORKSPACE",
        "status     not connected",
        "config DAG · unavailable",
        "config diff · unavailable",
        "routing · unavailable",
        "apply · unavailable",
    ] {
        assert!(text.contains(marker), "missing `{marker}` in:\n{text}");
    }
    for absent in [
        "CONFIG DAG",
        "routing suggest",
        "low/full",
        "fast-edit",
        "merge",
        "a apply",
        "sk-test-provider-secret",
    ] {
        assert!(!text.contains(absent), "unexpected `{absent}` in:\n{text}");
    }

    let wide = render(&application, 120, 40).join("\n");
    assert!(wide.contains("live · settings read-only"), "{wide}");
    assert!(wide.contains("SETTINGS · deepseek-flash"), "{wide}");
    assert!(wide.contains("model      deepseek-flash"), "{wide}");
    // The sidebar remains explicitly marked demo-only; it is not live config.
    assert!(wide.contains("CONFIG · demo only"), "{wide}");
}

#[test]
fn live_settings_shows_provider_unavailable_states_explicitly() {
    let mut application = live(Screen::Settings);
    application.provider_error = Some("set DEEPSEEK_API_KEY or MOLT_API_KEY_HELPER".to_string());
    assert_eq!(application.unavailable_panel(), None);

    let text = render(&application, 60, 40).join("\n");
    assert!(text.contains("SETTINGS · provider unavailable"), "{text}");
    assert!(text.contains("status     unavailable"), "{text}");
    assert!(
        text.contains("set DEEPSEEK_API_KEY or MOLT_API_KEY_HELPER"),
        "{text}"
    );
    assert!(text.contains("model      unavailable"), "{text}");
    assert!(text.contains("endpoint   unavailable"), "{text}");
    assert!(text.contains("credential unavailable"), "{text}");
    assert!(text.contains("WORKSPACE"), "{text}");
    assert!(!text.contains("deepseek-flash"), "{text}");
    assert!(!text.contains("api.deepseek.com"), "{text}");
    assert!(!text.contains("CONFIG DAG"), "{text}");

    let blank = live(Screen::Settings);
    let text = render(&blank, 60, 40).join("\n");
    assert!(text.contains("no provider configured"), "{text}");
    assert!(text.contains("status     unavailable"), "{text}");
}

#[test]
fn live_settings_redacts_credentialed_endpoints_and_api_keys() {
    let secret = "sk-settings-provider-secret";
    let mut application = live_settings_with_provider();
    application.provider.as_mut().unwrap().api_key = secret.to_string();

    for (base_url, expected_endpoint) in [
        (
            "https://user:password@api.example/v1",
            "endpoint   <provider endpoint>",
        ),
        (
            "https://api.example:8443/v1?token=query-secret",
            "endpoint   api.example:8443",
        ),
        (
            "https://api.example/v1/path-secret",
            "endpoint   api.example",
        ),
        ("not a url", "endpoint   <provider endpoint>"),
    ] {
        application.provider.as_mut().unwrap().base_url = base_url.to_string();
        let text = render(&application, 60, 40).join("\n");
        assert!(text.contains(expected_endpoint), "{base_url}:\n{text}");
        assert!(
            text.contains("credential configured · value redacted"),
            "{text}"
        );
        for forbidden in [secret, "password", "user:", "query-secret", "path-secret"] {
            assert!(
                !text.contains(forbidden),
                "{base_url} leaked `{forbidden}`:\n{text}"
            );
        }
    }
}

#[test]
fn live_settings_keyboard_flow_explains_unavailable_actions_and_navigates() {
    let mut application = live_settings_with_provider();
    let active = application.mock.active_config.clone();
    let selected = application.settings.selected;
    let routing = application.settings.routing;

    press(&mut application, KeyCode::Char('j'));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("config DAG unavailable in live Settings")));
    press(&mut application, KeyCode::Char('a'));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("apply unavailable in live Settings")));
    press(&mut application, KeyCode::Char('d'));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("config diff unavailable in live Settings")));
    assert_eq!(application.screen, Screen::Settings);
    press(&mut application, KeyCode::Char('r'));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("routing unavailable in live Settings")));
    press(&mut application, KeyCode::Enter);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("config detail unavailable in live Settings")));

    assert_eq!(application.mock.active_config, active);
    assert_eq!(application.settings.selected, selected);
    assert_eq!(application.settings.routing, routing);
    assert!(!application.settings.detail_open);
    assert!(!application.modal());

    // Tab still cycles Chat -> Tree -> Settings -> Diff -> Chat in Live mode.
    let mut navigation = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    navigation.mode = DataMode::Live;
    navigation.composer_focused = true;
    navigation.provider = application.provider.clone();
    press(&mut navigation, KeyCode::Tab);
    assert_eq!(navigation.screen, Screen::Tree);
    press(&mut navigation, KeyCode::Tab);
    assert_eq!(navigation.screen, Screen::Settings);
    assert_eq!(navigation.unavailable_panel(), None);
    assert!(!navigation.composer_focused);
    press(&mut navigation, KeyCode::Tab);
    assert_eq!(navigation.screen, Screen::Diff);
    press(&mut navigation, KeyCode::Tab);
    assert_eq!(navigation.screen, Screen::Chat);
    assert!(navigation.composer_focused);
}

#[test]
fn live_settings_labels_connected_workspace_information_separately() {
    let fake = FakeMolt::new("settings-workspace");
    let mut application = live_settings_with_provider();
    application.version_workspace = Some(fake.workspace(4, TO, TO, EVENT_2));

    let text = render(&application, 60, 40).join("\n");
    let provider = text.find("PROVIDER").expect("provider heading");
    let workspace = text.find("WORKSPACE").expect("workspace heading");
    assert!(provider < workspace, "{text}");
    for marker in [
        "model      deepseek-flash",
        "WORKSPACE",
        "WORKSPACE · local · read-only",
        &format!("state      {STATE_ID} · generation 4"),
        "active     ",
    ] {
        assert!(text.contains(marker), "missing `{marker}` in:\n{text}");
    }
    // Workspace details sit under their own heading, not in the provider block.
    let provider_block = &text[provider..workspace];
    assert!(!provider_block.contains(STATE_ID), "{text}");
    assert!(!provider_block.contains(TO), "{text}");

    let wide = render(&application, 120, 40).join("\n");
    assert!(wide.contains(&format!("active     {TO}")), "{wide}");
}

#[test]
fn live_diff_hides_mock_hunks_and_blocks_patch_actions() {
    let mut application = live(Screen::Diff);
    assert_eq!(application.unavailable_panel(), Some(Screen::Diff));

    for key in ['n', 's', 'a', 'r', 'o'] {
        press(&mut application, KeyCode::Char(key));
    }

    assert_eq!(application.diff.current, 0);
    assert!(!application.diff.split);
    assert!(!application.diff.restore);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("no real diff backend is connected")));

    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("DIFF · unavailable"), "{text}");
    assert!(text.contains("no real diff backend is connected"), "{text}");
    assert!(
        text.contains("start with --version-workspace for the read-only snapshot Diff"),
        "{text}"
    );
    assert!(!text.contains("+++"), "{text}");
    assert!(!text.contains("@@"), "{text}");
    assert!(!text.contains("3 hunks"), "{text}");
}

#[test]
fn live_diff_enters_from_tab_with_a_connected_workspace() {
    let fake = FakeMolt::new("diff-tab");
    simple_diff_fixture(&fake);
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Settings);
    application.mode = DataMode::Live;
    application.version_workspace = Some(fake.workspace(2, TO, TO, EVENT_2));

    press(&mut application, KeyCode::Tab);

    assert_eq!(application.screen, Screen::Diff);
    assert_eq!(application.unavailable_panel(), None);
    let outcome = application.diff.live.as_ref().expect("tab loads live diff");
    assert!(
        matches!(
            &outcome.status,
            molt_tui::version_workspace::LiveDiffStatus::Ready(_)
        ),
        "{:?}",
        outcome.status
    );
}

#[test]
fn live_diff_reloads_after_versions_switch() {
    use molt_tui::version_workspace::LiveDiffStatus;
    let fake = FakeMolt::new("diff-switch");
    simple_diff_fixture(&fake);
    let branches = |generation, active, event| {
        status_json(generation, active, TO, event)
            .replace(r#""main":"#, &format!(r#""side":"{FROM}","main":"#))
    };
    fake.respond("status", &branches(2, TO, EVENT_2));
    fake.respond("switched", &branches(3, FROM, EVENT_3));
    fake.respond("switch", &success_receipt(3, FROM, EVENT_3));
    fake.respond(
        &format!("show-{FROM}"),
        &show_json_files(FROM, &[BEFORE], &[("config.json", &test_hash(1), 4)]),
    );
    fake.respond(
        &format!("show-{BEFORE}"),
        &show_json_files(BEFORE, &[], &[]),
    );
    let mut app = fake.diff_app(2, TO, TO, EVENT_2);
    press(&mut app, KeyCode::Char('R'));
    assert!(matches!(&app.diff.live.as_ref().unwrap().status,
        LiveDiffStatus::Ready(diff) if diff.active == TO));
    app.handle_key(KeyEvent::new(KeyCode::Char('v'), KeyModifiers::CONTROL));
    press(&mut app, KeyCode::Char('x'));
    press(&mut app, KeyCode::Char('y'));
    assert!(fake
        .argv()
        .contains("switch side --expect-generation 2 --expect-head"));
    assert_eq!(app.status_text(), Some("active snapshot updated"));
    press(&mut app, KeyCode::Esc);
    assert!(!app.version_panel_open);
    assert_eq!(app.screen, Screen::Diff);
    let ws = app.version_workspace.as_ref().unwrap();
    assert_eq!(ws.generation, 3);
    assert_eq!(ws.active_snapshot.as_deref(), Some(FROM));
    let status = &app.diff.live.as_ref().unwrap().status;
    let LiveDiffStatus::Ready(diff) = status else {
        panic!("{status:?}")
    };
    assert_eq!(diff.state_id, STATE_ID);
    assert_eq!(diff.generation, ws.generation);
    assert_eq!(diff.active, FROM);
    assert_eq!(diff.parent, BEFORE);
    let frame = render(&app, 120, 30).join("\n");
    assert!(frame.contains(&format!("active {FROM}")), "{frame}");
    assert!(!frame.contains(&format!("active {TO}")));
}

#[test]
fn live_diff_rejects_each_stale_key_and_discards_ready_on_failed_return() {
    use molt_tui::version_workspace::LiveDiffStatus;
    let fake = FakeMolt::new("diff-stale");
    simple_diff_fixture(&fake);
    let mut app = fake.diff_app(2, TO, TO, EVENT_2);
    app.refresh_live_diff();
    let active = format!("active {TO}");
    assert!(render(&app, 120, 30).join("\n").contains(&active));
    for field in ["state", "generation", "active"] {
        let mut ws = fake.workspace(2, TO, TO, EVENT_2);
        match field {
            "state" => ws.state_id.push_str("-replacement"),
            "generation" => ws.generation += 1,
            _ => ws.active_snapshot = Some(FROM.into()),
        }
        app.version_workspace = Some(ws);
        assert!(
            !render(&app, 120, 30).join("\n").contains(&active),
            "{field}"
        );
    }
    app.handle_key(KeyEvent::new(KeyCode::Char('v'), KeyModifiers::CONTROL));
    press(&mut app, KeyCode::Char('r'));
    assert!(app.diff.live.is_none());
    fake.exit("status", 2);
    press(&mut app, KeyCode::Char('q'));
    assert!(matches!(
        app.diff.live.as_ref().expect("missing error").status,
        LiveDiffStatus::Error(_)
    ));
}

#[test]
fn live_diff_reads_real_managed_snapshots_and_cleans_exports() {
    use molt_tui::version_workspace::{DiffFileStatus, LiveDiffFileBody, LiveDiffStatus};

    let fake = FakeMolt::new("diff-real");
    let old_config = test_hash(1);
    let new_config = test_hash(2);
    let deleted_old = test_hash(3);
    let added_new = test_hash(4);
    let unchanged = test_hash(5);
    let old_blob = test_hash(6);
    let new_blob = test_hash(7);
    let old_latin = test_hash(8);
    let new_latin = test_hash(9);
    let added_big = test_hash(10);
    let big = "x".repeat(66 * 1024);

    fake.respond("status", &status_json(2, TO, TO, EVENT_2));
    fake.respond(
        &format!("show-{TO}"),
        &show_json_files(
            TO,
            &[FROM],
            &[
                ("config.json", &new_config, 14),
                ("same.txt", &unchanged, 5),
                ("new.txt", &added_new, 6),
                ("blob.bin", &new_blob, 4),
                ("latin.txt", &new_latin, 4),
                ("big.txt", &added_big, big.len() as u64),
            ],
        ),
    );
    fake.respond(
        &format!("show-{FROM}"),
        &show_json_files(
            FROM,
            &[],
            &[
                ("config.json", &old_config, 14),
                ("old.txt", &deleted_old, 5),
                ("same.txt", &unchanged, 5),
                ("blob.bin", &old_blob, 4),
                ("latin.txt", &old_latin, 4),
            ],
        ),
    );
    fake.snapshot_file(FROM, "config.json", b"line1\nold\nend\n");
    fake.snapshot_file(FROM, "old.txt", b"gone\n");
    fake.snapshot_file(FROM, "same.txt", b"same\n");
    fake.snapshot_file(FROM, "blob.bin", [0u8, 1, 2, 0xff]);
    fake.snapshot_file(FROM, "latin.txt", [0xff, 0xfe, b'a', b'\n']);
    fake.snapshot_file(TO, "config.json", b"line1\nnew\nend\n");
    fake.snapshot_file(TO, "same.txt", b"same\n");
    fake.snapshot_file(TO, "new.txt", b"added\n");
    fake.snapshot_file(TO, "blob.bin", [0u8, 3, 4, 0xff]);
    fake.snapshot_file(TO, "latin.txt", [0xff, 0xfe, b'b', b'\n']);
    fake.snapshot_file(TO, "big.txt", big.as_bytes());

    let mut application = fake.diff_app(2, TO, TO, EVENT_2);
    press(&mut application, KeyCode::Char('R'));

    let outcome = application.diff.live.as_ref().expect("live diff outcome");
    assert_eq!(outcome.cleanup.as_deref(), Some("private export removed"));
    let diff = match &outcome.status {
        LiveDiffStatus::Ready(diff) => diff,
        other => panic!("expected ready diff, got {other:?}"),
    };
    assert_eq!(diff.parent, FROM);
    assert_eq!(diff.active, TO);
    assert_eq!(diff.unchanged_omitted, 1);
    assert_eq!(diff.files.len(), 6);
    assert_eq!(diff.hunk_count(), 3);
    let by_path = diff
        .files
        .iter()
        .map(|file| (file.path.as_str(), file))
        .collect::<std::collections::BTreeMap<_, _>>();
    assert_eq!(by_path["config.json"].status, DiffFileStatus::Modified);
    assert_eq!(by_path["old.txt"].status, DiffFileStatus::Deleted);
    assert_eq!(by_path["new.txt"].status, DiffFileStatus::Added);
    assert_eq!(by_path["blob.bin"].status, DiffFileStatus::Modified);
    assert_eq!(by_path["latin.txt"].status, DiffFileStatus::Modified);
    assert_eq!(by_path["big.txt"].status, DiffFileStatus::Added);
    assert!(!by_path.contains_key("same.txt"));

    let config_body = &by_path["config.json"].body;
    let LiveDiffFileBody::Hunks(config_hunks) = config_body else {
        panic!("config should have text hunks: {config_body:?}");
    };
    let config_lines = &config_hunks[0].lines;
    assert!(config_lines
        .iter()
        .any(|line| line.kind == molt_tui::mock::DiffKind::Del && line.text == "old"));
    assert!(config_lines
        .iter()
        .any(|line| line.kind == molt_tui::mock::DiffKind::Add && line.text == "new"));
    assert!(matches!(
        by_path["blob.bin"].body,
        LiveDiffFileBody::Binary { .. }
    ));
    assert!(matches!(
        by_path["latin.txt"].body,
        LiveDiffFileBody::NonText { .. }
    ));
    assert!(matches!(
        &by_path["big.txt"].body,
        LiveDiffFileBody::Oversized { detail, .. } if detail.contains("byte diff preview limit")
    ));

    let argv = fake.argv();
    assert!(argv.contains("status"), "{argv}");
    assert!(argv.contains(&format!("show {TO}")), "{argv}");
    assert!(argv.contains(&format!("show {FROM}")), "{argv}");
    assert_eq!(fake.export_parents().len(), 2, "{argv}");
    for parent in fake.export_parents() {
        assert!(
            !parent.exists(),
            "export parent {parent:?} was not cleaned up"
        );
        assert!(!parent.starts_with(&fake.workspace), "{parent:?}");
    }
    for forbidden in [
        " commit",
        " rollback",
        " switch",
        " merge",
        " recover",
        " branch",
        " propose",
        " digest",
        " run",
        " serve",
    ] {
        assert!(!argv.contains(forbidden), "unexpected {forbidden}: {argv}");
    }

    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains(&format!("parent {FROM}")), "{text}");
    assert!(text.contains(&format!("active {TO}")), "{text}");
    assert!(text.contains("cleanup private export removed"), "{text}");
    assert!(text.contains("config.json · modified"), "{text}");
    assert!(text.contains("old.txt · deleted"), "{text}");
    assert!(text.contains("new.txt · added"), "{text}");
    assert!(text.contains("-old"), "{text}");
    assert!(text.contains("+new"), "{text}");
    assert!(text.contains("-gone"), "{text}");
    assert!(text.contains("+added"), "{text}");
    assert!(text.contains("binary"), "{text}");
    assert!(text.contains("non-text"), "{text}");
    assert!(text.contains("oversized summary"), "{text}");
    assert!(!text.contains("same.txt"), "{text}");
    let narrow = render(&application, 80, 24).join("\n");
    assert!(narrow.contains("DIFF ·"), "{narrow}");
    assert!(narrow.contains("config.json"), "{narrow}");
}

#[test]
fn live_diff_scrolls_through_a_single_long_hunk_at_80x24() {
    use molt_tui::version_workspace::{LiveDiffFileBody, LiveDiffStatus};
    let fake = FakeMolt::new("diff-long");
    simple_diff_fixture(&fake);
    let mut app = fake.diff_app(2, TO, TO, EVENT_2);
    app.refresh_live_diff();
    let LiveDiffStatus::Ready(diff) = &mut app.diff.live.as_mut().unwrap().status else {
        panic!("expected ready fixture");
    };
    let LiveDiffFileBody::Hunks(hunks) = &mut diff.files[0].body else {
        panic!("expected text");
    };
    assert_eq!(hunks.len(), 1);
    let line = hunks[0].lines.last().unwrap().clone();
    hunks[0].lines = (1..=55)
        .map(|n| molt_tui::mock::DiffLine {
            new: Some(n),
            text: format!("row-{n:02}"),
            ..line.clone()
        })
        .collect();
    let frame = |app: &App| render(app, 80, 24).join("\n");
    let first = frame(&app);
    assert!(first.contains("row-01") && !first.contains("row-55"));
    press(&mut app, KeyCode::Char('j'));
    assert_ne!(frame(&app), first);
    press(&mut app, KeyCode::Char('k'));
    assert_eq!(frame(&app), first);
    let mut pages = first;
    for _ in 0..8 {
        press(&mut app, KeyCode::PageDown);
        pages.push_str(&frame(&app));
    }
    for n in 1..=55 {
        assert!(pages.contains(&format!("row-{n:02}")), "skipped row {n}");
    }
    assert!(frame(&app).contains("row-55"));
    press(&mut app, KeyCode::Char('n'));
    assert!(frame(&app).contains("row-01"));
}

#[test]
fn live_diff_pages_binary_and_oversized_summaries_without_hunks_at_80x24() {
    use molt_tui::version_workspace::{
        DiffFileStatus, LiveDiffFile, LiveDiffFileBody, LiveDiffStatus,
    };
    let fake = FakeMolt::new("diff-summaries");
    simple_diff_fixture(&fake);
    let mut app = fake.diff_app(2, TO, TO, EVENT_2);
    app.refresh_live_diff();
    let LiveDiffStatus::Ready(diff) = &mut app.diff.live.as_mut().unwrap().status else {
        panic!("expected ready fixture");
    };
    diff.files = (0..30)
        .map(|i| LiveDiffFile {
            path: format!("item-{i:02}.bin"),
            status: DiffFileStatus::Added,
            body: if i == 29 {
                LiveDiffFileBody::Oversized {
                    old_bytes: None,
                    new_bytes: Some(3000000),
                    detail: "limit".into(),
                }
            } else {
                LiveDiffFileBody::Binary {
                    old_bytes: None,
                    new_bytes: Some(20),
                }
            },
        })
        .collect();
    assert_eq!(diff.hunk_count(), 0);
    let frame = |app: &App| render(app, 80, 24).join("\n");
    let first = frame(&app);
    assert!(first.contains("item-00.bin") && !first.contains("item-29.bin"));
    let mut pages = first.clone();
    for _ in 0..8 {
        press(&mut app, KeyCode::PageDown);
        pages.push_str(&frame(&app));
    }
    assert!(frame(&app).contains("oversized summary"));
    for i in 0..30 {
        assert!(
            pages.contains(&format!("item-{i:02}.bin")),
            "skipped file {i}"
        );
    }
    for _ in 0..8 {
        press(&mut app, KeyCode::PageUp);
        frame(&app);
    }
    assert_eq!(frame(&app), first);
}

#[test]
fn live_diff_blocks_apply_and_restore_without_claiming_success() {
    use molt_tui::version_workspace::LiveDiffStatus;

    let fake = FakeMolt::new("diff-readonly-keys");
    simple_diff_fixture(&fake);
    let mut application = fake.diff_app(2, TO, TO, EVENT_2);
    press(&mut application, KeyCode::Char('R'));
    assert!(matches!(
        application
            .diff
            .live
            .as_ref()
            .map(|outcome| &outcome.status),
        Some(LiveDiffStatus::Ready(_))
    ));

    press(&mut application, KeyCode::Char('a'));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("apply unavailable in live Diff")));
    press(&mut application, KeyCode::Char('r'));
    assert!(!application.diff.restore);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("restore unavailable in live Diff")));
    press(&mut application, KeyCode::Char('o'));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("pager unavailable in live Diff")));

    let text = render(&application, 120, 40).join("\n");
    assert!(!text.contains("patch applied"), "{text}");
    assert!(!text.contains("restored working tree"), "{text}");
    assert!(!text.contains("RESTORE"), "{text}");
    let argv = fake.argv();
    for forbidden in [
        "commit-files",
        "rollback",
        "switch",
        "merge",
        "recover",
        "apply",
    ] {
        assert!(!argv.contains(forbidden), "unexpected {forbidden}: {argv}");
    }
    for parent in fake.export_parents() {
        assert!(
            !parent.exists(),
            "export parent {parent:?} was not cleaned up"
        );
    }
}

#[test]
fn live_diff_empty_workspace_is_explicit_and_read_only() {
    use molt_tui::version_workspace::LiveDiffStatus;

    let fake = FakeMolt::new("diff-empty");
    fake.respond("status", &initial_status_json());
    let mut application = fake.diff_app(0, FROM, FROM, EVENT_2);
    press(&mut application, KeyCode::Char('R'));
    let outcome = application.diff.live.as_ref().unwrap();
    assert!(
        matches!(outcome.status, LiveDiffStatus::Empty(_)),
        "{:?}",
        outcome.status
    );
    assert_eq!(outcome.cleanup, None);
    assert!(!fake.argv().contains("export"), "{}", fake.argv());
    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("LIVE DIFF · EMPTY"), "{text}");
    assert!(!text.contains("+++"), "{text}");
}

#[test]
fn live_diff_rejects_multi_parent_merge_snapshots_as_unsupported() {
    use molt_tui::version_workspace::LiveDiffStatus;

    let fake = FakeMolt::new("diff-merge");
    let hash = test_hash(1);
    fake.respond("status", &status_json(3, NEW, NEW, EVENT_3));
    fake.respond(
        &format!("show-{NEW}"),
        &show_json_files(NEW, &[FROM, SIDE], &[("config.json", &hash, 4)]),
    );
    let mut application = fake.diff_app(3, NEW, NEW, EVENT_3);
    press(&mut application, KeyCode::Char('R'));
    let outcome = application.diff.live.as_ref().unwrap();
    let LiveDiffStatus::Unsupported(detail) = &outcome.status else {
        panic!("expected unsupported, got {:?}", outcome.status);
    };
    assert!(detail.contains("multi-parent"), "{detail}");
    assert_eq!(outcome.cleanup, None);
    assert!(!fake.argv().contains("export"), "{}", fake.argv());
    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("LIVE DIFF · UNSUPPORTED"), "{text}");
    assert!(text.contains("multi-parent"), "{text}");
}

#[test]
fn live_diff_reports_cli_errors_and_export_mismatch_without_partial_state() {
    use molt_tui::version_workspace::LiveDiffStatus;

    let failed = FakeMolt::new("diff-status-error");
    failed.exit("status", 2);
    failed.stderr("status", "error: workspace unavailable\n");
    let mut application = failed.diff_app(2, TO, TO, EVENT_2);
    press(&mut application, KeyCode::Char('R'));
    let outcome = application.diff.live.as_ref().unwrap();
    assert!(
        matches!(outcome.status, LiveDiffStatus::Error(_)),
        "{:?}",
        outcome.status
    );
    assert_eq!(outcome.cleanup, None);
    assert!(!failed.argv().contains("export"), "{}", failed.argv());
    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("LIVE DIFF · ERROR"), "{text}");
    assert!(!text.contains("+++"), "{text}");

    let mismatched = FakeMolt::new("diff-export-mismatch");
    simple_diff_fixture(&mismatched);
    mismatched.respond(
        "export",
        &format!(r#"{{"snapshot":"{SIDE}","tree":"/tmp/wrong"}}"#),
    );
    let mut application = mismatched.diff_app(2, TO, TO, EVENT_2);
    press(&mut application, KeyCode::Char('R'));
    let outcome = application.diff.live.as_ref().unwrap();
    let LiveDiffStatus::Error(detail) = &outcome.status else {
        panic!("expected export mismatch error, got {:?}", outcome.status);
    };
    assert!(detail.contains("does not match requested"), "{detail}");
    assert_eq!(outcome.cleanup.as_deref(), Some("private export removed"));
    let parents = mismatched.export_parents();
    assert_eq!(parents.len(), 1);
    assert!(
        !parents[0].exists(),
        "mismatched export parent was not cleaned"
    );
    for forbidden in ["commit", "rollback", "switch", "merge", "recover"] {
        assert!(
            !mismatched.argv().contains(forbidden),
            "{}",
            mismatched.argv()
        );
    }
}

#[test]
fn live_approval_hides_the_mock_request_and_blocks_decisions() {
    let mut application = live(Screen::Approval);
    assert_eq!(application.unavailable_panel(), Some(Screen::Approval));
    let pending = application.mock.pending_approvals().count();

    press(&mut application, KeyCode::Char('y'));
    press_shift(&mut application, 'A');
    press(&mut application, KeyCode::Char('x'));

    assert_eq!(application.mock.pending_approvals().count(), pending);
    assert!(application.approvals.saved_rules.is_empty());
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("approval unavailable")
            && status.contains("no real permission engine is connected")));

    let text = render(&application, 120, 40).join("\n");
    assert!(text.contains("APPROVAL · unavailable"), "{text}");
    assert!(
        text.contains("no real permission engine is connected"),
        "{text}"
    );
    assert!(!text.contains("proc.exec"), "{text}");
    assert!(!text.contains("cargo test"), "{text}");
    assert!(!text.contains("once (approved)"), "{text}");

    press(&mut application, KeyCode::Esc);
    assert_eq!(application.screen, Screen::Chat);
    assert!(application.composer_focused);
}

#[test]
fn live_chat_keeps_the_composer_and_opens_only_the_unavailable_approval_screen() {
    let mut application = live(Screen::Chat);
    assert!(application.unavailable_panel().is_none());

    press(&mut application, KeyCode::Char('h'));
    press(&mut application, KeyCode::Char('i'));
    assert_eq!(application.input, "hi");

    // `a` opens the panel, but the panel has no real backend and refuses
    // every decision below.
    press(&mut application, KeyCode::Esc);
    press(&mut application, KeyCode::Char('a'));
    assert_eq!(application.screen, Screen::Approval);
    assert_eq!(application.unavailable_panel(), Some(Screen::Approval));

    let pending = application.mock.pending_approvals().count();
    press(&mut application, KeyCode::Char('y'));
    assert_eq!(application.mock.pending_approvals().count(), pending);
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("approval unavailable")));

    press(&mut application, KeyCode::Esc);
    assert_eq!(application.screen, Screen::Chat);
    assert!(application.composer_focused);
    assert_eq!(application.input, "hi");
    assert!(!application.quit);
}

#[test]
fn mock_with_version_workspace_warns_before_activation_and_only_saves_on_confirmation() {
    let fake = FakeMolt::new("mock-connected");
    fake.respond("other", "{}");
    fake.respond("status", &status_json(2, TO, TO, EVENT_2));
    fake.respond("history", &two_commit_history());
    fake.respond("commit", &success_receipt(3, NEW, EVENT_3));
    let cli = molt_tui::Cli::parse(
        [
            "--mock",
            "--version-workspace",
            fake.workspace.to_str().unwrap(),
            "--molt-bin",
            fake.binary.to_str().unwrap(),
        ]
        .into_iter()
        .map(str::to_owned),
    )
    .unwrap();
    assert!(cli.mock);
    let mut app = App::with_screen(cli.color, Screen::Chat);
    app.version_workspace =
        Some(VersionWorkspace::connect(cli.molt_bin, cli.version_workspace.unwrap()).unwrap());
    assert_eq!(app.mode, DataMode::Mock);
    app.handle_key(KeyEvent::new(KeyCode::Char('v'), KeyModifiers::CONTROL));
    assert!(fake.argv().contains("recover"));
    for (key, action) in [('z', "rollback"), ('s', "save")] {
        press(&mut app, KeyCode::Char(key));
        let frame = render(&app, 80, 24).join("\n");
        assert!(frame.contains(&format!("Confirm {action}")), "{frame}");
        assert!(frame.contains("将修改真实本地版本工作区"), "{frame}");
        press(&mut app, KeyCode::Esc);
        assert!(app.version_panel_open);
    }
    assert!(!fake.argv().contains("rollback"));
    press(&mut app, KeyCode::Char('s'));
    assert!(commit_invocations(&fake).is_empty());
    press(&mut app, KeyCode::Char('y'));
    let writes = commit_invocations(&fake);
    assert_eq!(writes.len(), 1);
    assert!(writes[0].contains("--activate"));
    assert!(writes[0].contains(fake.workspace.to_str().unwrap()));
    assert_eq!(
        app.version_workspace
            .unwrap()
            .last_save_receipt
            .as_ref()
            .unwrap()
            .generation,
        3
    );
}

#[test]
fn mixed_mode_help_shows_read_only_tree_and_real_versions_writes() {
    let fake = FakeMolt::new("help-mixed");
    fake.respond("other", "{}");
    fake.respond("status", &status_json(2, TO, TO, EVENT_2));
    fake.respond("history", &two_commit_history());
    let cli = molt_tui::Cli::parse(
        [
            "--mock",
            "--version-workspace",
            fake.workspace.to_str().unwrap(),
            "--molt-bin",
            fake.binary.to_str().unwrap(),
        ]
        .into_iter()
        .map(str::to_owned),
    )
    .unwrap();
    let mut app = App::with_screen(cli.color, Screen::Chat);
    app.version_workspace =
        Some(VersionWorkspace::connect(cli.molt_bin, cli.version_workspace.unwrap()).unwrap());
    app.show_help = true;
    let text = render(&app, 120, 40).join("\n");
    assert!(text.contains("HELP"), "{text}");
    assert!(
        text.contains("Versions writes: s/x/z confirm; b/u direct"),
        "{text}"
    );
    assert!(text.contains("read-only fixed snapshot"), "{text}");
    assert!(
        !text.contains("Tree     j/k · h/l · f · r · p · Space · /"),
        "{text}"
    );

    let mut demo = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    demo.show_help = true;
    let demo_text = render(&demo, 120, 40).join("\n");
    assert!(
        demo_text.contains("Tree     j/k · h/l · f · r · p · Space · /"),
        "{demo_text}"
    );
}

#[test]
fn mock_mode_still_runs_the_demo_actions() {
    let mut tree = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    assert!(tree.unavailable_panel().is_none());
    let sessions = tree.mock.sessions.len();
    press(&mut tree, KeyCode::Char('f'));
    assert_eq!(tree.mock.sessions.len(), sessions + 1);

    let mut settings = App::with_screen(ColorMode::Ansi256, Screen::Settings);
    settings.select_config(1);
    press(&mut settings, KeyCode::Char('a'));
    assert_eq!(settings.mock.active_config, "low/full");
    let text = render(&settings, 120, 40).join("\n");
    assert!(text.contains("CONFIG DAG"), "{text}");
    assert!(text.contains("routing suggest"), "{text}");
    assert!(text.contains("applied low/full (mock)"), "{text}");
    // Mock keeps the detail overlay and routing cycle unaffected.
    press(&mut settings, KeyCode::Char('r'));
    assert_eq!(settings.settings.routing.label(), "auto");
    press(&mut settings, KeyCode::Enter);
    assert!(settings.settings.detail_open);
    assert!(settings.modal());

    let mut approval = App::with_screen(ColorMode::Ansi256, Screen::Approval);
    press(&mut approval, KeyCode::Char('y'));
    assert_eq!(approval.mock.pending_approvals().count(), 0);

    let mut diff = App::with_screen(ColorMode::Ansi256, Screen::Diff);
    press(&mut diff, KeyCode::Char('a'));
    assert!(diff
        .status_text()
        .is_some_and(|status| status.contains("patch applied")));
}

// ---------------------------------------------------------------------------
// C5 file recovery: a fake `molt` CLI drives the rejection matrix, the
// exported tree, the manifest and the exact `commit-files` argv.
// ---------------------------------------------------------------------------

use molt_tui::version_workspace::{
    FileRecoveryOutcome, FileRecoveryReport, VersionHistory, VersionWorkspace,
};
use std::fs;
use std::path::PathBuf;

const STATE_ID: &str = "state-1";
const FROM: &str = "1111111111111111111111111111111111111111111111111111111111111111";
const TO: &str = "2222222222222222222222222222222222222222222222222222222222222222";
const NEW: &str = "3333333333333333333333333333333333333333333333333333333333333333";
const SIDE: &str = "9999999999999999999999999999999999999999999999999999999999999999";
const BEFORE: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const HASH: &str = "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
const EVENT_1: &str = "sha256:4444444444444444444444444444444444444444444444444444444444444444";
const EVENT_2: &str = "sha256:5555555555555555555555555555555555555555555555555555555555555555";
const EVENT_3: &str = "sha256:6666666666666666666666666666666666666666666666666666666666666666";
const EVENT_4: &str = "sha256:7777777777777777777777777777777777777777777777777777777777777777";
const REQUEST_ID: &str = "synthetic-recovery-1234";

/// Linux duplicates every open descriptor into a forked child. If the test
/// process itself opens a fake CLI script for writing, a concurrent test's
/// fork can inherit that write descriptor, and an `execve` of the script while
/// the child is still between fork and exec fails with ETXTBSY. Writing the
/// script from a short-lived helper process keeps the test process free of
/// writable descriptors to executable files, so concurrent spawns need no
/// global lock and tests keep running in parallel.
fn write_executable_script(path: &std::path::Path, script: &str) {
    use std::io::Write;
    use std::process::{Command, Stdio};

    let mut writer = Command::new("/bin/sh")
        .arg("-c")
        .arg("umask 077 && cat > \"$1\" && chmod 755 \"$1\"")
        .arg("molt-tui-fake-writer")
        .arg(path)
        .stdin(Stdio::piped())
        .spawn()
        .expect("start fake molt script writer");
    writer
        .stdin
        .take()
        .expect("fake molt script writer stdin")
        .write_all(script.as_bytes())
        .expect("write fake molt script");
    let status = writer.wait().expect("wait for fake molt script writer");
    assert!(status.success(), "fake molt script writer failed: {status}");
}

fn press_b(application: &mut App) {
    application.handle_key(KeyEvent::new(KeyCode::Char('b'), KeyModifiers::NONE));
}

struct FakeMolt {
    directory: PathBuf,
    binary: PathBuf,
    workspace: PathBuf,
}

impl FakeMolt {
    fn new(label: &str) -> Self {
        let directory = std::env::temp_dir().join(format!(
            "molt-tui-fake-{label}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let workspace = directory.join("workspace");
        fs::create_dir_all(&workspace).unwrap();
        fs::create_dir_all(directory.join("tree")).unwrap();
        let binary = directory.join("molt");
        let script = format!(
            r#"#!/bin/sh
DIR='{dir}'
printf '%s\n' "$*" >> "$DIR/argv.log"
cmd="$4"
resp=""
codefile=""
errfile=""
case "$cmd" in
  status)
    n=0
    if [ -f "$DIR/status.count" ]; then n=$(cat "$DIR/status.count"); fi
    n=$((n+1))
    printf '%s' "$n" > "$DIR/status.count"
    resp="$DIR/status-$n.json"
    codefile="$DIR/status-$n.exit"
    errfile="$DIR/status-$n.err"
    if [ ! -f "$resp" ]; then resp="$DIR/status.json"; fi
    if [ ! -f "$codefile" ]; then codefile="$DIR/status.exit"; fi
    if [ ! -f "$errfile" ]; then errfile="$DIR/status.err"; fi
    ;;
  history)
    resp="$DIR/history.json"; codefile="$DIR/history.exit"; errfile="$DIR/history.err" ;;
  show)
    resp="$DIR/show-$5.json"; codefile="$DIR/show.exit"; errfile="$DIR/show.err"
    if [ ! -f "$resp" ]; then resp="$DIR/show.json"; fi
    ;;
  export)
    into=""
    prev=""
    for a in "$@"; do
      if [ "$prev" = "--into" ]; then into="$a"; fi
      prev="$a"
    done
    printf '%s\n' "$into" >> "$DIR/export-parents.log"
    if [ -f "$DIR/export.json" ]; then
      resp="$DIR/export.json"; codefile="$DIR/export.exit"; errfile="$DIR/export.err"
    else
      if [ -d "$DIR/trees/$5" ]; then
        slot="$into/molt-tree-$5"
        tree="$slot/project"
        mkdir -p "$tree"
        chmod 700 "$slot"
        cp -R "$DIR/trees/$5/." "$tree/"
      else
        tree="$into/molt-tree-fixture/project"
        mkdir -p "$tree"
        chmod 700 "$into/molt-tree-fixture"
        cp -R "$DIR/tree/." "$tree/"
      fi
      find "$tree" -type d -exec chmod 500 {{}} +
      find "$tree" -type f -exec chmod 400 {{}} +
      printf '{{"snapshot":"%s","tree":"%s"}}\n' "$5" "$tree"
      exit 0
    fi
    ;;
  switch)
    cp "$DIR/switched.json" "$DIR/status.json"
    resp="$DIR/switch.json"; codefile="$DIR/switch.exit"; errfile="$DIR/switch.err" ;;
  commit-files)
    resp="$DIR/commit.json"; codefile="$DIR/commit.exit"; errfile="$DIR/commit.err"
    prev=""
    for a in "$@"; do
      if [ "$prev" = "--manifest" ]; then cp "$a" "$DIR/manifest.json"; fi
      if [ "$prev" = "--root" ]; then printf '%s' "$a" > "$DIR/root.txt"; fi
      prev="$a"
    done
    ;;
  *)
    resp="$DIR/other.json"; codefile="$DIR/other.exit"; errfile="$DIR/other.err" ;;
esac
if [ "$cmd" = "commit-files" ] && [ -f "$DIR/signal" ]; then kill -TERM $$; sleep 1; fi
if [ -f "$errfile" ]; then cat "$errfile" >&2; fi
if [ -f "$resp" ]; then cat "$resp"; fi
if [ -f "$codefile" ]; then exit "$(cat "$codefile")"; fi
exit 0
"#,
            dir = directory.display()
        );
        write_executable_script(&binary, &script);
        Self {
            directory,
            binary,
            workspace,
        }
    }

    fn respond(&self, name: &str, body: &str) {
        fs::write(self.directory.join(format!("{name}.json")), body).unwrap();
    }

    fn exit(&self, name: &str, code: i32) {
        fs::write(
            self.directory.join(format!("{name}.exit")),
            code.to_string(),
        )
        .unwrap();
    }

    fn stderr(&self, name: &str, text: &str) {
        fs::write(self.directory.join(format!("{name}.err")), text).unwrap();
    }

    fn signal(&self) {
        fs::write(self.directory.join("signal"), "term").unwrap();
    }

    fn tree_file(&self, path: &str, contents: &str) {
        let path = self.directory.join("tree").join(path);
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).unwrap();
        }
        fs::write(path, contents).unwrap();
    }

    fn snapshot_file(&self, snapshot: &str, path: &str, contents: impl AsRef<[u8]>) {
        let path = self.directory.join("trees").join(snapshot).join(path);
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).unwrap();
        }
        fs::write(path, contents).unwrap();
    }

    fn export_parents(&self) -> Vec<PathBuf> {
        fs::read_to_string(self.directory.join("export-parents.log"))
            .unwrap_or_default()
            .lines()
            .map(PathBuf::from)
            .collect()
    }

    fn argv(&self) -> String {
        fs::read_to_string(self.directory.join("argv.log")).unwrap_or_default()
    }

    fn manifest(&self) -> String {
        fs::read_to_string(self.directory.join("manifest.json")).unwrap_or_default()
    }

    fn exported_root(&self) -> PathBuf {
        PathBuf::from(
            fs::read_to_string(self.directory.join("root.txt"))
                .expect("commit-files received --root"),
        )
    }

    fn workspace(
        &self,
        generation: u64,
        active: &str,
        main_head: &str,
        last_event: &str,
    ) -> VersionWorkspace {
        VersionWorkspace {
            binary: self.binary.clone(),
            workspace: self.workspace.clone(),
            state_id: STATE_ID.to_owned(),
            generation,
            active_snapshot: Some(active.to_owned()),
            last_event: Some(last_event.to_owned()),
            main_head: Some(main_head.to_owned()),
            history_view: VersionHistory::default(),
            pending_request: None,
            last_save_receipt: None,
            last_file_recovery: None,
            detail: Vec::new(),
            draft: String::new(),
            editing: false,
            pinned_reader: None,
            reader_parent: None,
            reader_tree: None,
            reader_snapshot: None,
            reader_files: Vec::new(),
            reader_selected: 0,
            reader_preview: String::new(),
            retired_reader_parents: Vec::new(),
        }
    }

    fn app(&self, generation: u64, active: &str, main_head: &str, last_event: &str) -> App {
        let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
        application.mode = DataMode::Live;
        application.version_workspace =
            Some(self.workspace(generation, active, main_head, last_event));
        application.version_panel_open = true;
        application
    }

    fn diff_app(&self, generation: u64, active: &str, main_head: &str, last_event: &str) -> App {
        let mut application = App::with_screen(ColorMode::Ansi256, Screen::Diff);
        application.mode = DataMode::Live;
        application.version_workspace =
            Some(self.workspace(generation, active, main_head, last_event));
        application
    }
}

impl Drop for FakeMolt {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.directory);
    }
}

fn status_json(generation: u64, active: &str, main: &str, last_event: &str) -> String {
    format!(
        r#"{{"state_id":"{STATE_ID}","generation":{generation},"current":{{"generation":{generation}}},"active":"{active}","last_event":"{last_event}","branches":{{"main":"{main}"}},"pending_request":null}}"#
    )
}

fn initial_status_json() -> String {
    format!(
        r#"{{"state_id":"{STATE_ID}","generation":0,"current":null,"active":null,"last_event":null,"branches":{{}},"pending_request":null}}"#
    )
}

#[allow(clippy::too_many_arguments)]
fn event(
    event: &str,
    generation: u64,
    action: &str,
    from: Option<&str>,
    to: &str,
    active_after: &str,
    branch: &str,
    previous_head: Option<&str>,
    parents: &[&str],
) -> String {
    let from = from
        .map(|value| format!("\"{value}\""))
        .unwrap_or_else(|| "null".to_owned());
    let previous_head = previous_head
        .map(|value| format!("\"{value}\""))
        .unwrap_or_else(|| "null".to_owned());
    let parents = parents
        .iter()
        .map(|parent| format!("\"{parent}\""))
        .collect::<Vec<_>>()
        .join(",");
    let base = if generation == 1 {
        "null".to_owned()
    } else {
        format!(r#"{{"generation":{}}}"#, generation - 1)
    };
    format!(
        r#"{{"event":"{event}","generation":{generation},"action":"{action}","from":{from},"to":"{to}","active_after":"{active_after}","branch":"{branch}","previous_head":{previous_head},"parents":[{parents}],"base":{base}}}"#
    )
}

fn history_json(events: &[String]) -> String {
    format!("[{}]", events.join(","))
}

fn two_commit_history() -> String {
    history_json(&[
        event(EVENT_1, 1, "commit", None, FROM, FROM, "main", None, &[]),
        event(
            EVENT_2,
            2,
            "commit",
            Some(FROM),
            TO,
            TO,
            "main",
            Some(FROM),
            &[],
        ),
    ])
}

fn show_json(snapshot: &str, parents: &[&str], files: &[(&str, u64)]) -> String {
    let parents = parents
        .iter()
        .map(|parent| format!("\"{parent}\""))
        .collect::<Vec<_>>()
        .join(",");
    let files = files
        .iter()
        .map(|(path, size)| format!(r#""{path}":{{"sha256":"{HASH}","size":{size}}}"#))
        .collect::<Vec<_>>()
        .join(",");
    format!(
        r#"{{"snapshot":"{snapshot}","descriptor":{{"parents":[{parents}]}},"files":{{{files}}}}}"#
    )
}

fn test_hash(seed: u8) -> String {
    format!("sha256:{}", format!("{seed:02x}").repeat(32))
}

fn show_json_files(snapshot: &str, parents: &[&str], files: &[(&str, &str, u64)]) -> String {
    let parents = parents
        .iter()
        .map(|parent| format!("\"{parent}\""))
        .collect::<Vec<_>>()
        .join(",");
    let files = files
        .iter()
        .map(|(path, sha256, size)| format!(r#""{path}":{{"sha256":"{sha256}","size":{size}}}"#))
        .collect::<Vec<_>>()
        .join(",");
    format!(
        r#"{{"snapshot":"{snapshot}","descriptor":{{"parents":[{parents}]}},"files":{{{files}}}}}"#
    )
}

fn simple_diff_fixture(fake: &FakeMolt) {
    let old_hash = test_hash(1);
    let new_hash = test_hash(2);
    fake.respond("status", &status_json(2, TO, TO, EVENT_2));
    fake.respond(
        &format!("show-{TO}"),
        &show_json_files(TO, &[FROM], &[("config.json", &new_hash, 4)]),
    );
    fake.respond(
        &format!("show-{FROM}"),
        &show_json_files(FROM, &[], &[("config.json", &old_hash, 4)]),
    );
    fake.snapshot_file(FROM, "config.json", b"old\n");
    fake.snapshot_file(TO, "config.json", b"new\n");
}

fn success_receipt(generation: u64, snapshot: &str, event: &str) -> String {
    format!(
        r#"{{"changed":true,"current":{{"generation":{generation}}},"snapshot":"{snapshot}","event":"{event}","request_id":"{REQUEST_ID}"}}"#
    )
}

fn standard_target(fake: &FakeMolt) {
    fake.respond("status", &status_json(2, TO, TO, EVENT_2));
    fake.respond("history", &two_commit_history());
    fake.respond(
        &format!("show-{FROM}"),
        &show_json(FROM, &[BEFORE], &[("config.json", 5), ("old.txt", 3)]),
    );
    fake.respond(
        &format!("show-{TO}"),
        &show_json(TO, &[FROM], &[("config.json", 5)]),
    );
    fake.tree_file("config.json", "hello");
    fake.tree_file("old.txt", "old");
}

fn report(application: &App) -> &FileRecoveryReport {
    application
        .version_workspace
        .as_ref()
        .unwrap()
        .last_file_recovery
        .as_ref()
        .expect("b records a report")
}

fn assert_outcome(application: &App, expected: FileRecoveryOutcome) {
    let report = report(application);
    assert_eq!(report.outcome, expected, "{:?}", report.lines);
}

fn commit_invocations(fake: &FakeMolt) -> Vec<String> {
    fake.argv()
        .lines()
        .filter(|line| line.contains("commit-files"))
        .map(str::to_owned)
        .collect()
}

#[test]
fn file_recovery_commits_the_previous_main_tree_once() {
    let fake = FakeMolt::new("restore");
    standard_target(&fake);
    fake.respond("commit", &success_receipt(3, NEW, EVENT_3));
    fake.respond("status-3", &status_json(3, NEW, NEW, EVENT_3));

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Restored);
    let workspace = application.version_workspace.as_ref().unwrap();
    assert_eq!(workspace.generation, 3);
    assert_eq!(workspace.main_head.as_deref(), Some(NEW));
    assert!(workspace
        .detail
        .iter()
        .any(|line| line.contains("request ID") && line.contains(REQUEST_ID)));
    assert!(application
        .status_text()
        .is_some_and(|status| status.contains("committed · generation 3")));

    let commits = commit_invocations(&fake);
    assert_eq!(commits.len(), 1, "{}", fake.argv());
    let commit = &commits[0];
    for token in [
        "version --workspace",
        "commit-files",
        "--root",
        "molt-tree-fixture/project",
        "--manifest",
        "--branch main",
        "--expect-generation 2",
        "--expect-head 2222222222222222222222222222222222222222222222222222222222222222",
        "--activate",
        "--reason",
        "--reason-source",
        "--include-request-id",
    ] {
        assert!(commit.contains(token), "missing {token}: {commit}");
    }
    assert!(!fake.argv().contains("rollback"), "{}", fake.argv());
    assert_eq!(fake.manifest(), r#"["config.json","old.txt"]"#);
    let parent = fake
        .exported_root()
        .parent()
        .and_then(|slot| slot.parent())
        .map(std::path::Path::to_path_buf)
        .unwrap();
    assert!(!parent.exists(), "recovery tree was not cleaned up");
}

#[test]
fn file_recovery_rejects_a_stale_panel_baseline_before_history() {
    let fake = FakeMolt::new("baseline");
    fake.respond("status", &status_json(5, TO, TO, EVENT_2));

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(report(&application).lines[2].contains("generation 5"));
    assert!(fake.argv().contains("status"), "{}", fake.argv());
    assert!(!fake.argv().contains("history"), "{}", fake.argv());
    assert!(commit_invocations(&fake).is_empty());
    assert_eq!(
        application.version_workspace.as_ref().unwrap().generation,
        2
    );
}

#[test]
fn file_recovery_refuses_to_run_while_a_pending_request_is_cached() {
    let fake = FakeMolt::new("pending");
    let mut application = fake.app(2, TO, TO, EVENT_2);
    application
        .version_workspace
        .as_mut()
        .unwrap()
        .pending_request = Some("synthetic-other".to_owned());

    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(report(&application).lines[2].contains("another request is pending"));
    assert!(fake.argv().is_empty(), "{}", fake.argv());
}

#[test]
fn file_recovery_rejects_a_switch_back_to_main() {
    let fake = FakeMolt::new("switch");
    fake.respond("status", &status_json(4, FROM, FROM, EVENT_4));
    fake.respond(
        "history",
        &history_json(&[
            event(EVENT_1, 1, "commit", None, FROM, FROM, "main", None, &[]),
            event(
                EVENT_2,
                2,
                "create-branch",
                Some(FROM),
                SIDE,
                FROM,
                "side",
                Some(FROM),
                &[FROM],
            ),
            event(
                EVENT_3,
                3,
                "switch",
                Some(FROM),
                SIDE,
                SIDE,
                "side",
                Some(SIDE),
                &[],
            ),
            event(
                EVENT_4,
                4,
                "switch",
                Some(SIDE),
                FROM,
                FROM,
                "main",
                Some(FROM),
                &[],
            ),
        ]),
    );

    let mut application = fake.app(4, FROM, FROM, EVENT_4);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(
        report(&application)
            .lines
            .iter()
            .any(|line| line.contains("was `switch`")),
        "{:?}",
        report(&application).lines
    );
    assert!(commit_invocations(&fake).is_empty());
}

#[test]
fn file_recovery_rejects_a_side_branch_write_that_activated_main() {
    let fake = FakeMolt::new("side");
    fake.respond("status", &status_json(4, TO, TO, EVENT_4));
    fake.respond(
        "history",
        &history_json(&[
            event(EVENT_1, 1, "commit", None, FROM, FROM, "main", None, &[]),
            event(
                EVENT_2,
                2,
                "create-branch",
                Some(FROM),
                SIDE,
                FROM,
                "side",
                Some(FROM),
                &[FROM],
            ),
            event(
                EVENT_3,
                3,
                "commit",
                Some(FROM),
                SIDE,
                SIDE,
                "side",
                Some(SIDE),
                &[FROM],
            ),
            event(
                EVENT_4,
                4,
                "commit",
                Some(SIDE),
                TO,
                TO,
                "main",
                Some(FROM),
                &[FROM],
            ),
        ]),
    );
    fake.respond(
        &format!("show-{TO}"),
        &show_json(TO, &[FROM], &[("config.json", 5)]),
    );

    let mut application = fake.app(4, TO, TO, EVENT_4);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(commit_invocations(&fake).is_empty());
    assert!(!fake.argv().contains("export"), "{}", fake.argv());
}

#[test]
fn file_recovery_rejects_an_empty_initial_parent() {
    let fake = FakeMolt::new("initial");
    fake.respond("status", &status_json(1, FROM, FROM, EVENT_1));
    fake.respond(
        "history",
        &history_json(&[event(
            EVENT_1,
            1,
            "commit",
            None,
            FROM,
            FROM,
            "main",
            None,
            &[],
        )]),
    );

    let mut application = fake.app(1, FROM, FROM, EVENT_1);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("no snapshot parent")));
    assert!(commit_invocations(&fake).is_empty());
}

#[test]
fn file_recovery_rejects_an_echo_target() {
    let fake = FakeMolt::new("echo");
    standard_target(&fake);
    fake.respond(
        &format!("show-{FROM}"),
        &format!(r#"{{"snapshot":"{FROM}","descriptor":{{"parents":[]}}}}"#),
    );

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("no managed files")));
    assert!(commit_invocations(&fake).is_empty());
}

#[test]
fn file_recovery_rejects_invalid_paths_sizes_and_extra_tree_files() {
    for (label, files, extra) in [
        ("traversal", vec![("../evil", 1u64)], false),
        ("oversize", vec![("big.bin", 300_000u64)], false),
        ("extra", vec![("config.json", 5u64)], true),
    ] {
        let fake = FakeMolt::new(label);
        standard_target(&fake);
        fake.respond(&format!("show-{FROM}"), &show_json(FROM, &[BEFORE], &files));
        if extra {
            fake.tree_file("unexpected.txt", "extra");
        }
        let mut application = fake.app(2, TO, TO, EVENT_2);
        press_b(&mut application);
        assert_outcome(&application, FileRecoveryOutcome::Rejected);
        assert!(commit_invocations(&fake).is_empty(), "{label}");
        assert!(
            !fake.argv().contains("commit-files"),
            "{label}: {}",
            fake.argv()
        );
    }
}

#[test]
fn file_recovery_rejects_an_export_tree_outside_the_private_parent() {
    let fake = FakeMolt::new("export-path");
    standard_target(&fake);
    fake.respond(
        "export",
        &format!(r#"{{"snapshot":"{FROM}","tree":"/tmp/not-the-export-parent/project"}}"#),
    );

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(report(&application).lines[1].contains("export tree"));
    assert!(commit_invocations(&fake).is_empty());
}

#[test]
fn file_recovery_rejects_a_status_drift_after_the_target_is_prepared() {
    let fake = FakeMolt::new("confirm");
    standard_target(&fake);
    fake.respond("status-2", &status_json(3, TO, TO, EVENT_3));

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(report(&application).lines[1].contains("confirm"));
    assert!(commit_invocations(&fake).is_empty());
    assert!(!fake.argv().contains("rollback"), "{}", fake.argv());
}

#[test]
fn file_recovery_reports_no_effect_for_the_current_head_tree() {
    let fake = FakeMolt::new("no-effect");
    standard_target(&fake);
    fake.respond(
        "commit",
        &format!(
            r#"{{"changed":false,"current":{{"generation":2}},"snapshot":"{TO}","event":null}}"#
        ),
    );

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::NoEffect);
    assert!(report(&application).lines[0].contains("no effect"));
    assert_eq!(
        application.version_workspace.as_ref().unwrap().generation,
        2
    );
    assert_eq!(commit_invocations(&fake).len(), 1);
    assert!(!fake.argv().contains("rollback"), "{}", fake.argv());
}

#[test]
fn file_recovery_classifies_a_stale_conflict_without_retrying() {
    let fake = FakeMolt::new("stale");
    standard_target(&fake);
    fake.exit("commit", 3);
    fake.stderr("commit", "error: stale generation 2\n");

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(
        report(&application).lines[0].contains("stale main"),
        "{:?}",
        report(&application).lines
    );
    assert_eq!(commit_invocations(&fake).len(), 1);
    assert!(!fake.argv().contains("rollback"), "{}", fake.argv());
}

#[test]
fn file_recovery_does_not_guess_an_unclassified_exit_3() {
    let fake = FakeMolt::new("exit3");
    standard_target(&fake);
    fake.exit("commit", 3);
    fake.stderr("commit", "error: resource temporarily unavailable\n");

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Unknown);
    assert!(report(&application).lines[0].contains("result unknown"));
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("not classified")));
    assert_eq!(commit_invocations(&fake).len(), 1);
}

#[test]
fn file_recovery_reports_runtime_failures_and_signals_as_unknown() {
    let fake = FakeMolt::new("runtime");
    standard_target(&fake);
    fake.exit("commit", 1);
    fake.stderr("commit", "error: kernel unavailable\n");

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);
    assert_outcome(&application, FileRecoveryOutcome::Unknown);
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("do not retry")));
    assert_eq!(commit_invocations(&fake).len(), 1);
    drop(application);

    let signaling = FakeMolt::new("signal");
    standard_target(&signaling);
    signaling.signal();

    let mut application = signaling.app(2, TO, TO, EVENT_2);
    press_b(&mut application);
    assert_outcome(&application, FileRecoveryOutcome::Unknown);
    assert!(
        report(&application)
            .lines
            .iter()
            .any(|line| line.contains("signal 15")),
        "{:?}",
        report(&application).lines
    );
    assert_eq!(commit_invocations(&signaling).len(), 1);
}

#[test]
fn file_recovery_distinguishes_foreign_pending_from_its_own_recovery() {
    let foreign = FakeMolt::new("foreign-pending");
    standard_target(&foreign);
    foreign.exit("commit", 4);
    foreign.stderr(
        "commit",
        "error: pending request synthetic-other; query request-status or run recover\n",
    );
    let mut application = foreign.app(2, TO, TO, EVENT_2);
    press_b(&mut application);
    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert_eq!(
        report(&application).request_id.as_deref(),
        Some("synthetic-other")
    );
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("not submitted by b")));
    assert!(!report(&application)
        .lines
        .iter()
        .any(|line| line.contains("request ID synthetic-other")));
    drop(application);

    let own = FakeMolt::new("own-recovery");
    standard_target(&own);
    own.exit("commit", 4);
    own.stderr(
        "commit",
        &format!("error: request {REQUEST_ID} needs recovery\n"),
    );
    let mut application = own.app(2, TO, TO, EVENT_2);
    press_b(&mut application);
    assert_outcome(&application, FileRecoveryOutcome::Unknown);
    assert_eq!(report(&application).request_id.as_deref(), Some(REQUEST_ID));
    assert!(report(&application).lines[0].contains("do not retry"));
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("request-status")));
}

#[test]
fn file_recovery_treats_an_incomplete_receipt_as_unknown() {
    let fake = FakeMolt::new("receipt");
    standard_target(&fake);
    fake.respond(
        "commit",
        &format!(
            r#"{{"changed":true,"current":{{"generation":3}},"snapshot":"{NEW}","event":"{EVENT_3}"}}"#
        ),
    );

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Unknown);
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("request ID")));
    assert_eq!(commit_invocations(&fake).len(), 1);
}

#[test]
fn file_recovery_empty_target_submits_an_empty_manifest() {
    let fake = FakeMolt::new("empty");
    fake.respond("status", &status_json(2, TO, TO, EVENT_2));
    fake.respond("history", &two_commit_history());
    fake.respond(&format!("show-{FROM}"), &show_json(FROM, &[BEFORE], &[]));
    fake.respond(
        &format!("show-{TO}"),
        &show_json(TO, &[FROM], &[("config.json", 5)]),
    );
    fake.respond("commit", &success_receipt(3, NEW, EVENT_3));
    fake.respond("status-3", &status_json(3, NEW, NEW, EVENT_3));

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Restored);
    assert_eq!(fake.manifest(), "[]");
    assert_eq!(commit_invocations(&fake).len(), 1);
}

#[test]
fn file_recovery_rejects_a_generation_zero_workspace() {
    let fake = FakeMolt::new("zero");
    fake.respond("status", &initial_status_json());
    fake.respond("history", "[]");

    let mut application = fake.app(0, FROM, FROM, EVENT_1);
    application
        .version_workspace
        .as_mut()
        .unwrap()
        .active_snapshot = None;
    application.version_workspace.as_mut().unwrap().last_event = None;
    application.version_workspace.as_mut().unwrap().main_head = None;

    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(
        report(&application)
            .lines
            .iter()
            .any(|line| line.contains("no committed generation")),
        "{:?}",
        report(&application).lines
    );
    assert!(commit_invocations(&fake).is_empty());
}

#[test]
fn file_recovery_rejects_history_without_an_active_change() {
    let fake = FakeMolt::new("no-target");
    fake.respond("status", &status_json(1, FROM, FROM, EVENT_1));
    fake.respond(
        "history",
        &history_json(&[event(
            EVENT_1,
            1,
            "commit",
            Some(FROM),
            FROM,
            FROM,
            "main",
            None,
            &[],
        )]),
    );

    let mut application = fake.app(1, FROM, FROM, EVENT_1);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("no event changed the active snapshot")));
    assert!(commit_invocations(&fake).is_empty());
}

fn assert_no_recovery_side_effects(fake: &FakeMolt, application: &App, expected: &str) {
    assert_outcome(application, FileRecoveryOutcome::Rejected);
    assert!(
        report(application)
            .lines
            .iter()
            .any(|line| line.contains(expected)),
        "{:?}",
        report(application).lines
    );
    let argv = fake.argv();
    assert!(
        !argv
            .lines()
            .any(|line| line.split_whitespace().nth(3) == Some("export")),
        "{argv}"
    );
    assert!(commit_invocations(fake).is_empty(), "{argv}");
}

#[test]
fn file_recovery_rejects_a_selected_event_whose_from_breaks_the_predecessor_link() {
    let fake = FakeMolt::new("broken-link");
    fake.respond("status", &status_json(2, TO, TO, EVENT_2));
    fake.respond(
        "history",
        &history_json(&[
            event(EVENT_1, 1, "commit", None, FROM, BEFORE, "main", None, &[]),
            event(
                EVENT_2,
                2,
                "commit",
                Some(FROM),
                TO,
                TO,
                "main",
                Some(FROM),
                &[],
            ),
        ]),
    );

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_no_recovery_side_effects(
        &fake,
        &application,
        "does not start from the snapshot the previous event left active",
    );
}

#[test]
fn file_recovery_rejects_a_selected_event_that_omits_its_from_link() {
    let fake = FakeMolt::new("missing-link");
    fake.respond("status", &status_json(2, TO, TO, EVENT_2));
    fake.respond(
        "history",
        &history_json(&[
            event(EVENT_1, 1, "commit", None, FROM, FROM, "main", None, &[]),
            event(EVENT_2, 2, "commit", None, TO, TO, "main", Some(FROM), &[]),
        ]),
    );

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_no_recovery_side_effects(
        &fake,
        &application,
        "does not start from the snapshot the previous event left active",
    );
}

#[test]
fn file_recovery_rejects_workspace_replacement_and_history_binding_drift() {
    let replaced = FakeMolt::new("replaced");
    replaced.respond(
        "status",
        &format!(
            r#"{{"state_id":"state-2","generation":2,"current":{{"generation":2}},"active":"{TO}","last_event":"{EVENT_2}","branches":{{"main":"{TO}"}},"pending_request":null}}"#
        ),
    );
    let mut application = replaced.app(2, TO, TO, EVENT_2);
    press_b(&mut application);
    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("state_id state-2")));
    assert!(commit_invocations(&replaced).is_empty());
    drop(application);
    drop(replaced);

    let unbound = FakeMolt::new("unbound");
    unbound.respond("status", &status_json(2, TO, TO, EVENT_2));
    unbound.respond(
        "history",
        &history_json(&[
            event(EVENT_1, 1, "commit", None, FROM, FROM, "main", None, &[]),
            event(
                EVENT_2,
                2,
                "commit",
                Some(FROM),
                TO,
                FROM,
                "main",
                Some(FROM),
                &[],
            ),
        ]),
    );
    let mut application = unbound.app(2, TO, TO, EVENT_2);
    press_b(&mut application);
    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("does not end at the status active")));
    assert!(commit_invocations(&unbound).is_empty());
}

#[test]
fn file_recovery_rejects_a_status_whose_current_generation_disagrees() {
    let fake = FakeMolt::new("current");
    fake.respond(
        "status",
        &format!(
            r#"{{"state_id":"{STATE_ID}","generation":2,"current":{{"generation":1}},"active":"{TO}","last_event":"{EVENT_2}","branches":{{"main":"{TO}"}},"pending_request":null}}"#
        ),
    );

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert_eq!(report(&application).lines[1], "stage read status");
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("current generation")));
    assert!(commit_invocations(&fake).is_empty());
}

#[test]
fn file_recovery_rejects_an_export_without_a_tree_path() {
    let fake = FakeMolt::new("export-missing");
    standard_target(&fake);
    fake.respond("export", &format!(r#"{{"snapshot":"{FROM}"}}"#));

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(report(&application)
        .lines
        .iter()
        .any(|line| line.contains("export omitted the tree path")));
    assert!(commit_invocations(&fake).is_empty());
}

#[test]
fn file_recovery_reports_exit_2_as_an_input_rejection() {
    let fake = FakeMolt::new("exit2");
    standard_target(&fake);
    fake.exit("commit", 2);
    fake.stderr("commit", "error: invalid managed path: ../evil\n");

    let mut application = fake.app(2, TO, TO, EVENT_2);
    press_b(&mut application);

    assert_outcome(&application, FileRecoveryOutcome::Rejected);
    assert!(report(&application).lines[0].contains("input or workspace refused"));
    assert_eq!(commit_invocations(&fake).len(), 1);
    assert!(!fake.argv().contains("rollback"), "{}", fake.argv());
}

/// Multiple worker threads create fresh fake CLI fixtures while other workers
/// spawn the fake CLI. Before the fixture stopped opening executable scripts
/// from the test process, a fork in one worker could inherit another worker's
/// write descriptor and make `execve` fail with ETXTBSY.
#[test]
fn parallel_fake_molt_fixtures_and_spawns_do_not_hit_text_file_busy() {
    use std::sync::{Arc, Barrier};

    const WORKERS: usize = 8;
    const ITERATIONS: usize = 16;
    const SPAWNS_PER_FIXTURE: usize = 2;

    let barrier = Arc::new(Barrier::new(WORKERS));
    let handles = (0..WORKERS)
        .map(|worker| {
            let barrier = Arc::clone(&barrier);
            std::thread::spawn(move || {
                barrier.wait();
                for round in 0..ITERATIONS {
                    let fake = FakeMolt::new(&format!("stress-{worker}-{round}"));
                    fake.respond("status", &initial_status_json());
                    let mut workspace = fake.workspace(0, "", "", "");
                    for attempt in 0..SPAWNS_PER_FIXTURE {
                        workspace.refresh().unwrap_or_else(|error| {
                            panic!("worker {worker} round {round} spawn {attempt}: {error:#}")
                        });
                    }
                }
            })
        })
        .collect::<Vec<_>>();
    for handle in handles {
        handle.join().expect("fake molt stress worker panicked");
    }
}
