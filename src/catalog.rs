//! Read only the indexed 0x0756442A appinfo shards and only for known IDs.
use std::{
    collections::{BTreeMap, BTreeSet},
    fs::{self, File},
    io::{self, BufReader, Read, Seek, SeekFrom},
    path::Path,
};

pub(super) fn names(root: &Path, ids: &BTreeSet<u32>) -> BTreeMap<u32, String> {
    let mut names = BTreeMap::new();
    if ids.is_empty() {
        return names;
    }
    for item in fs::read_dir(root.join("appcache/appinfo"))
        .into_iter()
        .flatten()
        .flatten()
    {
        let path = item.path();
        if item.file_name().to_string_lossy().starts_with("appinfo_")
            && path.extension().is_some_and(|s| s == "vdf")
            && path.is_file()
        {
            // Appinfo is an optional cache. Keep manifest names on unsupported or damaged shards.
            let _ = shard(&path, ids, &mut names);
        }
    }
    names
}

fn word(b: &[u8]) -> u32 {
    u32::from_le_bytes(b[..4].try_into().unwrap())
}

fn shard(path: &Path, ids: &BTreeSet<u32>, out: &mut BTreeMap<u32, String>) -> io::Result<()> {
    let file = File::open(path)?;
    let size = file.metadata()?.len();
    let mut f = BufReader::new(file);
    let mut header = [0; 44];
    f.read_exact(&mut header)?;
    let count = word(&header[16..]);
    let index_size = word(&header[20..]) as u64;
    let table_size = word(&header[28..]) as u64;
    let start = 44 + index_size + table_size;
    if word(&header) != 0x0756442a
        || start > size
        || table_size > 16 * 1024 * 1024
        || count as u64 * 16 > index_size
    {
        return Ok(());
    }
    let mut matched = Vec::new();
    let mut remaining = index_size;
    for _ in 0..count {
        if remaining < 16 {
            return Ok(());
        }
        let mut entry = [0; 16];
        f.read_exact(&mut entry)?;
        let id = word(&entry);
        let offset = start + word(&entry[4..]) as u64;
        let length = word(&entry[8..]) as u64;
        let meta = word(&entry[12..]) as u64;
        if remaining < 16 + meta {
            return Ok(());
        }
        remaining -= 16 + meta;
        f.seek_relative(meta as i64)?;
        if ids.contains(&id) && length > 25 && length <= 16 * 1024 * 1024 && offset + length <= size
        {
            matched.push((id, offset + 20, length as usize - 20));
        }
    }
    if matched.is_empty() {
        return Ok(());
    }
    f.seek(SeekFrom::Start(44 + index_size))?;
    let mut table = vec![0; table_size as usize];
    f.read_exact(&mut table)?;
    // Track only the keys needed for title lookup.
    let mut keys = [u32::MAX; 5];
    for (idx, s) in table.split(|b| *b == 0).enumerate() {
        for (key, name) in
            keys.iter_mut()
                .zip(["common", "name", "name_localized", "schinese", "tchinese"])
        {
            if s.eq_ignore_ascii_case(name.as_bytes()) {
                *key = idx as u32;
            }
        }
    }
    let mut record = Vec::new();
    for (id, offset, len) in matched {
        f.seek(SeekFrom::Start(offset))?;
        record.resize(len, 0);
        f.read_exact(&mut record)?;
        if record[0] != 0 {
            continue;
        }
        let mut found = ["", "", ""];
        let _ = read_kv(&mut &record[5..], &keys, 0, 0, &mut found);
        if let Some(name) = found.into_iter().find(|s| !s.is_empty()) {
            out.insert(id, name.into());
        }
    }
    Ok(())
}

fn read_kv<'a>(
    data: &mut &'a [u8],
    keys: &[u32; 5],
    depth: u8,
    section: u8,
    found: &mut [&'a str; 3],
) -> Option<()> {
    if depth > 48 {
        return None;
    }
    loop {
        let tag = *data.first()?;
        *data = &data[1..];
        if matches!(tag, 8 | 11) {
            return Some(());
        }
        let key = word(data.get(..4)?);
        *data = &data[4..];
        match tag {
            0 => {
                let child = if section == 0 && key == keys[0] {
                    1
                } else if section == 1 && key == keys[2] {
                    2
                } else {
                    3
                };
                read_kv(data, keys, depth + 1, child, found)?;
                if child == 1 {
                    return Some(());
                }
            }
            1 => {
                let end = data.iter().position(|x| *x == 0)?;
                let language = match section {
                    1 if key == keys[1] => Some(2),
                    2 if key == keys[3] => Some(0),
                    2 if key == keys[4] => Some(1),
                    _ => None,
                };
                if let Some(language) = language {
                    found[language] = std::str::from_utf8(&data[..end]).ok()?.trim();
                }
                *data = &data[end + 1..];
            }
            2 | 3 | 4 | 6 => *data = data.get(4..)?,
            7 | 10 => *data = data.get(8..)?,
            5 => {
                let end = data.chunks_exact(2).position(|x| x == [0, 0])?;
                *data = data.get((end + 1) * 2..)?;
            }
            _ => return None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn indexed_titles_support_localization_and_truncated_records() {
        let raw = b"\0\0\0\0\0\x01\x01\0\0\0name\0\0\x02\0\0\0\x01\x03\0\0\0local\0\x08\x08";
        for len in 0..=raw.len() {
            let mut data = &raw[..len];
            let mut found = ["", "", ""];
            let complete = read_kv(&mut data, &[0, 1, 2, 3, 4], 0, 0, &mut found);
            if len == raw.len() {
                assert!(complete.is_some());
                assert_eq!(found, ["local", "", "name"]);
            }
        }
    }
}
