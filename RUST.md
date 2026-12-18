# Steam 手柄方案切换器 · Rust 版

Rust 版是新增入口：目标是低占用，并让 Windows 与 Ubuntu 24.04（GNOME + Wayland）共用同一套 GTK4 界面。旧的 Python/Tk 版（`main.py`、`core/`、`ui/`、`native/`）仍保留，说明见 [README.md](README.md)。两者功能**并不对等**，差异见第 11 节。

> [!IMPORTANT]
> **验证范围**：后端有离线单元与集成测试。界面做过两项运行验收：
> - Ubuntu 24.04 容器内的 Weston 13 原生 Wayland 会话：窗口、单实例、模拟 URI 与权限均通过。这**不是真实 GNOME 桌面，也没有接触硬件**。
> - Windows 上解压后可以运行，**未在干净机器上验证**。
>
> 没有用真实 Steam、真实手柄或真实基米包验证过，详见第 12 节。

## 1. 入口

| 入口 | 平台 | 说明 |
| :--- | :--- | :--- |
| `bin/scs-desktop.exe` | Windows x64 | GTK4 图形界面，解压 `dist/scs-windows-x64.zip` 后运行 |
| `bin/scs.exe` | Windows x64 | 命令行，同在该压缩包 |
| 应用菜单「Steam 手柄方案切换器」或 `scs-desktop` | Ubuntu 24.04 | GTK4 图形界面，由 `dist/scs_0.1.0_amd64.deb` 安装 |
| `scs` | Ubuntu 24.04 | 命令行，安装在 `/usr/bin` |

两端界面共用同一份 GTK4 源码和样式（`desktop/src/style.css`），只有启动与单实例入口不同。Rust 版没有虚拟驱动路径，也不使用 ViGEmBus。

**渲染器**：界面默认使用 Cairo（程序在 GTK 启动前设置 `GSK_RENDERER=cairo`）。用户已设置 `GSK_RENDERER`（包括设为空值）时一律尊重，不覆盖。程序自己加上的默认值不会传给它启动的子进程（如 `xdg-open`、基米包启动器）。

## 2. 安装与运行

### Windows x64

- 需要 **Microsoft Visual C++ 2015–2022 Redistributable (x64)**（VC++ x64 运行库）。打包脚本只复制 GTK 的 DLL，没有专门捆绑 VC++ 运行库，请在目标机器自行安装。
- 解压 `scs-windows-x64.zip` 到**短的英文路径**，运行 `bin/scs-desktop.exe`。解压运行已成功，但未在干净系统上验证。
- 压缩包不含基米包本体。只有打包时传入 `-PulseDll` 才会带 `bin/SwitcherSDL3.dll`（见第 9 节）。
- **单实例**：重复启动不会开第二个窗口，而是唤起并还原已运行的窗口，不会转移 Steam 控制权。无法唤起时弹出提示，请从任务栏切回原窗口。程序沿用旧版的单实例名称，因此**不要与 Python 旧版同时运行**。

### Ubuntu 24.04

在文件管理器双击 `dist/scs_0.1.0_amd64.deb`，或：

```sh
sudo apt install ./scs_0.1.0_amd64.deb
```

- 依赖由打包脚本用 `dpkg-shlibdeps` 生成，另加 `xdg-utils`、`adwaita-icon-theme`、`librsvg2-common`（图标和 SVG 加载）。apt 会自动安装。
- 安装后从应用菜单启动，或在终端运行 `scs-desktop`。
- **单实例**：窗口由 GTK 应用（ID `org.steamcontrollerswitcher.Desktop`）通过会话总线管理，再次启动会激活已有窗口。
- 桌面入口文件带独立的「交还给 Steam」动作，等同 `scs release`（见第 5 节）。

## 3. 命令行

```
scs [--root 目录] [--account 账号ID] [命令]
```

