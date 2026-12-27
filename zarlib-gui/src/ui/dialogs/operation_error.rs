use super::super::*;

#[cfg(test)]
#[path = "operation_error_tests.rs"]
mod tests;

pub(in crate::ui) fn error_dialog_icon() -> egui::IconData {
    static ICON: OnceLock<egui::IconData> = OnceLock::new();
    ICON.get_or_init(|| {
        let icon = image::load_from_memory(include_bytes!("../../../assets/zarg-error.png"))
            .expect("embedded error dialog icon must be a valid PNG")
            .into_rgba8();
        let (width, height) = icon.dimensions();
        egui::IconData {
            rgba: icon.into_raw(),
            width,
            height,
        }
    })
    .clone()
}

fn error_parent_viewport(context: &egui::Context) -> egui::ViewportId {
    context.input(|input| {
        input
            .raw
            .viewports
            .iter()
            .find_map(|(id, info)| {
                (*id != egui::ViewportId::ROOT && info.focused == Some(true)).then_some(*id)
            })
            .unwrap_or(egui::ViewportId::ROOT)
    })
}

fn error_parent_rect(context: &egui::Context, parent: egui::ViewportId) -> egui::Rect {
    context
        .input(|input| {
            input
                .raw
                .viewports
                .get(&parent)
                .and_then(|viewport| viewport.outer_rect)
        })
        .unwrap_or_else(|| context.content_rect())
}

impl ZargApp {
    pub(in crate::ui) fn render_operation_error_dialog(&mut self, context: &egui::Context) {
        let Some(report) = self.report.clone() else {
            self.operation_error_presentation = None;
            return;
        };
        let now = context.input(|input| input.time);
        let presented_at = match &self.operation_error_presentation {
            Some(presentation) if presentation.report == report => presentation.presented_at,
            _ => {
                self.operation_error_presentation = Some(OperationErrorPresentation {
                    report: report.clone(),
                    presented_at: now,
                    shown: false,
                    centered: false,
                });
                now
            }
        };
        let elapsed = now - presented_at;
        if elapsed < TOP_LEVEL_DIALOG_DELAY.as_secs_f64() {
            context.request_repaint_after(Duration::from_secs_f64(
                TOP_LEVEL_DIALOG_DELAY.as_secs_f64() - elapsed,
            ));
            return;
        }

        let parent = error_parent_viewport(context);
        let parent_rect = error_parent_rect(context, parent);
        let viewport_id = egui::ViewportId::from_hash_of("operation-error-dialog");
        let size_key = "operation-error";
        let size = self.dialog_size(size_key, [520.0, 190.0]);
        let mut actual_size = None;
        let mut open = true;
        let viewport_builder = Self::centered_dialog_viewport_builder_for_parent(
            context,
            viewport_id,
            "Operation error",
            size,
            false,
            true,
            parent_rect,
        )
        .with_app_id("zarg-error")
        .with_icon(error_dialog_icon());
        context.show_viewport_immediate(viewport_id, viewport_builder, |ui, _class| {
            ui.painter()
                .rect_filled(ui.max_rect(), 0.0, ui.visuals().window_fill().to_opaque());
            actual_size = Self::viewport_inner_size(ui.ctx());
            if ui.ctx().input(|input| input.viewport().close_requested()) {
                open = false;
            }
            egui::Panel::bottom("operation-error-actions")
                .frame(egui::Frame::new().inner_margin(3))
                .show_separator_line(false)
                .show(ui, |ui| {
                    ui.separator();
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if close_or_cancel(
                            icon_button(ui, &self.icons, UiIcon::Close, "Close", true),
                            true,
                        ) {
                            open = false;
                        }
                    });
                });
            egui::CentralPanel::default()
                .frame(egui::Frame::new().inner_margin(3))
                .show(ui, |ui| {
                    let message_size = ui.available_size();
                    ui.allocate_ui_with_layout(
                        message_size,
                        egui::Layout::left_to_right(egui::Align::Min),
                        |ui| {
                            ui.set_min_size(message_size);
                            let error_icon = icon_texture(ui.ctx(), &self.icons, UiIcon::Error);
                            ui.add(
                                egui::Image::new(&error_icon)
                                    .fit_to_exact_size(egui::vec2(48.0, 48.0)),
                            );
                            ui.add_space(8.0);
                            ui.vertical(|ui| {
                                egui::ScrollArea::vertical()
                                    .max_height(ui.available_height())
                                    .auto_shrink([false, false])
                                    .show(ui, |ui| {
                                        ui.add_space(16.0);
                                        ui.add(egui::Label::new(report.as_str()).wrap());
                                    });
                            });
                        },
                    );
                });
            if !open {
                ui.ctx().send_viewport_cmd(egui::ViewportCommand::Close);
            }
        });

        let already_shown = self
            .operation_error_presentation
            .as_ref()
            .is_some_and(|presentation| presentation.shown);
        if !already_shown {
            context.send_viewport_cmd_to(
                viewport_id,
                egui::ViewportCommand::WindowLevel(egui::viewport::WindowLevel::AlwaysOnTop),
            );
            context.send_viewport_cmd_to(viewport_id, egui::ViewportCommand::Focus);
            if let Some(presentation) = &mut self.operation_error_presentation {
                presentation.shown = true;
            }
        }
        self.center_operation_error_dialog(context, viewport_id, parent);
        self.record_dialog_size(size_key, actual_size);
        if !open {
            self.report = None;
            self.operation_error_presentation = None;
        }
    }

    fn center_operation_error_dialog(
        &mut self,
        context: &egui::Context,
        viewport_id: egui::ViewportId,
        parent: egui::ViewportId,
    ) {
        let Some((presented_at, centered)) = self
            .operation_error_presentation
            .as_ref()
            .map(|presentation| (presentation.presented_at, presentation.centered))
        else {
            return;
        };
        if centered {
            return;
        }
        let now = context.input(|input| input.time);
        let rects = context.input(|input| {
            let parent_rect = input.raw.viewports.get(&parent)?.outer_rect?;
            let window = input.raw.viewports.get(&viewport_id)?.outer_rect?;
            (parent_rect.is_positive() && window.is_positive()).then_some((parent_rect, window))
        });
        if let Some((parent_rect, window)) = rects {
            let position = centered_window_position(
                parent_rect,
                window.size(),
                Self::dialog_monitor_rect(context, parent_rect),
            );
            let scale = context.pixels_per_point();
            context.send_viewport_cmd_to(
                viewport_id,
                egui::ViewportCommand::OuterPosition(egui::pos2(
                    Self::snap_to_device_pixel(position.x, scale),
                    Self::snap_to_device_pixel(position.y, scale),
                )),
            );
            if let Some(presentation) = &mut self.operation_error_presentation {
                presentation.centered = true;
            }
        } else if now < presented_at + 1.0 {
            context.request_repaint_after(Duration::from_millis(100));
        }
    }
}
