"""Chat-changeable switches and the panel schema projection.

These live apart from ``main.py`` because that module imports ``astrbot.api``, which
the test environment does not provide. Keeping the tables and the schema mapping in
a plain module makes the panel's behaviour testable.
"""

from __future__ import annotations

import json
from pathlib import Path

# Short titles for the panel and the chat list; the schema description is too long
# for a title line, so it goes into desc where the original layout expects it.
SWITCH_TITLES = {
    "enabled": "启用",
    "all_groups": "全部群",
    "all_private_users": "全部私聊",
    "bare_help": "帮助别名",
    "hard_rank": "幽境排名",  # 群幽境危战榜；关掉后 #幽境排名 / #更新幽境记录 都不接管
    "auto_hard_rank": "幽境自动补齐",  # 每天把已登录账号的战绩拉一遍；发排名时也会补
    "hard_rank_hour": "幽境补齐小时",
    "hard_rank_minute": "幽境补齐分钟",
    "auto_sign": "自动签到",
    "notify_daily": "签到推送",
    "auto_ledger": "账本采集",
    "runtime_root": "运行目录",
    "node_executable": "Node 可执行文件",
    "groups": "允许的群",
    "private_users": "额外私聊用户",
    "sign_hour": "签到小时",
    "sign_minute": "签到分钟",
    "ledger_hour": "账本采集小时",
    "ledger_minute": "账本采集分钟",
    "backup_hour": "备份小时",
    "backup_minute": "备份分钟",
    "mora_enabled": "攻略配队",
    "liangshi_enabled": "扩展计算",
    "panelmodel": "预设版本",
    "calc_mode": "计算模式",
}
CHAT_TOGGLES = {
    "enabled",
    "all_groups",
    "all_private_users",
    "bare_help",
    "auto_sign",
    "notify_daily",
    "auto_ledger",
    "mora_enabled",
    "liangshi_enabled",
}
CHAT_ALIASES = {
    "启用": "enabled",
    "开关": "enabled",
    "enabled": "enabled",
    "全部群": "all_groups",
    "全群": "all_groups",
    "all_groups": "all_groups",
    "全部私聊": "all_private_users",
    "所有私聊": "all_private_users",
    "all_private_users": "all_private_users",
    "帮助": "bare_help",
    "帮助别名": "bare_help",
    "bare_help": "bare_help",
    "自动签到": "auto_sign",
    "签到": "auto_sign",
    "auto_sign": "auto_sign",
    "签到推送": "notify_daily",
    "每日推送": "notify_daily",
    "notify_daily": "notify_daily",
    "账本采集": "auto_ledger",
    "账本自动采集": "auto_ledger",
    "auto_ledger": "auto_ledger",
    "攻略配队": "mora_enabled",
    "扩展计算": "liangshi_enabled",
}
OFF_WORDS = {"关", "关闭", "否", "不", "false", "0", "off", "no"}

