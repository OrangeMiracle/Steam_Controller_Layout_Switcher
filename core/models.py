"""前后端冻结数据模型契约 (core/models.py — v1.3)。

全量启用 @dataclass(slots=True) 消除每实例 __dict__ 哈希表开销，显著降低常驻内存。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(slots=True)
class GameSavedScheme:
    scheme_id: str               # 唯一稳定标识，如 "local:2622380:controller_neptune.vdf"、"workshop:<发布文件ID>"
    app_id: str                  # 归属逻辑游戏 AppID
    title: str                   # 方案显示标题
    description: str             # 方案简述
    source_type: str             # "active" | "workshop"
    source_label: str            # "Steam 当前布局" / "创意工坊·云端"
    vdf_path: str                # 源文件绝对路径 (只读)
    original_is_siapi: bool      # 源文件是否含 SIAPI game_action
    can_auto_xinput: bool        # 是否可自动无损编译为纯 XInput 代理生效
    is_selected: bool = False    # 是否为当前选中的子方案
    last_modified: float = 0.0


@dataclass(slots=True)
class ControllerProfile:
    app_id: str                  # 目录名/AppID, 如 "3167020", "2622380", "413080", "minecraft"
    game_name: str               # 易读游戏名 (优先简体中文名)
    vdf_title: str               # VDF 方案标题 (自动解引用 #Title -> schinese/english)
    vdf_description: str         # VDF 方案描述
    vdf_path: str                # 配置文件绝对路径
    controller_type: str         # 如 "controller_triton"
    is_siapi: bool               # True = 含 "game_action " / "game_action_analog " / "gameactions"
    is_desktop: bool             # True if app_id == "413080"
    is_protected: bool           # True if app_id in ("2622380", "413080")
    is_shortcut: bool            # True if 非数字目录或快捷方式
    force_id: str                # 发送给 steam://forceinputappid/<force_id> 的目标 ID
    last_modified: float         # 修改时间戳
    scheme_count: int = 1        # v1.2: 该游戏在本机发现的可用方案总数 (>1 支持多方案选择)
    selected_scheme_id: str = "" # v1.2: 当前选中子方案 ID
    selected_scheme_title: str = "" # v1.2: 当前选中子方案标题


@dataclass(slots=True)
class SteamGameItem:
    app_id: str                  # 数字 AppID 字符串
    name: str                    # 主显示名 (优先简体中文)
    name_en: str                 # 英文名
    name_cn: str                 # 简体中文名
    is_installed: bool           # 本地是否已安装
    has_neptune_config: bool     # config\<app_id>\controller_neptune.vdf 是否已存在
    active_vdf_path: str         # ...\config\<app_id>\controller_neptune.vdf
    current_vdf_title: str       # 当前已启用 VDF 的标题 (无则 "")
    current_is_siapi: bool       # 当前已启用 VDF 是否为 SIAPI
    is_protected: bool           # True if app_id in ("2622380", "413080")


@dataclass(slots=True)
class EffectiveStatus:
    control_mode: str            # "steam" | "software"
    target_app_id: str           # 软件当前锁定的目标 AppID ("0" 或 "" 表示交还 Steam)
    target_display_name: str     # 软件锁定目标显示名
    effective_app_id: str        # console_log.txt 最新 Loaded Config 的 AppID
    effective_game_name: str     # 实际生效游戏名
    effective_vdf_title: str     # 实际生效 VDF 标题
    effective_vdf_path: str      # 实际生效 VDF 路径
    effective_is_siapi: bool     # 实际生效 VDF 是否为 SIAPI
    effective_timestamp: str     # 最新 Loaded Config 时间 (如 "10:25:18")
    last_url_cmd: str            # 最新检测到的 forceinputappid URL
    pending_wake: bool           # True = 已下发锁定，尚未确认目标配置加载
    ingame_active_app_id: str    # 当前正在模拟「Steam 游戏中」的 AppID ("" 表示未模拟)
    ingame_active_name: str      # 当前正在模拟「Steam 游戏中」的游戏名
    # v1.1 新增：手柄硬件在线状态与实时电量遥测（全部带默认值，100% 向后兼容）
    controller_conn_state: str = "offline"       # "wired" | "docked" | "wireless" | "bluetooth" | "sleeping" | "offline"
    controller_is_connected: bool = False        # True if controller_conn_state in ("wired", "docked", "wireless", "bluetooth")
    controller_status_text: str = "手柄未连接"    # 如 "2.4G 无线" / "USB 有线" / "底座充电" / "蓝牙已连" / "休眠待机" / "手柄未连接"
    battery_percent: Optional[int] = None        # 0..100 精确百分比（无读数时为 None）
    battery_voltage_mv: Optional[int] = None     # 实时电池毫伏电压，如 3975（无读数时为 None）
    battery_is_charging: bool = False            # True = 充电中 / 底座供电中
    battery_is_cached: bool = False              # True = 手柄当前休眠，展示的是休眠前最后一次缓存电量
    # v1.2 新增：当前上下文多方案切换与透明纯 XInput 代理状态（全部带默认值）
    context_app_id: str = ""                     # 顶部状态内框右侧 '>' 关联的游戏 AppID
    context_game_name: str = ""                  # 关联游戏名
    context_scheme_count: int = 0                # 该游戏可用方案总数 (> 1 时显示 '>')
    active_scheme_id: str = ""                   # 当前选中的子方案 ID
    active_scheme_title: str = ""                # 当前选中的子方案标题
    using_xinput_proxy: bool = False             # Steam 日志确认加载指定代理文件，不代表游戏收到了 XInput
    proxy_app_id: str = ""                       # 下发目标槽位 AppID，等待加载期间也保留
    input_route_notice: str = ""                 # 原游戏的 Steam 输入偏好及本次设备路由结果
    input_resume_pending: bool = False           # 本会话中已持有的锁因设备偏好暂停，可手动取消
    hajimi_status: str = ""                     # 上次请求启动基米包的结果


@dataclass(slots=True)
class AppSettings:
    control_mode: str = "steam"              # "steam" | "software"
    selected_app_id: str = ""                # 当前选中的游戏 AppID
    auto_set_ingame_status: bool = False     # 自动把当前选中的游戏设置 Steam 状态为「游戏中」
    release_on_exit: bool = True             # 退出时自动交还给 Steam 控制 (forceinputappid/0)
    minimize_to_tray_on_close: bool = True   # 关闭面板时最小化到系统托盘
    steam_root: str = ""                    # 启动时检测，空值表示本机未定位到 Steam
    account_id: str = "0"
    selected_schemes: dict[str, str] = field(default_factory=dict)  # v1.2: {app_id: scheme_id}
    proxy_pool_app_ids: list[str] = field(default_factory=list)     # v1.2: 预注册的 10 个空闲自有代理槽位 AppID
    launcher_compat_mode: bool = True                               # v1.3: 「基米包手柄方案兼容」独立守护开关（默认开启）
    hajimi_exe_path: str = ""                                      # 用户选择的基米包启动器绝对路径
