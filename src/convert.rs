//! Ordered KeyValues and in-memory conversion. Deployment owns all filesystem changes.
use std::{collections::HashMap, iter::Peekable, path::Path, str::Chars, time::SystemTime};

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Value {
    Text(String),
    Block(Node),
}
pub type Node = Vec<(String, Value)>;
use Value::{Block, Text};

struct Reader<'a>(Peekable<Chars<'a>>);
impl Reader<'_> {
    fn skip(&mut self) {
        loop {
            while self.0.next_if(|c| c.is_whitespace()).is_some() {}
            if self.0.peek() != Some(&'/') || self.0.clone().nth(1) != Some('/') {
                break;
            }
            for c in self.0.by_ref() {
                if c == '\n' || c == '\r' {
                    break;
                }
            }
        }
    }
    fn word(&mut self) -> Result<String, String> {
        let mut s = String::new();
        if self.0.next_if_eq(&'"').is_some() {
            while let Some(c) = self.0.next() {
                match c {
                    '"' => return Ok(s),
                    '\\' => match self.0.next() {
                        Some(c @ ('\\' | '"')) => s.push(c),
                        Some(c) => {
                            s.push('\\');
                            s.push(c);
                        }
                        None => break,
                    },
                    _ => s.push(c),
                }
            }
            return Err("VDF 引号未闭合".into());
        }
        while let Some(c) = self
            .0
            .next_if(|c| !c.is_whitespace() && !matches!(c, '{' | '}' | '"'))
        {
            s.push(c);
        }
        if s.is_empty() {
            Err("VDF 缺少键或值".into())
        } else {
            Ok(s)
        }
    }
    fn node(&mut self, depth: usize) -> Result<Node, String> {
        if depth > 64 {
            return Err("VDF 嵌套过深".into());
        }
        let mut node = Vec::new();
        loop {
            self.skip();
            match self.0.peek() {
                None if depth == 0 => return Ok(node),
                None => return Err("VDF 缺少右括号".into()),
                Some('}') if depth > 0 => {
                    self.0.next();
                    return Ok(node);
                }
                _ => {}
            }
            let key = self.word()?;
            self.skip();
            let val = if self.0.next_if_eq(&'{').is_some() {
                Block(self.node(depth + 1)?)
            } else {
                Text(self.word()?)
            };
            node.push((key, val));
        }
    }
}

pub fn parse(text: &str) -> Result<Node, String> {
    if text.contains('\0') {
        return Err("VDF 包含空字节".into());
    }
    Reader(text.trim_start_matches('\u{feff}').chars().peekable()).node(0)
}

pub fn format(tree: &Node) -> String {
    fn quote(out: &mut String, s: &str) {
        out.push('"');
        for c in s.chars() {
            if matches!(c, '\\' | '"') {
                out.push('\\');
            }
            out.push(c);
        }
        out.push('"');
    }
    fn emit(out: &mut String, node: &Node, depth: usize) {
        let prefix = "\t".repeat(depth);
        for (key, value) in node {
            out.push_str(&prefix);
            quote(out, key);
            match value {
                Text(s) => {
                    out.push_str("\t\t");
                    quote(out, s);
                }
                Block(n) => {
                    out.push('\n');
                    out.push_str(&prefix);
                    out.push_str("{\n");
                    emit(out, n, depth + 1);
                    out.push_str(&prefix);
                    out.push('}');
                }
            }
            out.push('\n');
        }
    }
    let mut out = String::new();
    emit(&mut out, tree, 0);
    out
}

fn field<'a>(node: &'a Node, key: &str) -> &'a str {
    node.iter()
        .find_map(|(k, v)| match v {
            Text(s) if k.eq_ignore_ascii_case(key) => Some(s.trim()),
            _ => None,
        })
        .unwrap_or("")
}

fn block<'a>(node: &'a Node, key: &str) -> Option<&'a Node> {
    node.iter().find_map(|(k, v)| match v {
        Block(n) if k.eq_ignore_ascii_case(key) => Some(n),
        _ => None,
    })
}

