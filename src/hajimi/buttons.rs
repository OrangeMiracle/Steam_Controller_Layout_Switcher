// SDL 3.4.18 HIDAPI Triton. Preserve physical order and repeated logical targets.
pub(super) const GUIDS: [&str; 5] = [
    "03000000de2800000413000000006800",
    "05000000de2800000313000000006800",
    "03000000de2800000213000000006800",
    "03000000de2800000513000000006800",
    "03000000de2800000313000000006800",
];
pub(super) const DEFAULTS: &[(&str, &str)] = &[
    ("a", "b0"),
    ("b", "b1"),
    ("back", "b4"),
    ("dpdown", "h0.4"),
    ("dpleft", "h0.8"),
    ("dpright", "h0.2"),
    ("dpup", "h0.1"),
    ("guide", "b5"),
    ("leftshoulder", "b9"),
    ("leftstick", "b7"),
    ("lefttrigger", "a4"),
    ("leftx", "a0"),
    ("lefty", "a1"),
    ("rightshoulder", "b10"),
    ("rightstick", "b8"),
    ("righttrigger", "a5"),
    ("rightx", "a2"),
    ("righty", "a3"),
    ("start", "b6"),
    ("x", "b2"),
    ("y", "b3"),
    ("misc1", "b11"),
    ("paddle1", "b12"),
    ("paddle2", "b13"),
    ("paddle3", "b14"),
    ("paddle4", "b15"),
    ("touchpad", "b17"),
    ("misc2", "b16"),
    ("misc3", "b19"),
    ("misc4", "b18"),
    ("misc5", "b21"),
    ("misc6", "b20"),
];
pub(super) fn source(key: &str) -> Option<&'static str> {
    Some(match key {
        "button_back_left_upper" => "paddle2",
        "button_back_right_upper" => "paddle1",
        "button_back_left" => "paddle4",
        "button_back_right" => "paddle3",
        "left_joystick" => "leftstick",
        "right_joystick" => "rightstick",
        "left_trigger" => "lefttrigger",
        "right_trigger" => "righttrigger",
        "button_escape" => "start",
        "button_menu" => "back",
        "left_bumper" => "leftshoulder",
        "right_bumper" => "rightshoulder",
        "dpad_north" => "dpup",
        "dpad_south" => "dpdown",
        "dpad_west" => "dpleft",
        "dpad_east" => "dpright",
        "button_a" => "a",
        "button_b" => "b",
        "button_x" => "x",
        "button_y" => "y",
        _ => return None,
    })
}

pub(super) fn target(key: &str) -> Option<&'static str> {
    Some(match key {
        "a" | "pad_r_down" | "button_a" | "south" => "a",
        "b" | "pad_r_right" | "button_b" | "east" => "b",
        "x" | "pad_r_left" | "button_x" | "west" => "x",
        "y" | "pad_r_up" | "button_y" | "north" => "y",
        "start" | "pad_c_right" => "start",
        "select" | "back" | "pad_c_left" | "view" => "back",
        "guide" => "guide",
        "joystick_left" | "pad_l_thumb" | "left_stick_click" | "lstick_click" | "lthumb" | "l3" => {
            "leftstick"
        }
        "joystick_right" | "pad_r_thumb" | "right_stick_click" | "rstick_click" | "rthumb"
        | "r3" => "rightstick",
        "shoulder_left" | "pad_l_shoulder" | "left_bumper" | "lbumper" | "left_shoulder" | "lb"
        | "l1" => "leftshoulder",
        "shoulder_right" | "pad_r_shoulder" | "right_bumper" | "rbumper" | "right_shoulder"
        | "rb" | "r1" => "rightshoulder",
        "trigger_left" | "pad_l_trigger" | "left_trigger" | "ltrigger" | "lt" | "l2"
        | "ds_left_2" => "lefttrigger",
        "trigger_right" | "pad_r_trigger" | "right_trigger" | "rtrigger" | "rt" | "r2"
        | "ds_right_2" => "righttrigger",
        "dpad_up" | "pad_l_up" => "dpup",
        "dpad_left" | "pad_l_left" => "dpleft",
        "dpad_down" | "pad_l_down" => "dpdown",
        "dpad_right" | "pad_l_right" => "dpright",
        "lstick_up" => "-lefty",
        "lstick_down" => "+lefty",
        "lstick_left" => "-leftx",
        "lstick_right" => "+leftx",
        "rstick_up" => "-righty",
        "rstick_down" => "+righty",
        "rstick_left" => "-rightx",
        "rstick_right" => "+rightx",
        _ => return None,
    })
}

pub(super) fn label(key: &str) -> Option<&'static str> {
    Some(match key {
        "paddle2" => "L4",
        "paddle1" => "R4",
        "paddle4" => "L5",
        "paddle3" => "R5",
        "leftstick" => "L3",
        "rightstick" => "R3",
        "lefttrigger" => "LT",
        "righttrigger" => "RT",
        "leftshoulder" => "LB",
        "rightshoulder" => "RB",
        "dpup" => "↑",
        "dpdown" => "↓",
        "dpleft" => "←",
        "dpright" => "→",
        "back" => "Back",
        "start" => "Start",
        _ => return None,
    })
}
