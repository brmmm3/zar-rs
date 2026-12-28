use super::*;
use eframe::App as _;

fn click_text(
    app: &mut App,
    context: &egui::Context,
    frame: &mut eframe::Frame,
    text: &str,
) -> bool {
    let screen_rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(600.0, 300.0));
    let mut output = context.run_ui(
        egui::RawInput {
            screen_rect: Some(screen_rect),
            ..Default::default()
        },
        |ui| app.ui(ui, frame),
    );
    let position = output
        .shapes
        .iter()
        .find_map(|shape| match &shape.shape {
            egui::epaint::Shape::Text(text_shape) if text_shape.galley.text() == text => {
                Some(text_shape.visual_bounding_rect().center())
            }
            _ => None,
        })
        .unwrap_or_else(|| panic!("dialog should render {text:?}"));
    output.textures_delta.clear();
    let mut closes = false;
    for pressed in [true, false] {
        let mut output = context.run_ui(
            egui::RawInput {
                screen_rect: Some(screen_rect),
                events: vec![
                    egui::Event::PointerMoved(position),
                    egui::Event::PointerButton {
                        pos: position,
                        button: egui::PointerButton::Primary,
                        pressed,
                        modifiers: egui::Modifiers::NONE,
                    },
                ],
                ..Default::default()
            },
            |ui| app.ui(ui, frame),
        );
        closes |= output
            .viewport_output
            .get(&egui::ViewportId::ROOT)
            .is_some_and(|output| output.commands.contains(&egui::ViewportCommand::Close));
        output.textures_delta.clear();
    }
    closes
}

fn press_alt(
    app: &mut App,
    context: &egui::Context,
    frame: &mut eframe::Frame,
    key: egui::Key,
) -> bool {
    let mut output = context.run_ui(
        egui::RawInput {
            events: vec![
                egui::Event::ModifiersChanged(egui::Modifiers::ALT),
                egui::Event::Key {
                    key,
                    physical_key: None,
                    pressed: true,
                    repeat: false,
                    modifiers: egui::Modifiers::ALT,
                },
            ],
            ..Default::default()
        },
        |ui| app.ui(ui, frame),
    );
    let closes = output
        .viewport_output
        .get(&egui::ViewportId::ROOT)
        .is_some_and(|output| output.commands.contains(&egui::ViewportCommand::Close));
    output.textures_delta.clear();
    closes
}

#[test]
fn settings_use_first_valid_entry_for_each_field() {
    let mut theme = None;
    let mut icons = None;
    parse_settings(
        "ignored line\ntheme = dark\nnot-a-setting\nicon_theme=flat\n",
        &mut theme,
        &mut icons,
    )
    .unwrap();
    parse_settings("theme=light\nicon_theme=classic\n", &mut theme, &mut icons).unwrap();
    assert_eq!(theme, Some(ThemeMode::Dark));
    assert_eq!(icons, Some(IconTheme::Flat));
    let saved = render_settings(theme.unwrap(), icons.unwrap());
    let mut saved_theme = None;
    let mut saved_icons = None;
    parse_settings(&saved, &mut saved_theme, &mut saved_icons).unwrap();
    assert_eq!((saved_theme, saved_icons), (theme, icons));
}

#[test]
fn invalid_settings_are_rejected_only_when_field_is_unset() {
    let mut theme = None;
    let mut icons = None;
    assert_eq!(
        parse_settings("theme=invalid\n", &mut theme, &mut icons)
            .unwrap_err()
            .kind(),
        io::ErrorKind::InvalidData
    );
    assert_eq!(
        parse_settings("icon_theme=invalid\n", &mut theme, &mut icons)
            .unwrap_err()
            .kind(),
        io::ErrorKind::InvalidData
    );
    parse_settings("theme=dark\nicon_theme=flat\n", &mut theme, &mut icons).unwrap();
    parse_settings(
        "theme=invalid\nicon_theme=invalid\n",
        &mut theme,
        &mut icons,
    )
    .unwrap();
    assert_eq!(
        (theme, icons),
        (Some(ThemeMode::Dark), Some(IconTheme::Flat))
    );
}