fn ensure<'a>(node: &'a mut Node, key: &str) -> Result<&'a mut Node, String> {
    let i = node
        .iter()
        .position(|(k, _)| k.eq_ignore_ascii_case(key))
        .unwrap_or_else(|| {
            node.push((key.into(), Block(vec![])));
            node.len() - 1
        });
    match &mut node[i].1 {
        Block(n) => Ok(n),
        _ => Err(format!("VDF {key} 应为块")),
    }
}

fn set(node: &mut Node, key: &str, value: &str, overwrite: bool) -> Result<(), String> {
    let mut found = false;
    for (k, v) in node.iter_mut().filter(|(k, _)| k.eq_ignore_ascii_case(key)) {
        let Text(s) = v else {
            return Err(format!("VDF {k} 应为字符串"));
        };
        found = true;
        if overwrite || s.is_empty() {
            *s = value.into();
        }
    }
    if !found {
        node.push((key.into(), Text(value.into())));
    }
    Ok(())
}

fn button(action: &str) -> Result<&'static str, String> {
    Ok(match action.to_ascii_lowercase().as_str() {
        "pad_r_down" | "button_a" | "south" => "A",
        "pad_r_right" | "button_b" | "east" => "B",
        "pad_r_left" | "button_x" | "west" => "X",
        "pad_r_up" | "button_y" | "north" => "Y",
        "pad_l_up" | "dpad_up" => "DPAD_UP",
        "pad_l_down" | "dpad_down" => "DPAD_DOWN",
        "pad_l_left" | "dpad_left" => "DPAD_LEFT",
        "pad_l_right" | "dpad_right" => "DPAD_RIGHT",
        "pad_l_trigger" | "left_trigger" | "ltrigger" | "lt" | "l2" | "ds_left_2" => "TRIGGER_LEFT",
        "pad_r_trigger" | "right_trigger" | "rtrigger" | "rt" | "r2" | "ds_right_2" => {
            "TRIGGER_RIGHT"
        }
        "pad_l_shoulder" | "left_bumper" | "lbumper" | "left_shoulder" | "lb" | "l1" => {
            "shoulder_left"
        }
        "pad_r_shoulder" | "right_bumper" | "rbumper" | "right_shoulder" | "rb" | "r1" => {
            "shoulder_right"
        }
        "pad_l_thumb" | "left_stick_click" | "lstick_click" | "lthumb" | "l3" => "JOYSTICK_LEFT",
        "pad_r_thumb" | "right_stick_click" | "rstick_click" | "rthumb" | "r3" => "JOYSTICK_RIGHT",
        "pad_c_right" | "start" => "start",
        "pad_c_left" | "select" | "back" | "view" => "select",
        _ => return Err(format!("未知 SIAPI 动作 {action}")),
    })
}

fn binding(raw: &str) -> Result<String, String> {
    let mut parts = raw.split(',').map(str::trim);
    let mut words = parts.next().unwrap_or_default().split_whitespace();
    let cmd = words.next().unwrap_or_default().to_ascii_lowercase();
    match cmd.as_str() {
        "game_action" | "game_action_analog" => {
            if let (Some(_), Some(action), None) = (words.next(), words.next(), words.next()) {
                return Ok(format!("xinput_button {}, , ", button(action)?));
            }
        }
        "xinput_button" => {
            if let (Some(btn), None) = (words.next(), words.next()) {
                let label = parts.next().unwrap_or_default();
                let icon = parts.next().unwrap_or_default();
                if parts.next().is_some() {
                    return Ok(format!("xinput_button {btn}, , "));
                }
                return Ok(format!("xinput_button {btn}, {label}, {icon}"));
            }
        }
        "" => {}
        _ if !raw.to_ascii_lowercase().contains("game_action") => return Ok(raw.into()),
        _ => {}
    }
    Err(format!("无法识别绑定 {raw}"))
}

