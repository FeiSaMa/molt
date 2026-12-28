//! Full-frame rendering tests using Ratatui's `TestBackend`.

use molt_tui::provider::ProviderConfig;
use molt_tui::theme::Theme;
use molt_tui::{app, logo, mascot, App, ColorMode, DataMode, Screen};
use ratatui::{backend::TestBackend, style::Color, Terminal};
use std::process::Command;
use unicode_width::UnicodeWidthStr;

fn render_app(application: &App, width: u16, height: u16) -> Vec<String> {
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

fn render(screen: Screen, width: u16, height: u16) -> Vec<String> {
    let application = App::with_screen(ColorMode::Ansi256, screen);
    render_app(&application, width, height)
}

fn run_binary(args: &[&str]) -> String {
    let output = Command::new(env!("CARGO_BIN_EXE_molt-tui"))
        .args(args)
        .output()
        .expect("molt-tui binary should run");
    assert!(
        output.status.success(),
        "molt-tui {args:?} failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    String::from_utf8(output.stdout).expect("stdout is utf-8")
}

#[test]
fn chat_frame_at_120x40_has_shell_and_sidebar() {
    let lines = render(Screen::Chat, 120, 40);
    let text = lines.join("\n");
    for marker in ["molt", "SESSIONS", "MCP", "context", ">"] {
        assert!(text.contains(marker), "missing `{marker}` in:\n{text}");
    }
    assert!(
        text.contains("auto/config-B"),
        "sidebar fork missing:\n{text}"
    );
    assert!(
        text.contains("cargo test -p molt-tui"),
        "mock chat missing:\n{text}"
    );
}

#[test]
fn live_mode_marks_demo_panels_unavailable_and_hides_their_mock_content() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    application.mode = molt_tui::DataMode::Live;
    let chat = render_app(&application, 120, 40).join("\n");
    assert!(
        chat.contains("live chat · demo panels unavailable"),
        "{chat}"
    );
    assert!(chat.contains("MCP · demo only"), "{chat}");
    assert!(chat.contains("CONFIG · demo only"), "{chat}");

    for (screen, reason, absent) in [
        (
            Screen::Tree,
            "no real session-tree store is connected",
            "demo-6",
        ),
        (Screen::Diff, "no real diff backend is connected", "+++"),
        (
            Screen::Approval,
            "no real permission engine is connected",
            "proc.exec",
        ),
    ] {
        application.screen = screen;
        let text = render_app(&application, 120, 40).join("\n");
        assert!(
            text.contains("live · demo panels unavailable"),
            "{} header:\n{text}",
            screen.title()
        );
        assert!(
            text.contains(&format!("{} · unavailable", screen.title())),
            "{} title:\n{text}",
            screen.title()
        );
        assert!(
            text.contains("nothing on this screen reflects real state"),
            "{}:\n{text}",
            screen.title()
        );
        assert!(text.contains(reason), "{}:\n{text}", screen.title());
        assert!(!text.contains(absent), "{}:\n{text}", screen.title());

        let narrow = render_app(&application, 80, 24).join("\n");
        assert!(
            narrow.contains("unavailable"),
            "{} at 80x24:\n{narrow}",
            screen.title()
        );
    }
}

fn app_with_version_workspace() -> App {
    use molt_tui::version_workspace::VersionWorkspace;

    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    application.mode = molt_tui::DataMode::Live;
    application.version_workspace = Some(VersionWorkspace {
        binary: "molt".into(),
        workspace: "/tmp/synthetic".into(),
        state_id: "synthetic-state-id".to_owned(),
        generation: 3,
        active_snapshot: Some("snapshot-3".to_owned()),
        last_event: Some("event-3".to_owned()),
        main_head: Some("snapshot-3".to_owned()),
        history_view: Default::default(),
        pending_request: None,
        last_save_receipt: None,
        last_file_recovery: None,
        detail: vec![
            "state_id synthetic-state-id".to_owned(),
            "generation 3".to_owned(),
        ],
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
    });
    application
}

#[test]
fn live_diff_with_a_workspace_uses_the_read_only_diff_header() {
    let mut application = app_with_version_workspace();
    application.screen = Screen::Diff;
    let text = render_app(&application, 120, 40).join("\n");
    assert!(
        text.contains("molt · v3 · live · snapshot diff read-only"),
        "{text}"
    );
    assert!(!text.contains("live · demo panels unavailable"), "{text}");
    assert!(text.contains("LIVE DIFF · UNAVAILABLE"), "{text}");
    assert!(!text.contains("+++"), "{text}");
}

#[test]
fn live_managed_tree_empty_state_explains_how_to_load_a_snapshot() {
    let application = app_with_version_workspace();
    assert!(application.version_workspace.is_some());
    let text = render_app(&application, 80, 24).join("\n");
    assert!(text.contains("TREE · snapshot none loaded"), "{text}");
    assert!(text.contains("no snapshot loaded"), "{text}");
    assert!(text.contains("Ctrl+V"), "{text}");
    assert!(text.contains("p, l"), "{text}");
}

#[test]
fn live_help_states_the_reason_for_each_unavailable_panel() {
    let mut workspace_help = app_with_version_workspace();
    workspace_help.show_help = true;
    let text = render_app(&workspace_help, 80, 24).join("\n");
    assert!(
        text.contains("Approval unavailable in live (no permission engine)"),
        "{text}"
    );

    let mut session_tree = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    session_tree.mode = DataMode::Live;
    session_tree.store = Some(molt_tui::session::SessionStore::new("/tmp/molt-tui-unused"));
    session_tree.show_help = true;
    let text = render_app(&session_tree, 80, 24).join("\n");
    assert!(
        text.contains("Diff/Approval unavailable in live (no backend)"),
        "{text}"
    );

    let mut no_store = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    no_store.mode = DataMode::Live;
    no_store.show_help = true;
    let text = render_app(&no_store, 80, 24).join("\n");
    assert!(
        text.contains("Settings provider read-only; Tree/Diff/Approval unavailable"),
        "{text}"
    );
}

#[test]
fn version_panel_shows_the_handshake_identity_at_80x24() {
    use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};

    let mut application = app_with_version_workspace();
    application.handle_key(KeyEvent::new(KeyCode::Char('v'), KeyModifiers::CONTROL));
    let frame = render_app(&application, 80, 24).join("\n");
    assert!(frame.contains("VERSIONS"), "{frame}");
    assert!(frame.contains("synthetic-state-id"), "{frame}");
}