| 命令 | 作用 | 是否写入 |
| :--- | :--- | :--- |
| `list [关键词]` | 列出游戏库（默认命令），按名称、AppID、布局标题过滤 | 否 |
| `profiles [关键词]` | 仅列出有布局的游戏 | 否 |
| `show APPID` | 显示布局标题、类型与文件位置 | 否 |
| `status` | 显示 Steam 目录、账号、配置库、设备状态与最近加载日志 | 否 |
| `lock APPID` | 请求 Steam 锁定该游戏的当前布局，命令退出后仍保留 | 否，仅发 URI |
| `release` | 请求交还控制权，无需先扫描游戏库 | 否，仅发 URI |
| `deploy APPID --yes` | 把「自用SC」转换为纯 XInput 方案写入目标游戏 | **是** |

```sh
scs list dota
scs --account 12345678 show 570
scs lock 570          # 之后请在 Steam 中确认实际加载结果
scs release
scs deploy 570 --yes
```

- `list` 与 `profiles` 输出以制表符分隔：AppID、名称、是否已安装、类型（`SIAPI` 或 `通用 / 键鼠`）、布局标题。
- AppID 必须是非零十进制数字。`deploy` 没有 `--yes` 会被拒绝。
- `lock` 只表示请求已下发，**不保证**布局或游戏输入已生效。`deploy` 不发送锁定请求。
- 不带命令时只做离线读取。没有全局热键。

### 数据条件

CLI 需要本机有 Steam 的目录和账号数据，否则会明确报错，不会猜测：

- **Steam 目录**：`--root` > `SCS_STEAM_ROOT` > 自动识别。须为绝对路径且含 `steamapps`。
  - Windows 自动识别：注册表 `SteamPath`，其次 `Program Files (x86)\Steam`、`Program Files\Steam`。
  - Linux 自动识别：`~/.steam/steam`、`~/.steam/root`、`~/.steam/debian-installation`、`~/.local/share/Steam`、`$XDG_DATA_HOME/Steam`，以及 Flatpak 的 `~/.var/app/com.valvesoftware.Steam/` 下两个位置。找到不止一个不同目录时拒绝，要求指定 `--root`。
- **账号**：取当前登录账号。顺序为 Windows 注册表的活动用户、`config/loginusers.vdf`（`MostRecent`、时间戳、自动登录）、本机唯一的账号目录。无法唯一确认时拒绝。
- `--account` / `SCS_ACCOUNT` 只用于**核对**：与当前账号不符就报错，不会切换到别的账号。
- **配置库**：`steamapps/common/Steam Controller Configs/<账号>/config`。多个 Steam 库同时含有该账号配置、或账号目录是符号链接/联接点，均拒绝。
- 游戏库来自 `appmanifest_*.acf`、当前账号的布局索引和 `localconfig.vdf`，名称可选读取 appinfo 缓存。缓存缺失或损坏时回退到清单名称，不影响列表。
- 布局类型仅依据文件内容判断，不代表游戏一定会收到输入。

## 4. 账号和路径隔离

- 读取和写入都只作用于当前账号，不写死个人目录。
- `lock` 与 `deploy` 在动作前会重新扫描。账号、目录、配置库或布局路径与先前扫描不一致时中止并要求重新扫描。
- 写入前后各校验一次账号；目标目录和文件的每一级路径都会检查：拒绝符号链接、联接点、硬链接、非常规文件类型以及 Windows 文件别名（末尾 `.`/空格、含 `:`）。
- 离线集成测试覆盖：账号切换后旧扫描结果无法写入、指向其他账号受保护布局的硬链接被拒绝、扫描后被重定向的目标目录被拒绝（后者仅 Unix 用例）。

**界面中的持有状态**：只有本窗口成功发出锁定请求后才记为「持有」。

- 刷新后账号、Steam 目录、配置库都与之前相同：继续持有，关闭窗口时仍会交还。
- 账号或路径变化，或扫描失败：只清除本窗口的持有状态，**不会自动发出** `steam://forceinputappid/0`，以免误作用于另一账号。
- 此时仍可随时手动交还：「交还给 Steam」按钮在扫描失败时也可用，命令行 `scs release` 同样不依赖扫描。

## 5. 手动交还

