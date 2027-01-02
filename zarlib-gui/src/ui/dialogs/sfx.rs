use super::super::*;

const SFX_PLATFORMS: [&str; 6] = [
    "linux-x86_64",
    "linux-aarch64",
    "windows-x86_64",
    "windows-aarch64",
    "macos-x86_64",
    "macos-aarch64",
];

struct InstalledSfxStub {
    platform: &'static str,
    path: PathBuf,
}

pub(in crate::ui) struct SfxDialog {
    stubs: Vec<InstalledSfxStub>,
    selected: usize,
    discovery_error: Option<String>,
    save_receiver: Option<std::sync::mpsc::Receiver<Option<PathBuf>>>,
}

impl SfxDialog {
    pub(in crate::ui) fn new() -> Self {
        let (stubs, discovery_error) = match installed_sfx_stubs() {
            Ok(stubs) => (stubs, None),
            Err(error) => (Vec::new(), Some(error)),
        };
        let selected = operations::current_sfx_platform_name()
            .and_then(|platform| stubs.iter().position(|stub| stub.platform == platform))
            .unwrap_or(0);
        Self {
            stubs,
            selected,
            discovery_error,
            save_receiver: None,
        }
    }
}

fn installed_sfx_stubs() -> Result<Vec<InstalledSfxStub>, String> {
    let executable = std::env::current_exe()
        .map_err(|error| format!("Cannot locate the Zarg executable: {error}"))?;
    let roots = operations::sfx_stub_search_roots(&executable);
    discover_sfx_stubs(&roots)
}

fn discover_sfx_stubs(roots: &[PathBuf]) -> Result<Vec<InstalledSfxStub>, String> {
    let mut stubs = Vec::new();
    for platform in SFX_PLATFORMS {
        let executable_name = if platform.starts_with("windows-") {
            "zarc-sfx.exe"
        } else {
            "zarc-sfx"
        };
        for root in roots {
            let path = root.join(platform).join(executable_name);
            match std::fs::metadata(&path) {
                Ok(metadata) if metadata.is_file() => {
                    stubs.push(InstalledSfxStub { platform, path });
                    break;
                }
                Ok(_) => {}
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
                Err(error) => {
                    return Err(format!(
                        "Cannot inspect SFX stub {}: {error}",
                        path.display()
                    ));
                }
            }
        }
    }
    Ok(stubs)
}

fn platform_label(platform: &str) -> &'static str {
    match platform {
        "linux-x86_64" => "Linux x86_64",
        "linux-aarch64" => "Linux ARM64",
        "windows-x86_64" => "Windows x86_64",
        "windows-aarch64" => "Windows ARM64",
        "macos-x86_64" => "macOS x86_64",
        "macos-aarch64" => "macOS ARM64",
        _ => "Unknown platform",
    }
}

impl ZargApp {
    pub(in crate::ui) fn show_sfx_dialog(&mut self) {
        if self.can_create_sfx() && self.sfx_dialog.is_none() {
            self.sfx_dialog = Some(SfxDialog::new());
        }
    }