#[test]
fn version_panel_save_receipt_wraps_and_returns_to_previous_view() {
    use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
    use molt_tui::version_workspace::SaveReceipt;

    let mut application = app_with_version_workspace();
    application.version_panel_open = true;
    let open = KeyEvent::new(KeyCode::Char('v'), KeyModifiers::NONE);
    let escape = KeyEvent::new(KeyCode::Esc, KeyModifiers::NONE);
    application.handle_key(open);
    let empty = render_app(&application, 80, 24).join("\n");
    assert!(
        empty.contains("No successful save in this session"),
        "{empty}"
    );
    application.handle_key(escape);

    let workspace = application.version_workspace.as_mut().unwrap();
    let snapshot = "1234abcd".repeat(8);
    let event = format!("sha256:{}beef", "cdef5678".repeat(7) + "cdef");
    let request_id = "synthetic-versions-12345678-1234-1234-1234-123456789abc";
    workspace.last_save_receipt = Some(SaveReceipt {
        generation: 2,
        snapshot: snapshot.clone(),
        event: event.clone(),
        request_id: request_id.to_owned(),
    });
    workspace.draft = "preserved draft".to_owned();
    let before = render_app(&application, 80, 24);
    assert!(before.join("\n").contains("v save receipt"));
    application.handle_key(KeyEvent::new(KeyCode::Char('v'), KeyModifiers::CONTROL));
    assert_eq!(render_app(&application, 80, 24), before);
    application.handle_key(open);
    let frame = render_app(&application, 80, 24);
    let text = frame.join("\n");
    for token in [
        "LAST SUCCESSFUL SAVE",
        "generation 2",
        &snapshot,
        request_id,
    ] {
        assert!(text.contains(token), "{text}");
    }
    let event_row = frame
        .iter()
        .position(|line| line.contains("event ID"))
        .unwrap();
    let wrapped_event: String = frame[event_row + 1..=event_row + 2]
        .iter()
        .map(|line| line.chars().skip(5).take(70).collect::<String>())
        .map(|line| line.trim().to_owned())
        .collect();
    assert_eq!(wrapped_event, event);

    render_app(&application, 52, 14);
    for _ in 0..10 {
        application.handle_key(KeyEvent::new(KeyCode::Down, KeyModifiers::NONE));
    }
    let scrolled = render_app(&application, 52, 14).join("\n");
    assert!(scrolled.contains("123456789abc"), "{scrolled}");
    for key in ['s', 't'] {
        application.handle_key(KeyEvent::new(KeyCode::Char(key), KeyModifiers::NONE));
    }
    application.handle_key(escape);
    assert_eq!(render_app(&application, 80, 24), before);
    assert_eq!(
        application.version_workspace.as_ref().unwrap().draft,
        "preserved draft"
    );
}