#[test]
fn settings_reader_merges_migration_file_and_uses_defaults() {
    let temp = tempfile::tempdir().unwrap();
    let primary = temp.path().join("zarmount/settings.conf");
    let legacy = temp.path().join("zarg/settings.conf");
    std::fs::create_dir_all(primary.parent().unwrap()).unwrap();
    std::fs::create_dir_all(legacy.parent().unwrap()).unwrap();
    std::fs::write(&primary, "theme=dark\n").unwrap();
    std::fs::write(&legacy, "theme=light\nicon_theme=flat\n").unwrap();
    assert_eq!(
        read_settings_from([primary.clone(), legacy.clone()]).unwrap(),
        (ThemeMode::Dark, IconTheme::Flat)
    );
    assert_eq!(
        read_settings_from([temp.path().join("missing")]).unwrap(),
        (ThemeMode::default(), IconTheme::default())
    );
    std::fs::write(&legacy, "theme=invalid\n").unwrap();
    assert_eq!(
        read_settings_from([legacy.clone()]).unwrap_err().kind(),
        io::ErrorKind::InvalidData
    );
    assert!(read_settings_from([primary.parent().unwrap().to_owned()]).is_err());
}

#[test]
fn settings_save_round_trips_and_rejects_paths_without_a_parent() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("nested/settings.conf");
    save_settings_at(&path, ThemeMode::Dark, IconTheme::Flat).unwrap();
    assert_eq!(
        std::fs::read_to_string(path).unwrap(),
        "theme=dark\nicon_theme=flat\n"
    );
    assert!(
        save_settings_at(Path::new(""), ThemeMode::Dark, IconTheme::Flat)
            .unwrap_err()
            .to_string()
            .contains("invalid settings path")
    );
}

#[test]
fn dialog_spec_validates_arguments_and_selects_expected_dialogs() {
    assert!(dialog_spec("ask", None, ThemeMode::Dark).is_err());
    assert!(dialog_spec("password", None, ThemeMode::Dark).is_err());
    assert!(dialog_spec("error", None, ThemeMode::Dark).is_err());
    assert!(dialog_spec("unknown", None, ThemeMode::Dark).is_err());

    let (dialog, title, size) = dialog_spec("ask", Some("/mount"), ThemeMode::Dark).unwrap();
    assert!(matches!(dialog, Dialog::Ask { path } if path == "/mount"));
    assert_eq!(title, "Mount options");
    assert_eq!(size, [480.0, 130.0]);

    let (dialog, title, size) = dialog_spec("settings", None, ThemeMode::Dark).unwrap();
    assert!(matches!(
        dialog,
        Dialog::Settings {
            theme: ThemeMode::Dark
        }
    ));
    assert_eq!((title, size), ("Settings", [440.0, 190.0]));

    let (dialog, title, size) = dialog_spec("about", None, ThemeMode::Dark).unwrap();
    assert!(matches!(dialog, Dialog::About));
    assert_eq!((title, size), ("About zarmount", [440.0, 220.0]));

    let (dialog, title, size) = dialog_spec("error", Some("failed"), ThemeMode::Dark).unwrap();
    assert!(matches!(dialog, Dialog::Error { message } if message == "failed"));
    assert_eq!((title, size), ("Operation error", [520.0, 240.0]));
}

#[test]
fn settings_viewport_uses_the_configuration_icon() {
    let expected = image::load_from_memory(include_bytes!("../assets/zarg-config.png"))
        .expect("bundled settings icon must be valid")
        .into_rgba8();
    let (width, height) = expected.dimensions();
    let viewport = viewport_builder("settings", "Settings", [440.0, 190.0]);
    let icon = viewport.icon.expect("settings viewport must have an icon");

    assert_eq!(icon.width, width);
    assert_eq!(icon.height, height);
    assert_eq!(icon.rgba, expected.into_raw());
    assert!(
        viewport_builder("about", "About zarmount", [440.0, 220.0])
            .icon
            .is_none()
    );
}

