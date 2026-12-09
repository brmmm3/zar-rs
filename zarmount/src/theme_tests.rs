use super::*;

#[test]
fn all_theme_modes_round_trip_and_install() {
    let aliases = [
        ("latte", ThemeMode::CatppuccinLatte),
        ("frappe", ThemeMode::CatppuccinFrappe),
        ("macchiato", ThemeMode::CatppuccinMacchiato),
        ("mocha", ThemeMode::CatppuccinMocha),
    ];
    for mode in ThemeMode::ALL {
        assert_eq!(ThemeMode::from_setting(mode.as_setting()), Some(mode));
        assert!(!mode.label().is_empty());
        let context = egui::Context::default();
        install(&context, mode);
    }
    for (alias, mode) in aliases {
        assert_eq!(ThemeMode::from_setting(alias), Some(mode));
    }
    assert_eq!(ThemeMode::from_setting(" invalid "), None);
}
