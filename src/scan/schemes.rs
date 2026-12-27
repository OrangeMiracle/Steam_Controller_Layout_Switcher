use super::*;
use crate::{convert, deploy};
use std::collections::HashMap;

#[derive(Clone, Debug)]
pub struct Scheme {
    pub(crate) game: u32,
    pub id: String,
    pub layout: Layout,
    pub current: bool,
    pub source: String,
    pub can_auto_xinput: bool,
}

pub(crate) fn current_id(game: u32, layout: &Layout) -> String {
    format!(
        "local:{game}:{}",
        layout.path.file_name().unwrap().to_string_lossy()
    )
}

pub(super) fn association(map: &Node, shortcuts: &Shortcuts) -> Option<u32> {
    for key in ["url", "progenitor"] {
        let url = field(map, key).replace('\\', "/").to_ascii_lowercase();
        for prefix in ["/config/", "usercloud://", "cloud_"] {
            if let Some((part, _)) = url
                .split_once(prefix)
                .and_then(|(_, rest)| rest.split_once('/'))
            {
                let owner = if prefix == "usercloud://" {
                    shortcuts.cloud_owner(part)
                } else {
                    shortcuts.lookup(part)
                };
                if let Some(game) = owner {
                    return Some(game);
                }
            }
        }
    }
    None
}

fn index(path: &Path, key: &str) -> Option<Node> {
    if !deploy::inspect(path, false).ok()? {
        return None;
    }
    block(&vdf(path).ok()?, key).cloned()
}

// A shared workshop cache alone is never evidence of ownership.
fn registered(
    lib: &Library,
    apps: &[PathBuf],
    account: &Path,
    shortcuts: &Shortcuts,
    personal: &mut BTreeSet<(u32, String)>,
) -> BTreeMap<String, BTreeSet<u32>> {
    let mut items = BTreeMap::<String, BTreeSet<u32>>::new();
    for path in entries(&lib.config) {
        let name = path
            .file_name()
            .unwrap()
            .to_string_lossy()
            .to_ascii_lowercase();
        if !name.starts_with("configset_") || !name.ends_with(".vdf") {
            continue;
        }
        for (aid, v) in index(&path, "controller_config").unwrap_or_default() {
            if let (Some(game), Value::Block(entry)) = (shortcuts.lookup(&aid), v) {
                let reference = field(&entry, "template");
                if reference.to_ascii_lowercase().starts_with("cloud_") {
                    if let Some(path) = template(lib, &aid, reference) {
                        personal.insert((
                            game,
                            path.file_name().unwrap().to_string_lossy().into_owned(),
                        ));
                    }
                }
                items
                    .entry(field(&entry, "workshop").into())
                    .or_default()
                    .insert(game);
            }
        }
    }
    let subs = account.join("ugc/241100_subscriptions.vdf");
    let mut subscribed = BTreeSet::<String>::new();
    for (_, v) in index(&subs, "subscribedfiles").unwrap_or_default() {
        if let Value::Block(info) = v {
            if matches!(field(&info, "disabled_locally"), "" | "0") {
                subscribed.insert(field(&info, "publishedfileid").into());
            }
        }
    }
    let fallback = matches!(deploy::inspect(&subs, false), Ok(false));
    let mut installed = None::<BTreeSet<String>>;
    for app in apps {
        let Some(info) = index(&app.join("workshop/appworkshop_241100.acf"), "AppWorkshop") else {
            continue;
        };
        if fallback {
            for (item, v) in block(&info, "WorkshopItemDetails").into_iter().flatten() {
                if let Value::Block(details) = v {
                    if id(field(details, "subscribedby")) == Some(lib.account) {
                        subscribed.insert(item.clone());
                    }
                }
            }
        }
        if let Some(local) = block(&info, "WorkshopItemsInstalled") {
            installed
                .get_or_insert_with(Default::default)
                .extend(local.iter().map(|(k, _)| k.clone()));
        }
    }
    for item in subscribed {
        if installed.as_ref().is_none_or(|set| set.contains(&item)) {
            items.entry(item).or_default();
        }
    }
    items.remove("");
    items.remove("0");
    items
}

pub(crate) fn read_layout(path: &Path) -> Option<(String, Node)> {
    if !deploy::inspect(path, false).ok()? || path.metadata().ok()?.len() > 2097152 {
        return None;
    }
    let text = fs::read_to_string(path).ok()?;
    let tree = parse(&text).ok()?;
    let map = block(&tree, "controller_mappings")?;
    if field(map, "controller_type").eq_ignore_ascii_case("controller_mobile_touch") {
        return None;
    }
    Some((text, tree))
}