fn rewrite_bindings(node: &mut Node, dpad: bool) -> Result<(), String> {
    for (key, v) in node {
        let k = key.to_ascii_lowercase();
        match (k.as_str(), v) {
            ("binding", Text(s)) => *s = binding(s)?,
            ("binding", _)
            | ("inputs" | "activators" | "bindings", Text(_))
            | ("gameactions", _) => return Err(format!("无效的布局节点 {key}")),
            ("activators", Block(acts)) => {
                for (kind, act) in acts {
                    let Block(body) = act else {
                        return Err(format!("激活器 {kind} 应为块"));
                    };
                    rewrite_bindings(body, false)?;
                    if dpad && block(body, "settings").is_none() {
                        set(ensure(body, "settings")?, "haptic_intensity", "1", false)?;
                    }
                }
            }
            (_, Block(body)) => rewrite_bindings(body, dpad)?,
            (_, Text(s))
                if s.split_whitespace()
                    .next()
                    .is_some_and(|w| w.to_ascii_lowercase().starts_with("game_action")) =>
            {
                return Err(format!("未转换的 SIAPI 动作 {s}"))
            }
            _ => {}
        }
    }
    Ok(())
}

#[derive(Default)]
struct Slots {
    names: HashMap<String, String>,
    trackpad: bool,
    presets: usize,
    layers: bool,
}
fn slots(map: &Node) -> Result<Slots, String> {
    let mut slots = Slots::default();
    let mut groups = std::collections::HashSet::new();
    for (key, v) in map {
        match (key.to_ascii_lowercase().as_str(), v) {
            ("group", Block(g)) => {
                let id = field(g, "id");
                if id.is_empty() || field(g, "mode").is_empty() || !groups.insert(id) {
                    return Err(format!("布局组缺少 ID、模式或 ID 重复 {id}"));
                }
            }
            ("action_layers", Block(l)) => slots.layers |= !l.is_empty(),
            ("preset", Block(p)) => {
                slots.presets += 1;
                for (k, v) in p {
                    if !k.eq_ignore_ascii_case("group_source_bindings") {
                        continue;
                    }
                    let Block(b) = v else {
                        return Err("预设绑定应为块".into());
                    };
                    for (id, entry) in b {
                        let Text(s) = entry else {
                            return Err("预设绑定应为字符串".into());
                        };
                        let desc = s.trim().to_ascii_lowercase();
                        if desc.ends_with(" active") {
                            slots.trackpad |= desc.contains("trackpad");
                            slots.names.insert(id.clone(), desc);
                        } else {
                            slots.names.entry(id.clone()).or_insert(desc);
                        }
                    }
                }
            }
            (
                "group" | "actions" | "action_layers" | "preset" | "localization" | "settings",
                Text(_),
            ) => return Err(format!("布局 {key} 应为块")),
            _ => {}
        }
    }
    if groups.is_empty()
        || slots.names.is_empty()
        || slots.names.keys().any(|id| !groups.contains(id.as_str()))
    {
        return Err("布局缺少有效的预设或引用了不存在的组".into());
    }
    Ok(slots)
}