#[test]
fn password_dialog_spec_lists_only_encrypted_commits() {
    use zarlib::operations::{EncodingOptions, create_archive_with_password};

    let temp = tempfile::tempdir().unwrap();
    let input = temp.path().join("secret.txt");
    let archive = temp.path().join("secret.zar");
    std::fs::write(&input, b"secret").unwrap();
    create_archive_with_password(
        archive.to_str().unwrap(),
        &[input],
        false,
        EncodingOptions::default(),
        Some(b"secret"),
    )
    .unwrap();
    let (dialog, title, size) =
        dialog_spec("password", archive.to_str(), ThemeMode::default()).unwrap();
    let Dialog::Password { rows } = dialog else {
        panic!("password mode should create a password dialog");
    };
    assert_eq!(rows.len(), 1);
    assert_eq!(title, "Open encrypted archive");
    assert_eq!(size, [520.0, 240.0]);
}

#[test]
fn every_dialog_can_render_without_a_window_system() {
    for dialog in [
        Dialog::Ask {
            path: "/mount".into(),
        },
        Dialog::Password {
            rows: vec![CommitPassword {
                id: [1, 2, 3, 4],
                password: String::new(),
            }],
        },
        Dialog::Settings {
            theme: ThemeMode::default(),
        },
        Dialog::About,
        Dialog::Error {
            message: "test error".into(),
        },
    ] {
        let context = egui::Context::default();
        let mut app = App {
            dialog,
            error: None,
            icon_theme: IconTheme::default(),
            settings_path: PathBuf::new(),
        };
        let mut frame = eframe::Frame::_new_kittest();
        let mut output = context.run_ui(Default::default(), |ui| app.ui(ui, &mut frame));
        output.textures_delta.clear();
    }
}

#[test]
fn empty_ask_path_is_rejected_when_mount_is_clicked() {
    let context = egui::Context::default();
    let mut app = App {
        dialog: Dialog::Ask {
            path: String::new(),
        },
        error: None,
        icon_theme: IconTheme::default(),
        settings_path: PathBuf::new(),
    };
    let mut frame = eframe::Frame::_new_kittest();
    click_text(&mut app, &context, &mut frame, "Mount");
    assert_eq!(app.error.as_deref(), Some("Enter a mount path."));
}

#[test]
fn ask_and_password_submit_actions_write_results_and_close() {
    let context = egui::Context::default();
    let mut frame = eframe::Frame::_new_kittest();
    let mut ask = App {
        dialog: Dialog::Ask {
            path: "/tmp/mount".into(),
        },
        error: None,
        icon_theme: IconTheme::default(),
        settings_path: PathBuf::new(),
    };
    assert!(click_text(&mut ask, &context, &mut frame, "Mount"));

    let mut password = App {
        dialog: Dialog::Password { rows: Vec::new() },
        error: None,
        icon_theme: IconTheme::default(),
        settings_path: PathBuf::new(),
    };
    assert!(click_text(&mut password, &context, &mut frame, "Open"));
}

#[test]
fn alt_shortcuts_submit_settings_and_close_about_dialog() {
    let context = egui::Context::default();
    let mut ask = App {
        dialog: Dialog::Ask {
            path: "/tmp/mount".into(),
        },
        error: None,
        icon_theme: IconTheme::default(),
        settings_path: PathBuf::new(),
    };
    let mut frame = eframe::Frame::_new_kittest();
    assert!(press_alt(&mut ask, &context, &mut frame, egui::Key::M));

    let context = egui::Context::default();
    let mut password = App {
        dialog: Dialog::Password { rows: Vec::new() },
        error: None,
        icon_theme: IconTheme::default(),
        settings_path: PathBuf::new(),
    };
    assert!(press_alt(&mut password, &context, &mut frame, egui::Key::O));

    let context = egui::Context::default();
    let mut about = App {
        dialog: Dialog::About,
        error: None,
        icon_theme: IconTheme::default(),
        settings_path: PathBuf::new(),
    };
    assert!(press_alt(&mut about, &context, &mut frame, egui::Key::C));
}

