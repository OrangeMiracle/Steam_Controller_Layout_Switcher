use super::{buttons::*, field, group, groups};
use crate::convert::{Node, Value};
use std::collections::{HashMap, HashSet};

type Key = &'static str;

#[derive(PartialEq, Eq)]
pub(super) struct Mapping {
    pub summary: String,
    pub config: String,
    pub pulse: Option<String>,
}

fn display(key: &str) -> String {
    label(key).unwrap_or(key).to_ascii_uppercase()
}

fn digital(key: &str) -> Option<Key> {
    DEFAULTS
        .iter()
        .find(|(k, v)| *k == key && v.starts_with('b'))
        .map(|(_, raw)| *raw)
}

// Reject mixed activators, macros and nontrivial timing instead of flattening them.
fn direct(body: &Node, preset: &str) -> Option<(Key, bool, bool)> {
    let acts = group(body, "activators")?;
    let [(kind, Value::Block(action))] = acts.as_slice() else {
        return None;
    };
    let start = match kind.to_ascii_lowercase().as_str() {
        "full_press" => false,
        "start_press" => true,
        _ => return None,
    };
    let mut plain = true;
    let mut seen = HashSet::new();
    for (key, value) in action {
        match key.to_ascii_lowercase().as_str() {
            "bindings" => continue,
            "settings" => {}
            _ => return None,
        }
        let Value::Block(settings) = value else {
            return None;
        };
        for (name, value) in settings {
            let Value::Text(v) = value else { return None };
            let name = name.to_ascii_lowercase();
            let v = v.trim();
            if !seen.insert(name.clone()) {
                return None;
            }
            match name.as_str() {
                "repeat_rate" => {}
                "interruptible" | "interruptable" if matches!(v, "0" | "1") => {}
                "long_press_time" | "double_tap_time" => plain &= v.parse::<u32>().ok()? == 0,
                "delay_start" | "delay_end" | "toggle" | "cycle" | "hold_repeats" if v != "0" => {
                    return None
                }
                k if k.starts_with("haptic_") => {}
                _ if v.is_empty() || v == "0" => {}
                _ => return None,
            }
        }
    }
    let [(key, Value::Text(binding))] = group(action, "bindings")?.as_slice() else {
        return None;
    };
    if !key.eq_ignore_ascii_case("binding") {
        return None;
    }
    let command = binding.split(',').next()?.to_ascii_lowercase();
    let words = command.split_whitespace().collect::<Vec<_>>();
    let dst = match words.as_slice() {
        ["xinput_button", dst] => target(dst)?,
        [cmd @ ("game_action" | "game_action_analog"), name, dst] => {
            plain &= *cmd == "game_action" && name.eq_ignore_ascii_case(preset);
            target(dst)?
        }
        _ => return None,
    };
    Some((dst, start, plain))
}

fn base(root: &Node) -> Result<(&Node, bool), String> {
    let presets = groups(root, "preset");
    if let [preset] = presets.as_slice() {
        return Ok((preset, false));
    }
    for (key, val) in [("name", "fnr_controls"), ("id", "0"), ("name", "default")] {
        let mut found = presets
            .iter()
            .filter(|p| field(p, key).eq_ignore_ascii_case(val));
        if let (Some(p), None) = (found.next(), found.next()) {
            return Ok((p, true));
        }
    }
    Err("无法确定布局的基础预设。".into())
}

fn axes(slot: &str, group_node: &Node, preset: &str) -> Vec<(Key, Key)> {
    let actions = group(group_node, "gameactions").filter(|g| !g.is_empty());
    let setting = |k| group(group_node, "settings").map_or("", |g| field(g, k));
    let action = actions.map(|g| field(g, preset).to_ascii_lowercase());
    if let Some(src @ ("lefttrigger" | "righttrigger")) = source(slot) {
        let dest = match action {
            Some(s) => target(&s),
            None => match setting("output_trigger") {
                "1" => Some("lefttrigger"),
                "2" => Some("righttrigger"),
                _ => None,
            },
        };
        return match dest {
            Some(d @ ("lefttrigger" | "righttrigger")) => vec![(src, d)],
            _ => vec![],
        };
    }
    let left = ["leftx", "lefty"];
    let right = ["rightx", "righty"];
    let src = if slot == "right_joystick" {
        right
    } else {
        left
    };
    let dest = match action.as_deref() {
        Some("left_analog_controls") => left,
        Some("right_analog_controls") => right,
        None => match setting("output_joystick") {
            "" => src,
            "0" => left,
            "1" => right,
            _ => return vec![],
        },
        _ => return vec![],
    };
    src.into_iter().zip(dest).collect()
}

