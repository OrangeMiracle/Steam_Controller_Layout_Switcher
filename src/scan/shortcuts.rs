//! Steam stores shortcut AppIDs as little-endian integers, but layout keys
//! may be names. Never turn a raw name or an index field into a path.
use super::*;
use std::io::Read;

pub(crate) fn safe_key(key: &str) -> bool {
    if key.is_empty()
        || key.trim() != key
        || key.ends_with('.')
        || key.len() > 255
        || key.contains(['/', '\\', ':', '*', '?', '"', '<', '>', '|', '~'])
        || key.chars().any(char::is_control)
    {
        return false;
    }
    let stem = key
        .split('.')
        .next()
        .unwrap()
        .trim_end()
        .to_ascii_uppercase();
    !matches!(
        stem.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) && !["COM", "LPT"].iter().any(|p| {
        stem.strip_prefix(p)
            .is_some_and(|s| s.chars().count() == 1 && "0123456789¹²³".contains(s))
    })
}

fn string<'a>(data: &mut &'a [u8]) -> Option<&'a [u8]> {
    let end = data.iter().position(|b| *b == 0)?;
    let s = data.split_off(..end)?;
    data.split_off_first()?;
    Some(s)
}

// Only direct fields of shortcuts/<index> are meaningful. Skip tags,
// launch parameters and other metadata without decoding or retaining them.
fn parse_binary(mut data: &[u8]) -> Option<Vec<(u32, String)>> {
    let mut out = Vec::new();
    if data.split_off_first()? != &0 || !string(&mut data)?.eq_ignore_ascii_case(b"shortcuts") {
        return None;
    }
    let mut depth = 1;
    let (mut aid, mut name) = (None, None);
    loop {
        let kind = *data.split_off_first()?;
        if matches!(kind, 8 | 11) {
            if depth == 2 {
                let (id, s): (u32, String) = (aid.take()?, name.take()?);
                if id <= i32::MAX as u32 || s.is_empty() {
                    return None;
                }
                out.push((id, s));
            }
            depth -= 1;
            if depth == 0 {
                return matches!(data, [] | [8] | [11]).then_some(out);
            }
            continue;
        }
        let key = string(&mut data)?;
        if depth == 2
            && ((key.eq_ignore_ascii_case(b"appname") && kind != 1)
                || (key.eq_ignore_ascii_case(b"appid") && kind != 2))
        {
            return None;
        }
        match kind {
            0 if depth < 32 => depth += 1,
            1 => {
                let value = string(&mut data)?;
                if depth == 2 && key.eq_ignore_ascii_case(b"appname") {
                    if name.is_some() {
                        return None;
                    }
                    name = Some(std::str::from_utf8(value).ok()?.to_owned());
                }
            }
            2 | 3 | 4 | 6 => {
                let value = data.split_off(..4)?;
                if depth == 2 && kind == 2 && key.eq_ignore_ascii_case(b"appid") {
                    if aid.is_some() {
                        return None;
                    }
                    aid = Some(u32::from_le_bytes(value.try_into().ok()?));
                }
            }
            5 => while data.split_off(..2)? != [0, 0] {},
            7 | 10 => {
                data.split_off(..8)?;
            }
            _ => return None,
        }
    }
}

#[derive(Default, Debug)]
pub(super) struct Shortcuts {
    pub names: BTreeMap<u32, String>,
    aliases: BTreeMap<String, u32>,
    observed: BTreeMap<u32, String>,
    pub blocked: BTreeSet<u32>,
}

impl Shortcuts {
    pub fn read(lib: &Library) -> Self {
        let path = lib
            .root
            .join(format!("userdata/{}/config/shortcuts.vdf", lib.account));
        let mut result = Self::default();
        if !crate::deploy::inspect(&path, false).unwrap_or(false) {
            return result;
        }
        const MAX: u64 = 16 * 1024 * 1024;
        let mut bytes = Vec::new();
        if fs::File::open(path)
            .and_then(|f| f.take(MAX + 1).read_to_end(&mut bytes))
            .is_err()
            || bytes.len() as u64 > MAX
        {
            return result;
        }
        for (aid, name) in parse_binary(&bytes).unwrap_or_default() {
            let key = name.to_lowercase();
            if !safe_key(&key) || key.parse::<i128>().is_ok() {
                result.blocked.insert(aid);
            } else if let Some(other) = result.aliases.insert(key, aid) {
                result.blocked.extend([aid, other]);
            }
            result.aliases.insert((aid as i32).to_string(), aid);
            result
                .aliases
                .insert(((u64::from(aid) << 32) | 0x02000000).to_string(), aid);
            if result.names.insert(aid, name).is_some() {
                result.blocked.insert(aid);
            }
        }
        result
    }

    pub fn lookup(&self, key: &str) -> Option<u32> {
        id(key)
            .or_else(|| self.aliases.get(&key.to_lowercase()).copied())
            .filter(|aid| !self.blocked.contains(aid))
    }

    // Legacy usercloud URLs may append a suffix to a numeric AppID.
    // A full shortcut name (even one shared by two entries) takes precedence.
    pub fn cloud_owner(&self, part: &str) -> Option<u32> {
        if self.aliases.contains_key(&part.to_lowercase()) {
            return self.lookup(part);
        }
        self.lookup(part).or_else(|| id(part.split_once('-')?.0))
    }

    // Observe directories first so a case-insensitive index resolves to
    // the actual spelling on Linux. Distinct directories are ambiguous.
    pub fn observe(&mut self, key: &str, folder: bool) -> Option<u32> {
        let aid = self.lookup(key)?;
        if self.names.contains_key(&aid) {
            let first = self.observed.entry(aid).or_insert_with(|| key.into());
            if first != key && (folder || first.to_lowercase() != key.to_lowercase()) {
                self.blocked.insert(aid);
                return None;
            }
        }
        Some(aid)
    }

    pub fn key(&self, aid: u32) -> Option<String> {
        if self.blocked.contains(&aid) {
            return None;
        }
        if aid <= i32::MAX as u32 {
            return Some(aid.to_string());
        }
        let name = self.names.get(&aid)?;
        Some(
            self.observed
                .get(&aid)
                .cloned()
                .unwrap_or_else(|| name.to_lowercase()),
        )
    }
}