#[test]
fn version_panel_offers_file_recovery_and_renders_each_outcome() {
    use molt_tui::version_workspace::{FileRecoveryOutcome, FileRecoveryReport};

    let mut application = app_with_version_workspace();
    application.version_panel_open = true;
    let frame = render_app(&application, 120, 40).join("\n");
    assert!(frame.contains("b restore previous files"), "{frame}");
    assert!(!frame.contains("file recovery unavailable"), "{frame}");

    for (outcome, headline) in [
        (
            FileRecoveryOutcome::Rejected,
            "file recovery rejected · not submitted",
        ),
        (
            FileRecoveryOutcome::NoEffect,
            "file recovery no effect · generation unchanged",
        ),
        (
            FileRecoveryOutcome::Restored,
            "file recovery committed · generation 3",
        ),
        (
            FileRecoveryOutcome::Unknown,
            "file recovery result unknown · do not retry",
        ),
    ] {
        let workspace = application.version_workspace.as_mut().unwrap();
        workspace.last_file_recovery = Some(FileRecoveryReport {
            outcome,
            lines: vec![headline.to_owned(), "stage commit-files".to_owned()],
            request_id: None,
        });
        workspace.detail = vec![headline.to_owned(), "stage commit-files".to_owned()];
        let frame = render_app(&application, 120, 40).join("\n");
        assert!(frame.contains(headline), "{frame}");
        assert!(frame.contains("stage commit-files"), "{frame}");
    }
}

#[test]
fn managed_tree_shows_snapshot_paths_and_text_preview_at_80x24() {
    use molt_tui::version_workspace::VersionWorkspace;
    use std::path::PathBuf;

    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Tree);
    application.mode = molt_tui::DataMode::Live;
    application.version_workspace = Some(VersionWorkspace {
        binary: "molt".into(),
        workspace: "/tmp/synthetic".into(),
        state_id: "synthetic-state-id".to_owned(),
        generation: 3,
        active_snapshot: Some("snapshot-3".to_owned()),
        last_event: Some("event-3".to_owned()),
        main_head: Some("snapshot-3".to_owned()),
        history_view: Default::default(),
        pending_request: None,
        last_save_receipt: None,
        last_file_recovery: None,
        detail: Vec::new(),
        draft: String::new(),
        editing: false,
        pinned_reader: Some("snapshot-3".to_owned()),
        reader_parent: None,
        reader_tree: Some("/tmp/synthetic-export/project".into()),
        reader_snapshot: Some("snapshot-b".to_owned()),
        reader_files: vec![PathBuf::from("nested/config.txt")],
        reader_selected: 0,
        reader_preview: "byte-for-byte preview".to_owned(),
        retired_reader_parents: Vec::new(),
    });

    let frame = render_app(&application, 80, 24).join("\n");

    assert!(frame.contains("snapshot-b"), "{frame}");
    assert!(frame.contains("nested/config.txt"), "{frame}");
    assert!(frame.contains("byte-for-byte preview"), "{frame}");
}

#[test]
fn every_screen_at_80x24_stays_within_80_columns() {
    for screen in Screen::ALL {
        let lines = render(screen, 80, 24);
        assert_eq!(lines.len(), 24);
        for (row, line) in lines.iter().enumerate() {
            let width = UnicodeWidthStr::width(line.as_str());
            assert!(
                width <= 80,
                "{} row {row} is {width} cells wide: {line:?}",
                screen.title()
            );
        }
    }
}

