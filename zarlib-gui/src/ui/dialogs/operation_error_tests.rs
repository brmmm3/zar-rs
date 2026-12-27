use super::*;

fn error_viewport_id() -> egui::ViewportId {
    egui::ViewportId::from_hash_of("operation-error-dialog")
}

fn error_commands(
    output: &egui::FullOutput,
    viewport_id: egui::ViewportId,
) -> &[egui::ViewportCommand] {
    output
        .viewport_output
        .get(&viewport_id)
        .map_or(&[], |viewport| viewport.commands.as_slice())
}

fn assert_topmost_and_focus(commands: &[egui::ViewportCommand]) {
    assert!(commands.iter().any(|command| matches!(
        command,
        egui::ViewportCommand::WindowLevel(egui::viewport::WindowLevel::AlwaysOnTop)
    )));
    assert!(
        commands
            .iter()
            .any(|command| matches!(command, egui::ViewportCommand::Focus))
    );
}

fn outer_position(commands: &[egui::ViewportCommand]) -> Option<egui::Pos2> {
    commands.iter().find_map(|command| match command {
        egui::ViewportCommand::OuterPosition(position) => Some(*position),
        _ => None,
    })
}

#[test]
fn error_dialog_is_delayed_then_topmost_and_centered_on_main() {
    let context = egui::Context::default();
    context.set_embed_viewports(false);
    let viewport_id = error_viewport_id();
    let mut app = ZargApp {
        report: Some("boom".to_owned()),
        ..Default::default()
    };
    let main = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1000.0, 800.0));
    let window = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(536.0, 238.0));
    let input = |time: f64, outer_rect: Option<egui::Rect>| {
        let mut input = egui::RawInput {
            time: Some(time),
            ..Default::default()
        };
        let root = input.viewports.get_mut(&egui::ViewportId::ROOT).unwrap();
        root.outer_rect = Some(main);
        root.focused = Some(true);
        if let Some(outer_rect) = outer_rect {
            input.viewports.insert(
                viewport_id,
                egui::ViewportInfo {
                    outer_rect: Some(outer_rect),
                    focused: Some(false),
                    ..Default::default()
                },
            );
        }
        input
    };

    for time in [0.0, 0.1] {
        let output = context.run_ui(input(time, None), |ui| {
            app.render_operation_error_dialog(ui.ctx());
        });
        assert!(error_commands(&output, viewport_id).is_empty());
        output.drop_without_applying_deltas();
        assert!(
            !app.operation_error_presentation
                .as_ref()
                .is_some_and(|presentation| presentation.shown)
        );
    }

    let output = context.run_ui(input(0.31, Some(window)), |ui| {
        app.render_operation_error_dialog(ui.ctx());
        ui.ctx()
            .show_viewport_deferred(viewport_id, egui::ViewportBuilder::default(), |_, _| {});
    });
    let commands = error_commands(&output, viewport_id);
    assert_topmost_and_focus(commands);
    let position = outer_position(commands);
    output.drop_without_applying_deltas();
    let expected = centered_window_position(
        main,
        window.size(),
        ZargApp::dialog_monitor_rect(&context, main),
    );
    let scale = context.pixels_per_point();
    let expected = egui::pos2(
        ZargApp::snap_to_device_pixel(expected.x, scale),
        ZargApp::snap_to_device_pixel(expected.y, scale),
    );
    assert_eq!(position, Some(expected));
    let presentation = app.operation_error_presentation.as_ref().unwrap();
    assert!(presentation.shown);
    assert!(presentation.centered);

    let output = context.run_ui(input(0.32, Some(window)), |ui| {
        app.render_operation_error_dialog(ui.ctx());
        ui.ctx()
            .show_viewport_deferred(viewport_id, egui::ViewportBuilder::default(), |_, _| {});
    });
    let commands = error_commands(&output, viewport_id);
    assert!(
        !commands
            .iter()
            .any(|command| matches!(command, egui::ViewportCommand::Focus))
    );
    assert!(outer_position(commands).is_none());
    output.drop_without_applying_deltas();

    app.report = Some("new error".to_owned());
    let output = context.run_ui(input(0.33, Some(window)), |ui| {
        app.render_operation_error_dialog(ui.ctx());
    });
    assert!(error_commands(&output, viewport_id).is_empty());
    output.drop_without_applying_deltas();
    let presentation = app.operation_error_presentation.as_ref().unwrap();
    assert_eq!(presentation.report, "new error");
    assert_eq!(presentation.presented_at, 0.33);
    assert!(!presentation.shown);
    assert!(!presentation.centered);
}

#[test]
fn error_dialog_centers_on_focused_progress_viewport() {
    let context = egui::Context::default();
    context.set_embed_viewports(false);
    let progress = egui::ViewportId::from_hash_of("progress-dialog");
    let viewport_id = error_viewport_id();
    let mut app = ZargApp {
        report: Some("boom".to_owned()),
        operation_error_presentation: Some(OperationErrorPresentation {
            report: "boom".to_owned(),
            presented_at: -1.0,
            shown: false,
            centered: false,
        }),
        ..Default::default()
    };
    let main = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(1000.0, 800.0));
    let progress_rect =
        egui::Rect::from_min_size(egui::pos2(200.0, 150.0), egui::vec2(580.0, 360.0));
    let window = egui::Rect::from_min_size(egui::Pos2::ZERO, egui::vec2(536.0, 238.0));
    let mut input = egui::RawInput::default();
    let root = input.viewports.get_mut(&egui::ViewportId::ROOT).unwrap();
    root.outer_rect = Some(main);
    root.focused = Some(false);
    input.viewports.insert(
        progress,
        egui::ViewportInfo {
            outer_rect: Some(progress_rect),
            focused: Some(true),
            ..Default::default()
        },
    );
    input.viewports.insert(
        viewport_id,
        egui::ViewportInfo {
            outer_rect: Some(window),
            focused: Some(false),
            ..Default::default()
        },
    );

    let output = context.run_ui(input, |ui| {
        assert_eq!(error_parent_viewport(ui.ctx()), progress);
        app.render_operation_error_dialog(ui.ctx());
        ui.ctx()
            .show_viewport_deferred(viewport_id, egui::ViewportBuilder::default(), |_, _| {});
    });
    let commands = error_commands(&output, viewport_id);
    assert_topmost_and_focus(commands);
    let position = outer_position(commands);
    output.drop_without_applying_deltas();
    let expected = centered_window_position(
        progress_rect,
        window.size(),
        ZargApp::dialog_monitor_rect(&context, progress_rect),
    );
    let scale = context.pixels_per_point();
    let expected = egui::pos2(
        ZargApp::snap_to_device_pixel(expected.x, scale),
        ZargApp::snap_to_device_pixel(expected.y, scale),
    );
    assert_eq!(position, Some(expected));
}
