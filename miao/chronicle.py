"""Game records and exploration, sharing the existing owned account gateway.

Chronicle(accounts, gateway, engine).handle(incoming, reply) accepts explicit
game commands and sends a card with service-provided totals, stages and teams.
Period selection stays in the request; no missing score is replaced with zero.
"""

from __future__ import annotations

import re

from .accounts import Accounts
from .cards import mask_uid
from .hoyolab import Hoyolab
from .messages import Incoming, at_reply

COMMANDS = {
    "sr": {
        "混沌": ("spiralAbyss", "混沌回忆"),
        "混沌回忆": ("spiralAbyss", "混沌回忆"),
        "虚构": ("challenge_story", "虚构叙事"),
        "虚构叙事": ("challenge_story", "虚构叙事"),
        "末日": ("challenge_boss", "末日幻影"),
        "末日幻影": ("challenge_boss", "末日幻影"),
        "仲裁": ("challenge_peak", "异相仲裁"),
        "异相仲裁": ("challenge_peak", "异相仲裁"),
        "模拟宇宙": ("rogue", "模拟宇宙"),
        "蝗灾": ("rogue_locust", "寰宇蝗灾"),
        "黄金机械": ("rogue_nous", "黄金与机械"),
        "黄金与机械": ("rogue_nous", "黄金与机械"),
        "不可知域": ("rogue_magic", "不可知域"),
        "差分宇宙": ("rogue_tourn", "差分宇宙"),
        "货币战争": ("grid_fight", "货币战争"),
    },
    "zzz": {
        "式舆": ("shiyu", "式舆防卫战"),
        "式舆防卫战": ("shiyu", "式舆防卫战"),
        "危局": ("deadly", "危局强袭"),
        "危局强袭": ("deadly", "危局强袭"),
        "拟境": ("holo", "拟境试炼"),
        "零号空洞": ("hollow", "零号空洞"),
        "迷失之地": ("lost_void", "迷失之地"),
        "临界推演": ("threshold", "临界推演"),
        "漫行巡奏": ("zenkov", "漫行巡奏"),
        "邦布": ("buddy", "邦布"),
        "爬塔": ("tower", "战斗爬塔"),
        "探索": ("exploration", "探索记录"),
    },
    "gs": {
        "探索": ("index", "探索概况"),
        "账号概况": ("index", "账号概况"),
        "七圣概况": ("basicInfo", "七圣召唤概况"),
    },
}