fn collect(lib: &Library, only: Option<u32>) -> Result<HashMap<u32, Vec<Scheme>>, String> {
    let (now, mut apps) = open(Some(&lib.root), Some(lib.account))?;
    if lib.config != now.config {
        return Err("配置目录已切换，请刷新".into());
    }
    deploy::inspect(&lib.config, true)?;
    apps.sort_by_key(|p| !lib.config.starts_with(p));
    let account = lib.root.join(format!("userdata/{}", lib.account));
    let shortcuts = Shortcuts::read(lib);
    let mut personal = BTreeSet::new();
    let workshops = registered(lib, &apps, &account, &shortcuts, &mut personal);
    let folders: BTreeSet<_> = entries(&lib.config).collect();
    let mut files = Vec::new();
    let mut result = HashMap::<u32, Vec<Scheme>>::new();
    let mut active = HashMap::new();
    for game in &lib.games {
        if only.is_some_and(|x| x != game.id) {
            continue;
        }
        let list = result.entry(game.id).or_default();
        if let Some(key) = &game.config_key {
            let dir = lib.config.join(key);
            if folders.contains(&dir)
                && safe_key(key)
                && deploy::inspect(&dir, true).unwrap_or(false)
                && matches!(
                    deploy::inspect(&dir.join(".sc_proxy_marker"), false),
                    Ok(false)
                )
            {
                let mut paths = entries(&dir).collect::<Vec<_>>();
                paths.sort();
                for path in paths {
                    let Some(name) = path.file_name().and_then(|s| s.to_str()) else {
                        continue;
                    };
                    if name.to_ascii_lowercase().ends_with(".vdf")
                        && game.layout.as_ref().is_none_or(|l| l.path != path)
                    {
                        files.push((
                            format!("personal:{}:{name}", game.id),
                            "本地",
                            path,
                            BTreeSet::from([game.id]),
                        ));
                    }
                }
            }
        }
        let Some(layout) = &game.layout else { continue };
        let Some((_, tree)) = read_layout(&layout.path) else {
            continue;
        };
        let url = field(block(&tree, "controller_mappings").unwrap(), "url").to_ascii_lowercase();
        if let Some(item) = url.strip_prefix("workshop://") {
            active.insert(game.id, format!("workshop:{}", item.trim_end_matches('/')));
        }
        list.push(Scheme {
            game: game.id,
            id: current_id(game.id, layout),
            layout: layout.clone(),
            current: true,
            source: "Steam 当前布局".into(),
            can_auto_xinput: true,
        });
    }
    for (item, games) in workshops {
        if let Some(path) = workshop(&apps, &item) {
            files.push((format!("workshop:{item}"), "创意工坊", path, games));
        }
    }
    let remote = account.join("241100/remote");
    if deploy::inspect(&remote, true).unwrap_or(false) {
        let mut paths = entries(&remote).collect::<Vec<_>>();
        paths.sort();
        for path in paths {
            let Some(name) = path.file_name().and_then(|s| s.to_str()) else {
                continue;
            };
            if name.ends_with("_controller_config.vdf") {
                files.push((format!("cloud:{name}"), "云端", path, BTreeSet::new()));
            }
        }
    }
    for (sid, label, path, mut games) in files {
        let Some((text, tree)) = read_layout(&path) else {
            continue;
        };
        let map = block(&tree, "controller_mappings").unwrap();
        if sid.starts_with("personal:") {
            let name = path.file_name().unwrap().to_string_lossy();
            if !name.to_ascii_lowercase().starts_with("controller_")
                && !field(map, "export_type").eq_ignore_ascii_case("personal_local")
                && !personal.contains(&(*games.first().unwrap(), name.into_owned()))
            {
                continue;
            }
        }
        if games.is_empty() {
            games.extend(association(map, &shortcuts));
        }
        for game in games {
            let Some(list) = result.get_mut(&game) else {
                continue;
            };
            if active.get(&game) == Some(&sid) || list.iter().any(|s| s.layout.path == path) {
                continue;
            }
            let mut title = title(map);
            if title.is_empty() {
                title = path.file_name().unwrap().to_string_lossy().into_owned();
            }
            list.push(Scheme {
                game,
                id: sid.clone(),
                layout: Layout {
                    path: path.clone(),
                    title,
                    siapi: siapi(map),
                },
                current: false,
                source: label.into(),
                can_auto_xinput: only.is_some() && convert::convert(&text, 10).is_ok(),
            });
        }
    }
    Ok(result)
}

pub fn scheme_counts(lib: &Library) -> Result<HashMap<u32, usize>, String> {
    Ok(collect(lib, None)?
        .into_iter()
        .map(|(game, list)| (game, list.len()))
        .collect())
}

pub fn schemes(lib: &Library, game: u32) -> Result<Vec<Scheme>, String> {
    let mut list = collect(lib, Some(game))?
        .remove(&game)
        .ok_or("该游戏不在当前账号的游戏库")?;
    let mut seen = BTreeMap::new();
    for s in &list {
        *seen.entry(s.layout.title.to_lowercase()).or_insert(0) += 1;
    }
    for s in &mut list {
        if !s.current && seen[&s.layout.title.to_lowercase()] > 1 {
            s.layout.title.push_str(&format!(" [{}]", s.id));
        }
    }
    Ok(list)
}

/// Return the physical AppID to dispatch. The caller owns confirmation and locking.
pub fn prepare_scheme(lib: &Library, game: u32, scheme_id: &str) -> Result<u32, String> {
    crate::verify_account(lib)?;
    let mut fresh = scan(Some(&lib.root), Some(lib.account))?;
    fresh.follows_preferences = lib.follows_preferences;
    let old = lib
        .games
        .iter()
        .find(|g| g.id == game)
        .ok_or("游戏已变更，请刷新")?;
    if fresh.config != lib.config
        || !fresh.games.iter().any(|g| {
            g.id == game
                && g.shortcut == old.shortcut
                && (!g.shortcut
                    || (g.name == old.name
                        && g.config_key.is_some()
                        && g.config_key == old.config_key))
        })
    {
        return Err("账号或游戏已变更，请刷新".into());
    }
    let target = schemes(&fresh, game)?
        .into_iter()
        .find(|s| {
            if scheme_id.is_empty() {
                s.current
            } else {
                s.id == scheme_id
            }
        })
        .ok_or("方案已失效，请刷新后重试")?;
    if target.current {
        return Ok(game);
    }
    deploy::proxy::prepare(&fresh, game, &target)
}
