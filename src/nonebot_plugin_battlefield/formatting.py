from .bf1 import BF1Stats
from .gametools import Failure

HELP = "\n".join(
    (
        "战地查询指令",
        "/bfbind <EAID>  保存或更换查询账户",
        "/bfunbind  解除绑定",
        "/bfme  查看绑定",
        "/bf1 stats [EAID]  查询《战地1》基础战绩",
        "/bfhelp  查看帮助",
    )
)
NO_BINDING = "你还没有绑定 EA 账户。请使用 /bfbind <EAID> 绑定。"
INVALID_EAID = "EAID 应为 4–16 位英文字母、数字、下划线或连字符，且至少含一个字母或数字。"
DB_UNAVAILABLE = "战地插件的账户数据库暂时不可用，请稍后再试。"
ERROR_MESSAGES = {
    Failure.NOT_FOUND: "在当前平台找不到该《战地1》玩家，请检查 EAID。",
    Failure.TIMEOUT: "GameTools 查询超时，请稍后再试。",
    Failure.RATE_LIMITED: "GameTools 查询受到限流，请稍后再试。",
    Failure.API_UNAVAILABLE: "GameTools 暂时不可用，请稍后再试。",
    Failure.INVALID_DATA: "GameTools 返回的战绩数据异常，请稍后再试。",
    Failure.BUSY: "战绩查询繁忙，请稍后再试。",
}


def _duration(seconds: int) -> str:
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours} 小时 {minutes} 分 {seconds} 秒"


def format_stats(stats: BF1Stats, platform: str) -> str:
    lines = [f"《战地1》基础战绩（{platform.upper()}）"]
    if stats.player_name is not None:
        lines.append(f"玩家 {stats.player_name}")
    if stats.rank is not None:
        lines.append(f"等级 {stats.rank}")
    if stats.seconds_played is not None:
        lines.append(f"游戏时长 {_duration(stats.seconds_played)}")
    for label, count in (("击杀", stats.kills), ("死亡", stats.deaths)):
        if count is not None:
            lines.append(f"{label} {count:,}")
    for label, value in (("K/D", stats.kd), ("KPM", stats.kpm), ("SPM", stats.spm)):
        if value is not None:
            lines.append(f"{label} {value:,.2f}")
    if stats.win_percent is not None:
        lines.append(f"胜率 {stats.win_percent:.2f}%")
    return "\n".join(lines)