- 窗口：顶部的「交还给 Steam」按钮。
- 命令行：`scs release`，向 Steam 请求交还（`steam://forceinputappid/0`）。
- Ubuntu：应用图标的右键动作「交还给 Steam」，同样执行 `scs release`，不需要先打开窗口。
- 关闭窗口时，若本窗口持有锁，会先发送交还请求再关闭；有操作进行中则等它完成。没有持有时直接关闭。
- 交还只是请求，是否生效请在 Steam 中确认。界面也只提示「已发送」。

URI 投递方式：

| 平台 | 方式 |
| :--- | :--- |
| Linux | `xdg-open steam://forceinputappid/<id>` |
| Windows `release` | `ShellExecuteW` 打开 URI |
| Windows `lock` | 查询系统注册的 `steam` 协议处理程序，必须是已扫描 Steam 目录下的 `steam.exe`，否则取消并报错，再直接调用它 |

Ubuntu 容器里用模拟的 URI 处理程序验证了 URI 内容与调用，没有连接真实 Steam。Flatpak 版 Steam 的目录会被识别，但 URI 实际投递未验证。

## 6. 部署保护与备份恢复

`deploy` 以当前账号的 `2622380`「自用SC」为源（缺失时回退到公共原版模板 `controller_base/templates/controller_neptune_nightreign_orig.vdf`），在内存中转换为纯 XInput 方案，写入 `config/<AppID>/controller_neptune.vdf`，并在 `configset_controller_neptune.vdf` 为目标登记 `autosave 1`。界面里先弹出确认框，显示目标游戏、账号与目录，确认后才写入；成功后自动刷新。

**拒绝的目标**：AppID `0`、`7`、`760`、`769`、`228980`、`241100`、`413080`、`413090`、`443510`、`2622380`，以及不在当前账号游戏库中的 AppID。`2622380` 与 `413080` 的原件另在路径层面禁止写入，界面里这两项显示「受保护」，部署按钮不可用，仍可锁定。

**保护机制**：

- 写入前取得独占锁文件 `.scs-deploy.lock`，先写临时文件，通过重命名生效。写入前确认文件仍是扫描时的内容，否则报「文件已变更，请重新扫描」。
- 索引中若目标已有工坊或模板选择，写入时只清除该目标的这类选择，其他游戏的条目保持不变。
- 设备专属索引 `configset_fx*.vdf` 中若有该目标的工坊或模板选择，其优先级更高，`deploy` 会**拒绝**并要求先在 Steam 中取消选择，不会改动设备索引。
- 索引文件格式异常（重复键、多根节点等）时不写入。
- 写入布局后若后续校验或索引替换失败，会回滚布局；回滚也失败时给出提示，请检查备份。

**备份**：被替换的布局和索引在同目录保存为 `*.vdf.scs-<数字>.bak`，每个文件保留最近 3 份。测试中连续写入 5 次后保留 3 份。目标原先没有布局时没有备份可存。

**恢复**：目前**没有**恢复命令，需手动操作。关闭 Steam，把需要的 `.bak` 复制回原文件名（`controller_neptune.vdf` 或 `configset_controller_neptune.vdf`），再启动 Steam。若目标原先没有布局，需手动删除新建的布局文件并取消索引中的 `autosave` 登记。操作前建议先另存当前文件。

## 7. 无托盘时的操作

GNOME 默认没有系统托盘，Rust 版**不依赖托盘**，也不提供托盘：

- 切换、锁定、交还都在窗口中完成；「状态与日志」按钮显示设备、账号、目录、最近加载的布局和本次操作记录（最近 60 条）。
- 快捷键：`F5` / `Ctrl+R` 刷新，`Ctrl+F` 搜索，`Ctrl+Q` 关闭。没有全局热键，Wayland 下的前台窗口检测与全局快捷键本版不做。
- 窗口被关掉后无后台驻留。需要交还时用窗口、`scs release` 或 Ubuntu 的「交还给 Steam」桌面动作。

## 8. Linux 的基米包置灰

基米包的启动、映射和守护仅 Windows 编译（`cfg(windows)`）。Linux 界面中，整行基米包区域（路径、仅静态映射、选择启动器、启动）置灰，显示「Linux 暂不支持基米包」，命令行也没有对应命令。Windows 基米包在 Proton 下能否配合定制 SDL 尚未验证。

