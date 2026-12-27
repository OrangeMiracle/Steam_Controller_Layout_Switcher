use super::group;
use crate::convert::{parse, Node, Value};
use std::{
    collections::BTreeSet,
    fs,
    io::Read,
    os::windows::fs::MetadataExt,
    path::{Path, PathBuf},
};

const APP: &str = "2622380";
const SLOTS: [&str; 2] = ["controller_neptune", "controller_triton"];

fn read(path: &Path) -> Result<Node, String> {
    let mut text = String::new();
    let err = || format!("无法读取布局或索引 {}", path.display());
    for p in [path, path.parent().ok_or_else(err)?] {
        if p.symlink_metadata().map_err(|_| err())?.file_attributes() & 0x400 != 0 {
            return Err(err());
        }
    }
    const LIMIT: u64 = 16 * 1024 * 1024;
    let mut f = fs::File::open(path).map_err(|_| err())?.take(LIMIT + 1);
    if f.read_to_string(&mut text).map_err(|_| err())? as u64 > LIMIT {
        return Err(err());
    }
    parse(text.trim_start_matches('\u{feff}'))
}

fn reference(root: &Path, entry: &Node, slot: &str) -> Result<PathBuf, String> {
    let folder = root.join(APP);
    let bad = "无法确定当前方案，请在 Steam 中重新应用布局。";
    let selection = |key: &str| {
        let mut values = entry.iter().filter(|(k, _)| k.eq_ignore_ascii_case(key));
        match (values.next(), values.next()) {
            (None, None) => Ok(""),
            (Some((_, Value::Text(value))), None) => Ok(value.as_str()),
            _ => Err("布局索引包含重复或无效的选择。"),
        }
    };
    let workshop = selection("workshop")?;
    let template = selection("template")?.replace('\\', "/");
    let autosave = selection("autosave")?;
    if !matches!(workshop, "" | "0") {
        if !workshop.bytes().all(|b| b.is_ascii_digit()) {
            return Err(bad.into());
        }
        let dir = root
            .ancestors()
            .nth(4)
            .ok_or(bad)?
            .join("workshop/content/241100")
            .join(workshop);
        let mut files = fs::read_dir(dir)
            .map_err(|_| bad)?
            .collect::<Result<Vec<_>, _>>()
            .map_err(|_| bad)?
            .into_iter()
            .map(|e| e.path())
            .filter(|p| {
                p.is_file()
                    && p.extension().is_some_and(|s| {
                        s.eq_ignore_ascii_case("bin") || s.eq_ignore_ascii_case("vdf")
                    })
            });
        if let (Some(file), None) = (files.next(), files.next()) {
            return Ok(file);
        }
    } else if !template.is_empty() {
        let (section, name) = template.split_once('/').ok_or(bad)?;
        if section.eq_ignore_ascii_case("cloud_2622380")
            && !name.is_empty()
            && !name.ends_with(['.', ' '])
            && !name.contains(['/', '\0', ':'])
        {
            return Ok(folder.join(if name.to_ascii_lowercase().ends_with(".vdf") {
                name.to_owned()
            } else {
                format!("{name}.vdf")
            }));
        }
    } else if autosave == "1" {
        return Ok(folder.join(crate::scan::autosave_name(slot).ok_or(bad)?));
    }
    Err(bad.into())
}

pub(super) fn current(root: &Path) -> Result<(PathBuf, Node), String> {
    let mut indexes = Vec::new();
    for e in fs::read_dir(root).map_err(|e| e.to_string())? {
        let p = e.map_err(|e| e.to_string())?.path();
        let Some(name) = p.file_name().and_then(|s| s.to_str()) else {
            continue;
        };
        let lower = name.to_ascii_lowercase();
        let Some(slot) = lower
            .strip_prefix("configset_")
            .and_then(|s| s.strip_suffix(".vdf"))
        else {
            continue;
        };
        if slot.starts_with("fx") || SLOTS.contains(&slot) {
            indexes.push((
                slot.starts_with("fx"),
                name["configset_".len()..name.len() - 4].to_owned(),
                p,
            ))
        }
    }
    for device in [true, false] {
        let mut choices = BTreeSet::new();
        for (is_fx, slot, p) in &indexes {
            if *is_fx != device {
                continue;
            }
            let index = read(p)?;
            let entries = group(&index, "controller_config").ok_or("布局索引格式无效。")?;
            for (_, val) in entries.iter().filter(|(id, _)| id == APP) {
                let Value::Block(entry) = val else {
                    return Err("布局索引格式无效。".into());
                };
                if !entry.is_empty() {
                    choices.insert(reference(root, entry, slot)?);
                }
            }
        }
        if choices.len() > 1 {
            return Err("多个当前布局存在冲突，请在 Steam 中重新应用布局。".into());
        }
        if let Some(path) = choices.into_iter().next() {
            return Ok((path.clone(), read(&path)?));
        }
    }
    for slot in SLOTS {
        let p = root.join(APP).join(format!("{slot}.vdf"));
        if p.is_file() {
            return Ok((p.clone(), read(&p)?));
        }
    }
    Err("请先在 Steam 中应用 2622380 的布局。".into())
}

#[cfg(test)]
#[test]
fn confined_templates() {
    let root = Path::new(r"C:\fixtures");
    for name in [
        "../x",
        "cloud_2622380/../x",
        "cloud_2622380/C:x",
        "cloud_12/abc",
    ] {
        assert!(reference(
            root,
            &vec![("template".into(), Value::Text(name.into()))],
            ""
        )
        .is_err());
    }
}
