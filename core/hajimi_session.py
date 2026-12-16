"""旧入口已停用。直接执行时立即退出，不读取输入或加载设备组件。"""


class HajimiSession:
    @classmethod
    def start(cls, *args, **kwargs):
        raise RuntimeError("已移除手柄转发，无法创建会话。")


if __name__ == "__main__":
    raise SystemExit(2)
