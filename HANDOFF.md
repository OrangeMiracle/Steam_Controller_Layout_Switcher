# Steam 手柄方案切换器：Rust 重写与 Linux 兼容层交接

## 1. 新需求（只有这两项）

1. **用 Rust 重写，目标是低占用。**
2. **做 Linux 兼容层。** 用户在 Ubuntu 桌面版上使用，环境是 GNOME + Wayland。

现有 Windows 版已经能用，是行为参照，不是必须逐项复刻的规格。下文其他内容都是建议或待验证问题，不是硬指标。不要替用户选框架，也不要设定资源阈值。

## 2. 现有功能

详见 `README.md`。

- **方案管理：** 读取 Steam 布局，列出「已有方案」，并检索游戏库。可把「自用SC」转换成纯 XInput 方案，写入指定游戏。
- 控制权由 `steam://forceinputappid/<id>` 锁定，`steam://forceinputappid/0` 交还 Steam，设置和托盘均可操作，未注册全局热键。下发不等于布局或游戏输入已生效。
- **遥测：** 显示手柄连接方式和电量，支持 USB、2.4G、底座、蓝牙。
- **基米包：** 启动器子进程环境映射，LAN 模式，兼容守护，蓝牙下让出强制锁。
- **游戏中状态：** 通过独立子进程走 Steam 本地 IPC 管道。
- **保护：** `2622380` 与 `413080` 的原文件只读。写入前自动做 `.bak` 滚动备份。

## 3. 源码入口

项目入口为 Windows 下的 Python/Tk 程序 `main.py`，主面板为 `ui/main_window.py`，托盘为 `ui/tray_icon.py`，下表是核心模块。

| 文件 | 职责 |
| :--- | :--- |
| `core/backend_service.py` | 后端门面，编排下列各模块并持久化设置 |
| `core/steam_scanner.py` | 找 Steam 目录与账号，解析 VDF/ACF/appinfo，建游戏库 |
| `core/vdf_converter.py` | 转换为纯 XInput 方案并安全写入 |
| `core/steam_ipc.py` | URL 下发，游戏中子进程管理 |
| `core/ingame_worker.py` | 游戏中守护子进程 |
| `core/log_watcher.py` | 增量读取 `console_log.txt` |
| `core/launcher_compat_guard.py` | 基米包抢锁后的补发守护 |
| `core/controller_telemetry.py`, `core/controller_routing.py` | 遥测，设备族与 Steam 输入策略 |
| `core/steam_input_policy.py` | 读取各游戏的 Steam 输入偏好，不写入 |
| `core/hajimi_*.py` | 基米包：布局转 SDL 映射、激活器、启动器、定制库核验 |
| `core/models.py` | 数据契约 |

`native/` 放定制 SDL3：

- `apply_patch.py` 给 SDL 3.4.18 打补丁。
- `build_sdl.py` 校验源包并构建。
- `scs_start_press.h` 实现按键定时释放。
- `SDL3-LICENSE.txt` 是 SDL 自有授权。

## 4. 平台依赖

以下大量依赖 Windows API，是适配层的主要工作量：

- 注册表和 `ctypes`。
- 命名互斥锁与 Job Object。
- HID 和 PnP 枚举。
- 托盘与窗口。

建议先拆成两层：

- **共用逻辑：** VDF 解析、转换、策略、布局转映射、守卫状态机。
- **OS 适配：** 路径与进程、HID、托盘、窗口、单实例、IPC。

## 5. 测试与验证状态

- 测试在 `tests/`，用 `unittest`，以离线构造数据为主。
- 上轮在 Windows 上离线运行 `python -B -m unittest discover -s tests`，143 项通过。**本轮未复测。**
- 实测记录：
  - `Start_Press` 单按键约 20ms，B/R4 已获用户实测。
  - 蓝牙 LAN 强制锁导致全无输入发生在另一台机器，手动交还立即恢复。
  - 最近的自动避让只做过离线验证，没有实机验证。
- 基线 Git 为 `dd888d2`，已含 MIT 授权，上一提交为 `b755bd8`。
- `dist` 与 `native/out` 产物未追踪。

## 6. 已知边界与禁区

- 复杂宏不支持，`Start_Press` 仅限单个按键。
- LAN 仅向本次启动器进程树传入 `SDL_GAMECONTROLLERCONFIG`，单键开始按压另通过官方 `SDL3_DYNAMIC_API` 选择定制库，非注入。启动本身不改游戏、Steam 或系统文件，用户明确部署布局时才会写入目标及索引。
- 不能串账号，也不能写死个人目录。
- 必须保护 `2622380` 和 `413080` 的原件。
- **历史上 ViGEmBus 导致过两次蓝屏，不要恢复虚拟驱动路径。** 这不归咎于毫秒值。
- 基米包能否采纳映射，取决于其版本与 SDL 加载情况，没有保证。

## 7. 建议先量化，再重写

先在现有 Windows 版上记录以下场景的 CPU、内存和唤醒次数：

- 空闲，只有托盘。
- 打开 UI。
- 手柄已连接。

这样 Rust 版有对照基线。资源目标由用户决定。

## 8. Linux（Ubuntu GNOME + Wayland）待验证问题

下面每一项都没有结论，不要断言支持：

- **托盘：** GNOME 默认没有托盘。没有托盘时用户如何切换和交还控制权？这个交互需要用户确认。
- **Steam 路径：** 原生安装与 Flatpak 的目录和账号目录是否一致，`steam://` URI 如何投递。
- **HID：** 读取遥测所需的 hidraw / udev 权限，能否做到只读被动采样。
- **输入与窗口：** Wayland 下全局快捷键和前台窗口检测受限。现有版本没有全局热键，不要因此新增需求。
- Proton 下 Windows 基米包与定制 SDL 动态库能否工作仍待验证。
- **基米包与 MOD：** 是否需要支持基米包，由用户决定。不要预设要移植 MOD。

## 9. 风险

- Windows 与 Linux 的 HID 和蓝牙行为不同，现有结论不能直接外推。
- Steam 目录差异可能影响账号识别，进而影响多库写入隔离。
- 重写容易遗漏保护逻辑和备份行为，这些需要用测试覆盖。

## 10. 建议最先做的小闭环

做一个只读的 Linux 原型：

1. 自动识别 Steam 目录和账号。
2. 离线列出游戏库。
3. 读取某个游戏的当前布局。
4. 输出到命令行。

这个闭环不写入文件，也不发送输入。它能同时验证 Rust 解析与 Linux 路径，并提供第一组占用数据。

## 11. 用户工作偏好（延续）

- 主进程负责协调。
- 后端用 Astra6.3 high，其余用 mid/low 子代理。
- 前端和文档用 `agent-delegate` 调 Claude Code Sonnet 5.5 high。
- 设计沿用 Material 3 Expressive。参考：
  - https://m3.material.io/
  - https://github.com/kyra-labs/m3exp-web
  - https://github.com/material-foundation/material-theme-builder
- 不要强加其他需求。
- 如果用户指定使用某个模型作为agent，听从用户的
