use std::{
    fs,
    path::{Path, PathBuf},
    process::Command,
    time::SystemTime,
};

const SEED: &str = r#""controller_mappings" {
"title" "自用SC"
"controller_type" "controller_triton"
"group" { "id" "1" "mode" "four_buttons"
 "inputs" { "button_a" { "activators" { "Full_Press" { "bindings" {
 "binding" "game_action fnr_controls pad_r_down, , "
 "binding" "key_press E, , "
 } } } } } }
"preset" { "id" "0" "group_source_bindings" { "1" "button_diamond active" } }
}"#;

struct Steam(PathBuf);

fn write(path: impl AsRef<Path>, data: &str) {
    fs::create_dir_all(path.as_ref().parent().unwrap()).unwrap();
    fs::write(path, data).unwrap();
}

impl Steam {
    fn new() -> Self {
        let nonce = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let s = Self(std::env::temp_dir().join(format!("scs-{}-{nonce}", std::process::id())));
        fs::create_dir(&s.0).unwrap();
        s.login(42);
        for account in [42, 89] {
            fs::create_dir_all(s.0.join(format!("userdata/{account}/config"))).unwrap();
            let cfg = s.config(account);
            write(cfg.join("2622380/controller_neptune.vdf"), SEED);
            write(cfg.join("413080/controller_neptune.vdf"), SEED);
            write(
                cfg.join("570/controller_neptune.vdf"),
                &SEED.replace("自用SC", &format!("原布局{account}")),
            );
        }
        write(
            s.0.join("steamapps/appmanifest_570.acf"),
            r#""AppState" { "appid" "570" "name" "测试 Dota" "StateFlags" "4" }"#,
        );
        s
    }
    fn login(&self, account: u32) {
        write(
            self.0.join("config/loginusers.vdf"),
            &format!(
                r#""users" {{ "{}" {{ "MostRecent" "1" }} }}"#,
                76561197960265728u64 + account as u64
            ),
        );
    }
    fn config(&self, account: u32) -> PathBuf {
        self.0.join(format!(
            "steamapps/common/Steam Controller Configs/{account}/config"
        ))
    }
    fn cli(&self) -> Command {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_scs"));
        cmd.env_remove("SCS_ACCOUNT")
            .env_remove("SCS_STEAM_ROOT")
            .arg("--root")
            .arg(&self.0);
        cmd
    }
}
impl Drop for Steam {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn read_only_cli_scopes_to_current_user() {
    let steam = Steam::new();
    for args in [["list", "dota"], ["show", "570"], ["profiles", "570"]] {
        let out = steam.cli().args(args).output().unwrap();
        assert!(
            out.status.success(),
            "{:?}",
            String::from_utf8_lossy(&out.stderr)
        );
        let stdout = String::from_utf8(out.stdout).unwrap();
        assert!(
            stdout.contains("原布局42") && !stdout.contains("原布局89"),
            "{stdout}"
        );
    }
    for args in [
        ["deploy", "570"],
        ["lock", "0"],
        ["lock", "1/2"],
        ["show", "-1"],
    ] {
        assert!(!steam.cli().args(args).output().unwrap().status.success());
    }
    assert!(!steam
        .config(42)
        .join("configset_controller_neptune.vdf")
        .exists());
}

#[test]
fn deploy_updates_only_target_and_index() {
    let s = Steam::new();
    let lib = scs::scan(Some(&s.0), None).unwrap();
    let conf = s.config(42);
    let dest = conf.join("570/controller_neptune.vdf");
    let other = s.config(89).join("570/controller_neptune.vdf");
    let original = fs::read(&other).unwrap();
    for id in [0, 2622380, 413080] {
        assert!(scs::deploy::deploy(&lib, id).is_err());
    }
    for _ in 0..5 {
        scs::deploy::deploy(&lib, 570).unwrap();
    }
    let text = fs::read_to_string(&dest).unwrap();
    assert!(
        text.contains("xinput_button A")
            && text.contains("key_press E")
            && !text.contains("game_action ")
    );
    assert!(
        fs::read_to_string(conf.join("configset_controller_neptune.vdf"))
            .unwrap()
            .contains("autosave")
    );
    assert_eq!(
        fs::read_dir(dest.parent().unwrap())
            .unwrap()
            .flatten()
            .filter(|e| e.path().extension().is_some_and(|x| x == "bak"))
            .count(),
        3
    );
    assert_eq!(fs::read(other).unwrap(), original);
    for id in [2622380, 413080] {
        assert_eq!(
            fs::read_to_string(conf.join(format!("{id}/controller_neptune.vdf"))).unwrap(),
            SEED
        );
    }
}

#[test]
fn stale_scan_cannot_write_after_account_change() {
    let s = Steam::new();
    let lib = scs::scan(Some(&s.0), None).unwrap();
    s.login(89);
    assert!(scs::deploy::deploy(&lib, 570).is_err());
    for id in [42, 89] {
        assert!(!s
            .config(id)
            .join("configset_controller_neptune.vdf")
            .exists());
    }
}

#[cfg(target_os = "linux")]
#[test]
fn standalone_flatpak_and_native_discovery_with_mock_uri_handler() {
    use std::os::unix::fs::{symlink, PermissionsExt};
    for rel in [
        ".local/share/Steam",
        ".var/app/com.valvesoftware.Steam/.local/share/Steam",
    ] {
        let s = Steam::new();
        let home = s.0.join("home");
        let link = home.join(rel);
        fs::create_dir_all(link.parent().unwrap()).unwrap();
        symlink(&s.0, &link).unwrap();
        let opener = home.join("xdg-open");
        write(&opener, "#!/bin/sh\nprintf '%s' \"$1\" > \"$HOME/uri\"\n");
        fs::set_permissions(&opener, fs::Permissions::from_mode(0o700)).unwrap();
        for (args, id) in [(vec!["lock", "570"], 570), (vec!["release"], 0)] {
            let output = Command::new(env!("CARGO_BIN_EXE_scs"))
                .env_clear()
                .env("HOME", &home)
                .env("PATH", &home)
                .args(args)
                .output()
                .unwrap();
            assert!(
                output.status.success(),
                "{:?}",
                String::from_utf8_lossy(&output.stderr)
            );
            assert_eq!(
                fs::read_to_string(home.join("uri")).unwrap(),
                format!("steam://forceinputappid/{id}")
            );
        }
    }
}

#[test]
fn corrupt_index_preserves_both_files_and_releases_lock() {
    let s = Steam::new();
    let cfg = s.config(42);
    let index = cfg.join("configset_controller_neptune.vdf");
    let dest = cfg.join("570/controller_neptune.vdf");
    let original = fs::read(&dest).unwrap();
    let lib = scs::scan(Some(&s.0), None).unwrap();
    for broken in [b"\"configset\" {".as_slice(), b"\xff\xff"] {
        fs::write(&index, broken).unwrap();
        assert!(scs::deploy::deploy(&lib, 570).is_err());
        assert_eq!(fs::read(&dest).unwrap(), original);
        assert_eq!(fs::read(&index).unwrap(), broken);
        assert!(!cfg.join(".scs-deploy.lock").exists());
    }
    fs::remove_file(index).unwrap();
    scs::deploy::deploy(&lib, 570).unwrap();
}

#[test]
fn reject_hard_link_to_other_accounts_protected_layout() {
    let s = Steam::new();
    let lib = scs::scan(Some(&s.0), None).unwrap();
    let dest = s.config(42).join("570/controller_neptune.vdf");
    let protected = s.config(89).join("413080/controller_neptune.vdf");
    fs::remove_file(&dest).unwrap();
    fs::hard_link(&protected, &dest).unwrap();
    assert!(scs::deploy::deploy(&lib, 570).is_err());
    for path in [protected, dest] {
        assert_eq!(fs::read_to_string(path).unwrap(), SEED);
    }
}

#[cfg(unix)]
#[test]
fn reject_target_directory_redirected_after_scan() {
    let s = Steam::new();
    let lib = scs::scan(Some(&s.0), None).unwrap();
    let dir = s.config(42).join("570");
    let foreign = s.config(89).join("570");
    let other = foreign.join("controller_neptune.vdf");
    let original = fs::read(&other).unwrap();
    fs::rename(&dir, dir.with_extension("old")).unwrap();
    std::os::unix::fs::symlink(foreign, dir).unwrap();
    assert!(scs::deploy::deploy(&lib, 570).is_err());
    assert_eq!(fs::read(other).unwrap(), original);
}

#[test]
fn deployed_neptune_layout_matches_rescanned_index() {
    for field in [r#""workshop" "55""#, r#""template" "templates/base""#] {
        let s = Steam::new();
        let cfg = s.config(42);
        let index = cfg.join("configset_controller_neptune.vdf");
        let original = format!(
            r#""controller_config" {{ "570" {{ {field} "autosave" "1" }} "413080" {{ "workshop" "999" }} }}"#
        );
        write(&index, &original);
        let lib = scs::scan(Some(&s.0), None).unwrap();
        let target = scs::deploy::deploy(&lib, 570).unwrap();
        let rescanned = scs::scan(Some(&s.0), None).unwrap();
        let game = rescanned.games.iter().find(|g| g.id == 570).unwrap();
        assert_eq!(game.layout.as_ref().map(|l| &l.path), Some(&target));
        assert!(fs::read_to_string(&index).unwrap().contains("999"));
        let backup = fs::read_dir(&cfg)
            .unwrap()
            .flatten()
            .map(|e| e.path())
            .find(|p| p.extension().is_some_and(|ext| ext == "bak"))
            .unwrap();
        assert_eq!(fs::read_to_string(backup).unwrap(), original);
    }
}

#[test]
fn reject_higher_priority_workshop_without_writing() {
    let s = Steam::new();
    let cfg = s.config(42);
    let fx = cfg.join("configset_fx1.vdf");
    let entry = r#""controller_config" { "570" { "workshop" "55" } }"#;
    write(&fx, entry);
    let dest = cfg.join("570/controller_neptune.vdf");
    let before = fs::read(&dest).unwrap();
    let lib = scs::scan(Some(&s.0), None).unwrap();
    assert!(scs::deploy::deploy(&lib, 570).is_err());
    assert_eq!(fs::read(&dest).unwrap(), before);
    assert_eq!(fs::read_to_string(&fx).unwrap(), entry);
    assert!(!cfg.join("configset_controller_neptune.vdf").exists());
}

#[cfg(windows)]
#[test]
fn index_rename_blocked_by_open_handle_rolls_layout_back() {
    use std::os::windows::fs::OpenOptionsExt;
    let s = Steam::new();
    let cfg = s.config(42);
    let index = cfg.join("configset_controller_neptune.vdf");
    let original = r#""controller_config" { "570" { "autosave" "0" } }"#;
    write(&index, original);
    let dest = cfg.join("570/controller_neptune.vdf");
    let before = fs::read(&dest).unwrap();
    let lib = scs::scan(Some(&s.0), None).unwrap();
    // Allow reads/writes but deny deletion, so only the index rename fails.
    let handle = fs::OpenOptions::new()
        .read(true)
        .share_mode(3)
        .open(&index)
        .unwrap();
    let error = scs::deploy::deploy(&lib, 570).unwrap_err();
    assert!(error.contains("已回滚"), "{error}");
    assert_eq!(fs::read(&dest).unwrap(), before);
    assert_eq!(fs::read_to_string(&index).unwrap(), original);
    drop(handle);
    scs::deploy::deploy(&lib, 570).unwrap();
}