LABELS = {
    "narrow": "已获行者之道",
    "miracle": "已获奇物",
    "event": "已遇事件",
    "desc": "说明",
    "boss_stars": "王棋星数",
    "mob_stars": "骑士星数",
    "cur_duty": "已完成赏金",
    "max_duty": "赏金总数",
    "season_stage": "赛季阶段",
    "cur_quest": "已完成赛季任务",
    "max_quest": "赛季任务总数",
    "cur_coin": "赛季货币",
    "max_coin": "赛季货币上限",
    "cur": "当前数量",
    "number": "数量",
    "material_total_value": "物资总价值",
    "difficult": "难度",
    "challenge_time": "挑战时长",
    "climbing_tower_layer": "最高层数",
    "floor_mvp_num": "MVP层数",
    "collection_progress": "收集进度",
    "total": "总数",
    "leave_percent": "撤离排名百分比",
    "max_price": "最高撤离价值",
    "avatar_card_num_gained": "已得角色牌",
    "avatar_card_num_total": "角色牌总数",
    "action_card_num_gained": "已得行动牌",
    "action_card_num_total": "行动牌总数",
    "win_cnt": "胜场",
    "medal": "奖章",
    "collect_total_value": "累计搜集价值",
    "big_red_num": "大红数量",
    "millions_evacuations": "百万撤离次数",
    "max_rank": "最高段位",
    "star_num": "星数",
    "extra_star_num": "额外星数",
    "total_star": "总星数",
    "star": "星数",
    "score": "分数",
    "total_score": "总分",
    "max_floor": "最高层",
    "battle_num": "战斗次数",
    "rank_percent": "排名百分比",
    "hard_rank_percent": "高难排名百分比",
    "round_num": "轮数",
    "rounds": "轮数",
    "level": "等级",
    "rarity": "稀有度",
    "difficulty": "难度",
    "finish_time": "完成时间",
    "battle_time": "挑战时刻",
    "cost_time": "用时（秒）",
    "time_used": "用时（秒）",
    "second": "用时（秒）",
    "elapsed_seconds": "用时（秒）",
    "nick_name": "昵称",
    "nickname": "昵称",
    "world_level": "世界等级",
    "active_day_number": "活跃天数",
    "avatar_number": "角色数",
    "achievement_number": "成就数",
    "way_point_number": "传送点",
    "domain_number": "秘境",
    "anemoculus_number": "风神瞳",
    "geoculus_number": "岩神瞳",
    "electroculus_number": "雷神瞳",
    "dendroculus_number": "草神瞳",
    "hydroculus_number": "水神瞳",
    "pyroculus_number": "火神瞳",
    "magic_chest_number": "奇馈宝箱",
    "luxurious_chest_number": "华丽宝箱",
    "precious_chest_number": "珍贵宝箱",
    "exquisite_chest_number": "精致宝箱",
    "common_chest_number": "普通宝箱",
    "exploration_percentage": "探索进度（千分比）",
    "reputation_level": "声望等级",
    "player_level": "牌手等级",
    "player_exp": "牌手经验",
    "card_number": "卡牌数",
    "win_card_number": "获胜卡牌",
    "medal_num": "勋章数",
    "max_round_id": "最高幕",
    "unlock_num": "解锁数量",
    "count": "数量",
    "num": "数量",
    "pass_num": "通过次数",
    "max_difficulty": "最高难度",
    "cur_score": "当前分数",
    "current_score": "当前分数",
    "max_score": "最高分数",
    "rank": "排名",
    "rating": "评价",
    "cur_progress": "当前进度",
    "max_progress": "总进度",
    "cur_rolling": "已解锁骰面",
    "max_rolling": "骰面总数",
    "unlock_miracle": "已解锁奇物",
    "active_nerve": "神经网络",
    "unlock_event": "已解锁事件",
    "linear_tree_num": "行迹进度",
    "magic_compendium": "权杖图鉴",
    "discover_secrets": "发现秘密",
    "challenge_task_total_num": "挑战任务总数",
    "challenge_task_current_num": "已完成任务",
    "season_level": "周期等级",
    "weekly_score": "本周积分",
    "weekly_score_cur": "本周积分",
    "weekly_score_max": "本周积分上限",
    "possibility_gallery_progress": "可能性画廊",
    "possibility_gallery_total": "画廊总数",
    "possibility_gallery_finished": "已解锁画廊",
    "skill_tree_activated": "已激活技能",
    "season_task_total": "周期任务总数",
    "season_task_finished": "已完成周期任务",
    "titan_total": "泰坦总数",
    "titan_current": "已解锁泰坦",
    "name_with_num": "段位",
    "handbook_progress": "图鉴进度",
    "trait_progress": "羁绊进度",
    "quest_cur": "已完成任务",
    "quest_max": "任务总数",
    "schedule_total_floor_num": "总关卡",
    "schedule_current_floor_num": "已通关",
    "additional_problems_num": "额外难题",
    "additional_rounds": "追加轮次",
    "weekly_challenge_counts": "本周挑战次数",
    "total_max_score": "满分",
    "room_max_score": "单关满分",
    "ending_record_name": "达成结局",
    "hadal_ver": "记录版本",
    "max_level": "最高等级",
    "total_num": "总数量",
    "cur_num": "当前数量",
    "finished_num": "已完成数量",
    "total_count": "总数量",
    "current_count": "当前数量",
    "layer": "层数",
}
GROUPS = {
    "cnt": "收集概况",
    "destiny": "命途",
    "group": "周期",
    "season_quest": "赛季任务",
    "season_coin": "赛季货币",
    "medal_data": "勋章收藏",
    "goods_data": "藏品收藏",
    "record_list": "详细记录",
    "layer_info": "最高层记录",
    "mvp_info": "MVP记录",
    "display_avatar_rank_list": "角色表现",
    "map_collections": "分区收集",
    "collections": "收藏项目",
    "challenge_basic": "七圣挑战",
    "schedule": "赛季",
    "season_data": "本赛季",
    "collection_data": "收藏",
    "map_list": "地图",
    "cat_notes": "喵吉笔记",
    "climbing_tower_s1": "塔第一期",
    "climbing_tower_s2": "塔第二期",
    "climbing_tower_s3": "塔第三期",
    "climbing_tower_s4": "塔第四期",
    "stats": "账号统计",
    "role": "账号",
    "brief": "概况",
    "basic": "概况",
    "basic_info": "概况",
    "current_record": "本期",
    "last_record": "上期",
    "records": "挑战记录",
    "list": "记录",
    "all_floor_detail": "楼层",
    "floors": "楼层",
    "groups": "分组",
    "challenge_peak_records": "仲裁记录",
    "challenge_peak_best_record_brief": "最佳记录",
    "hadal_info_v1": "式舆记录",
    "hadal_info_v2": "式舆记录",
    "fourth_layer_detail": "第四层",
    "fitfh_layer_detail": "第五层",
    "node_1": "上半",
    "node_2": "下半",
    "node_3": "第三队",
    "node1": "上半",
    "node2": "下半",
    "boss_record": "王棋",
    "mob_records": "骑士",
    "world_explorations": "地区探索",
    "homes": "洞天",
    "grid_fight_brief": "货币战争概况",
    "grid_fight_archive_list": "货币战争记录",
    "hard_list": "高难记录",
    "data": "记录",
    "floor_detail": "关卡",
    "abyss_record": "空洞记录",
    "abyss_record_list": "空洞记录",
    "floor_list": "楼层",
    "zone_list": "区域",
    "areas": "区域",
    "detail": "挑战详情",
    "normal_detail": "常规挑战",
    "cur_week_detail": "本周挑战",
    "last_week_detail": "上周挑战",
    "normal_record_list": "常规记录",
    "custom_record_list": "自定义记录",
    "magic_record": "最佳记录",
    "latest_record": "最近记录",
    "division": "段位",
    "void_front_battle_abstract_info_brief": "临界推演概况",
    "boss_challenge_record": "首领挑战",
    "main_challenge_record_list": "挑战记录",
    "role_basic_info": "账号",
    "abyss_level": "空洞等级",
    "abyss_point": "空洞积分",
    "abyss_duty": "赏金委托",
    "abyss_task": "调查任务",
    "abyss_talent": "空洞天赋",
    "abyss_max": "最高难度",
    "abyss_collect": "空洞收集",
    "abyss_nest": "巢都",
    "abyss_throne": "王座",
    "special_mission": "特别任务",
    "area_collections": "区域收集",
}
TEAMS = {"avatars", "avatar_list", "avatar", "characters", "avatar_states"}