pub(super) fn convert(tree: &Node, static_only: bool) -> Result<Mapping, String> {
    let root = group(tree, "controller_mappings").ok_or("布局格式无效。")?;
    if !matches!(
        field(root, "controller_type").to_ascii_lowercase().as_str(),
        "controller_triton" | "controller_neptune"
    ) {
        return Err("该布局不适用于二代 Steam Controller。".into());
    }
    let (preset, multiple) = base(root)?;
    let name = field(preset, "name");
    let mut warnings = Vec::new();
    if multiple {
        warnings.push("只转换基础预设，不能动态切换动作集。".to_owned())
    }
    let all = groups(root, "group");
    let mut slots = HashSet::new();
    let mut changes = HashMap::new();
    let mut candidates = vec![];
    let mut seen = HashSet::new();
    let bindings = group(preset, "group_source_bindings").ok_or("缺少启用组索引。")?;
    for (id, state) in bindings {
        let Value::Text(spec) = state else { continue };
        let spec = spec.to_ascii_lowercase();
        let parts = spec.split_whitespace().collect::<Vec<_>>();
        let &[slot, "active"] = parts.as_slice() else {
            continue;
        };
        let mut matches = all.iter().filter(|g| field(g, "id") == id);
        let g = matches.next().ok_or("缺少启用组。")?;
        if matches.next().is_some() || !slots.insert(slot.to_owned()) {
            return Err("启用组冲突。".into());
        }
        if group(g, "settings").is_some_and(|s| !matches!(field(s, "layer"), "" | "0")) {
            warnings.push("未转换动作层。".into());
            continue;
        }
        let axis = match (slot, field(g, "mode").to_ascii_lowercase().as_str()) {
            ("joystick" | "left_joystick" | "right_joystick", "joystick_move")
            | ("left_trigger" | "right_trigger", "trigger") => axes(slot, g, name),
            ("switch", "switches") | ("button_diamond", "four_buttons") | ("dpad", "dpad") => {
                vec![]
            }
            _ => {
                warnings.push(format!("未转换 {slot} 组。"));
                continue;
            }
        };
        for &(src, dst) in &axis {
            if !seen.insert(src) {
                return Err("重复的物理轴。".into());
            }
            changes.insert(src, dst);
        }
        for (k, v) in group(g, "inputs").into_iter().flatten() {
            let Value::Block(body) = v else { continue };
            let k = k.to_ascii_lowercase();
            let src = match (k.as_str(), slot) {
                ("click", "joystick") => Some("leftstick"),
                (
                    "click",
                    "left_joystick" | "right_joystick" | "left_trigger" | "right_trigger",
                ) => source(slot),
                _ => source(&k),
            };
            let Some(src) = src else {
                warnings.push(format!("未转换 {k}。"));
                continue;
            };
            let rule = direct(body, name);
            if let Some((_, dest)) = axis.iter().find(|(s, _)| *s == src) {
                if !matches!(rule,Some((d,false,_)) if d==*dest) {
                    warnings.push(format!("{} 只转换连续轴。", display(src)))
                }
                continue;
            }
            if !seen.insert(src) {
                return Err("重复的物理按键。".into());
            }
            let Some((dst, start, plain)) = rule else {
                warnings.push(format!(
                    "{} 的复杂绑定、键鼠或不支持的动作未转换，保留原键。",
                    display(src)
                ));
                continue;
            };
            changes.insert(src, dst);
            if start {
                candidates.push((src, dst, plain))
            }
        }
    }
    if changes.is_empty() {
        return Err("当前预设没有可转换的按键或轴。".into());
    }
    let mut pairs = Vec::new();
    for &(key, raw) in DEFAULTS {
        let dst = changes.get(key).copied().unwrap_or(key);
        pairs.push((dst, raw));
        if key.starts_with("paddle") && key != dst {
            pairs.push((key, raw))
        }
    }
    // SDL takes the first nonzero axis value. Digital buttons must precede stick drift.
    pairs.sort_by_key(|(_, raw)| raw.starts_with('a'));
    let mut pulses = vec![];
    for (src, dst, plain) in candidates {
        let shared = pairs.iter().any(|&(t, r)| t == dst && !r.starts_with('b'));
        let label = format!("{}→{}", display(src), display(dst));
        if !static_only && plain && !shared && dst != "guide" && digital(dst).is_some() {
            if let Some(raw) = digital(src) {
                pulses.push((raw, label));
                continue;
            }
        }
        warnings.push(format!("{label} 使用普通按压，松开实体键时释放。"))
    }
    pulses.sort_by_key(|(raw, _)| raw[1..].parse::<u8>().unwrap());
    let raw = pulses.iter().map(|p| p.0).collect::<Vec<_>>();
    let pulse =
        (!raw.is_empty()).then(|| GUIDS.map(|id| format!("{id}:{}", raw.join(","))).join(";"));
    let body = pairs
        .iter()
        .filter(|(t, r)| !t.starts_with("paddle") || !raw.contains(r))
        .map(|(t, r)| format!("{t}:{r},"))
        .collect::<String>();
    let config = GUIDS
        .map(|id| format!("{id},Steam Controller,{body}"))
        .join("\n");
    let paddles = ["paddle2", "paddle1", "paddle4", "paddle3"]
        .map(|src| {
            let dst = changes.get(src).map_or_else(
                || {
                    if seen.contains(src) {
                        "未转换".into()
                    } else {
                        "默认".into()
                    }
                },
                |d| display(d),
            );
            format!("{}→{dst}", display(src))
        })
        .join("   ");
    let title = field(root, "title")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    let mode = if pulse.is_some() {
        let buttons = pulses
            .iter()
            .map(|p| p.1.as_str())
            .collect::<Vec<_>>()
            .join("、");
        format!("SDL 开始按压 {buttons}，约 20 ms 自动弹起，按住不连发。需加载随附的 SDL3。")
    } else if static_only {
        "静态 SDL 映射，不支持自动弹起。".into()
    } else {
        "没有可用的单键开始按压，自动使用静态 SDL 映射。".into()
    };
    let title = if title.is_empty() {
        "Steam 当前布局"
    } else {
        &title
    };
    let summary = format!(
        "「{title}」已转换 {} 项。\n{paddles}\n{mode}\n仅限局域网（LAN），不支持宏。\n{}",
        changes.len(),
        warnings.join("\n")
    );
    Ok(Mapping {
        summary,
        config,
        pulse,
    })
}
