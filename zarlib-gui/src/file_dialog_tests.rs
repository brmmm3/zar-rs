use super::*;
use crate::ui::IconCache;

fn entry(name: &str, is_dir: bool, size: u64, modified: Option<i64>) -> DirEntry {
    DirEntry {
        name: name.into(),
        path: PathBuf::from(name),
        is_dir,
        size,
        modified,
    }
}

fn frame(
    context: &egui::Context,
    dialog: &mut FileDialog,
    cache: &IconCache,
    events: Vec<egui::Event>,
) -> (egui::FullOutput, bool) {
    let screen_rect = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1200.0, 800.0));
    let mut confirmed = false;
    let mut output = context.run_ui(
        egui::RawInput {
            screen_rect: Some(screen_rect),
            events,
            ..Default::default()
        },
        |ui| confirmed = dialog.ui(ui, cache),
    );
    output.textures_delta.clear();
    (output, confirmed)
}

fn find_text(shapes: &[egui::epaint::ClippedShape], text: &str) -> Option<egui::Pos2> {
    fn find(shape: &egui::Shape, text: &str) -> Option<egui::Pos2> {
        match shape {
            egui::Shape::Text(value) if value.galley.text() == text => {
                Some(value.visual_bounding_rect().center())
            }
            egui::Shape::Vec(children) => children.iter().find_map(|child| find(child, text)),
            _ => None,
        }
    }
    shapes.iter().find_map(|shape| find(&shape.shape, text))
}

fn click_text(
    context: &egui::Context,
    dialog: &mut FileDialog,
    cache: &IconCache,
    text: &str,
    modifiers: egui::Modifiers,
) -> bool {
    let (mut output, _) = frame(context, dialog, cache, Vec::new());
    let position =
        find_text(&output.shapes, text).unwrap_or_else(|| panic!("missing rendered text {text:?}"));
    output.textures_delta.clear();
    let mut confirmed = false;
    for pressed in [true, false] {
        let (mut output, result) = frame(
            context,
            dialog,
            cache,
            vec![
                egui::Event::ModifiersChanged(modifiers),
                egui::Event::PointerMoved(position),
                egui::Event::PointerButton {
                    pos: position,
                    button: egui::PointerButton::Primary,
                    pressed,
                    modifiers,
                },
            ],
        );
        confirmed |= result;
        output.textures_delta.clear();
    }
    confirmed
}

fn type_into(
    context: &egui::Context,
    dialog: &mut FileDialog,
    cache: &IconCache,
    label: &str,
    value: &str,
) {
    let (mut output, _) = frame(context, dialog, cache, Vec::new());
    let position = find_text(&output.shapes, label)
        .unwrap_or_else(|| panic!("missing rendered text {label:?}"));
    output.textures_delta.clear();
    for pressed in [true, false] {
        let (mut output, _) = frame(
            context,
            dialog,
            cache,
            vec![
                egui::Event::PointerMoved(position),
                egui::Event::PointerButton {
                    pos: position,
                    button: egui::PointerButton::Primary,
                    pressed,
                    modifiers: egui::Modifiers::NONE,
                },
            ],
        );
        output.textures_delta.clear();
    }
    let (mut output, _) = frame(
        context,
        dialog,
        cache,
        vec![egui::Event::Text(value.into())],
    );
    output.textures_delta.clear();
}

#[test]
fn sorting_filtering_and_selection_cover_all_columns() {
    let mut dialog = FileDialog::new();
    dialog.entries = vec![
        entry("z.rs", false, 2, Some(10)),
        entry("docs", true, 0, None),
        entry("a.txt", false, 4, Some(20)),
        entry("b", false, 4, None),
    ];

    for (sort_by, expected) in [
        (FileSortBy::Name, vec!["docs", "a.txt", "b", "z.rs"]),
        (FileSortBy::Size, vec!["docs", "z.rs", "a.txt", "b"]),
        (FileSortBy::Date, vec!["docs", "a.txt", "z.rs", "b"]),
        (FileSortBy::Type, vec!["docs", "b", "z.rs", "a.txt"]),
    ] {
        dialog.sort_by = sort_by;
        dialog.sort_reversed = false;
        dialog.apply_filter_and_sort();
        let names = dialog
            .visible_indices
            .iter()
            .map(|&index| dialog.entries[index].name.as_str())
            .collect::<Vec<_>>();
        assert_eq!(names, expected);
    }

    dialog.sort_by = FileSortBy::Size;
    dialog.sort_reversed = true;
    dialog.apply_filter_and_sort();
    assert_eq!(
        dialog
            .visible_indices
            .iter()
            .map(|&index| dialog.entries[index].name.as_str())
            .collect::<Vec<_>>(),
        ["b", "a.txt", "z.rs", "docs"]
    );

    dialog.filter = "TXT".into();
    dialog.apply_filter_and_sort();
    assert_eq!(dialog.visible_indices, [2]);
    dialog.selected.insert(1);
    assert!(dialog.selected_paths().is_empty());
    dialog.selected.clear();
    dialog.selected.insert(0);
    dialog.visible_indices = vec![2];
    assert_eq!(dialog.selected_paths(), [PathBuf::from("a.txt")]);
    dialog.open_for_selection();
    assert!(dialog.selected.is_empty());
    assert!(dialog.selection_anchor.is_none());
    assert!(dialog.filter.is_empty());
    assert!(dialog.error.is_none());
    assert!(dialog.open);
}