#[test]
fn settings_controls_persist_theme_and_icon_choices() {
    let temp = tempfile::tempdir().unwrap();
    let path = temp.path().join("settings.conf");
    let context = egui::Context::default();
    let mut app = App {
        dialog: Dialog::Settings {
            theme: ThemeMode::System,
        },
        error: None,
        icon_theme: IconTheme::Crystal,
        settings_path: path.clone(),
    };
    let mut frame = eframe::Frame::_new_kittest();

    click_text(&mut app, &context, &mut frame, "System");
    click_text(&mut app, &context, &mut frame, "Dark");
    assert_eq!(
        std::fs::read_to_string(&path).unwrap(),
        "theme=dark\nicon_theme=crystal\n"
    );

    click_text(&mut app, &context, &mut frame, "Crystal");
    click_text(&mut app, &context, &mut frame, "Flat");
    assert_eq!(
        std::fs::read_to_string(&path).unwrap(),
        "theme=dark\nicon_theme=flat\n"
    );
    assert!(app.error.is_none());
    assert!(click_text(&mut app, &context, &mut frame, "Close"));
}

#[test]
fn settings_report_save_failures_without_closing() {
    let temp = tempfile::tempdir().unwrap();
    let non_directory = temp.path().join("not-a-directory");
    std::fs::write(&non_directory, b"file").unwrap();
    let context = egui::Context::default();
    let mut app = App {
        dialog: Dialog::Settings {
            theme: ThemeMode::System,
        },
        error: None,
        icon_theme: IconTheme::Crystal,
        settings_path: non_directory.join("settings.conf"),
    };
    let mut frame = eframe::Frame::_new_kittest();

    click_text(&mut app, &context, &mut frame, "System");
    click_text(&mut app, &context, &mut frame, "Dark");
    assert!(app.error.is_some());
    assert!(!click_text(&mut app, &context, &mut frame, "Close"));
    assert!(app.error.is_some());
}

#[test]
fn password_dialog_copies_password_and_cancel_closes() {
    let context = egui::Context::default();
    let mut app = App {
        dialog: Dialog::Password {
            rows: vec![
                CommitPassword {
                    id: [1, 0, 0, 0],
                    password: "secret".into(),
                },
                CommitPassword {
                    id: [2, 0, 0, 0],
                    password: String::new(),
                },
            ],
        },
        error: None,
        icon_theme: IconTheme::default(),
        settings_path: PathBuf::new(),
    };
    let mut frame = eframe::Frame::_new_kittest();
    click_text(
        &mut app,
        &context,
        &mut frame,
        "Same password for all encrypted commits",
    );
    let Dialog::Password { rows } = &app.dialog else {
        panic!("password dialog should remain active");
    };
    assert_eq!(rows[1].password, "secret");

    assert!(click_text(&mut app, &context, &mut frame, "Cancel"));
}

#[test]
fn error_dialog_close_button_closes_window() {
    let context = egui::Context::default();
    let mut app = App {
        dialog: Dialog::Error {
            message: "operation failed".into(),
        },
        error: None,
        icon_theme: IconTheme::default(),
        settings_path: PathBuf::new(),
    };
    let mut frame = eframe::Frame::_new_kittest();
    assert!(click_text(&mut app, &context, &mut frame, "Close"));
}

#[test]
fn about_dialog_close_button_closes_window() {
    let context = egui::Context::default();
    let mut app = App {
        dialog: Dialog::About,
        error: None,
        icon_theme: IconTheme::default(),
        settings_path: PathBuf::new(),
    };
    let mut frame = eframe::Frame::_new_kittest();
    assert!(click_text(&mut app, &context, &mut frame, "Close"));
}

#[test]
fn escape_closes_the_active_dialog() {
    let context = egui::Context::default();
    let mut app = App {
        dialog: Dialog::Error {
            message: "error".into(),
        },
        error: None,
        icon_theme: IconTheme::default(),
        settings_path: PathBuf::new(),
    };
    let mut frame = eframe::Frame::_new_kittest();
    let mut output = context.run_ui(
        egui::RawInput {
            events: vec![egui::Event::Key {
                key: egui::Key::Escape,
                physical_key: None,
                pressed: true,
                repeat: false,
                modifiers: egui::Modifiers::NONE,
            }],
            ..Default::default()
        },
        |ui| app.ui(ui, &mut frame),
    );
    let closes = output
        .viewport_output
        .get(&egui::ViewportId::ROOT)
        .is_some_and(|output| output.commands.contains(&egui::ViewportCommand::Close));
    output.textures_delta.clear();
    assert!(closes);
}
