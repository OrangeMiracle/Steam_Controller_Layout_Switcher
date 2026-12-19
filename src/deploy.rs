use crate::{
    convert::{self, Node, Value},
    Library,
};
use std::{
    fs::{self, OpenOptions},
    io::{self, Write},
    path::{Component, Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

#[path = "copy.rs"]
pub mod copy;
pub(crate) mod proxy;
const LAYOUT: &str = "controller_neptune.vdf";
const INDEX: &str = "configset_controller_neptune.vdf";

pub fn check_target(id: u32) -> Result<(), String> {
    match id {
        0 | 7 | 760 | 769 | 228980 | 241100 | 413080 | 413090 | 443510 | 2622380 => {
            Err(format!("禁止部署到 AppID {id}"))
        }
        _ => Ok(()),
    }
}

#[cfg(windows)]
fn shared_file(path: &Path) -> Result<bool, String> {
    use std::{ffi::c_void, os::windows::io::AsRawHandle};
    // FILE_STANDARD_INFO includes the hard link count, which is unavailable
    // through stable Windows MetadataExt.
    #[derive(Default)]
    #[repr(C)]
    struct StandardInfo {
        allocation_size: i64,
        end_of_file: i64,
        links: u32,
        delete_pending: u8,
        directory: u8,
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn GetFileInformationByHandleEx(
            handle: *mut c_void,
            class: i32,
            info: *mut StandardInfo,
            size: u32,
        ) -> i32;
    }
    let file = fs::File::open(path).map_err(|e| format!("{} {e}", path.display()))?;
    let mut info = StandardInfo::default();
    // SAFETY: FileStandardInfo (1) writes to this repr(C) buffer. The handle
    // remains open for the duration of the synchronous call.
    let ok = unsafe {
        GetFileInformationByHandleEx(
            file.as_raw_handle(),
            1,
            &mut info,
            std::mem::size_of::<StandardInfo>() as u32,
        )
    };
    if ok == 0 {
        return Err(format!("{} {}", path.display(), io::Error::last_os_error()));
    }
    Ok(info.links > 1)
}

// Check every existing component, including dangling links and Windows junctions.
// Check the physical destination independently of the requested AppID.
pub(crate) fn inspect(path: &Path, directory: bool) -> Result<bool, String> {
    if !path.is_absolute() || path.components().any(|c| c == Component::ParentDir) {
        return Err(format!("路径不是规范绝对路径 {}", path.display()));
    }
    let mut prefix = PathBuf::new();
    for component in path.components() {
        prefix.push(component);
        if !matches!(component, Component::Normal(_)) {
            continue;
        }
        #[cfg(windows)]
        if component
            .as_os_str()
            .to_string_lossy()
            .ends_with(['.', ' '])
            || component.as_os_str().to_string_lossy().contains(':')
        {
            return Err("禁止含有 Windows 文件别名的路径".into());
        }
        let meta = match fs::symlink_metadata(&prefix) {
            Ok(m) => m,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(false),
            Err(e) => return Err(format!("{} {e}", prefix.display())),
        };
        #[cfg(windows)]
        let link = {
            use std::os::windows::fs::MetadataExt;
            meta.file_attributes() & 0x400 != 0
        };
        #[cfg(not(windows))]
        let link = meta.is_symlink();
        #[cfg(unix)]
        let shared = {
            use std::os::unix::fs::MetadataExt;
            meta.is_file() && meta.nlink() > 1
        };
        #[cfg(windows)]
        let shared = !link && meta.is_file() && shared_file(&prefix)?;
        #[cfg(not(any(unix, windows)))]
        let shared = false;
        let valid = if directory || prefix != path {
            meta.is_dir()
        } else {
            meta.is_file()
        };
        if link || shared || !valid {
            return Err(format!("拒绝链接或异常文件类型 {}", prefix.display()));
        }
    }
    Ok(true)
}

fn writable(path: &Path) -> Result<(), String> {
    if path.ancestors().any(|p| {
        matches!(
            p.file_name().and_then(|n| n.to_str()),
            Some("2622380" | "413080")
        ) && p
            .parent()
            .and_then(Path::file_name)
            .and_then(|s| s.to_str())
            .is_some_and(|s| s.eq_ignore_ascii_case("config"))
    }) {
        return Err(format!("禁止写入受保护目录 {}", path.display()));
    }
    inspect(path, false)?;
    Ok(())
}

fn read(path: &Path) -> Result<Option<Vec<u8>>, String> {
    if !inspect(path, false)? {
        return Ok(None);
    }
    fs::read(path)
        .map(Some)
        .map_err(|e| format!("{} {e}", path.display()))
}

fn unique(node: &Node, name: &str) -> Result<Option<usize>, String> {
    let mut matches = node.iter().enumerate().filter(|(_, (k, _))| {
        k.eq_ignore_ascii_case(name)
            || (!name.is_ascii() && k.to_lowercase() == name.to_lowercase())
    });
    let first = matches.next().map(|(i, _)| i);
    if matches.next().is_some() {
        return Err(format!("索引含有重复键 {name}"));
    }
    Ok(first)
}

fn explicit_selection(key: &str, value: &Value) -> bool {
    match value {
        Value::Text(s) if key.eq_ignore_ascii_case("workshop") => !matches!(s.trim(), "" | "0"),
        Value::Text(s) if key.eq_ignore_ascii_case("template") => !s.trim().is_empty(),
        _ => false,
    }
}

// Device-specific FX references outrank Neptune, even when the referenced
// workshop item is missing. Never change a device's own index to resolve this.
fn check_device_overrides(cfg: &Path, target: u32) -> Result<(), String> {
    check_overrides(cfg, &target.to_string())
}

fn check_overrides(cfg: &Path, target: &str) -> Result<(), String> {
    for file in fs::read_dir(cfg).map_err(|e| e.to_string())? {
        let file = file.map_err(|e| e.to_string())?;
        let name = file.file_name().to_string_lossy().to_ascii_lowercase();
        #[cfg(not(windows))]
        if name == INDEX && file.file_name() != INDEX {
            return Err("存在大小写不一致的 Neptune 索引，请先核对文件".into());
        }
        if !name.starts_with("configset_fx") || !name.ends_with(".vdf") {
            continue;
        }
        let Some(bytes) = read(&file.path())? else {
            continue;
        };
        let tree = convert::parse(std::str::from_utf8(&bytes).map_err(|e| e.to_string())?)
            .map_err(|e| format!("无法核对设备索引 {name}，{e}"))?;
        let [(root, Value::Block(entries))] = tree.as_slice() else {
            return Err(format!("设备索引格式错误 {name}"));
        };
        if !root.eq_ignore_ascii_case("controller_config") {
            return Err(format!("设备索引根节点错误 {name}"));
        }
        if let Some(i) = unique(entries, target)? {
            let Value::Block(fields) = &entries[i].1 else {
                return Err(format!("设备索引游戏节点错误 {name}"));
            };
            check_fields(fields)?;
            if fields.iter().any(|(k, v)| explicit_selection(k, v)) {
                return Err(format!("设备索引 {name} 中的工坊或模板布局优先于 {target} 的自动保存布局。请先在 Steam 中取消该选择。"));
            }
        }
    }
    Ok(())
}

fn update_index(old: Option<&[u8]>, target: u32) -> Result<Option<String>, String> {
    check_target(target)?;
    index_for(old, &target.to_string())
}

fn check_fields(fields: &Node) -> Result<(), String> {
    for key in ["template", "workshop", "autosave"] {
        if let Some(i) = unique(fields, key)? {
            if !matches!(fields[i].1, Value::Text(_)) {
                return Err(format!("索引 {key} 节点错误"));
            }
        }
    }
    Ok(())
}

fn index_for(old: Option<&[u8]>, id: &str) -> Result<Option<String>, String> {
    let mut tree = match old {
        Some(bytes) => convert::parse(std::str::from_utf8(bytes).map_err(|e| e.to_string())?)?,
        None => vec![("controller_config".into(), Value::Block(vec![]))],
    };
    if tree.len() != 1 {
        return Err("索引必须有唯一的 controller_config 根节点".into());
    }
    let root = unique(&tree, "controller_config")?.ok_or("索引缺少 controller_config")?;
    let Value::Block(games) = &mut tree[root].1 else {
        return Err("索引根节点错误".into());
    };
    let i = match unique(games, id)? {
        Some(i) => i,
        None => {
            games.push((id.into(), Value::Block(vec![])));
            games.len() - 1
        }
    };
    let renamed = games[i].0 != id;
    games[i].0 = id.into();
    let Value::Block(game) = &mut games[i].1 else {
        return Err("索引游戏节点错误".into());
    };
    check_fields(game)?;
    let previous_len = game.len();
    game.retain(|(k, v)| !explicit_selection(k, v));
    let cleared = previous_len != game.len();
    match unique(game, "autosave")? {
        Some(i) => match &mut game[i].1 {
            Value::Text(v) if v == "1" && !cleared && !renamed => return Ok(None),
            Value::Text(v) => *v = "1".into(),
            _ => return Err("索引 autosave 节点错误".into()),
        },
        None => game.push(("autosave".into(), Value::Text("1".into()))),
    }
    let mut output = convert::format(&tree);
    if let Some(bytes) = old {
        if bytes.starts_with(&[0xef, 0xbb, 0xbf]) {
            output.insert(0, '\u{feff}');
        }
    }
    if convert::parse(&output)? != tree {
        return Err("索引写入前校验失败".into());
    }
    Ok(Some(output))
}

// Only remove files successfully created by this transaction.
struct Temporary(PathBuf);
impl Drop for Temporary {
    fn drop(&mut self) {
        if !self.0.as_os_str().is_empty() && writable(&self.0).is_ok() {
            let _ = fs::remove_file(&self.0);
        }
    }
}

fn create(path: PathBuf, data: &[u8]) -> Result<Temporary, String> {
    writable(&path)?;
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut f = options
        .open(&path)
        .map_err(|e| format!("{} {e}", path.display()))?;
    let tmp = Temporary(path);
    let result = f.write_all(data).and_then(|_| f.sync_all());
    drop(f);
    result.map_err(|e| format!("{} {e}", tmp.0.display()))?;
    Ok(tmp)
}

fn stamp() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos()
}

fn stage(path: &Path, data: &[u8]) -> Result<Temporary, String> {
    create(
        path.with_extension(format!("{}.{}.tmp", std::process::id(), stamp())),
        data,
    )
}

fn unchanged(path: &Path, expected: Option<&[u8]>) -> Result<(), String> {
    if read(path)?.as_deref() != expected {
        return Err(format!("文件已变更，请重新扫描 {}", path.display()));
    }
    Ok(())
}

fn replace(mut tmp: Temporary, path: &Path, expected: Option<&[u8]>) -> Result<(), String> {
    writable(path)?;
    unchanged(path, expected)?;
    fs::rename(&tmp.0, path).map_err(|e| format!("{} {e}", path.display()))?;
    tmp.0.clear();
    Ok(())
}

fn backup(path: &Path, old: Option<&[u8]>) -> Result<(), String> {
    if let Some(data) = old {
        let mut copy = create(
            path.with_extension(format!("vdf.scs-{:039}.bak", stamp())),
            data,
        )?;
        copy.0.clear();
    }
    Ok(())
}

fn prune(path: &Path) {
    let Some(dir) = path.parent() else { return };
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let prefix = format!("{}.scs-", path.file_name().unwrap().to_string_lossy());
    let mut copies: Vec<_> = entries
        .flatten()
        .map(|e| e.path())
        .filter(|p| {
            p.file_name()
                .and_then(|s| s.to_str())
                .and_then(|s| s.strip_prefix(&prefix))
                .and_then(|s| s.strip_suffix(".bak"))
                .is_some_and(|s| s.len() == 39 && s.bytes().all(|b| b.is_ascii_digit()))
        })
        .collect();
    copies.sort_unstable();
    for p in copies.into_iter().rev().skip(3) {
        if writable(&p).is_ok() {
            let _ = fs::remove_file(p);
        }
    }
}

pub(crate) fn check_account(lib: &Library) -> Result<(), String> {
    crate::verify_account(lib)?;
    if lib.account == 0
        || !lib.config.ends_with(format!(
            "steamapps/common/Steam Controller Configs/{}/config",
            lib.account
        ))
    {
        return Err("Steam 当前账号或配置库不一致，请重新扫描".into());
    }
    if !inspect(&lib.config, true)? {
        return Err("已找到 Steam，但尚未生成手柄配置目录，请在 Steam 中保存布局后刷新".into());
    }
    Ok(())
}

fn restore(path: &Path, old: Option<&[u8]>, written: &[u8]) -> Result<(), String> {
    if let Some(data) = old {
        replace(stage(path, data)?, path, Some(written))
    } else {
        writable(path)?;
        unchanged(path, Some(written))?;
        fs::remove_file(path).map_err(|e| e.to_string())
    }
}

/// Deploy the current account's original layout without changing Steam input ownership.
pub fn deploy(lib: &Library, target: u32) -> Result<PathBuf, String> {
    check_target(target)?;
    if !lib.games.iter().any(|g| {
        g.id == target && !g.shortcut && g.config_key.as_deref() == Some(&target.to_string())
    }) {
        return Err("目标不在当前游戏库".into());
    }
    check_account(lib)?;
    let cfg = &lib.config;
    let dest = cfg.join(target.to_string()).join(LAYOUT);
    let index = cfg.join(INDEX);
    writable(&dest)?;
    writable(&index)?;
    let _lock = create(cfg.join(".scs-deploy.lock"), b"")?;
    check_device_overrides(cfg, target)?;
    let source = match read(&cfg.join("2622380").join(LAYOUT))? {
        Some(data) => data,
        None => read(
            &lib.root
                .join("controller_base/templates/controller_neptune_nightreign_orig.vdf"),
        )?
        .ok_or("本账号缺少 2622380 布局，且没有公共原版模板")?,
    };
    let converted = convert::convert_to(
        std::str::from_utf8(&source).map_err(|e| e.to_string())?,
        &dest,
    )?;
    if inspect(
        &cfg.join(target.to_string()).join(".sc_proxy_marker"),
        false,
    )? {
        return Err("该游戏正在用作代理槽位".into());
    }
    write_layout(lib, target, &converted, None)
}

fn write_layout(
    lib: &Library,
    target: u32,
    converted: &str,
    expected: Option<Option<&[u8]>>,
) -> Result<PathBuf, String> {
    let cfg = &lib.config;
    let dest = cfg.join(target.to_string()).join(LAYOUT);
    let index = cfg.join(INDEX);
    let old = read(&dest)?;
    if expected.is_some_and(|e| e != old.as_deref()) {
        return Err("代理布局已被修改".into());
    }
    let previous = read(&index)?;
    if let Some(before) = expected {
        proxy::available(lib, target, before.is_some())?;
    }
    let update = update_index(previous.as_deref(), target)?;
    commit(
        lib,
        &target.to_string(),
        converted,
        old.as_deref(),
        previous.as_deref(),
        update.as_deref(),
        || Ok(()),
    )
}

fn commit(
    lib: &Library,
    key: &str,
    converted: &str,
    old: Option<&[u8]>,
    previous: Option<&[u8]>,
    update: Option<&str>,
    validate: impl Fn() -> Result<(), String>,
) -> Result<PathBuf, String> {
    let cfg = &lib.config;
    let dest = cfg.join(key).join(LAYOUT);
    let index = cfg.join(INDEX);
    let pending = update
        .as_ref()
        .map(|s| stage(&index, s.as_bytes()))
        .transpose()?;
    let dir = dest.parent().unwrap();
    if !inspect(dir, true)? {
        fs::create_dir(dir).map_err(|e| format!("{} {e}", dir.display()))?;
    }
    let layout = stage(&dest, converted.as_bytes())?;
    check_account(lib)?;
    unchanged(&index, previous)?;
    backup(&dest, old)?;
    if pending.is_some() {
        backup(&index, previous)?;
    }
    validate()?;
    replace(layout, &dest, old)?;
    let result = check_account(lib)
        .and_then(|_| unchanged(&dest, Some(converted.as_bytes())))
        .and_then(|_| check_overrides(cfg, key))
        .and_then(|_| match pending {
            Some(tmp) => replace(tmp, &index, previous),
            None => unchanged(&index, previous),
        });
    if let Err(e) = result {
        return match restore(&dest, old, converted.as_bytes()) {
            Ok(()) => Err(format!("{e}，已回滚布局")),
            Err(err) => Err(format!("{e}，回滚失败，请检查备份。{err}")),
        };
    }
    unchanged(&dest, Some(converted.as_bytes()))
        .and_then(|_| unchanged(&index, update.map(str::as_bytes).or(previous)))
        .map_err(|e| format!("写入后文件已被修改，请检查 Steam 和备份。{e}"))?;
    prune(&dest);
    if update.is_some() {
        prune(&index);
    }
    Ok(dest)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reject_protected_id_and_path_separately() {
        for id in [2622380, 413080] {
            assert!(update_index(None, id).is_err());
            let path = std::env::temp_dir().join(format!("config/{id}/{LAYOUT}"));
            assert!(writable(&path).is_err());
        }
    }

    #[test]
    fn update_keeps_unrelated_and_repeated_fields() {
        let tree = r#""controller_config" {
            "413080" { "tag" "first" "tag" "second" }
            "570" { "other" "keep" "autosave" "0" }
        }"#;
        let new = update_index(Some(tree.as_bytes()), 570).unwrap().unwrap();
        assert_eq!(
            convert::parse(&new),
            convert::parse(&tree.replace("\"0\"", "\"1\""))
        );
        assert!(update_index(Some(new.as_bytes()), 570).unwrap().is_none());
    }

    #[test]
    fn remove_only_target_selections_even_with_autosave_enabled() {
        let old = "controller_config { 571 { workshop 99 } 570 { WorkShop 1 TEMPLATE x autosave 1 other keep } }";
        let expected = "controller_config { 571 { workshop 99 } 570 { autosave 1 other keep } }";
        let new = update_index(Some(old.as_bytes()), 570).unwrap().unwrap();
        assert_eq!(convert::parse(&new), convert::parse(expected));
    }

    #[test]
    fn only_explicit_higher_priority_references_block_deploy() {
        let dir = Sandbox::new();
        let fx = dir.0.join("configset_FX001.vdf");
        let triton = dir.0.join("configset_controller_triton.vdf");
        let data =
            "controller_config { 570 { template custom } 571 { workshop 123 } 572 { autosave 1 } }";
        fs::write(&triton, data).unwrap();
        check_device_overrides(&dir.0, 570).unwrap();
        fs::write(&fx, data).unwrap();
        for target in [570, 571] {
            assert!(check_device_overrides(&dir.0, target).is_err());
        }
        check_device_overrides(&dir.0, 572).unwrap();
        for file in [fx, triton] {
            assert_eq!(fs::read_to_string(file).unwrap(), data);
        }
    }

    #[test]
    fn invalid_index_cannot_be_replaced() {
        for bad in [
            "",
            "other {}",
            "controller_config {",
            "controller_config {} other {}",
            "controller_config {570 {} 570 {}}",
            "controller_config {570 {autosave 0 AutoSave 1}}",
            "controller_config {570 invalid}",
        ] {
            assert!(update_index(Some(bad.as_bytes()), 570).is_err(), "{bad}");
        }
    }

    struct Sandbox(PathBuf);
    impl Sandbox {
        fn new() -> Self {
            let path =
                std::env::temp_dir().join(format!("scs-deploy-{}-{}", std::process::id(), stamp()));
            fs::create_dir(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for Sandbox {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn restore_previous_or_remove_new_layout_unless_steam_changed_it() {
        let dir = Sandbox::new();
        let path = dir.0.join(LAYOUT);
        fs::write(&path, b"new").unwrap();
        restore(&path, Some(b"old"), b"new").unwrap();
        assert_eq!(fs::read(&path).unwrap(), b"old");
        assert!(restore(&path, None, b"new").is_err());
        assert_eq!(fs::read(&path).unwrap(), b"old");
        restore(&path, None, b"old").unwrap();
        assert!(!path.exists());
    }

    #[test]
    fn failed_exclusive_creation_never_removes_someone_elses_file() {
        let dir = Sandbox::new();
        let lock = dir.0.join(".scs-deploy.lock");
        let owner = create(lock.clone(), b"owner").unwrap();
        assert!(create(lock.clone(), b"other").is_err());
        assert_eq!(fs::read(&lock).unwrap(), b"owner");
        drop(owner);
        assert!(!lock.exists());
    }

    #[test]
    fn refuse_linked_layout() {
        let dir = Sandbox::new();
        let source = dir.0.join("2622380");
        fs::create_dir(&source).unwrap();
        fs::write(source.join(LAYOUT), b"original").unwrap();
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(&source, dir.0.join("570")).unwrap();
            assert!(writable(&dir.0.join("570").join(LAYOUT)).is_err());
        }
        fs::hard_link(source.join(LAYOUT), dir.0.join(INDEX)).unwrap();
        assert!(writable(&dir.0.join(INDEX)).is_err());
    }
}