    pub(in crate::ui) fn render_sfx_dialog(&mut self, context: &egui::Context) {
        self.poll_sfx_save(context);
        let can_create_archive = self.can_create_sfx();
        let viewport_id = egui::ViewportId::from_hash_of("sfx-dialog");
        let size_key = "sfx";
        let size = self.dialog_size(size_key, [440.0, 190.0]);
        let Some(dialog) = self.sfx_dialog.as_mut() else {
            return;
        };
        let mut actual_size = None;
        let mut open = true;
        let mut browse = false;
        let mut create_enabled =
            can_create_archive && !dialog.stubs.is_empty() && dialog.save_receiver.is_none();
        let icons = &self.icons;
        let archive = self.archive.clone();
        let selected_stub = dialog.stubs.get(dialog.selected);
        let selected_platform = selected_stub.map(|stub| stub.platform);
        let browse_pending = dialog.save_receiver.is_some();
        create_enabled &= selected_stub.is_some();
        context.show_viewport_immediate(
            viewport_id,
            Self::centered_dialog_viewport_builder_with_topmost(
                context,
                viewport_id,
                "Create SFX",
                size,
                true,
                false,
            )
            .with_app_id("zarg-sfx"),
            |ui, _class| {
                ui.painter().rect_filled(
                    ui.max_rect(),
                    0.0,
                    ui.visuals().window_fill().to_opaque(),
                );
                actual_size = Self::viewport_inner_size(ui.ctx());
                if ui.ctx().input(|input| input.viewport().close_requested()) && !browse_pending
                    || ui.ctx().input(|input| input.key_pressed(egui::Key::Escape))
                        && !browse_pending
                {
                    open = false;
                }
                egui::Panel::bottom("sfx-actions")
                    .frame(egui::Frame::new().inner_margin(3))
                    .show_separator_line(false)
                    .show(ui, |ui| {
                        ui.separator();
                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            if close_or_cancel(
                                icon_button(ui, icons, UiIcon::Cancel, "Cancel", !browse_pending),
                                !browse_pending,
                            ) {
                                open = false;
                            }
                            if icon_button(ui, icons, UiIcon::Confirm, "Create", create_enabled)
                                .clicked()
                            {
                                browse = true;
                            }
                        });
                    });
                egui::CentralPanel::default()
                    .frame(egui::Frame::new().inner_margin(8))
                    .show(ui, |ui| {
                        ui.add_enabled_ui(can_create_archive && !browse_pending, |ui| {
                            ui.label("Self-extracting stub");
                            if dialog.stubs.is_empty() {
                                ui.colored_label(
                                    ui.visuals().error_fg_color,
                                    dialog.discovery_error.as_deref().unwrap_or(
                                        "No SFX stubs were found. Reinstall zar-rs with SFX stubs.",
                                    ),
                                );
                            } else {
                                egui::ComboBox::from_id_salt("sfx-platform")
                                    .selected_text(
                                        selected_platform
                                            .map(platform_label)
                                            .unwrap_or("Select a stub"),
                                    )
                                    .show_ui(ui, |ui| {
                                        for (index, stub) in dialog.stubs.iter().enumerate() {
                                            ui.selectable_value(
                                                &mut dialog.selected,
                                                index,
                                                platform_label(stub.platform),
                                            );
                                        }
                                    });
                            }
                            ui.add_space(6.0);
                            ui.label(format!("Archive: {archive}"));
                            if browse_pending {
                                ui.weak("Choose an output file in the save dialog.");
                            } else if !can_create_archive {
                                ui.colored_label(
                                    ui.visuals().error_fg_color,
                                    "Save the current archive before creating an SFX.",
                                );
                            }
                        });
                    });
            },
        );
        self.record_dialog_size(size_key, actual_size);
        if !open {
            self.sfx_dialog = None;
            return;
        }
        if browse {
            let selected = self.sfx_dialog.as_mut().and_then(|dialog| {
                let stub = dialog.stubs.get(dialog.selected)?;
                Some((stub.platform, dialog))
            });
            if let Some((platform, dialog)) = selected {
                let executable_suffix = if platform.starts_with("windows-") {
                    ".exe"
                } else {
                    ""
                };
                let default_name = format!(
                    "{}-sfx{executable_suffix}",
                    Path::new(&archive)
                        .file_stem()
                        .and_then(|name| name.to_str())
                        .unwrap_or("archive")
                );
                let directory = Path::new(&archive)
                    .parent()
                    .filter(|parent| !parent.as_os_str().is_empty())
                    .map(Path::to_path_buf);
                let (sender, receiver) = std::sync::mpsc::channel();
                dialog.save_receiver = Some(receiver);
                std::thread::spawn(move || {
                    let mut picker = rfd::FileDialog::new()
                        .set_title("Create self-extracting archive")
                        .set_file_name(default_name);
                    if let Some(directory) = directory {
                        picker = picker.set_directory(directory);
                    }
                    let _ = sender.send(picker.save_file());
                });
            }
        }
    }

    fn poll_sfx_save(&mut self, context: &egui::Context) {
        let result = {
            let Some(dialog) = self.sfx_dialog.as_mut() else {
                return;
            };
            let Some(receiver) = dialog.save_receiver.as_ref() else {
                return;
            };
            match receiver.try_recv() {
                Ok(path) => {
                    dialog.save_receiver = None;
                    Some(Ok(path))
                }
                Err(std::sync::mpsc::TryRecvError::Empty) => None,
                Err(std::sync::mpsc::TryRecvError::Disconnected) => {
                    dialog.save_receiver = None;
                    Some(Err("the save dialog closed unexpectedly".to_owned()))
                }
            }
        };
        let picker_finished = result.is_some();
        match result {
            Some(Ok(Some(output))) => {
                let Some(dialog) = self.sfx_dialog.take() else {
                    return;
                };
                let Some(stub) = dialog.stubs.get(dialog.selected) else {
                    return;
                };
                self.start_sfx_creation(output, stub.path.clone());
            }
            Some(Err(error)) => {
                self.status = format!("Cannot complete the SFX save dialog: {error}");
            }
            Some(Ok(None)) | None => {}
        }
        if picker_finished {
            context.request_repaint();
        }
    }

    fn start_sfx_creation(&mut self, output: PathBuf, stub: PathBuf) {
        if !self.can_create_sfx() {
            return;
        }
        let archive = PathBuf::from(&self.archive);
        let (events_tx, events_rx) = std::sync::mpsc::channel();
        let (answer_tx, _answer_rx) = std::sync::mpsc::channel();
        self.begin_worker(events_rx, answer_tx, "Creating self-extracting archive");
        std::thread::spawn(move || {
            let outcome =
                operations::write_self_extracting_archive(&output, &archive, &stub, false)
                    .map(|_| format!("Created self-extracting archive at {}", output.display()))
                    .map_err(|error| format!("Cannot create self-extracting archive: {error}"));
            finish_with_events(events_tx, outcome);
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn discovers_each_stub_using_platform_specific_executable_names() {
        let directory = tempfile::tempdir().unwrap();
        let root = directory.path().join("sfx-stubs");
        for (platform, filename) in [
            ("linux-x86_64", "zarc-sfx"),
            ("windows-aarch64", "zarc-sfx.exe"),
            ("macos-aarch64", "zarc-sfx"),
        ] {
            let path = root.join(platform).join(filename);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, b"stub").unwrap();
        }

        let stubs = discover_sfx_stubs(&[root]).unwrap();
        assert_eq!(
            stubs.iter().map(|stub| stub.platform).collect::<Vec<_>>(),
            vec!["linux-x86_64", "windows-aarch64", "macos-aarch64"]
        );
    }
}