# 原生指令的完整清单，`#原生功能` 就按这张表回答。上游帮助卡按它自己的规则生成，
# 所以这里列的是卡片上不容易找到的那部分；抽卡那一组已经并进 miao/help_card.py
# 的卡片（`#帮助` 里看），不再两处各写一份。
NATIVE_COMMANDS = [
    ("全服角色排行 / 抽卡计算", ["#全服排行 帮助", "#抽卡概率 帮助"]),
    ("账号", ["#扫码登录", "#绑定 <UID>", "#uid", "#删除ck"]),
    ("签到", ["#签到", "#签到状态", "#签到记录"]),
    ("账本", ["#账本 [月份]", "#账本历史", "#原石统计", "#今年原石统计"]),
    # 排名读本地快照；发 #幽境排名 时按已绑定名单自动补齐，不必本人先发一次 #幽境。
    ("剧诗 / 幽境", ["#剧诗", "#剧诗圣牌", "#幽境", "#幽境角色", "#幽境排名", "#更新幽境记录"]),
    ("七圣召唤", ["#七圣卡组 [序号]", "#七圣卡牌 <牌名或技能名>", "#七圣召唤查询角色牌", "#七圣召唤查询行动牌"]),
    ("资讯 / 活动", ["#兑换码", "#星铁兑换码", "#活动"]),
    # 抽卡主流程（记录 / 统计 / 更新 / 导入 / 导出）已并进 help_card.py 的卡片，
    # 这里只留卡片上没有的群文件清单两步。
    ("抽卡记录", ["#抽卡文件", "#导入抽卡文件 序号"]),
    (
        "星铁战绩",
        [
            "*混沌",
            "*虚构",
            "*末日",
            "*异相仲裁",
            "*模拟宇宙",
            "*蝗灾",
            "*黄金机械",
            "*不可知域",
            "*差分宇宙",
            "*货币战争",
        ],
    ),
    (
        "绝区零战绩",
        [
            "%式舆",
            "%危局",
            "%拟境",
            "%零号空洞",
            "%迷失之地",
            "%临界推演",
            "%漫行巡奏",
            "%邦布",
            "%爬塔",
            "%探索",
        ],
    ),
    (
        "资讯/订阅",
        [
            "#公告",
            "#资讯",
            "#公告2",
            "#资讯2",
            "#米游搜索 关键词",
            "#米游帖子 帖子ID",
            "#资源预估",
            "#订阅公告",
            "#订阅资讯",
            "#开启资讯推送",
            "#关闭资讯推送",
            "#订阅活动提醒",
            "#订阅状态",
            "#取消全部订阅",
        ],
    ),
    (
        "提醒",
        [
            "#体力提醒 160",
            "#派遣提醒",
            "#提醒免打扰 23-8",
            "#取消体力提醒",
            "#取消派遣提醒",
        ],
    ),
    (
        "游戏工具",
        [
            "#探索",
            "#武器",
            "#武器 飞雷",
            "#我的武器",
            "#武器背包",
            "#七圣概况",
            "#尘歌壶 模数",
            "#尘歌壶模数",
            "#生日留影",
            "#留影",
            "#领取生日留影",
            "#查询体力",
            "#原石",
            "#札记",
            "#消费记录（私聊）",
            "#绝区零兑换码",
        ],
    ),
    (
        "账号关联",
        [
            "#账号关联 QQ",
            "#接受账号关联 QQ",
            "#关联便笺 QQ",
            "#解除账号关联 QQ",
            "#关联账号",
        ],
    ),
    (
        "攻略",
        [
            "#攻略帮助",
            "#设置默认攻略",
        ],
    ),
    (
        "模拟抽卡",
        [
            "#模拟十连",
            "#模拟十连2",
            "#模拟十连武器",
            "#模拟十连常驻",
            "#模拟定轨 武器",
            "#定轨",
            "#模拟卡池",
            "#模拟规则",
            "#模拟记录",
        ],
    ),
    ("星铁养成", ["*养成计算 <角色> [等级…] [全行迹]"]),
    (
        "主人",
        [
            "#喵喵开关",
            "#推送测试",
            "#喵喵开发状态",
            "#喵喵更新",
            "#喵喵更新图像",
            "#喵喵api",
            "#用户统计",
            "#检查失效登录",
            "#公共查询列表",
            "#开放公共查询 UID",
            "#关闭公共查询 UID",
        ],
    ),
]

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "_conf_schema.json"


def config_schema() -> dict[str, dict]:
    """Describe this plugin's real switches in the shape the original page expects.

    Returns:
        cfgKey to ``{key, title, desc, type, def}`` read from ``_conf_schema.json``.
        Integer settings become ``num`` because the original layout renders any
        other type as a boolean badge, which would hide the value.
    """
    raw = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    kinds = {"bool": "bool", "int": "num", "float": "num", "string": "str"}
    return {
        key: {
            "key": key,
            "title": SWITCH_TITLES.get(key) or key,
            "desc": str(item.get("description") or ""),
            "type": kinds.get(str(item.get("type")), "str"),
            "def": item.get("default"),
        }
        for key, item in raw.items()
    }
