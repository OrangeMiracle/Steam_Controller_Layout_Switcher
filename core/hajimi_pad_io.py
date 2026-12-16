"""旧入口已停用。直接执行时立即退出，不读取输入或加载设备组件。"""


def run_bridge(*args, **kwargs):
    raise RuntimeError("已移除手柄转发，切换器仅支持静态 SDL 映射。")


if __name__ == "__main__":
    raise SystemExit(2)