Linux 设备状态只读 `/sys/bus/hid/devices`（厂商 `28DE`），不打开 hidraw，不需要额外权限。电量取自内核暴露的 `power_supply`，没有时显示「电量未知」。2.4G 接收器或底座在线并不说明手柄已连接，因此显示「手柄连接未知」。

## 9. Windows 基米包：静态映射与单键模式

仅 Windows。界面中选择启动器（路径保存在 `%LOCALAPPDATA%\scs\launcher.txt`，仅此一个路径），可勾选「仅静态映射」，点「启动」先弹出预览框，确认后才启动；启动时重新扫描并重新核对，账号、目录或布局有变化就要求重新预览。

- 启动器和游戏必须已退出；仅检测到第三方手柄时按普通方式启动，不加映射。
- 只读取 `2622380` 的当前布局，只转换二代 Steam Controller 布局的**基础预设**。
- 映射仅通过环境变量传入**本次启动器进程树**（`SDL_GAMECONTROLLERCONFIG`），不修改 Steam、系统或游戏文件。
- 若已存在 `SDL_GAMECONTROLLERCONFIG*`、`SDL3_DYNAMIC_API` 等相关环境变量，拒绝并提示使用原启动方式。
- **仅限局域网（LAN）**。基米包是否采纳映射取决于其版本与 SDL 加载情况，没有保证。

两种模式：

| 模式 | 行为 |
| :--- | :--- |
| **静态映射** | 只做换键。「开始按压」跟随实体键，按住不松开，不会自动弹起。无需额外 DLL |
| **单键开始按压** | 仅限单个数字键、无延时/切换/循环/长按/双击等的普通绑定；约 20 ms 自动松开，按住不连发。需要随附的 `SwitcherSDL3.dll` |

边界：

- 不支持宏、定时序列、动作层、键鼠绑定和复杂绑定，这些在预览中给出警告，对应实体键保持原样。不是 Steam 原生输入。
- 没有可用的单键时自动使用静态映射；也可手动勾选仅静态映射。
- `SwitcherSDL3.dll` 必须与程序同目录，路径短、无逗号、无链接，并通过内置 SHA-256 校验。校验失败，或环境变量禁用了 HIDAPI 时，单键模式被拒绝，请改用静态映射。它通过官方 `SDL3_DYNAMIC_API` 选择，**不是注入**。
- `Start_Press` 约 20 ms 的实测记录来自 Python 旧版（B/R4），Rust 版未做实机验证。

**守护**（仅在本次成功启动带映射的启动器后创建，界面约每 500 ms 检查一次）：只对新日志触发，并保守处理。

| 守护结论 | 界面动作 |
| :--- | :--- |
| `Release` | 确认存在有效 LAN 进程、本次 SDL 已初始化、二代 Steam Controller 蓝牙实际在线时，让出本次对 `2622380` 的锁，避免蓝牙下全无输入。有操作进行中或正在扫描时跳过，并提示检查输入 |
| `Reassert` | 启动器改写了锁定指令且当前不是二代蓝牙时，补发本窗口原本持有的锁 |
| `TakenOver` | 检测到别的程序接管：只忘记本窗口的持有状态，**不发** `/0`，退出时保留当前控制权 |
| `Stop` | 停止守护 |

守护本身只给出动作请求，由界面执行。不保证输入一定恢复；整合包版本变化导致检测不到时，请手动交还。

## 10. 构建与复测

### Windows

要求：Gvsbuild 2026.10.0 生成的 GTK4 x64 MSVC 运行时、PowerShell 7、Rust 与 VS Build Tools（用 `dumpbin` 收集依赖 DLL）。

```powershell
pwsh packaging/windows.ps1 -GtkRoot <GTK 根目录>
pwsh packaging/windows.ps1 -GtkRoot <GTK 根目录> -PulseDll <SwitcherSDL3.dll>
```

`-PulseDll` 可选，传入后核对 SHA-256，再复制为 `bin/SwitcherSDL3.dll` 并附 SDL 授权。脚本在 `build/` 下新建带 GUID 的目录组装，避免带入旧 DLL。产物是 `dist/scs-windows-x64.zip`。

