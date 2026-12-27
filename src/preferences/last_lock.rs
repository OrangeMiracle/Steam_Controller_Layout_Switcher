//! A bookmark for the source layout. Proxy AppIDs are temporary and can be reused.
use super::{atomic_write, config_path};
use crate::{scan::schemes::current_id, Game, Library, Scheme};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs, io, path::Path};

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct LastLock {
    pub game: u32,
    pub scheme: String,
    pub title: String,
    scope: Value,
    path: String,
    digest: String,
}

fn path_text(path: &Path) -> Result<&str, String> {
    path.to_str()
        .ok_or_else(|| "方案路径无法保存为 Unicode".into())
}

fn scope(lib: &Library, game: &Game) -> Result<Value, String> {
    Ok(json!({
        "root": path_text(&lib.root)?,
        "config": path_text(&lib.config)?,
        "account": lib.account,
        "shortcut": game.shortcut.then_some((&game.name, &game.config_key))
    }))
}

fn digest(path: &Path) -> Result<String, String> {
    let (text, _) =
        crate::scan::schemes::read_layout(path).ok_or("方案文件已失效，请刷新后重试")?;
    Ok(format!("{:x}", Sha256::digest(text.as_bytes())))
}

impl LastLock {
    /// Capture before dispatch. Only commit this snapshot after dispatch succeeds.
    pub fn capture(lib: &Library, game: u32, scheme: Option<&str>) -> Result<Self, String> {
        let entry = lib
            .games
            .iter()
            .find(|g| g.id == game)
            .ok_or("游戏已失效，请刷新")?;
        let (id, layout) = if let Some(id) = scheme {
            let item = crate::schemes(lib, game)?
                .into_iter()
                .find(|s| s.id == id)
                .ok_or("方案已失效，请刷新后重试")?;
            (item.id, item.layout)
        } else {
            let layout = entry.layout.clone().ok_or("当前布局已失效，请刷新")?;
            (current_id(game, &layout), layout)
        };
        Ok(Self {
            game,
            scheme: id,
            title: format!("{}  ·  {}", entry.name, layout.title),
            scope: scope(lib, entry)?,
            path: path_text(&layout.path)?.to_owned(),
            digest: digest(&layout.path)?,
        })
    }

    pub fn save(&self) -> Result<(), String> {
        self.write_to(&config_path()?.with_file_name("last-lock.json"))
    }

    pub(crate) fn write_to(&self, file: &Path) -> Result<(), String> {
        let data = json!({
            "game": self.game, "scheme": self.scheme, "title": self.title,
            "scope": self.scope, "path": self.path, "sha256": self.digest
        });
        atomic_write(file, |out| Ok(serde_json::to_writer(out, &data)?))
            .map_err(|e| format!("保存上次锁定方案失败，{e}"))
    }

    pub fn load(lib: &Library) -> Result<Option<Self>, String> {
        Self::read_from(lib, &config_path()?.with_file_name("last-lock.json"))
    }

    pub(crate) fn read_from(lib: &Library, file: &Path) -> Result<Option<Self>, String> {
        let data = match fs::read(file) {
            Ok(data) => data,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(e) => return Err(format!("读取上次锁定方案失败，{e}")),
        };
        let invalid = "上次锁定记录已损坏，请重新选择方案";
        let value: Value = serde_json::from_slice(&data).map_err(|_| invalid)?;
        let game = value["game"]
            .as_u64()
            .and_then(|n| u32::try_from(n).ok())
            .ok_or(invalid)?;
        let saved = &value["scope"];
        if saved["account"] != lib.account || saved["root"] != path_text(&lib.root)? {
            return Ok(None);
        }
        let entry = lib
            .games
            .iter()
            .find(|g| g.id == game)
            .ok_or("上次锁定的游戏已不在游戏库中")?;
        if *saved != scope(lib, entry)? {
            return Err("上次锁定的游戏或配置目录已变更，请重新选择方案".into());
        }
        let string = |key: &str| value[key].as_str().map(str::to_owned).ok_or(invalid);
        Ok(Some(Self {
            game,
            scheme: string("scheme")?,
            title: string("title")?,
            scope: saved.clone(),
            path: string("path")?,
            digest: string("sha256")?,
        }))
    }

    fn same_id_or_role_change(&self, id: &str) -> bool {
        self.scheme == id || self.scheme.starts_with("local:") != id.starts_with("local:")
    }

    /// A localized title or a new duplicate-title suffix does not change identity.
    pub fn matches(&self, updated: &Self) -> bool {
        self.game == updated.game
            && self.scope == updated.scope
            && self.path == updated.path
            && self.digest == updated.digest
            && self.same_id_or_role_change(&updated.scheme)
    }

    /// Only read a freshly enumerated path, never a path supplied by settings.
    pub fn match_scheme<'a>(&self, entries: &'a [Scheme]) -> Result<&'a Scheme, String> {
        // Steam can promote a personal or workshop file to the current
        // layout (or demote it), changing only its scanner ID.
        let mut matches = entries
            .iter()
            .filter(|s| s.game == self.game && s.layout.path.to_str() == Some(self.path.as_str()));
        let item = matches
            .next()
            .ok_or("上次锁定的方案已不存在或来源已变更，请重新选择")?;
        if matches.next().is_some() || entries.iter().filter(|s| s.id == item.id).count() != 1 {
            return Err("有多个方案匹配上次锁定记录，请重新选择".into());
        }
        if !self.same_id_or_role_change(&item.id) || digest(&item.layout.path)? != self.digest {
            return Err("上次锁定的方案文件已变更，请重新选择".into());
        }
        Ok(item)
    }
}