fn group(g: &mut Node, slots: &Slots) -> Result<(), String> {
    let slot = slots.names.get(field(g, "id")).map_or("", String::as_str);
    let mode = field(g, "mode").to_ascii_lowercase();
    let active = slot.ends_with(" active");
    let mut analog = false;
    let mut right = None;
    for (k, v) in g.iter() {
        match (k.to_ascii_lowercase().as_str(), v) {
            ("gameactions", Block(actions)) => {
                analog |= !actions.is_empty();
                for (_, action) in actions {
                    let Text(s) = action else {
                        return Err("模拟动作应为字符串".into());
                    };
                    let name = s.to_ascii_lowercase();
                    if ["l_trigger", "left", "abackward", "l2"]
                        .iter()
                        .any(|p| name.contains(p))
                    {
                        right = Some(false);
                    }
                    if ["r_trigger", "right", "aforward", "r2"]
                        .iter()
                        .any(|p| name.contains(p))
                    {
                        right = Some(true);
                    }
                }
            }
            ("settings" | "gameactions" | "inputs", Text(_)) => return Err(format!("{k} 应为块")),
            _ => {}
        }
    }
    if analog
        && !matches!(
            mode.as_str(),
            "trigger"
                | "dpad"
                | "four_buttons"
                | "switches"
                | "joystick_move"
                | "mouse_joystick"
                | "joystick_mouse"
        )
    {
        return Err(format!("未知 SIAPI 组模式 {mode}"));
    }
    g.retain(|(k, _)| !k.eq_ignore_ascii_case("gameactions"));
    let settings = block(g, "settings");
    let layer = settings.is_some_and(|s| !matches!(field(s, "layer"), "" | "0"));
    let dpad = active && !layer && mode == "dpad";
    let defaults = dpad && (analog || settings.is_none());
    let trigger = mode == "trigger"
        && !layer
        && (analog || active && !settings.is_some_and(|s| !field(s, "output_trigger").is_empty()));
    if analog {
        if mode == "mouse_joystick" {
            set(g, "mode", "joystick_move", true)?;
        }
        if block(g, "settings").is_some() {
            ensure(g, "settings")?.retain(|(k, _)| !k.eq_ignore_ascii_case("virtual_mode"));
        }
    }
    if trigger {
        let right = if slot.contains("left_trigger") {
            false
        } else if slot.contains("right_trigger") {
            true
        } else {
            right.ok_or("无法判断扳机方向")?
        };
        let inputs = ensure(g, "inputs")?;
        if inputs.is_empty() {
            let press = ensure(
                ensure(ensure(inputs, "click")?, "activators")?,
                "Full_Press",
            )?;
            let side = if right { "RIGHT" } else { "LEFT" };
            set(
                ensure(press, "bindings")?,
                "binding",
                &format!("xinput_button TRIGGER_{side}, , "),
                false,
            )?;
            set(ensure(press, "settings")?, "haptic_intensity", "2", false)?;
            ensure(ensure(inputs, "click")?, "disabled_activators")?;
        }
        set(
            ensure(g, "settings")?,
            "output_trigger",
            if right { "2" } else { "1" },
            false,
        )?;
    }
    if defaults {
        let settings = ensure(g, "settings")?;
        set(settings, "requires_click", "0", false)?;
        set(settings, "haptic_intensity_override", "0", false)?;
    }
    rewrite_bindings(g, dpad)
}

fn has_binding(node: &Node) -> bool {
    node.iter().any(|(key, v)| match v {
        Block(children) => has_binding(children),
        Text(s) if key.eq_ignore_ascii_case("binding") => {
            let mut parts = s.split(',').next().unwrap_or_default().split_whitespace();
            let cmd = parts.next().unwrap_or_default();
            !cmd.is_empty() && !cmd.eq_ignore_ascii_case("none") && parts.next().is_some()
        }
        _ => false,
    })
}

fn has_output(map: &Node, slots: &Slots) -> bool {
    map.iter().any(|(key, v)| {
        let Block(g) = v else { return false };
        if !key.eq_ignore_ascii_case("group")
            || !slots
                .names
                .get(field(g, "id"))
                .is_some_and(|desc| desc.ends_with(" active"))
        {
            return false;
        }
        match field(g, "mode").to_ascii_lowercase().as_str() {
            "joystick_move" | "joystick_mouse" | "mouse_joystick" | "mouse" | "absolute_mouse" => {
                true
            }
            "trigger"
                if block(g, "settings").is_some_and(|settings| {
                    matches!(field(settings, "output_trigger"), "1" | "2")
                }) =>
            {
                true
            }
            _ => block(g, "inputs").is_some_and(has_binding),
        }
    })
}

/// Structural check only. SIAPI bindings need not be convertible to XInput.
pub(crate) fn has_active_output(map: &Node) -> bool {
    slots(map).is_ok_and(|groups| has_output(map, &groups))
}

