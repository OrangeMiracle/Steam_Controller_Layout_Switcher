# Steam 手柄方案切换器

手动让 Steam 持续使用指定游戏的手柄布局，也能查找和复制方案。当前版本为 Rust 0.2.8，界面基于 GTK4。

| 主界面 · 选择游戏与布局 | 设置 · 管理 Steam 联动 |
| :---: | :---: |
| [![主界面示例](assets/screenshots/main.png)](assets/screenshots/main.png) | [![设置页示例](assets/screenshots/settings.png)](assets/screenshots/settings.png) |

截图使用示例账号、游戏库和设备状态，点击可查看原图。

## 使用

1. 先登录 Steam，再打开本程序。
2. 选择游戏和手柄方案，点「锁定此方案」。
3. 需要时点「交还给 Steam」。

Windows 可选设置“尝试在 Steam 显示「游戏中」”默认关闭。开启后，锁定时会为原游戏尝试联动，无需启动游戏，交还时停止。

## 安装

从 [GitHub Releases](https://github.com/OrangeMiracle/Steam_Controller_Layout_Switcher/releases/latest) 下载对应平台的安装包，或按 [RUST.md 第 10 节](RUST.md#10-构建与复测) 自行构建。

- **Windows x64** 解压 ZIP，运行 `bin/scs-desktop.exe`。
- **Ubuntu 24.04 amd64** 在下载目录执行 `sudo apt install ./scs_0.2.8_amd64.deb`，再运行 `scs-desktop`。

## 更多

完整说明见 [RUST.md](RUST.md)，本项目采用 [MIT 许可证](LICENSE)。