#[test]
fn live_settings_renders_read_only_provider_state_without_mock_dag() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Settings);
    application.mode = DataMode::Live;
    application.provider = Some(ProviderConfig {
        base_url: "https://api.deepseek.com/v1".to_string(),
        model: "deepseek-flash".to_string(),
        api_key: "sk-render-secret".to_string(),
    });

    for (width, height) in [(120, 40), (80, 24)] {
        let lines = render_app(&application, width, height);
        let text = lines.join("\n");
        assert!(text.contains("SETTINGS · deepseek-flash"), "{text}");
        assert!(text.contains("PROVIDER · read-only"), "{text}");
        assert!(text.contains("status     configured"), "{text}");
        assert!(text.contains("model      deepseek-flash"), "{text}");
        assert!(text.contains("endpoint   api.deepseek.com"), "{text}");
        assert!(text.contains("WORKSPACE"), "{text}");
        assert!(text.contains("config DAG · unavailable"), "{text}");
        assert!(text.contains("config diff · unavailable"), "{text}");
        assert!(text.contains("routing · unavailable"), "{text}");
        assert!(text.contains("apply · unavailable"), "{text}");
        assert!(!text.contains("CONFIG DAG"), "{text}");
        assert!(!text.contains("sk-render-secret"), "{text}");
    }
    let narrow = render_app(&application, 60, 20).join("\n");
    assert!(narrow.contains("model      deepseek-flash"), "{narrow}");
    assert!(narrow.contains("WORKSPACE"), "{narrow}");
    assert!(!narrow.contains("CONFIG DAG"), "{narrow}");
    assert!(!narrow.contains("sk-render-secret"), "{narrow}");
    let header = render_app(&application, 120, 40)[0].clone();
    assert!(header.contains("live · settings read-only"), "{header}");

    application.provider = None;
    application.provider_error = Some("set DEEPSEEK_API_KEY or MOLT_API_KEY_HELPER".to_string());
    for (width, height) in [(80, 24), (60, 20)] {
        let text = render_app(&application, width, height).join("\n");
        assert!(text.contains("SETTINGS · provider unavailable"), "{text}");
        assert!(text.contains("status     unavailable"), "{text}");
        assert!(
            text.contains("set DEEPSEEK_API_KEY or MOLT_API_KEY_HELPER"),
            "{text}"
        );
        assert!(!text.contains("deepseek-flash"), "{text}");
        assert!(!text.contains("api.deepseek.com"), "{text}");
        assert!(!text.contains("CONFIG DAG"), "{text}");
    }

    for (width, height) in [(40, 10), (20, 5), (10, 3)] {
        let _ = render_app(&application, width, height);
    }
}

#[test]
fn each_main_screen_renders_its_title_and_mock_content() {
    for screen in [
        Screen::Tree,
        Screen::Settings,
        Screen::Diff,
        Screen::Approval,
    ] {
        let lines = render(screen, 120, 40);
        let text = lines.join("\n");
        for marker in app::screen_markers(screen) {
            assert!(
                text.contains(marker),
                "{} missing `{marker}` in:\n{text}",
                screen.title()
            );
        }
    }
}

#[test]
fn startup_splash_renders_large_art_at_both_sizes() {
    // 38 columns is the exact boundary: the 38-wide mark (shadow included)
    // must still draw there, and 37 columns must fall back.
    for (width, height) in [(120, 40), (80, 24), (38, 24)] {
        let lines = render(Screen::Startup, width, height);
        let text = lines.join("\n");
        for marker in app::screen_markers(Screen::Startup) {
            assert!(
                text.contains(marker),
                "startup {width}x{height} missing `{marker}` in:\n{text}"
            );
        }
        assert!(
            text.contains('█'),
            "startup {width}x{height} lost the large block wordmark:\n{text}"
        );
        assert!(
            text.contains("press any key"),
            "startup hint missing:\n{text}"
        );
    }
}

#[test]
fn narrow_startup_falls_back_to_plain_text() {
    for (width, height) in [(37, 24), (40, 10), (30, 20)] {
        let text = render(Screen::Startup, width, height).join("\n");
        assert!(text.contains("MOLT"), "{width}x{height}:\n{text}");
        assert!(
            !text.contains('█') && !text.contains('▀') && !text.contains('▄'),
            "startup {width}x{height} still draws blocks:\n{text}"
        );
    }
}

#[test]
fn startup_text_is_horizontally_centered() {
    for (width, height) in [(120, 40), (80, 24)] {
        let lines = render(Screen::Startup, width, height);
        for needle in ["v3 · mock", "MOLT · press any key · Ctrl+Q quits · ? keys"] {
            let row = lines
                .iter()
                .find(|line| line.trim() == needle)
                .unwrap_or_else(|| panic!("startup {width}x{height} missing {needle:?}"));
            assert_centered(row, width, needle);
        }
    }
}

#[test]
fn live_startup_does_not_claim_to_be_mock() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Startup);
    application.mode = DataMode::Live;
    let text = render_app(&application, 120, 40).join("\n");
    assert!(text.contains("v3 · live"), "{text}");
    assert!(!text.contains("v3 · mock"), "{text}");
}