def original_report(game: str, operation: str, body: dict, uid: str) -> dict | None:
    """Project the matching Yunzai cards from this request's already authorized result."""
    masked = mask_uid(uid)
    if game == "zzz" and operation == "buddy" and isinstance(body.get("list"), list):
        return {
            "kind": "buddy",
            "uid": masked,
            "list": [
                {
                    "name": row["name"].replace("/", "／").replace("\\", "＼"),
                    "level": row.get("level"),
                    "rarity": row.get("rarity"),
                    "star": row.get("star"),
                }
                for row in body["list"]
                if isinstance(row, dict) and isinstance(row.get("name"), str)
            ],
        }
    if game != "gs" or operation != "index":
        return None  # 其它玩法继续使用分页战绩图。
    stats = body.get("stats")
    stats = stats if isinstance(stats, dict) else {}
    summary = [
        {"lable": LABELS[key], "num": value}
        for key, value in stats.items()
        if key in LABELS and type(value) in (str, int, float)
    ]
    explorations = []
    for area in body.get("world_explorations") or []:
        if not isinstance(area, dict):
            continue
        name = area.get("name")
        if not isinstance(name, str) or not name:
            continue
        line = []
        progress = area.get("exploration_percentage")
        if type(progress) in (int, float):
            line.append({"name": "探索度", "text": f"{progress / 10:g}%"})
        if type(area.get("level")) is int and area["level"] > 0:
            line.append({"name": "等级", "text": area["level"]})
        if type(area.get("reputation_level")) is int:
            line.append({"name": "声望等级", "text": area["reputation_level"]})
        if line:
            explorations.append({"name": name.replace("/", "／").replace("\\", "＼"), "line": line})
    if not (summary or explorations):
        return None
    role = body.get("role") or {}
    nickname = role.get("nickname") or role.get("nick_name")
    return {
        "kind": "index",
        "uid": masked,
        "nickname": masked if str(nickname) == str(uid) else nickname,
        "level": role.get("level"),
        "lines": [summary[index : index + 5] for index in range(0, len(summary), 5)],
        "explorations": explorations,
        "extra": [
            f"{section['title']} · " + " · ".join(f"{row['label']} {row['value']}" for row in section["rows"])
            for section in record_sections({"homes": body.get("homes")}, game=game)
            if section["rows"]
        ],
    }