#[test]
fn refresh_entries_reports_errors_and_discovers_directory_contents() {
    let temp = tempfile::tempdir().unwrap();
    let folder = temp.path().join("folder");
    std::fs::create_dir(&folder).unwrap();
    std::fs::write(temp.path().join("notes.txt"), b"hello").unwrap();

    let mut dialog = FileDialog::new();
    dialog.current_dir = temp.path().to_owned();
    dialog.refresh_entries();
    assert!(dialog.error.is_none());
    assert_eq!(dialog.entries.len(), 2);
    assert!(dialog.entries[0].is_dir);
    assert_eq!(dialog.entries[1].size, 5);
    assert_eq!(dialog.visible_indices, [0, 1]);

    dialog.current_dir = temp.path().join("missing");
    dialog.refresh_entries();
    assert!(dialog.entries.is_empty());
    assert!(dialog.visible_indices.is_empty());
    assert!(
        dialog
            .error
            .as_deref()
            .unwrap()
            .starts_with("Cannot open directory:")
    );
}

#[test]
fn ui_sort_selection_navigation_errors_and_confirmation_are_interactive() {
    let temp = tempfile::tempdir().unwrap();
    std::fs::create_dir(temp.path().join("folder")).unwrap();
    std::fs::write(temp.path().join("alpha.txt"), b"a").unwrap();
    std::fs::write(temp.path().join("beta.bin"), b"bb").unwrap();

    let context = egui::Context::default();
    let cache = IconCache::default();
    let mut dialog = FileDialog::new();
    dialog.current_dir = temp.path().to_owned();
    dialog.address = temp.path().to_string_lossy().into_owned();
    dialog.places = vec![Place {
        label: "Fixture".into(),
        path: temp.path().to_owned(),
        is_drive: false,
    }];
    dialog.refresh_entries();

    frame(&context, &mut dialog, &cache, Vec::new());
    click_text(&context, &mut dialog, &cache, "Size", egui::Modifiers::NONE);
    assert!(dialog.sort_by == FileSortBy::Size);
    click_text(&context, &mut dialog, &cache, "Size", egui::Modifiers::NONE);
    assert!(dialog.sort_reversed);
    for column in ["Date modified", "Type", "Name"] {
        click_text(&context, &mut dialog, &cache, column, egui::Modifiers::NONE);
    }
    click_text(
        &context,
        &mut dialog,
        &cache,
        "alpha.txt",
        egui::Modifiers::NONE,
    );
    click_text(
        &context,
        &mut dialog,
        &cache,
        "beta.bin",
        egui::Modifiers::CTRL,
    );
    assert_eq!(dialog.selected.len(), 2);
    click_text(
        &context,
        &mut dialog,
        &cache,
        "beta.bin",
        egui::Modifiers::CTRL,
    );
    assert_eq!(dialog.selected.len(), 1);
    click_text(
        &context,
        &mut dialog,
        &cache,
        "alpha.txt",
        egui::Modifiers::SHIFT,
    );
    assert_eq!(dialog.selected.len(), 2);

    click_text(
        &context,
        &mut dialog,
        &cache,
        "Fixture",
        egui::Modifiers::NONE,
    );
    type_into(&context, &mut dialog, &cache, "Filter files...", "alpha");
    assert_eq!(dialog.visible_indices.len(), 1);
    click_text(
        &context,
        &mut dialog,
        &cache,
        "Clear",
        egui::Modifiers::NONE,
    );
    assert!(dialog.filter.is_empty());

    dialog.address = temp.path().join("missing").display().to_string();
    click_text(&context, &mut dialog, &cache, "Go", egui::Modifiers::NONE);
    assert_eq!(dialog.error.as_deref(), Some("Invalid directory path"));
    click_text(
        &context,
        &mut dialog,
        &cache,
        "Refresh",
        egui::Modifiers::NONE,
    );
    assert!(dialog.error.is_none());
    dialog.address = temp.path().to_string_lossy().into_owned();
    click_text(&context, &mut dialog, &cache, "Go", egui::Modifiers::NONE);
    click_text(
        &context,
        &mut dialog,
        &cache,
        "Refresh",
        egui::Modifiers::NONE,
    );
    click_text(&context, &mut dialog, &cache, "Up", egui::Modifiers::NONE);
    assert!(click_text(
        &context,
        &mut dialog,
        &cache,
        "Apply",
        egui::Modifiers::NONE,
    ));
    assert!(!dialog.open);

    let mut cancelled = FileDialog::new();
    cancelled.open = true;
    assert!(!click_text(
        &context,
        &mut cancelled,
        &cache,
        "Cancel",
        egui::Modifiers::NONE,
    ));
    assert!(!cancelled.open);
}

#[test]
fn display_helpers_handle_sizes_extensions_and_file_types() {
    assert_eq!(human_size(0), "0 B");
    assert_eq!(human_size(1023), "1023 B");
    assert_eq!(human_size(1024), "1.0 KB");
    assert_eq!(human_size(1024 * 1024), "1.0 MB");
    assert!(human_size(u64::MAX).ends_with("TB"));

    assert_eq!(file_extension("archive.tar.gz"), "gz");
    assert_eq!(file_extension("README"), "");
    assert_eq!(file_extension(".profile"), "profile");
    for (name, expected) in [
        ("readme.md", "Text document"),
        ("photo.jpeg", "Image"),
        ("music.flac", "Audio"),
        ("movie.webm", "Video"),
        ("report.pdf", "PDF document"),
        ("archive.tar", "Archive"),
        ("archive.zar", "ZAR archive"),
        ("program.exe", "Application"),
        ("main.rs", "Source code"),
        ("custom.xyz", "xyz file"),
        ("LICENSE", "File"),
    ] {
        assert_eq!(file_type_label(name), expected);
    }
}