#[test]
fn narrow_startup_fallback_text_is_horizontally_centered() {
    let lines = render(Screen::Startup, 40, 10);
    for needle in ["MOLT", "v3 · mock"] {
        let row = lines
            .iter()
            .find(|line| line.trim() == needle)
            .unwrap_or_else(|| panic!("fallback startup missing {needle:?}"));
        assert_centered(row, 40, needle);
    }
}

fn assert_centered(row: &str, width: u16, needle: &str) {
    let left = row
        .chars()
        .take_while(|character| *character == ' ')
        .count();
    let content_width = UnicodeWidthStr::width(needle);
    let right = usize::from(width)
        .checked_sub(left)
        .and_then(|rest| rest.checked_sub(content_width))
        .unwrap_or_else(|| panic!("{needle:?} overflows width {width}: {row:?}"));
    assert!(
        left.abs_diff(right) <= 1,
        "{needle:?} is not centered at {width}: left={left} right={right} row={row:?}"
    );
}

#[test]
fn shell_sidebar_width_follows_the_spacing_breakpoints() {
    use molt_tui::app::ShellLayout;
    use ratatui::layout::Rect;

    let narrow = ShellLayout::new(Rect::new(0, 0, 71, 24));
    assert!(narrow.sidebar.is_none(), "sidebar must hide below 72");
    assert_eq!(narrow.main.width, 71);

    let standard = ShellLayout::new(Rect::new(0, 0, 80, 24));
    let sidebar = standard.sidebar.expect("80x24 keeps the sidebar");
    assert_eq!(sidebar.width, 20);
    assert_eq!(standard.main.x, sidebar.right());

    let wide = ShellLayout::new(Rect::new(0, 0, 120, 40));
    let sidebar = wide.sidebar.expect("120x40 keeps the sidebar");
    assert!(
        (28..=34).contains(&sidebar.width),
        "120-column sidebar width {} is outside 28-34",
        sidebar.width
    );
    assert_eq!(wide.main.x, sidebar.right());
    assert_eq!(wide.main.width, 120 - sidebar.width);
}

#[test]
fn startup_has_no_ouroboros_mascot_or_legacy_candidates() {
    let application = App::new(ColorMode::Ansi256);
    for (width, height) in [(120, 40), (80, 24), (40, 10)] {
        let text = render_app(&application, width, height).join("\n");
        for banned in [
            "ouroboros",
            "Ouroboros",
            "Terminal Crest",
            "Braille Ring",
            "╭",
            "╰",
        ] {
            assert!(
                !text.contains(banned),
                "startup {width}x{height} still shows `{banned}`:\n{text}"
            );
        }
        assert!(text.contains("v3 · mock"), "{text}");
        assert!(text.contains("MOLT"), "{text}");
    }
}

#[test]
fn logo_candidate_flag_does_not_change_the_shell() {
    // `--logo` only feeds the legacy preview; the startup mark is fixed.
    let first = render_app(&App::with_options(ColorMode::Ansi256, 0), 120, 40).join("\n");
    let last = render_app(&App::with_options(ColorMode::Ansi256, 2), 120, 40).join("\n");
    assert_eq!(first, last);
}

#[test]
fn every_candidate_renders_in_every_colour_mode() {
    for mode in [ColorMode::Ansi16, ColorMode::Ansi256, ColorMode::TrueColor] {
        for index in 0..logo::CANDIDATES.len() {
            for variant in [logo::Variant::Compact, logo::Variant::Large] {
                let theme = Theme::new(mode);
                let (width, height) = match variant {
                    logo::Variant::Compact => (logo::COMPACT_WIDTH, logo::COMPACT_HEIGHT),
                    logo::Variant::Large => logo::large_size(index),
                };
                let backend = TestBackend::new(width, height);
                let mut terminal = Terminal::new(backend).expect("test backend is infallible");
                terminal
                    .draw(|frame| {
                        logo::render_candidate(frame, frame.area(), &theme, index, variant);
                    })
                    .expect("test backend is infallible");
                let buffer = terminal.backend().buffer();
                assert!(
                    app::buffer_overflow(buffer).is_none(),
                    "candidate {index} {variant:?} {mode} overflowed {width}x{height}"
                );
                if mode != ColorMode::TrueColor {
                    assert_no_rgb(buffer, "logo");
                }
            }
        }
    }
}

