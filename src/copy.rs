//! Native Steam autosave copy. This path never dispatches a lock or borrows a proxy.
use super::*;
use crate::{Game, Scheme};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CopyMode {
    Native,
    XInput,
}

#[derive(Clone)]
pub struct CopyPlan {
    pub summary: String,
    pub dest: PathBuf,
    source: u32,
    scheme: Scheme,
    target: u32,
    mode: CopyMode,
    key: String,
    data: Vec<u8>,
    old: Option<Vec<u8>>,
    index: Option<Vec<u8>>,
    update: Option<String>,
    shortcuts: Option<(PathBuf, Vec<u8>)>,
    output: String,
    follows_preferences: bool,
}

// Do not include raw shortcuts (which may contain login arguments), layout
// contents, or the account's complete index in diagnostic output.
impl std::fmt::Debug for CopyPlan {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("CopyPlan")
            .field("source", &self.source)
            .field("target", &self.target)
            .field("mode", &self.mode)
            .finish_non_exhaustive()
    }
}

fn entry<'a>(lib: &Library, fresh: &'a Library, id: u32) -> Result<&'a Game, String> {
    let game = fresh
        .games
        .iter()
        .find(|g| g.id == id)
        .ok_or("游戏或软件不在当前账号的库中")?;
    if !lib.games.iter().any(|g| {
        g.id == id
            && g.shortcut == game.shortcut
            && g.name == game.name
            && g.config_key == game.config_key
    }) {
        return Err("游戏或快捷方式已变化，请刷新".into());
    }
    let key = game
        .config_key
        .as_deref()
        .ok_or("快捷方式名称不安全或配置归属不唯一")?;
    if !crate::scan::safe_key(key) || (key.parse::<u32>().is_ok() && key != id.to_string()) {
        return Err("配置目录无效".into());
    }
    Ok(game)
}

fn render(mode: CopyMode, data: &[u8], dest: &Path, title: &str) -> Result<String, String> {
    let source = std::str::from_utf8(data).map_err(|e| e.to_string())?;
    let mut tree = match mode {
        CopyMode::Native => convert::parse(source)?,
        CopyMode::XInput => convert::parse(&convert::named(source, dest, title)?)?,
    };
    let [(root, Value::Block(mapping))] = tree.as_mut_slice() else {
        return Err("布局根节点无效".into());
    };
    if !root.eq_ignore_ascii_case("controller_mappings") || mapping.is_empty() {
        return Err("缺少有效布局".into());
    }
    // Remove source-specific cloud/workshop identity only at the top level.
    mapping.retain(|(k, _)| {
        !matches!(
            k.to_ascii_lowercase().as_str(),
            "url" | "progenitor" | "export_type" | "timestamp" | "workshopid" | "publishedfileid"
        )
    });
    if mapping.is_empty() {
        return Err("来源仅含文件信息，没有可复制的布局".into());
    }
    mapping.splice(
        0..0,
        [
            (
                "url".into(),
                Value::Text(format!(
                    "autosave://{}",
                    dest.to_str().ok_or("目标路径不是 UTF-8")?
                )),
            ),
            ("export_type".into(), Value::Text("personal_local".into())),
            (
                "Timestamp".into(),
                Value::Text((stamp() / 1_000_000_000).to_string()),
            ),
        ],
    );
    let output = convert::format(&tree);
    if output.len() > 2097152 || convert::parse(&output)? != tree {
        return Err("布局过大或写入前校验失败".into());
    }
    Ok(output)
}

fn check_slot(dest: &Path) -> Result<(), String> {
    writable(dest)?;
    if inspect(&dest.with_file_name(".sc_proxy_marker"), false)? {
        return Err("禁止覆盖代理槽".into());
    }
    Ok(())
}

