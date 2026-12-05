import sqlite3

from nonebot import get_driver, get_plugin_config, logger, on_command
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    Message,
    MessageEvent,
    MessageSegment,
)
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot.plugin import PluginMetadata
from nonebot.rule import is_type
from pydantic import ValidationError

from .bf1 import BF1Service, BF1Stats, InvalidPersonaID, NoBinding
from .bf1_servers import ServerQuery, ServerRequest
from .bindings import BindingService, InvalidEAID
from .commands import InvalidQuery, QueryCommand, parse_command
from .config import Config
from .database import BindingDatabase, UserKey
from .formatting import (
    DB_UNAVAILABLE,
    ERROR_MESSAGES,
    HELP,
    INVALID_EAID,
    INVALID_PERSONA_ID,
    NO_BINDING,
    format_details,
    format_stats,
)
from .gametools import Failure, GameToolsClient, GameToolsError
from .server_formatting import format_server_result

__plugin_meta__ = PluginMetadata(
    name="战地系列查询",
    description="绑定 EAID 并查询《战地1》玩家战绩和服务器信息",
    usage=HELP,
    type="application",
    config=Config,
    supported_adapters={"~onebot.v11"},
)

try:
    config = get_plugin_config(Config)
except ValidationError as exc:
    invalid_fields = ", ".join(str(error["loc"][0]) for error in exc.errors())
    logger.error("[Battlefield] 插件配置无效 {}", invalid_fields)
    raise RuntimeError("Battlefield 插件配置无效") from None

driver = get_driver()
# 某些宿主只在加载插件期间切换到其配置目录。
database = BindingDatabase(config.battlefield_db_path.absolute())
bindings: BindingService | None = None
bf1_service: BF1Service | None = None


@driver.on_startup
async def startup() -> None:
    global bindings, bf1_service
    try:
        bf1_service = BF1Service(GameToolsClient(config), None, config)
    except ValueError as exc:
        logger.error("[Battlefield] 查询服务初始化失败（{}）", type(exc).__name__)
    try:
        await database.initialize()
        bindings = BindingService(database)
        if bf1_service is not None:
            bf1_service.bindings = bindings
    except (OSError, sqlite3.Error, ValueError) as exc:
        logger.error("[Battlefield] 绑定数据库初始化失败（{}）", type(exc).__name__)


@driver.on_shutdown
async def shutdown() -> None:
    global bindings, bf1_service
    service, bf1_service, bindings = bf1_service, None, None
    if service is not None:
        await service.aclose()


onebot_rule = is_type(MessageEvent)
COMMAND_ARG = CommandArg()
bfbind = on_command("bfbind", rule=onebot_rule, force_whitespace=True, priority=10, block=True)
bfunbind = on_command("bfunbind", rule=onebot_rule, force_whitespace=True, priority=10, block=True)
bfme = on_command("bfme", rule=onebot_rule, force_whitespace=True, priority=10, block=True)
bfhelp = on_command("bfhelp", rule=onebot_rule, force_whitespace=True, priority=10, block=True)
bf1_command = on_command("bf1", rule=onebot_rule, force_whitespace=True, priority=10, block=True)


async def _binding_user(matcher: type[Matcher], bot: Bot, event: MessageEvent) -> UserKey:
    if isinstance(event, GroupMessageEvent) and (event.anonymous or event.sub_type == "anonymous"):
        await matcher.finish("匿名消息无法识别账户绑定。可用 /bf1 stats <EAID> 直接查询。")
    return bot.adapter.get_name(), event.get_user_id()


def _args(message: Message) -> list[str] | None:
    if any(segment.type != "text" for segment in message):
        return None
    return message.extract_plain_text().split()


@bfbind.handle()
async def handle_bind(bot: Bot, event: MessageEvent, message: Message = COMMAND_ARG) -> None:
    args = _args(message)
    if args is None or len(args) != 1:
        await bfbind.finish("用法 /bfbind <EAID>")
    if bindings is None:
        await bfbind.finish(DB_UNAVAILABLE)
    eaid = args[0]
    try:
        result = await bindings.bind(await _binding_user(bfbind, bot, event), eaid)
    except InvalidEAID:
        await bfbind.finish(INVALID_EAID)
    except sqlite3.Error as exc:
        logger.error("[Battlefield] 数据库写入绑定失败（{}）", type(exc).__name__)
        await bfbind.finish(DB_UNAVAILABLE)
    replies = {
        "created": f"已绑定 EAID {eaid}。绑定仅供快捷查询。",
        "unchanged": f"你已绑定 EAID {eaid}。",
        "replaced": f"已将绑定更新为 EAID {eaid}。",
    }
    await bfbind.finish(MessageSegment.text(replies[result]))