#[test]
fn compact_mark_fits_the_fifteen_by_three_header_slot() {
    let theme = Theme::new(ColorMode::Ansi256);
    for index in 0..logo::CANDIDATES.len() {
        let backend = TestBackend::new(15, 3);
        let mut terminal = Terminal::new(backend).expect("test backend is infallible");
        terminal
            .draw(|frame| {
                logo::render_candidate(frame, frame.area(), &theme, index, logo::Variant::Compact);
            })
            .expect("test backend is infallible");
        let buffer = terminal.backend().buffer();
        assert!(app::buffer_overflow(buffer).is_none(), "candidate {index}");
    }

    // Narrower than the mark: fall back to a plain wordmark instead of clipping
    // the art mid-glyph.
    let backend = TestBackend::new(8, 3);
    let mut terminal = Terminal::new(backend).expect("test backend is infallible");
    terminal
        .draw(|frame| {
            logo::render_candidate(frame, frame.area(), &theme, 0, logo::Variant::Compact);
        })
        .expect("test backend is infallible");
    let text = app::buffer_lines(terminal.backend().buffer()).join("\n");
    assert!(text.contains("MOLT"), "compact fallback missing: {text}");
}

#[test]
fn header_is_plain_text_without_block_glyphs() {
    for width in [40, 79, 80, 99, 120] {
        let lines = render(Screen::Chat, width, 24);
        let header = &lines[0];
        assert!(
            header.contains("molt"),
            "header at {width} columns lost the label: {header:?}"
        );
        assert!(
            !header.contains('█') && !header.contains('▀') && !header.contains('▄'),
            "header at {width} columns still draws block art: {header:?}"
        );
    }
}

#[test]
fn header_truncates_instead_of_drawing_an_icon() {
    for width in [20, 12, 10] {
        let lines = render(Screen::Chat, width, 24);
        let header = &lines[0];
        assert!(
            header.contains("molt"),
            "header at {width} columns lost the label: {header:?}"
        );
        assert!(
            !header.contains('█') && !header.contains('▀') && !header.contains('▄'),
            "header at {width} columns still draws block art: {header:?}"
        );
    }
}

#[test]
fn header_shows_the_live_provider_endpoint_and_model_without_the_key() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    application.mode = DataMode::Live;
    let endpoint = " endpoint 127.0.0.1:8080";
    let key = "test-only-provider-secret";
    for (width, height, scheme) in [(120, 40, "https"), (40, 24, "http")] {
        application.provider = Some(ProviderConfig {
            base_url: format!("{scheme}://127.0.0.1:8080/path?query#fragment"),
            model: "llama3".into(),
            api_key: key.into(),
        });
        let lines = render_app(&application, width, height);
        assert_eq!(lines[1].trim_end(), format!("{endpoint} · model llama3"));
        assert!(lines.iter().all(|line| !line.contains(key)));
    }
    application.provider.as_mut().unwrap().model = "llama3-with-a-long-name".into();
    let truncated = format!("{endpoint} · model llama3-");
    assert_eq!(render_app(&application, 40, 24)[1], truncated);
    assert_eq!(render_app(&application, 24, 24)[1], endpoint);
}

#[test]
fn header_and_footer_report_an_unavailable_provider() {
    let mut app = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    app.mode = DataMode::Live;
    app.provider_error = Some("no key".into());
    let lines = render_app(&app, 120, 40);
    assert_eq!(lines[1].trim_end(), " provider unavailable · no key");
    assert!(lines[39].starts_with("provider unavailable · live"));
}

#[test]
fn mock_frames_keep_the_provider_row_blank() {
    assert!(render(Screen::Chat, 120, 40)[1].trim().is_empty());
}

#[test]
fn ansi16_logo_never_uses_rgb_or_indexed_cells() {
    let theme = Theme::new(ColorMode::Ansi16);
    for index in 0..logo::CANDIDATES.len() {
        let (width, height) = logo::large_size(index);
        let backend = TestBackend::new(width, height);
        let mut terminal = Terminal::new(backend).expect("test backend is infallible");
        terminal
            .draw(|frame| {
                logo::render_candidate(frame, frame.area(), &theme, index, logo::Variant::Large);
            })
            .expect("test backend is infallible");
        let buffer = terminal.backend().buffer();
        for y in 0..buffer.area.height {
            for x in 0..buffer.area.width {
                let cell = &buffer[(x, y)];
                assert!(
                    !matches!(cell.fg, Color::Rgb(..) | Color::Indexed(..)),
                    "candidate {index} cell ({x},{y}) fg {:?}",
                    cell.fg
                );
                assert!(
                    !matches!(cell.bg, Color::Rgb(..) | Color::Indexed(..)),
                    "candidate {index} cell ({x},{y}) bg {:?}",
                    cell.bg
                );
            }
        }
    }
}