/// Read-only. The caller should display summary and obtain explicit confirmation.
pub fn preview(
    lib: &Library,
    source: u32,
    scheme: &Scheme,
    target: u32,
    mode: CopyMode,
) -> Result<CopyPlan, String> {
    if source == target {
        return Err("请选择不同的来源和目标".into());
    }
    check_target(target)?;
    check_account(lib)?;
    let fresh = crate::scan(Some(&lib.root), Some(lib.account))?;
    if fresh.config != lib.config {
        return Err("账号配置库已变更".into());
    }
    let from = entry(lib, &fresh, source)?;
    let to = entry(lib, &fresh, target)?;
    let key = to.config_key.clone().unwrap();
    let shortcuts = if from.shortcut || to.shortcut {
        let path = lib
            .root
            .join(format!("userdata/{}/config/shortcuts.vdf", lib.account));
        let bytes = read(&path)?.ok_or("快捷方式文件已消失")?;
        Some((path, bytes))
    } else {
        None
    };
    let selected = crate::schemes(&fresh, source)?
        .into_iter()
        .find(|s| {
            s.id == scheme.id
                && s.current == scheme.current
                && s.layout.path == scheme.layout.path
                && s.layout.title == scheme.layout.title
                && s.layout.siapi == scheme.layout.siapi
        })
        .ok_or("来源方案已变化，请刷新后重新选择")?;
    let dest = lib.config.join(&key).join(LAYOUT);
    if selected.layout.path == dest
        || from.config_key.as_ref().unwrap().to_lowercase() == key.to_lowercase()
    {
        return Err("来源和目标共用配置".into());
    }
    check_slot(&dest)?;
    check_overrides(&lib.config, &key)?;
    let data = read(&selected.layout.path)?.ok_or("来源文件已消失")?;
    let output = render(mode, &data, &dest, &selected.layout.title)?;
    let old = read(&dest)?;
    let index_path = lib.config.join(INDEX);
    writable(&index_path)?;
    let index = read(&index_path)?;
    let update = index_for(index.as_deref(), &key)?;
    let action = if old.is_some() { "覆盖" } else { "新建" };
    let index_action = if update.is_some() {
        "更新目标的自动保存选择，清除该项已有的工坊或模板选择"
    } else {
        "保留现有自动保存选择"
    };
    let description = match mode {
        CopyMode::Native if selected.layout.siapi => {
            "原样保留映射。含游戏专用 SIAPI 动作，Parsec 等软件可能无法响应。"
        }
        CopyMode::Native => "原样保留按键、宏和映射。",
        CopyMode::XInput => "转换为 XInput 兼容布局。保留键鼠绑定，部分动作和图层可能变化。",
    };
    let summary = format!(
        "账号 {}　{} ({source}) → {} ({target})\n{} · {}\n{description}\n{action}布局并设为目标的当前布局　{}\n索引项 [{key}]　{index_action}\n{}\n被替换的文件在同目录保留最近 3 份 .bak 备份。不会自动锁定。",
        lib.account, from.name, to.name, selected.source, selected.layout.title,
        dest.display(), index_path.display()
    );
    Ok(CopyPlan {
        summary,
        dest,
        source,
        scheme: selected,
        target,
        mode,
        key,
        data,
        old,
        index,
        update,
        shortcuts,
        output,
        follows_preferences: lib.follows_preferences,
    })
}

