use super::*;
use crate::convert::parse;

const SAMPLE: &str = r#"controller_mappings {
 controller_type controller_triton
 group { id 1 mode switches inputs {
 button_back_right_upper { activators { Start_Press { bindings { binding "game_action fnr_controls pad_r_up, ," } } } }
 button_b { activators { Start_Press { bindings { binding "xinput_button A" } } } }
 } }
 preset { name fnr_controls group_source_bindings { 1 "switch active" } }
}"#;

fn convert(s: &str, static_only: bool) -> Result<layout::Mapping, String> {
    layout::convert(&parse(s)?, static_only)
}

#[test]
fn fx_autosave_beats_generic_slot_without_guessing() {
    let root = env::temp_dir().join(format!(
        "scs-hajimi-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    fs::create_dir(&root).unwrap();
    let folder = root.join("2622380");
    fs::create_dir(&folder).unwrap();
    let index = "controller_config {2622380 {autosave 1}}";
    let fx = root.join("configset_FXabc.vdf");
    fs::write(&fx, index).unwrap();
    fs::write(root.join("configset_controller_neptune.vdf"), index).unwrap();
    fs::write(folder.join("controller_neptune.vdf"), SAMPLE).unwrap();
    assert!(source::current(&root).is_err());
    let device = folder.join("FXabc.vdf");
    fs::write(&device, SAMPLE).unwrap();
    let (path, tree) = source::current(&root).unwrap();
    assert_eq!(path, device);
    assert!(layout::convert(&tree, false).unwrap().pulse.is_some());
    for bad in [
        "template {}",
        "autosave 0",
        "workshop invalid",
        "template ../bad",
    ] {
        fs::write(
            &fx,
            index.replace("autosave 1", &format!("autosave 1 {bad}")),
        )
        .unwrap();
        assert!(source::current(&root).is_err());
    }
    fs::write(&fx, index).unwrap();
    fs::write(root.join("configset_FXdef.vdf"), index).unwrap();
    fs::write(folder.join("FXdef.vdf"), SAMPLE).unwrap();
    assert!(source::current(&root).unwrap_err().contains("冲突"));
    fs::remove_dir_all(&root).unwrap();
}

#[test]
fn pulse_and_static() {
    let pulse = convert(SAMPLE, false).unwrap();
    assert_eq!(pulse.config.lines().count(), 5);
    assert!(pulse
        .config
        .lines()
        .all(|s| s.contains("y:b12,") && !s.contains("paddle1:b12,")));
    assert_eq!(pulse.pulse.unwrap().matches(":b1,b12").count(), 5);
    let plain = convert(SAMPLE, true).unwrap();
    assert!(plain.pulse.is_none());
    assert!(plain.config.contains("y:b12,paddle1:b12,"));
    assert!(plain.config.contains("a:b0,a:b1,"));
}

#[test]
fn shared_hat_and_analog_are_not_pulsed() {
    let sample = SAMPLE
        .replace("button_b {", "dpad_north {")
        .replace("xinput_button A", "xinput_button Y");
    let map = convert(&sample, false).unwrap();
    assert!(map.pulse.is_none());
    assert!(map.config.contains("y:h0.1,"));
    assert!(map.config.contains("y:b12,paddle1:b12,"));
    let map = convert(
        &SAMPLE
            .replace("game_action ", "game_action_analog ")
            .replace("xinput_button A", "xinput_button guide"),
        false,
    )
    .unwrap();
    assert!(map.pulse.is_none());
}

#[test]
fn reject_conflicting_or_unsupported_layouts() {
    for (k, v) in [
        ("controller_triton", "controller_xbox"),
        ("button_b {", "button_back_right_upper {"),
        ("switch active", "switch inactive"),
        ("Start_Press", "Double_Press"),
        (" bindings {", " settings { delay_start 100 } bindings {"),
        (" bindings {", " bindings { binding \"xinput_button B\""),
    ] {
        let tree = parse(&SAMPLE.replace(k, v)).unwrap();
        assert!(layout::convert(&tree, false).is_err(), "{k} -> {v}");
    }
}

#[test]
fn base_axes_and_digital_priority() {
    let map = convert(
        r#"controller_mappings {
        controller_type controller_neptune
        group { id 1 mode joystick_move gameactions { fnr_controls right_analog_controls } }
        group { id 2 mode trigger settings { output_trigger 1 } }
        group { id 3 mode switches inputs {
            button_back_left { activators { Full_Press {
                bindings { binding "xinput_button RSTICK_UP" }
                settings { repeat_rate 76 }
            } } }
        } }
        preset { id 0 name other group_source_bindings { 4 "switch active" } }
        preset { name fnr_controls group_source_bindings {
            1 "joystick active" 2 "right_trigger active" 3 "switch active"
        } }
    }"#,
        false,
    )
    .unwrap();
    assert!(map.pulse.is_none());
    assert!(map.config.contains("lefttrigger:a5,"));
    assert!(map.config.contains("rightx:a0,righty:a1,"));
    let digital = map.config.find("-righty:b15,").unwrap();
    assert!(digital < map.config.find("righty:a1,").unwrap());
}

#[test]
fn pulse_requires_clean_child_environment() {
    assert!(check_env(false, |k| (k == "SDL3_DYNAMIC_API").then(|| "other".into())).is_err());
    assert!(check_env(true, |k| (k == "SDL_JOYSTICK_HIDAPI")
        .then(|| "false".into()))
    .is_err());
    assert!(check_env(true, |k| match k {
        "SDL_JOYSTICK_HIDAPI_STEAM" => Some("1".into()),
        "SDL_JOYSTICK_HIDAPI" => Some("0".into()),
        _ => None,
    })
    .is_ok());
    assert!(!compatible("abc,def"));
    assert!(!compatible(&"x".repeat(260)));
    assert!(compatible(r"C:\App\SwitcherSDL3.dll"));
}