#[test]
fn mascot_renders_three_distinct_frames_without_overflow() {
    let theme = Theme::new(ColorMode::Ansi256);
    let mut rendered = Vec::new();
    for index in 0..mascot::FRAME_COUNT {
        let backend = TestBackend::new(mascot::WIDTH, mascot::HEIGHT);
        let mut terminal = Terminal::new(backend).expect("test backend is infallible");
        terminal
            .draw(|frame| mascot::render_frame(frame, frame.area(), &theme, index))
            .expect("test backend is infallible");
        let buffer = terminal.backend().buffer();
        assert!(app::buffer_overflow(buffer).is_none(), "frame {index}");
        rendered.push(app::buffer_lines(buffer));
    }
    assert_ne!(rendered[0], rendered[1], "blink frame must differ");
    assert_ne!(rendered[0], rendered[2], "tongue frame must differ");
    assert_eq!(rendered[0].len(), usize::from(mascot::HEIGHT));
    assert_eq!(
        UnicodeWidthStr::width(rendered[0][0].as_str()),
        usize::from(mascot::WIDTH)
    );
}

#[test]
fn mascot_policy_hides_on_narrow_or_dumb_terminals() {
    let env = mascot::Environment::default();
    assert_eq!(
        mascot::policy(70, ColorMode::TrueColor, env, false, false),
        mascot::MascotMode::Hidden
    );
    assert_eq!(
        mascot::policy(
            120,
            ColorMode::TrueColor,
            mascot::Environment {
                dumb: true,
                no_color: false
            },
            false,
            false
        ),
        mascot::MascotMode::Hidden
    );
    assert_eq!(
        mascot::policy(120, ColorMode::Ansi16, env, false, false),
        mascot::MascotMode::Static
    );
    assert_eq!(
        mascot::policy(120, ColorMode::TrueColor, env, false, false),
        mascot::MascotMode::Animate
    );
}

#[test]
fn help_overlay_renders_over_chat() {
    let mut application = App::with_screen(ColorMode::Ansi256, Screen::Chat);
    application.show_help = true;
    let lines = render_app(&application, 120, 40);
    let text = lines.join("\n");
    for marker in ["HELP", "quit", "approval screen"] {
        assert!(text.contains(marker), "missing `{marker}` in:\n{text}");
    }
}

#[test]
fn live_workspace_help_does_not_truncate_workspace_hint() {
    let mut application = app_with_version_workspace();
    application.show_help = true;
    for (width, height) in [(80, 24), (120, 40)] {
        let text = render_app(&application, width, height).join("\n");
        assert!(text.contains("HELP"), "{width}x{height}:\n{text}");
        assert!(
            text.contains("Tree/Diff read-only"),
            "{width}x{height}:\n{text}"
        );
        assert!(
            text.contains("Settings provider read-only") && text.contains("Approval unavailable"),
            "{width}x{height}:\n{text}"
        );
    }
}

#[test]
fn default_theme_uses_reset_backgrounds_in_every_state() {
    for screen in Screen::ALL {
        assert_reset_background(&App::with_screen(ColorMode::TrueColor, screen), 120, 40);
    }

    let mut help = App::with_screen(ColorMode::TrueColor, Screen::Chat);
    help.show_help = true;
    assert_reset_background(&help, 120, 40);

    let mut detail = App::with_screen(ColorMode::TrueColor, Screen::Settings);
    detail.select_config(1);
    detail.settings.detail_open = true;
    assert_reset_background(&detail, 120, 40);
}

#[test]
fn explicit_transparent_flag_matches_the_default_palette() {
    let default = Theme::new(ColorMode::TrueColor);
    let explicit = Theme::new(ColorMode::TrueColor).with_transparent();
    assert_eq!(default.bg, Color::Reset);
    assert_eq!(explicit.bg, Color::Reset);
    assert_eq!(default.panel, explicit.panel);
    let application = App::with_options_theme(ColorMode::TrueColor, 2, true);
    assert_reset_background(&application, 120, 40);
}

#[test]
fn help_documents_transparency_without_kitty_config_edits() {
    let output = run_binary(&["--help"]);
    assert!(output.contains("--transparent"), "{output}");
    assert!(output.contains("Color::Reset"), "{output}");
    assert!(output.contains("kitty"), "{output}");
    assert!(output.contains("Ctrl+Q"), "{output}");
    for unwanted in ["background_opacity", "background_blur", "copy_on_select"] {
        assert!(
            !output.contains(unwanted),
            "help still asks the user to edit kitty config: {unwanted}"
        );
    }
}