/// Re-resolve membership and selections under the same lock used by deployment.
pub fn execute(lib: &Library, plan: &CopyPlan) -> Result<PathBuf, String> {
    check_account(lib)?;
    let _lock = create(lib.config.join(".scs-deploy.lock"), b"")?;
    let now = preview(lib, plan.source, &plan.scheme, plan.target, plan.mode)?;
    if now.summary != plan.summary
        || now.dest != plan.dest
        || now.data != plan.data
        || now.old != plan.old
        || now.index != plan.index
        || now.shortcuts != plan.shortcuts
        || now.follows_preferences != plan.follows_preferences
    {
        return Err("账号、方案或目标已变化，请重新预览".into());
    }
    commit(
        lib,
        &now.key,
        &now.output,
        now.old.as_deref(),
        now.index.as_deref(),
        now.update.as_deref(),
        || {
            check_slot(&now.dest)?;
            unchanged(&now.scheme.layout.path, Some(&now.data))?;
            if let Some((path, data)) = &now.shortcuts {
                unchanged(path, Some(data))?;
            }
            Ok(())
        },
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    const PARSEC: u32 = 2304404200;
    const SOURCE: &str = r#"controller_mappings {
        title Example
        url "autosave://config/2622380/controller_neptune.vdf"
        progenitor "workshop://321"
        group { id 1 mode four_buttons inputs { button_a { activators { Full_Press { bindings {
            binding "game_action fnr_controls pad_r_down, , "
            binding "key_press E, , "
        } } } } } }
        preset { id 0 group_source_bindings { 1 "button_diamond active" } }
    }"#;
    struct Fixture(PathBuf);
    impl Fixture {
        fn new() -> Self {
            let f = Self(std::env::temp_dir().join(format!(
                "scs-copy-{}-{}",
                std::process::id(),
                stamp()
            )));
            let data = f.0.join("userdata/42/config");
            fs::create_dir_all(&data).unwrap();
            let mut binary = b"\0shortcuts\0\x000\0\x02appid\0".to_vec();
            binary.extend(PARSEC.to_le_bytes());
            binary.extend(b"\x01AppName\0Parsec\0\x08\x08");
            fs::write(data.join("shortcuts.vdf"), binary).unwrap();
            fs::write(data.join("localconfig.vdf"), "apps { 570 {} 730 {} }").unwrap();
            for id in [2622380, 413080] {
                let dir = f.cfg().join(id.to_string());
                fs::create_dir_all(&dir).unwrap();
                fs::write(dir.join(LAYOUT), SOURCE).unwrap();
            }
            f
        }
        fn cfg(&self) -> PathBuf {
            self.0
                .join("steamapps/common/Steam Controller Configs/42/config")
        }
        fn lib(&self) -> Library {
            crate::scan(Some(&self.0), Some(42)).unwrap()
        }
        fn plan(&self, source: u32, target: u32) -> Result<CopyPlan, String> {
            let lib = self.lib();
            preview(
                &lib,
                source,
                crate::schemes(&lib, source)?.first().ok_or("missing")?,
                target,
                CopyMode::Native,
            )
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
    #[test]
    fn round_trip_and_backups() {
        let f = Fixture::new();
        let index = f.cfg().join(INDEX);
        let initial = "controller_config { 413080 { tag keep } 570 { workshop 12 } }";
        fs::write(&index, initial).unwrap();
        let original = f.cfg().join("2622380").join(LAYOUT);
        let saved = fs::metadata(&original).unwrap().permissions();
        let mut protected = saved.clone();
        protected.set_readonly(true);
        fs::set_permissions(&original, protected).unwrap();
        let plan = f.plan(2622380, PARSEC).unwrap();
        assert!(!plan.dest.exists() && plan.summary.contains("SIAPI"));
        let dest = execute(&f.lib(), &plan).unwrap();
        fs::set_permissions(&original, saved).unwrap();
        assert!(fs::read_dir(f.cfg()).unwrap().flatten().any(|e| e
            .file_name()
            .to_string_lossy()
            .starts_with(INDEX)
            && fs::read(e.path()).unwrap() == initial.as_bytes()));
        assert!(crate::schemes(&f.lib(), PARSEC)
            .unwrap()
            .iter()
            .any(|s| s.current && s.layout.path == dest && s.layout.siapi));
        assert!(dest.ends_with(Path::new("parsec").join(LAYOUT)));
        let new = fs::read_to_string(&dest).unwrap();
        assert!(
            new.contains("game_action")
                && new.contains("key_press E")
                && !new.contains("2622380")
                && !new.contains("workshop://")
        );
        let back = f.plan(PARSEC, 570).unwrap();
        let file = execute(&f.lib(), &back).unwrap();
        assert!(file.is_file());
        let selection = fs::read_to_string(index).unwrap();
        assert!(
            selection.contains("parsec")
                && selection.contains("keep")
                && !selection.contains("workshop")
        );
        let plan = f.plan(570, 730).unwrap();
        execute(&f.lib(), &plan).unwrap();
        fs::write(&file, "previous").unwrap();
        let plan = f.plan(413080, 570).unwrap();
        execute(&f.lib(), &plan).unwrap();
        assert!(fs::read_dir(file.parent().unwrap())
            .unwrap()
            .flatten()
            .any(|e| fs::read(e.path()).unwrap() == b"previous"));
        assert_eq!(
            fs::read_to_string(f.cfg().join("2622380").join(LAYOUT)).unwrap(),
            SOURCE
        );
        assert_eq!(
            fs::read_to_string(f.cfg().join("413080").join(LAYOUT)).unwrap(),
            SOURCE
        );
        for id in [413080, 2622380, PARSEC] {
            assert!(f.plan(PARSEC, id).is_err());
        }
    }
    #[test]
    fn associated_scheme_and_explicit_xinput() {
        let f = Fixture::new();
        let remote = f.0.join("userdata/42/241100/remote");
        fs::create_dir_all(&remote).unwrap();
        let file = remote.join("123_controller_config.vdf");
        fs::write(&file, SOURCE.replace("Example", "Cloud")).unwrap();
        let lib = f.lib();
        let scheme = crate::schemes(&lib, 2622380)
            .unwrap()
            .into_iter()
            .find(|s| !s.current && s.layout.path.ends_with("123_controller_config.vdf"))
            .unwrap();
        let plan = preview(&lib, 2622380, &scheme, PARSEC, CopyMode::XInput).unwrap();
        let text = fs::read_to_string(execute(&lib, &plan).unwrap()).unwrap();
        assert!(
            text.contains("Cloud")
                && text.contains("xinput_button A")
                && !text.contains("game_action")
        );
        assert_eq!(
            fs::read_to_string(file).unwrap(),
            SOURCE.replace("Example", "Cloud")
        );
    }
    #[test]
    fn conflicts_and_stale_preview() {
        let f = Fixture::new();
        let lib = f.lib();
        let plan = f.plan(2622380, PARSEC).unwrap();
        let index = f.cfg().join(INDEX);
        for bad in [
            "invalid",
            "controller_config { parsec {} PARSEC {} }",
            "controller_config { parsec { workshop {} } }",
        ] {
            fs::write(&index, bad).unwrap();
            assert!(f.plan(2622380, PARSEC).is_err());
        }
        fs::write(&index, "controller_config {}").unwrap();
        assert!(execute(&lib, &plan).is_err());
        let fx = f.cfg().join("configset_fx1.vdf");
        fs::write(&fx, "controller_config { PARSEC { template x } }").unwrap();
        assert!(f.plan(2622380, PARSEC).is_err());
        fs::remove_file(fx).unwrap();
        let plan = f.plan(2622380, PARSEC).unwrap();
        fs::write(&plan.scheme.layout.path, format!("{SOURCE} ")).unwrap();
        assert!(execute(&lib, &plan).is_err());
        let plan = f.plan(2622380, PARSEC).unwrap();
        fs::create_dir(plan.dest.parent().unwrap()).unwrap();
        fs::write(&plan.dest, "user changed").unwrap();
        assert!(execute(&lib, &plan).is_err());
        let plan = f.plan(2622380, PARSEC).unwrap();
        fs::create_dir(f.0.join("userdata/43")).unwrap();
        assert!(execute(&lib, &plan).is_err());
        assert_eq!(fs::read_to_string(plan.dest).unwrap(), "user changed");
    }
}
