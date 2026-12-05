import nonebot
from nonebot.adapters.onebot.v11 import Adapter

nonebot.init(
    driver="~websockets",
    command_start={"/"},
    onebot_v11_ws_urls=[],
    log_level="WARNING",
    _env_file=(),
)
driver = nonebot.get_driver()
driver.register_adapter(Adapter)
plugin = nonebot.load_plugin("nonebot_plugin_battlefield")
if plugin is None:
    raise RuntimeError("NoneBot failed to load nonebot_plugin_battlefield")
