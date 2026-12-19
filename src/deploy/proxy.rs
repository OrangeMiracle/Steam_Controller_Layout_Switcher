//! Only Steam account-owned AppIDs with no real configuration are eligible.
//! A marker includes the exact output so a Steam/user edit retires the slot.
use super::*;
use crate::Scheme;
use std::{collections::BTreeSet, sync::Mutex};

const MARKER: &str = ".sc_proxy_marker";
const LIMIT: usize = 10;
struct Dispatch {
    dir: PathBuf,
    id: u32,
    snapshot: Vec<u8>,
}
static PENDING: Mutex<Option<Dispatch>> = Mutex::new(None);

fn owned(lib: &Library) -> Result<BTreeSet<u32>, String> {
    let file = lib
        .root
        .join(format!("userdata/{}/config/localconfig.vdf", lib.account));
    let bytes = read(&file)?.ok_or("缺少本账号 localconfig.vdf，无法选择代理槽")?;
    let mut ids = BTreeSet::new();
    crate::scan::account_apps(
        &convert::parse(std::str::from_utf8(&bytes).map_err(|e| e.to_string())?)?,
        &mut ids,
    );
    Ok(ids)
}

// Only a solitary Neptune autosave is valid for reuse. Even unknown devices
// and explicit bindings without a local file reserve an AppID.
fn occupied(lib: &Library) -> Result<(BTreeSet<u32>, BTreeSet<u32>), String> {
    let mut taken = BTreeSet::new();
    let mut reuse = BTreeSet::new();
    for file in fs::read_dir(&lib.config).map_err(|e| e.to_string())? {
        let file = file.map_err(|e| e.to_string())?;
        let name = file.file_name().to_string_lossy().to_ascii_lowercase();
        if !name.starts_with("configset_") || !name.ends_with(".vdf") {
            continue;
        }
        let bytes = read(&file.path())?.ok_or("设备索引已变化")?;
        let tree = convert::parse(std::str::from_utf8(&bytes).map_err(|e| e.to_string())?)?;
        let [(key, Value::Block(entries))] = tree.as_slice() else {
            return Err(format!("无法核对设备索引 {name}"));
        };
        if !key.eq_ignore_ascii_case("controller_config") {
            return Err(format!("未知设备索引 {name}"));
        }
        for (game, v) in entries {
            let Ok(id) = game.parse::<u32>() else {
                continue;
            };
            let autosave = match v {
                Value::Block(fields) => matches!(fields.as_slice(), [(key, Value::Text(value))]
                    if key.eq_ignore_ascii_case("autosave") && value == "1"),
                _ => false,
            };
            if name == INDEX && autosave && reuse.insert(id) {
                continue;
            }
            taken.insert(id);
        }
    }
    Ok((taken, reuse))
}

fn header(lib: &Library, id: u32) -> String {
    format!("SCS-1 {} {id} ", lib.account)
}

fn verify(lib: &Library, id: u32, snapshot: &[u8]) -> Result<Vec<u8>, String> {
    let dir = lib.config.join(id.to_string());
    let old = read(&dir.join(LAYOUT))?.ok_or("代理布局消失")?;
    let line = snapshot.split(|c| *c == b'\n').next().unwrap_or_default();
    if !line.starts_with(header(lib, id).as_bytes())
        || snapshot.get(line.len() + 1..) != Some(old.as_slice())
    {
        return Err("代理槽已被修改，请刷新".into());
    }
    Ok(old)
}

pub(crate) fn prepared(lib: &Library, id: u32) -> Result<bool, String> {
    if lib
        .games
        .iter()
        .any(|game| game.id == id && game.layout.is_some())
    {
        return Ok(false); // A refreshed real game must go through normal layout validation.
    }
    let guard = PENDING.lock().map_err(|_| "代理请求已中断")?;
    let Some(p) = guard.as_ref().filter(|p| p.id == id && p.dir == lib.config) else {
        return Ok(false);
    };
    check_account(lib)?;
    available(lib, id, true)?;
    unchanged(&p.dir.join(id.to_string()).join(MARKER), Some(&p.snapshot))?;
    verify(lib, id, &p.snapshot)?;
    Ok(true)
}

pub(crate) fn intact(lib: &Library, id: u32) -> bool {
    (10..=i32::MAX as u32).contains(&id)
        && check_target(id).is_ok()
        && read(&lib.config.join(id.to_string()).join(MARKER))
            .ok()
            .flatten()
            .is_some_and(|snapshot| verify(lib, id, &snapshot).is_ok())
}

fn has_other_layout(dir: &Path) -> Result<bool, String> {
    for entry in fs::read_dir(dir).map_err(|e| e.to_string())? {
        let path = entry.map_err(|e| e.to_string())?.path();
        if path
            .extension()
            .is_some_and(|s| s.eq_ignore_ascii_case("vdf"))
            && !path
                .file_name()
                .is_some_and(|s| s.eq_ignore_ascii_case(LAYOUT))
        {
            return Ok(true);
        }
    }
    Ok(false)
}