const TITLE: &str = "自用SC (通用XInput)";

fn build(source: &str, url: &str, title: &str) -> Result<String, String> {
    let mut tree = parse(source)?;
    let [(root, Block(map))] = tree.as_mut_slice() else {
        return Err("源布局应只有一个 controller_mappings 块".into());
    };
    if !root.eq_ignore_ascii_case("controller_mappings") {
        return Err("源布局缺少 controller_mappings".into());
    }
    let slots = slots(map)?;
    let legacy = slots.layers || slots.presets > 1;
    let caps = if field(map, "controller_type").eq_ignore_ascii_case("controller_triton")
        && !field(map, "controller_caps").is_empty()
    {
        field(map, "controller_caps").to_owned()
    } else {
        "1096925183".into()
    };
    map.retain(|(k, _)| match k.to_ascii_lowercase().as_str() {
        "actions" => legacy,
        "action_layers" => slots.layers,
        _ => true,
    });
    for (k, v) in map.iter_mut() {
        let name = k.to_ascii_lowercase();
        if matches!(name.as_str(), "gameactions" | "binding") {
            return Err(format!("布局顶层存在意外节点 {k}"));
        }
        let Block(body) = v else {
            continue;
        };
        match name.as_str() {
            "group" => {
                group(body, &slots)?;
                continue;
            }
            "preset" if !legacy => set(body, "name", "Default", true)?,
            "actions" | "action_layers" => {
                for (_, v) in body.iter_mut() {
                    if let Block(set_body) = v {
                        set_body.retain(|(k, _)| {
                            !matches!(
                                k.to_ascii_lowercase().as_str(),
                                "stickpadgyro" | "analogtrigger" | "button"
                            )
                        });
                        set(set_body, "legacy_set", "1", true)?;
                        if name == "action_layers" {
                            set(set_body, "set_layer", "1", false)?;
                        }
                    }
                }
            }
            "localization" => {
                for (_, v) in body.iter_mut() {
                    if let Block(lang) = v {
                        set(lang, "title", title, true)?;
                    }
                }
                continue;
            }
            _ => {}
        }
        rewrite_bindings(body, false)?;
    }
    if !has_output(map, &slots) {
        return Err("方案没有可用的活动按键或模拟输出，已取消转换".into());
    }
    let ts = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_err(|e| e.to_string())?
        .as_secs()
        .to_string();
    let pos = map
        .iter()
        .position(|(_, v)| matches!(v, Block(_)))
        .unwrap_or(map.len());
    let old = map.len();
    for (k, v) in [
        ("title", title),
        ("url", url),
        ("export_type", "personal_local"),
        ("controller_type", "controller_triton"),
        ("controller_caps", &caps),
        ("Timestamp", &ts),
    ] {
        set(map, k, v, true)?;
    }
    map[pos..].rotate_left(old - pos);
    if !slots.trackpad {
        let settings = ensure(map, "settings")?;
        for key in ["left_trackpad_mode", "right_trackpad_mode"] {
            set(settings, key, "0", false)?;
        }
    }
    let text = format(&tree);
    if text.to_ascii_lowercase().contains("game_action") {
        return Err("布局仍含未转换的 SIAPI 动作".into());
    }
    Ok(text)
}

/// Preview only. Deployment uses convert_to with the actual account path.
pub fn convert(source: &str, target: u32) -> Result<String, String> {
    if matches!(target, 0 | 2622380 | 413080) {
        return Err("无效或受保护的目标 AppID".into());
    }
    build(
        source,
        &format!("autosave://config/{target}/controller_neptune.vdf"),
        TITLE,
    )
}

pub fn convert_to(source: &str, dest: &Path) -> Result<String, String> {
    named(source, dest, TITLE)
}