#[test]
fn tiny_terminals_do_not_panic() {
    for screen in [Screen::Startup, Screen::Chat] {
        for (width, height) in [(40, 10), (20, 5), (10, 3)] {
            let application = App::with_screen(ColorMode::Ansi16, screen);
            let _ = render_app(&application, width, height);
        }
    }
}

#[test]
fn selftest_returns_ok() {
    molt_tui::selftest().expect("selftest should render all frames");
}

#[test]
fn selftest_reports_six_screens_and_twelve_frames() {
    let output = run_binary(&["--selftest"]);
    assert!(output.contains("screens=6"), "{output}");
    assert!(output.contains("frames=12"), "{output}");
    assert!(output.contains("sizes=2"), "{output}");
    assert!(output.contains("states=5"), "{output}");
}

#[test]
fn selftest_honours_an_explicit_size() {
    let output = run_binary(&["--selftest", "--width", "80", "--height", "24"]);
    assert!(output.contains("screens=6"), "{output}");
    assert!(output.contains("frames=6"), "{output}");
    assert!(output.contains("sizes=1"), "{output}");
    assert!(output.contains("states=5"), "{output}");
}

#[test]
fn selftest_rejects_a_zero_size() {
    let output = Command::new(env!("CARGO_BIN_EXE_molt-tui"))
        .args(["--selftest", "--width", "0", "--height", "24"])
        .output()
        .expect("molt-tui binary should run");
    assert!(!output.status.success(), "zero width should fail");
    assert_eq!(output.status.code(), Some(2), "bad usage must exit 2");
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("greater than 0"), "{stderr}");
}

#[test]
fn width_without_selftest_is_rejected() {
    let output = Command::new(env!("CARGO_BIN_EXE_molt-tui"))
        .args(["--width", "80", "--height", "24"])
        .output()
        .expect("molt-tui binary should run");
    assert!(
        !output.status.success(),
        "size without selftest should fail"
    );
    assert_eq!(output.status.code(), Some(2), "bad usage must exit 2");
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(stderr.contains("--selftest"), "{stderr}");
}

#[test]
fn logo_all_prints_three_titles_in_every_colour_mode() {
    for mode in ["16", "256", "truecolor"] {
        let output = run_binary(&["--logo", "all", "--color", mode]);
        for title in ["Ouroboros Pixel", "Braille Ring", "Terminal Crest"] {
            assert!(output.contains(title), "mode {mode} missing {title}");
        }
        if mode == "16" {
            assert!(!output.contains("38;2;"), "16-colour output has RGB");
            assert!(
                !output.contains("38;5;"),
                "16-colour output has 256-indexed"
            );
        }
        if mode == "256" {
            assert!(!output.contains("38;2;"), "256-colour output has RGB");
        }
        if mode == "truecolor" {
            assert!(output.contains("38;2;"), "truecolor output has no RGB");
        }
    }
}

#[test]
fn logo_one_preview_lists_only_that_candidate() {
    // Non-TTY stdout falls back to the review sheet, which keeps the single
    // candidate path testable in CI.
    let output = run_binary(&["--logo", "2", "--color", "16"]);
    assert!(output.contains("[2] Braille Ring"), "{output}");
    assert!(!output.contains("[1] Ouroboros Pixel"), "{output}");
    assert!(!output.contains("[3] Terminal Crest"), "{output}");
}

fn assert_reset_background(application: &App, width: u16, height: u16) {
    let backend = TestBackend::new(width, height);
    let mut terminal = Terminal::new(backend).expect("test backend is infallible");
    terminal
        .draw(|frame| application.draw(frame))
        .expect("test backend is infallible");
    let buffer = terminal.backend().buffer();
    for y in 0..buffer.area.height {
        for x in 0..buffer.area.width {
            assert_eq!(
                buffer[(x, y)].bg,
                Color::Reset,
                "{} cell ({x},{y}) paints a background",
                application.screen.title()
            );
        }
    }
}

fn assert_no_rgb(buffer: &ratatui::buffer::Buffer, context: &str) {
    for y in 0..buffer.area.height {
        for x in 0..buffer.area.width {
            let cell = &buffer[(x, y)];
            assert!(
                !matches!(cell.fg, Color::Rgb(..)),
                "{context} cell ({x},{y}) uses RGB fg"
            );
            assert!(
                !matches!(cell.bg, Color::Rgb(..)),
                "{context} cell ({x},{y}) uses RGB bg"
            );
        }
    }
}