@bfunbind.handle()
async def handle_unbind(bot: Bot, event: MessageEvent, message: Message = COMMAND_ARG) -> None:
    if _args(message) != []:
        await bfunbind.finish("用法 /bfunbind")
    if bindings is None:
        await bfunbind.finish(DB_UNAVAILABLE)
    try:
        removed = await bindings.unbind(await _binding_user(bfunbind, bot, event))
    except sqlite3.Error as exc:
        logger.error("[Battlefield] 数据库解除绑定失败（{}）", type(exc).__name__)
        await bfunbind.finish(DB_UNAVAILABLE)
    await bfunbind.finish("已解除 EA 账户绑定。" if removed else NO_BINDING)


@bfme.handle()
async def handle_me(bot: Bot, event: MessageEvent, message: Message = COMMAND_ARG) -> None:
    if _args(message) != []:
        await bfme.finish("用法 /bfme")
    if bindings is None:
        await bfme.finish(DB_UNAVAILABLE)
    try:
        eaid = await bindings.get(await _binding_user(bfme, bot, event))
    except sqlite3.Error as exc:
        logger.error("[Battlefield] 数据库读取绑定失败（{}）", type(exc).__name__)
        await bfme.finish(DB_UNAVAILABLE)
    await bfme.finish(MessageSegment.text(f"当前绑定 EAID {eaid}。" if eaid else NO_BINDING))


@bfhelp.handle()
async def handle_help(message: Message = COMMAND_ARG) -> None:
    await bfhelp.finish(MessageSegment.text(HELP if _args(message) == [] else "用法 /bfhelp"))


@bf1_command.handle()
async def handle_bf1(bot: Bot, event: MessageEvent, message: Message = COMMAND_ARG) -> None:
    plain_text = (
        message.extract_plain_text() if all(segment.is_text() for segment in message) else None
    )
    try:
        query = parse_command(plain_text)
    except InvalidQuery as exc:
        await bf1_command.finish(str(exc))
    service = bf1_service
    if service is None:
        await bf1_command.finish("战地插件暂时不可用，请稍后再试。")
    if not isinstance(query, QueryCommand):
        await _handle_server_query(service, query)
        return
    try:
        user = await _binding_user(bf1_command, bot, event) if query.player is None else None
        result = await service.query_for(user, query.kind, query.player)
    except NoBinding:
        await bf1_command.finish(
            f"{NO_BINDING}\n也可使用 /bf1 {query.kind} <EAID 或 #PersonaID> 直接查询。"
        )
    except InvalidEAID:
        await bf1_command.finish(INVALID_EAID)
    except InvalidPersonaID:
        await bf1_command.finish(INVALID_PERSONA_ID)
    except GameToolsError as exc:
        await bf1_command.finish(ERROR_MESSAGES[exc.reason])
    except sqlite3.Error as exc:
        logger.error("[Battlefield] 战绩查询读取绑定失败（{}）", type(exc).__name__)
        await bf1_command.finish(DB_UNAVAILABLE)
    if isinstance(result, BF1Stats):
        reply = format_stats(result, service.platform)
    else:
        reply = format_details(
            result, service.platform, limit=query.limit, equipment_name=query.equipment_name
        )
    await bf1_command.finish(MessageSegment.text(reply))


async def _handle_server_query(service: BF1Service, query: ServerRequest) -> None:
    try:
        result = await service.query_server(query)
    except GameToolsError as exc:
        reason = exc.reason
        if reason is Failure.NOT_FOUND and isinstance(query, ServerQuery):
            reply = "在当前平台无法查询该 GameID，服务器可能已关闭或 GameID 已失效。请重新搜索。"
        elif reason is Failure.INVALID_DATA:
            reply = "GameTools 返回的服务器数据异常，请稍后再试。"
        elif reason is Failure.BUSY:
            reply = "战地查询繁忙，请稍后再试。"
        else:
            reply = ERROR_MESSAGES[
                Failure.API_UNAVAILABLE if reason is Failure.NOT_FOUND else reason
            ]
        await bf1_command.finish(reply)
    await bf1_command.finish(MessageSegment.text(format_server_result(result, query)))