pub(crate) fn named(source: &str, dest: &Path, title: &str) -> Result<String, String> {
    if !dest.is_absolute() {
        return Err("目标必须为绝对路径".into());
    }
    let app_id = dest
        .parent()
        .and_then(Path::file_name)
        .and_then(|s| s.to_str())
        .and_then(|s| s.parse::<u32>().ok());
    if matches!(app_id, Some(0 | 2622380 | 413080))
        || dest
            .components()
            .any(|c| c == std::path::Component::ParentDir)
    {
        return Err("无效或受保护的目标路径".into());
    }
    let path = dest.to_str().ok_or("目标路径不是 UTF-8")?;
    build(source, &format!("autosave://{path}"), title)
}

#[cfg(test)]
mod tests {
    use super::*;
    const SAMPLE: &str = r#"controller_mappings {
        group { id 1 mode switches inputs { a { activators { Start_Press {
            bindings { binding "game_action set pad_r_thumb, 点击, , " binding "key_press E, , " }
            settings { delay_start 20 }
        } } } } }
        preset { group_source_bindings { 1 "switch active" } }
    }"#;
    #[test]
    fn ordered_round_trip() {
        let tree = parse("\u{feff}// note\nkey { a \"}\" a \"\\\"\\\\\" }").unwrap();
        assert_eq!(parse(&format(&tree)).unwrap(), tree);
        for bad in ["}", "k {", "k { a }", "\"bad", "a b }", "{ a b }"] {
            assert!(parse(bad).is_err());
        }
    }
    #[test]
    fn preserves_macros() {
        let out = convert(SAMPLE, 570).unwrap();
        assert!(
            out.find("xinput_button JOYSTICK_RIGHT, , ").unwrap()
                < out.find("key_press E").unwrap()
        );
        assert!(out.contains("Start_Press") && out.contains("\"delay_start\"\t\t\"20\""));
        assert_eq!(
            binding("xinput_button A, foo, bar, ").unwrap(),
            "xinput_button A, , "
        );
    }
    #[test]
    fn reject_invalid() {
        for bad in [
            "controller_mappings {group {id 1 mode four_buttons} preset {group_source_bindings {1 \"button_diamond active\"}}}".to_string(),
            SAMPLE.replace("switch active","switch inactive"),
            SAMPLE.replace("pad_r_thumb", "unknown"),
            SAMPLE.replace("pad_r_thumb", ""),
            SAMPLE.replace("id 1", "id 2"),
            SAMPLE.replace("bindings {", "bindings value {"),
        ] {
            assert!(convert(&bad, 570).is_err());
        }
    }
    #[test]
    fn destination_and_dpad() {
        let dest = std::env::temp_dir().join("example/570/controller_neptune.vdf");
        let sample = SAMPLE
            .replace("switches", "dpad")
            .replace("switch active", "left_trackpad active")
            .replace("settings { delay_start 20 }", "");
        let out = convert_to(&sample, &dest).unwrap();
        let tree = parse(&out).unwrap();
        let map = block(&tree, "controller_mappings").unwrap();
        assert_eq!(field(map, "url"), format!("autosave://{}", dest.display()));
        assert!(!out.contains("left_trackpad_mode"));
        assert!(out.contains("haptic_intensity") && out.contains("requires_click"));
        assert!(convert_to(SAMPLE, Path::new("relative")).is_err());
        assert!(convert_to(SAMPLE, &std::env::temp_dir().join("2622380/example.vdf")).is_err());
    }
    #[test]
    fn trigger_and_layers() {
        let src = r#"controller_mappings {
            action_layers { L { Button { a b } } }
            group { id 1 mode trigger gameactions { set pad_r_trigger } }
            preset { group_source_bindings { 1 "right_trigger active" } }
        }"#;
        let out = convert(src, 570).unwrap();
        assert!(out.contains("TRIGGER_RIGHT") && out.contains("\"output_trigger\"\t\t\"2\""));
        assert!(out.contains("legacy_set") && out.contains("set_layer"));
        assert!(!out.contains("Button") && !out.contains("gameactions"));
    }
}
