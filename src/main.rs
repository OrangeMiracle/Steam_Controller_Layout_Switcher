use std::env;
use std::io::{self, Write};
use std::path::PathBuf;
use std::process::ExitCode;

const HELP: &str = "Steam 手柄方案切换器
用法  scs [--root 目录] [--account 账号ID] [命令]

  list [关键词]          列出游戏库（默认）
  profiles [关键词]      仅列出已有布局
  show APPID             查看布局类型与文件位置
  status                 显示账号、设备与最近的加载日志
  lock APPID             请求 Steam 锁定当前布局，退出命令后仍保留
  release                请求交还控制权，无需先扫描游戏库
  deploy APPID --yes     写入自用SC 通用版及索引，不发送锁定请求

目录优先级为 --root、SCS_STEAM_ROOT、设置中保存的目录、自动检测。--account 优先于 SCS_ACCOUNT。未显式指定操作时仅离线读取。";

fn number(s: &str) -> Result<u32, String> {
    s.parse::<u32>()
        .ok()
        .filter(|n| *n != 0 && s.bytes().all(|b| b.is_ascii_digit()))
        .ok_or_else(|| format!("需要非零数字 ID，收到 {s:?}"))
}

fn clean(s: &str) -> String {
    s.chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect()
}

fn run() -> Result<(), String> {
    let args = env::args_os()
        .skip(1)
        .map(|s| {
            s.into_string()
                .map_err(|_| "命令行参数不是有效的 Unicode 文本")
        })
        .collect::<Result<Vec<_>, _>>()?;
    let mut args: Vec<_> = args.iter().map(String::as_str).collect();
    if matches!(args.as_slice(), ["-h" | "--help" | "help"]) {
        println!("{HELP}");
        return Ok(());
    }
    let mut root = env::var_os("SCS_STEAM_ROOT").map(PathBuf::from);
    let mut account = env::var_os("SCS_ACCOUNT");
    while let [opt @ ("--root" | "--account"), value, ..] = args.as_slice() {
        if *opt == "--root" {
            root = Some(PathBuf::from(value));
        } else {
            account = Some((*value).into());
        }
        args.drain(..2);
    }
    let command = args.first().copied().unwrap_or("list");
    let id = match args.as_slice() {
        ["release"] => {
            scs::release()?;
            println!("已请求交还给 Steam");
            return Ok(());
        }
        ["show" | "lock", id] | ["deploy", id, "--yes"] => Some(number(id)?),
        ["deploy", _] => return Err("写入需要显式确认，请核对目标后添加 --yes".into()),
        [] | ["status" | "profiles" | "list"] | ["profiles" | "list", _] => None,
        _ => return Err(HELP.into()),
    };

    let account = account
        .as_deref()
        .map(|s| number(s.to_str().ok_or("SCS_ACCOUNT 必须为数字")?))
        .transpose()?;
    if root.is_none() {
        root = scs::preferences::steam_root()?;
    }
    let lib = scs::scan(root.as_deref(), account)?;
    if command == "status" {
        println!(
            "Steam  {}\n账号   {}\n配置   {}",
            lib.root.display(),
            lib.account,
            lib.config.display()
        );
        println!("设备   {}", scs::device_status());
        println!(
            "近期加载日志   {}",
            clean(&scs::last_loaded(&lib.root).unwrap_or_else(|| "无记录".into()))
        );
    } else if let Some(id) = id {
        let game = lib
            .games
            .iter()
            .find(|g| g.id == id)
            .ok_or("当前账号游戏库中未找到该 AppID")?;
        match command {
            "lock" => {
                scs::lock(&lib, id)?;
                println!("已请求锁定 {id}。请在 Steam 中确认实际加载结果，用 scs release 交还。");
            }
            "deploy" => {
                let dest = scs::deploy::deploy(&lib, id)?;
                println!("已写入 {}", dest.display());
            }
            _ => {
                println!("{}  {}", id, clean(&game.name));
                if let Some(layout) = &game.layout {
                    println!(
                        "{}  {}\n{}",
                        clean(&layout.title),
                        kind(layout.siapi),
                        layout.path.display()
                    );
                } else {
                    println!("未找到当前布局");
                }
            }
        }
    } else {
        let query = args.get(1).unwrap_or(&"").to_lowercase();
        let mut out = io::BufWriter::new(io::stdout().lock());
        for game in &lib.games {
            if command == "profiles" && game.layout.is_none() {
                continue;
            }
            if !query.is_empty()
                && !game.name.to_lowercase().contains(&query)
                && !game.id.to_string().contains(&query)
                && !game
                    .layout
                    .as_ref()
                    .is_some_and(|l| l.title.to_lowercase().contains(&query))
            {
                continue;
            }
            let (title, mode) = game
                .layout
                .as_ref()
                .map_or(("-", "-"), |l| (l.title.as_str(), kind(l.siapi)));
            let result = writeln!(
                out,
                "{}\t{}\t{}\t{}\t{}",
                game.id,
                clean(&game.name),
                if game.installed { "已安装" } else { "-" },
                mode,
                clean(title)
            );
            if let Err(e) = result {
                return output_error(e);
            }
        }
        if let Err(e) = out.flush() {
            return output_error(e);
        }
    }
    Ok(())
}

fn output_error(e: io::Error) -> Result<(), String> {
    if e.kind() == io::ErrorKind::BrokenPipe {
        Ok(())
    } else {
        Err(e.to_string())
    }
}

fn kind(siapi: bool) -> &'static str {
    if siapi {
        "SIAPI"
    } else {
        "通用 / 键鼠"
    }
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}