### Ubuntu 24.04

要求 rustup 安装的最新 stable，以及：

```sh
sudo apt install build-essential pkg-config libgtk-4-dev dpkg-dev
sh packaging/ubuntu.sh
```

脚本在系统临时目录（`mktemp -d`）组装，结束后清理，不修改 `/usr` 或 Steam。`dpkg-dev` 提供 `dpkg-shlibdeps`，用来生成依赖。产物是 `dist/scs_0.1.0_amd64.deb`（版本取自 `Cargo.toml`，架构取自本机）。

### 复测

```sh
cargo test --locked
cargo test --locked --manifest-path desktop/Cargo.toml
```

均为离线构造数据：VDF 解析与转换、账号隔离、受保护目标、备份数量、索引异常、设备索引优先级、日志归属、HID 识别、基米包映射和守护判定，以及界面「仅同账号同路径才保留持有」的状态判定。Linux 专属用例只在 Linux 运行，Windows 专属用例只在 Windows 运行。各平台用例数量会变化，**以最新一次运行输出为准**，本文不记录具体数字。

离线命令行扫描实测（临时目录、账号 42、1000 份 ACF，各 10 次，不含 GUI、真实 Steam 和后台驻留）：

| 环境 | 墙钟中位 | 峰值内存 |
| :--- | :--- | :--- |
| Ubuntu 24.04 容器 | 4.21 ms | 约 2.5–2.6 MiB（RSS） |
| Windows | 94.12 ms | 约 8.4–8.6 MiB（峰值工作集） |

两处文件系统和测量方式不同，数值不宜互相比较，也不代表 GUI 占用。复现脚本见 `build/delegate/bench-notes.md`。

## 11. 新版与 Python 旧版的差异

| 项目 | Rust 版 | Python 旧版 |
| :--- | :--- | :--- |
| 界面 | GTK4，Windows/Ubuntu 共用；无托盘 | Tk Canvas，仅 Windows，托盘常驻 |
| 命令行 | 有（`scs`） | 无（仅启动参数 `--tray`/`--minimized`） |
| 部署「自用SC」 | 仅写入，不自动锁定；保护 ID 更多；设备索引优先级检查；失败回滚 | 写入后立即下发锁定 |
| 控制权 | 手动锁定和交还；账号变化不自动发 `/0`；无「自动恢复」等待逻辑 | 含 Steam 输入策略读取、自动暂停与恢复 |
| 基米包 | 仅 Windows：静态与单键模式，守护；Linux 整行置灰 | Windows，含「仅静态启动」与旧守护 |
| 遥测 | 只读检测设备与电量，Linux 读 sysfs | 含电压、多级状态胶囊、实时刷新 |
| 游戏中状态（IPC） | 无 | 有 |
| 侧边方案窗、纯 XInput 代理槽位 | 无 | 有 |
| 单实例 | Windows 互斥体加事件唤起；Linux 由 GtkApplication 处理 | 命名互斥锁 |
| 设置 | 仅 Windows 保存基米包启动器路径，不保存其他设置 | `settings.json` |
| 虚拟驱动 | 无 | 无 |

## 12. 未验证项

- 真实 GNOME 桌面（Mutter）下的窗口、字体、主题表现；Weston 容器验收不能代替。
- 真实手柄、2.4G、底座、蓝牙下的设备与电量识别，Linux 内核是否暴露对应的 `power_supply`。
- 真实 Steam 对 `steam://forceinputappid` 的响应，以及 `deploy` 后 Steam 是否按预期选用新布局；Flatpak Steam 的 URI 投递。
- 基米包采纳映射、单键 20 ms 弹起、蓝牙让出锁，均未在 Rust 版上实机验证；Proton 下的行为同样未验证。
- Windows 干净机器上的 VC++ 运行库依赖与 GTK 运行时完整性；Windows 实机下的单实例唤起细节。
- 没有 Rust 版 GUI 的资源占用数据（CPU、内存、唤醒次数）。

不要在 Rust 版上假设上述任何一项已经成立。

## 13. 许可

MIT。SDL3 适用其[独立许可](native/SDL3-LICENSE.txt)。