def record_sections(body: dict, *, game: str = "") -> list[dict]:
    """Project known service counters and nested stages into readable sections."""
    sections = []

    def visit(node, title, depth):
        if depth > 6 or len(sections) >= 60 or not isinstance(node, dict):
            return  # Bound external response size before rendering a message.
        rows = [
            {
                "label": LABELS[key],
                "value": f"{float(value) / 100:g}%"
                if game == "zzz"
                and key in {"rank_percent", "leave_percent"}
                and str(value).replace(".", "", 1).isdigit()
                else str(value),
            }
            for key, value in node.items()
            if key in LABELS
            and isinstance(value, (str, int, float))
            and not isinstance(value, bool)
            and str(value).strip()
        ]
        if node.get("unlock") is False or node.get("unlocked") is False:
            rows.insert(0, {"label": "状态", "value": "尚未解锁"})
        if node.get("hell_unlock") is False:
            rows.append({"label": "高危区域", "value": "尚未解锁"})
        if node.get("abyss_unlock") is False:
            rows.insert(0, {"label": "状态", "value": "玩法尚未解锁"})
        if node.get("season_unlock") is False:
            rows.append({"label": "赛季", "value": "尚未解锁"})
        for field, label in [
            ("start_time", "开始"),
            ("end_time", "结束"),
            ("begin_time", "开始"),
            ("completed_time", "完成时间"),
        ]:
            date = node.get(field)
            if isinstance(date, dict) and all(
                type(date.get(key)) is int and date[key] > 0
                for key in ["year", "month", "day"]
            ):
                rows.append(
                    {
                        "label": label,
                        "value": f"{date['year']:04d}-{date['month']:02d}-{date['day']:02d} {date.get('hour', 0):02d}:{date.get('minute', 0):02d}",
                    }
                )
        if any(
            node.get(key) is False
            for key in [
                "has_data",
                "has_challenge_record",
                "exist_data",
                "has_played",
                "has_ending_record",
            ]
        ):
            rows.insert(
                0, {"label": "记录", "value": "本期暂无挑战记录"}
            )  # Empty gameplay is distinct from zero points.
        avatars = []
        for key in TEAMS:
            values = node.get(key)
            if isinstance(values, list):
                avatars.extend(
                    {
                        "id": row.get("id", row.get("avatar_id")),
                        "name": row.get("name"),
                        "level": row.get("level"),
                        "rank": row.get("rank", row.get("rarity")),
                    }
                    for row in values
                    if isinstance(row, dict)
                )
        if rows or avatars:
            sections.append(
                {
                    "title": str(
                        node.get("name")
                        or node.get("map_name")
                        or node.get("floor_name")
                        or node.get("title")
                        or title
                    ),
                    "rows": rows,
                    "avatars": avatars,
                }
            )
        for key, label in GROUPS.items():
            child = node.get(key)
            if isinstance(child, dict):
                visit(child, label, depth + 1)
            elif isinstance(child, list):
                for index, item in enumerate(child):
                    visit(item, f"{label} {index + 1}", depth + 1)

    visit(body, "概况", 0)
    return sections


