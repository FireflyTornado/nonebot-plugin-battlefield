from .bf1_details import (
    ClassStats,
    DetailEntry,
    DetailStats,
    ModeStats,
    VehicleStats,
    WeaponStats,
    equipment_matches,
    rank_equipment,
)
from .bf1_stats import BF1Stats
from .commands import EQUIPMENT_USAGE
from .gametools import Failure
from .names import bilingual_name

HELP = "\n".join(
    (
        "战地查询指令",
        "/bfbind <EAID>  保存或更换查询账户",
        "/bfunbind  解除绑定",
        "/bfme  查看绑定",
        "/bf1 stats [玩家]  基础战绩（别名 战绩）",
        "/bf1 weapons [玩家]  武器战绩（别名 武器）",
        "/bf1 vehicles [玩家]  载具战绩（别名 载具）",
        "/bf1 vehicles [玩家] --by-category  按载具类别汇总（PC）",
        "/bf1 classes [玩家]  兵种战绩（别名 兵种）",
        "/bf1 modes [玩家]  游戏模式（别名 模式）",
        "玩家可填 EAID 或 #PersonaID，省略时使用绑定。",
        "战绩与服务器查询默认发图。加 --text 使用原文字输出。",
        "装备图片每行一件，默认 10 件。可加 --limit 1–10 调整数量。",
        "装备文字默认前 10 项。" + EQUIPMENT_USAGE,
        '/bf1 weapons --name "SMLE MKIII"',
        '/bf1 servers "服务器关键词"  搜索（别名 服务器）',
        "搜索可加 --region、--mode、--slots、--platform 或 --limit 1–10，默认 5 条。",
        "/bf1 server <GameID>  详情（别名 服务器详情），可加 --rotation 或 --settings。",
        "/bf1 status  在线统计（别名 在线）。详情与在线均可加 --platform pc|ps4|xboxone。",
        "/bfhelp  查看帮助",
    )
)
NO_BINDING = "你还没有绑定 EA 账户。请使用 /bfbind <EAID> 绑定。"
INVALID_EAID = "EAID 应为 4–16 位英文字母、数字、下划线或连字符，且至少含一个字母或数字。"
INVALID_PERSONA_ID = "Persona ID 请写成 # 加正整数，例如 #794397421。数字须在 1–9223372036854775807 之间，且无前导零。"
DB_UNAVAILABLE = "战地插件的账户数据库暂时不可用，请稍后再试。"
ERROR_MESSAGES = {
    Failure.IDENTITY_MISMATCH: "无法核实返回的玩家身份。请核对 EAID，或使用已核实的 #PersonaID 查询。",
    Failure.NOT_FOUND: "在当前平台找不到该《战地1》玩家，请检查 EAID 或 Persona ID。",
    Failure.NAME_UNVERIFIED: "名称索引未能核实该 EAID，请核对名称或使用 #PersonaID 查询。",
    Failure.TIMEOUT: "GameTools 查询超时，请稍后再试。",
    Failure.RATE_LIMITED: "GameTools 查询受到限流，请稍后再试。",
    Failure.API_UNAVAILABLE: "GameTools 暂时不可用，请稍后再试。",
    Failure.INVALID_DATA: "GameTools 返回的战绩数据异常，请稍后再试。",
    Failure.UNAUTHORIZED: "数据源认证暂时不可用，请联系管理员。",
    Failure.FORBIDDEN: "数据源暂未授权此查询，请联系管理员。",
    Failure.UNSUPPORTED: "当前平台没有可用的数据源支持此查询。",
    Failure.AMBIGUOUS_IDENTITY: "找到多个精确匹配的玩家。请核实后使用 #PersonaID 查询。",
    Failure.INCOMPLETE_CATEGORY: "当前响应无法验证载具类别汇总。可去掉 --by-category 查询型号。",
    Failure.BUSY: "战绩查询繁忙，请稍后再试。",
}
DETAIL_TITLES = {"weapons": "武器", "vehicles": "载具", "classes": "兵种", "modes": "游戏模式"}
MAX_DETAIL_MESSAGE = 1800