pub(crate) fn available(lib: &Library, id: u32, existing: bool) -> Result<(), String> {
    if id > i32::MAX as u32 || lib.games.iter().any(|g| g.id == id && g.shortcut) {
        return Err("非 Steam 快捷方式不能用作代理槽".into());
    }
    let (taken, reuse) = occupied(lib)?;
    if taken.contains(&id) || reuse.contains(&id) != existing || !owned(lib)?.contains(&id) {
        return Err("代理槽已占用".into());
    }
    if existing && has_other_layout(&lib.config.join(id.to_string()))? {
        return Err("代理槽新增了其他布局，请刷新".into());
    }
    for app in crate::scan::libraries(&lib.root) {
        if inspect(&app.join(format!("appmanifest_{id}.acf")), false)? {
            return Err("该代理游戏已安装或正在下载，请重新选择方案".into());
        }
    }
    Ok(())
}

fn choose(lib: &Library, game: u32, sid: &str) -> Result<u32, String> {
    let (taken, reuse) = occupied(lib)?;
    let owned = owned(lib)?;
    let mut existing = vec![];
    let mut vacant = None;
    let apps = crate::scan::libraries(&lib.root);
    for id in owned {
        if !(10..=i32::MAX as u32).contains(&id)
            || id == game
            || check_target(id).is_err()
            || taken.contains(&id)
        {
            continue;
        }
        if vacant.is_some() && !reuse.contains(&id) {
            continue;
        }
        if apps.iter().any(|p| {
            let manifest = p.join(format!("appmanifest_{id}.acf"));
            !matches!(manifest.symlink_metadata(), Err(e) if e.kind()==io::ErrorKind::NotFound)
        }) {
            continue;
        }
        let dir = lib.config.join(id.to_string());
        if reuse.contains(&id) {
            let marker = dir.join(MARKER);
            if let Ok(Some(snapshot)) = read(&marker) {
                if verify(lib, id, &snapshot).is_err() || has_other_layout(&dir).unwrap_or(true) {
                    continue;
                }
                if snapshot.starts_with(format!("{}{game} {sid}\n", header(lib, id)).as_bytes()) {
                    return Ok(id);
                }
                existing.push((marker.metadata().and_then(|m| m.modified()).ok(), id));
            }
            continue;
        }
        let Some(entry) = lib.games.iter().find(|g| g.id == id) else {
            continue;
        };
        if entry.shortcut
            || entry.installed
            || entry.layout.is_some()
            || !matches!(inspect(&dir, true), Ok(false))
        {
            continue;
        }
        let name = entry.name.to_ascii_lowercase();
        if [
            "steamworks common redistributables",
            "steam linux runtime",
            "proton ",
            "proton-",
            "steam controller configs",
            "steamvr",
            "directx",
            "vcredist",
        ]
        .iter()
        .any(|s| name.contains(s))
        {
            continue;
        }
        vacant.get_or_insert(id);
    }
    if existing.len() < LIMIT {
        if let Some(id) = vacant {
            return Ok(id);
        }
    }
    existing
        .into_iter()
        .min()
        .map(|(_, id)| id)
        .ok_or_else(|| "没有空闲代理槽。需要当前账号名下未安装且没有布局或设备绑定的游戏。".into())
}

pub(crate) fn prepare(lib: &Library, game: u32, target: &Scheme) -> Result<u32, String> {
    check_account(lib)?;
    let _lock = create(lib.config.join(".scs-deploy.lock"), b"")?;
    let id = choose(lib, game, &target.id)?;
    let dir = lib.config.join(id.to_string());
    let marker = dir.join(MARKER);
    let dest = dir.join(LAYOUT);
    let data = read(&target.layout.path)?.ok_or("方案文件已失效")?;
    let converted = convert::named(
        std::str::from_utf8(&data).map_err(|e| e.to_string())?,
        &dest,
        &target.layout.title,
    )?;
    let snapshot = format!("{}{game} {}\n{converted}", header(lib, id), target.id).into_bytes();
    let previous = read(&marker)?;
    let old = previous.as_ref().map(|s| verify(lib, id, s)).transpose()?;
    available(lib, id, old.is_some())?;
    if previous.is_none() {
        fs::create_dir(&dir).map_err(|e| e.to_string())?;
    }
    let result = (|| {
        let staged = stage(&marker, &snapshot)?;
        unchanged(&target.layout.path, Some(&data))?;
        check_account(lib)?;
        replace(staged, &marker, previous.as_deref())?;
        if let Err(error) = write_layout(lib, id, &converted, Some(old.as_deref())) {
            restore(&marker, previous.as_deref(), &snapshot)
                .map_err(|e| format!("{error}，代理标记回滚失败 {e}"))?;
            return Err(error);
        }
        Ok(())
    })();
    if previous.is_none() && result.is_err() && inspect(&dir, true).is_ok() {
        let _ = fs::remove_dir(&dir);
    }
    result?;
    *PENDING.lock().map_err(|_| "代理请求已中断")? = Some(Dispatch {
        dir: lib.config.clone(),
        id,
        snapshot,
    });
    Ok(id)
}