class Chronicle:
    """Own record commands and format cards; credentials stay in Hoyolab."""

    def __init__(self, accounts: Accounts, gateway: Hoyolab, engine):
        self.accounts, self.gateway, self.engine = accounts, gateway, engine

    async def handle(self, event: Incoming, reply) -> bool:
        if not event.text.startswith("#"):
            return False  # Ordinary conversation must keep the existing chat route.
        text = re.sub(r"^#(?:原神|星铁|绝区零)?", "", event.text).strip()
        previous = text.startswith("上期")
        text = re.sub(r"^(?:本期|上期)", "", text)
        text = re.sub(r"(?:数据|战绩)$", "", text)
        game = event.game
        choice = COMMANDS[game].get(text)
        if not choice and game == "gs":
            matches = [
                (key, values[text])
                for key, values in COMMANDS.items()
                if text in values
            ]
            if len(matches) == 1:
                game, choice = matches[
                    0
                ]  # Unique gameplay names select their own game.
        if not choice:
            return False
        # 战绩是只读查询：@ 谁就报谁的，没 @ 就是自己的。
        target = event.mentioned_user()
        actor = event.actor_of(target) if target else event.actor
        selected = self.accounts.selected(actor, game)
        if not selected:
            await reply(
                at_reply(target, "还没有绑定并登录游戏账号。")
                if target
                else f"请先绑定并登录{'星铁' if game == 'sr' else '绝区零' if game == 'zzz' else '原神'}账号。"
            )
            return True
        operation, title = choice
        periodic = operation in {
            "spiralAbyss",
            "challenge_story",
            "challenge_boss",
            "challenge_peak",
            "shiyu",
            "deadly",
            "holo",
            "threshold",
            "rogue",
            "rogue_tourn",
        }
        if previous and not periodic:
            await reply(f"{title}接口不提供上期选择；请去掉“上期”查询当前概况。")
            return True
        # Arbitration's 3 means recent three seasons, not "previous". Universe
        # endpoints similarly return named current/last records in one response.
        period = (
            3
            if operation in {"challenge_peak", "rogue", "rogue_tourn"}
            else 2
            if previous
            else 1
        )
        result = await self.gateway.query(
            actor, game, selected["uid"], operation, {"schedule_type": period}
        )
        if result["retcode"] != 0:
            # -100 means that member never lent this bot their Miyoushe login.
            await reply(
                at_reply(target, "这个账号没有米游社登录，查不到 ta 的数据。")
                if target and result["retcode"] == -100
                else result["message"]
            )
            return True
        body = result["data"]
        if operation == "challenge_peak":

            def period_key(row):
                date = (row.get("group") or {}).get("begin_time") or {}
                return tuple(
                    int(date.get(key) or 0)
                    for key in ("year", "month", "day", "hour", "minute")
                )

            records = sorted(
                body.get("challenge_peak_records") or [], key=period_key, reverse=True
            )
            selected_records = records[1:2] if previous else records[:1]
            body = {
                "role": body.get("role"),
                "challenge_peak_records": selected_records,
                "has_data": bool(selected_records),
            }
        elif operation == "rogue":
            field = "last_record" if previous else "current_record"
            body = {
                "role": body.get("role"),
                "basic_info": body.get("basic_info"),
                field: body.get(field),
                "has_data": bool(body.get(field)),
            }
        elif operation == "rogue_tourn":
            body = dict(body)
            body.pop("cur_week_detail" if previous else "last_week_detail", None)
            if previous:
                body.pop("normal_detail", None)
        sections = record_sections(body, game=game)
        if operation == "shiyu":
            latest = result["data"].get("hadal_info_v2")
            if isinstance(latest, dict) and all(
                latest.get(key) is None
                for key in ("brief", "fourth_layer_detail", "fitfh_layer_detail")
            ):
                sections.append(
                    {
                        "title": "式舆记录",
                        "rows": [
                            {"label": "记录", "value": "接口确认本期暂无挑战明细"}
                        ],
                        "avatars": [],
                    }
                )
        if operation == "buddy" and result["data"].get("list") == []:
            sections = [
                {
                    "title": "邦布",
                    "rows": [{"label": "收藏", "value": "接口确认暂无已拥有邦布"}],
                    "avatars": [],
                }
            ]
        if operation in {"tower", "exploration"} and not sections:
            sections = [
                {
                    "title": title,
                    "rows": [
                        {
                            "label": "记录",
                            "value": "接口确认暂无可展示记录（未解锁或未参与）",
                        }
                    ],
                    "avatars": [],
                }
            ]
        if not sections:
            await reply(f"{title}：接口本次没有返回可展示的记录。")
            return True
        original = original_report(game, operation, body, selected["uid"])
        page_size = len(sections) if original else 12
        for start in range(0, len(sections), page_size):
            image = await self.engine.request(
                "card",
                {
                    "event": event.worker_payload(),
                    "template": "game-report",
                    "data": {
                        "title": title,
                        "subtitle": f"{selected['uid']} · {'上期' if previous else '本期'}",
                        "game": game,
                        "sections": sections[start : start + page_size],
                        "original": original,
                    },
                },
            )
            await reply(image)
        return True