def source_label(source: str, used_backup: bool = False) -> str:
    return f"数据来源 {source}" + ("（备用）" if used_backup else "")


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
    lines.append(source_label(stats.source, stats.used_backup))
    return "\n".join(lines)


def _entry_label(entry: DetailEntry) -> str:
    groups = {
        WeaponStats: "weapons",
        VehicleStats: "vehicles",
        ClassStats: "classes",
        ModeStats: "modes",
    }
    name = bilingual_name(groups[type(entry)], entry.name)
    if isinstance(entry, (WeaponStats, VehicleStats)) and entry.category:
        return f"{name}（{bilingual_name('categories', entry.category)}）"
    return name


def _entry_line(entry: DetailEntry, rank: int | None) -> str:
    prefix = f"{rank}. " if rank is not None else "• "
    parts = [prefix + _entry_label(entry)]
    if isinstance(entry, ModeStats):
        counts = (("胜", entry.wins), ("负", entry.losses), ("得分", entry.score))
        ratios = (
            (
                "胜率",
                entry.win_percent if entry.win_percent is not None else entry.reported_win_percent,
                "%",
            ),
        )
    else:
        counts = (("击杀", entry.kills),)
        ratios = (("KPM", entry.kpm, ""),)
        if isinstance(entry, WeaponStats):
            counts += (("爆头击杀", entry.headshot_kills),)
            ratios += (
                (
                    "命中率",
                    entry.accuracy_percent
                    if entry.accuracy_percent is not None
                    else entry.reported_accuracy_percent,
                    "%",
                ),
                (
                    "爆头率",
                    entry.headshot_percent
                    if entry.headshot_percent is not None
                    else entry.reported_headshot_percent,
                    "%",
                ),
            )
        elif isinstance(entry, VehicleStats):
            counts += (("摧毁载具", entry.destroyed),)
            if entry.is_category and entry.kills is not None:
                counts += (("★", entry.kills // 100),)
        elif isinstance(entry, ClassStats):
            counts += (("得分", entry.score),)
    parts.extend(f"{name} {value:,}" for name, value in counts if value is not None)
    if not isinstance(entry, ModeStats) and entry.seconds_played is not None:
        parts.append(f"时长 {_duration(entry.seconds_played)}")
    parts.extend(
        f"{name} {value:.2f}{suffix}" for name, value, suffix in ratios if value is not None
    )
    return "｜".join(parts)


def format_details(
    stats: DetailStats,
    platform: str,
    *,
    limit: int,
    equipment_name: str | None = None,
) -> str:
    title = DETAIL_TITLES[stats.kind]
    lines = [f"《战地1》{title}战绩（{platform.upper()}）"]
    if stats.player_name is not None:
        lines.append(f"玩家 {stats.player_name}")
    lines.append(source_label(stats.source, stats.used_backup))
    if not stats.entries:
        return "\n".join([*lines, f"暂无{title}战绩。"])
    if equipment_name is not None:
        matches = equipment_matches(stats.entries, equipment_name)
        if not matches:
            return "\n".join([*lines, "未找到名称完全匹配的装备。请使用战绩列表中的完整名称。"])
        if len(matches) > 1:
            lines.append(f"找到 {len(matches)} 条同名装备记录，无法唯一确定。")
            lines.extend(f"• {_entry_label(entry)}" for entry in matches[:3])
            if len(matches) > 3:
                lines.append("仅列出前 3 条同名记录。")
            return "\n".join(lines)
        return "\n".join([*lines, _entry_line(matches[0], None)])

    if stats.kind in {"weapons", "vehicles"}:
        entries = rank_equipment(stats.entries)
    else:
        entries = [(None, entry) for entry in stats.entries]
    length = sum(len(line) + 1 for line in lines)
    displayed = 0
    for rank, entry in entries[:limit]:
        line = _entry_line(entry, rank)
        if length + len(line) + 1 > MAX_DETAIL_MESSAGE - 32:
            break
        lines.append(line)
        length += len(line) + 1
        displayed += 1
    if displayed < len(entries):
        lines.append(f"显示 {displayed} / {len(entries)} 条。")
    return "\n".join(lines)
