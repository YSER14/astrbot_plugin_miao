"""Owned inventory, teapot materials, birthday photos and transaction queries.

GameTools(accounts, gateway).handle(event, reply) uses selected-account identity.
Birthday lookup and collection are separate commands. Transaction authkeys are
read from a private TXT attachment and discarded after the bounded query.
"""

from __future__ import annotations

import re

import httpx

from pathlib import Path

from .accounts import game_server
from .cards import mask_uid, send_card, weapon_overview_view
from .messages import at_reply
from .paylog import PayLogStore, filtrate_pay_data, format_pay_text
from .records import attachment, authkey_from_file
from .weapon_overview import build_weapon_overview, format_weapon_overview, parse_weapon_command


class GameTools:
    def __init__(self, accounts, gateway, engine=None):
        self.accounts, self.gateway = accounts, gateway
        self.engine = engine  # None keeps the text version when tests build a tool without a renderer.
        self.paylogs = PayLogStore(Path(accounts.path).with_name("paylog.sqlite3"))

    async def birthday(self, actor: str, uid: str, *, claim=False):
        cookies = self.accounts.credentials(actor, "gs", uid)
        if not cookies:
            raise ValueError("请先扫码登录原神账号。")
        server = game_server("gs", uid)
        cn = server in {"cn_gf01", "cn_qd01"}
        login = (
            "https://api-takumi.mihoyo.com"
            if cn
            else "https://api-os-takumi.mihoyo.com"
        )
        game_biz = "hk4e_cn" if cn else "hk4e_global"
        params = {
            "lang": "zh-cn",
            "badge_uid": uid,
            "badge_region": server,
            "game_biz": game_biz,
            "activity_id": "20220301153521",
        }
        async with httpx.AsyncClient(
            cookies=cookies,
            timeout=20,
            headers={
                "Referer": "https://webstatic.mihoyo.com/",
                "Origin": "https://webstatic.mihoyo.com",
            },
        ) as client:
            response = await client.post(
                login + "/common/badge/v1/login/account",
                json={
                    "uid": int(uid),
                    "region": server,
                    "game_biz": game_biz,
                    "lang": "zh-cn",
                },
            )
            response.raise_for_status()
            body = response.json()
            if body.get("retcode") != 0 or not client.cookies.get("e_hk4e_token"):
                raise ValueError("生日活动登录未被接受，原账号登录仍保留。")
            activity_headers = {
                "Cookie": "; ".join(
                    f"{key}={value}"
                    for key, value in {
                        **cookies,
                        "e_hk4e_token": client.cookies.get("e_hk4e_token"),
                    }.items()
                )
            }  # The badge token is scoped to a different official host.
            response = await client.get(
                "https://hk4e-api.mihoyo.com/event/birthdaystar/account/index",
                params=params,
                headers=activity_headers,
            )
            response.raise_for_status()
            body = response.json()
            if body.get("retcode") != 0:
                raise ValueError(
                    f"生日活动暂不可用（{body.get('retcode', '未知错误')}）。"
                )
            roles = (body.get("data") or {}).get("role")
            if not isinstance(roles, list):
                raise ValueError("生日活动接口结构已变化，本次没有领取。")
            results = []
            for role in roles[:10]:
                item = {
                    "name": str(role.get("name", "生日角色")),
                    "picture": role.get("take_picture"),
                    "claimed": False,
                }
                if claim:
                    answer = await client.post(
                        "https://hk4e-api.mihoyo.com/event/birthdaystar/account/post_my_draw",
                        params=params,
                        headers=activity_headers,
                        json={"role_id": int(role["role_id"])},
                    )
                    answer.raise_for_status()
                    code = answer.json().get("retcode")
                    if code != 0:
                        raise ValueError(
                            f"该次生日领取未成功（{code}），不会标记为已领取。"
                        )
                    item["claimed"] = True
                results.append(item)
            return results


    async def _pay_statistics(self, event, reply, actor: str, uid: str, *, refresh: bool):
        cached = self.paylogs.get(actor, uid)
        if cached and not refresh:
            await reply(format_pay_text(cached))
            return
        if not event.private:
            await reply(
                "充值统计需先在私聊更新：请附带包含官方客服或流水链接的 TXT 文件。"
                "本地已有记录时可直接发送 #充值统计 查看。"
            )
            return
        server = game_server("gs", uid)
        client = self.gateway.factory(
            self.accounts.credentials(actor, "gs", uid) or {},
            "gs",
            uid,
            server,
        )
        files = [
            row
            for row in event.segments
            if row.get("type") == "file" and row.get("url")
        ]
        if files:
            token = authkey_from_file(await attachment(files[0]["url"], limit=65536))
        elif server not in {"cn_gf01", "cn_qd01"}:
            token = await client.fetch_authkey(int(uid), auth_appid="csc")
        else:
            await reply(
                "请在私聊附带官方客服或流水链接的 TXT 文件；抽卡链接通常无法获取充值记录。"
            )
            return
        crystal_rows = [
            row async for row in client.transaction_log(kind="crystal", authkey=token)
        ]
        primogem_rows = [
            row async for row in client.transaction_log(kind="primogem", authkey=token)
        ]
        if len(crystal_rows) > 10000 or len(primogem_rows) > 10000:
            raise ValueError("充值记录超过单次分页上限，本次没有截断保存。")
        data = filtrate_pay_data(crystal_rows, primogem_rows, uid)
        self.paylogs.save(actor, uid, data)
        await reply(format_pay_text(data))

    async def handle(self, event, reply) -> bool:
        if not event.text.startswith("#"):
            return False
        text = re.sub(r"^#(?:原神|星铁|绝区零)?", "", event.text).strip()
        furnishing = re.fullmatch(
            r"(?:尘歌壶(?:模数|养成计算|养成)?|壶模数|家具材料)\s*(\d{1,20})",
            text,
        )
        teapot_help = re.fullmatch(r"尘歌壶模数(?:养成|计算|养成计算)?", text)
        birthday_claim = re.fullmatch(
            r"(?:领取|领)(?:生日留影|留影叙佳期|留影|(?:角色)?生日(?:卡|留影)?)",
            text,
        )
        birthday_query = re.fullmatch(
            r"(?:留影(?:叙佳期)?|(?:角色)?生日(?:卡|留影)?)",
            text,
        )
        birthday = birthday_claim or birthday_query
        transaction = re.fullmatch(
            r"(?:消费记录|道具流水)(?:\s*(原石|结晶|树脂|圣遗物|武器))?", text
        )
        # 入口：#武器、#我的武器、#武器背包、#背包武器；#五星武器/#四星武器按星级过滤
        inventory, weapon_rarities = parse_weapon_command(text)
        pay_help = re.fullmatch(r"(?:充值|消费)(?:记录|统计)帮助", text)
        pay_update = re.fullmatch(r"更新(?:充值|消费)(?:记录|统计)", text)
        pay_show = text in {"充值统计", "充值记录", "消费统计"}
        if not (
            furnishing
            or birthday
            or transaction
            or inventory
            or pay_help
            or pay_update
            or pay_show
            or teapot_help
        ):
            return False
        if event.game != "gs":
            await reply(
                "这组工具属于原神，请使用原神前缀；星铁/绝区零的装备可在角色面板查看。"
            )
            return True
        if teapot_help:
            await reply(
                "指令：#尘歌壶模数<模数id>\n"
                "示例：#尘歌壶模数12345678901\n"
                "参数为模数 id（10-15 位数字）。也可发送 #尘歌壶 12345678901。"
            )
            return True
        if pay_help or pay_update or pay_show:
            selected = self.accounts.selected(event.actor, "gs")
            if not selected:
                await reply("请先绑定并登录原神账号。")
                return True
            try:
                if pay_help:
                    await reply(
                        "请私聊发送 #更新充值记录，并附带包含官方客服或流水链接的 TXT 文件。"
                        "不要把链接正文发到聊天。抽卡链接通常无法获取充值记录。"
                        "已保存的统计可发送 #充值统计 查看。"
                    )
                else:
                    await self._pay_statistics(
                        event,
                        reply,
                        event.actor,
                        selected["uid"],
                        refresh=bool(pay_update),
                    )
            except ValueError as error:
                message = str(error)
                await reply(
                    "充值链接无效或已过期，请重新获取 TXT 链接文件。"
                    if "authkey" in message.lower()
                    else message
                )
            except Exception:
                await reply("充值统计未完成，原账号和本地记录均保留；请稍后重试。")
            return True
        # 尘歌壶、流水和背包是只读查询，@ 谁查谁；生日留影会真的领取，只认本人。
        target = "" if birthday else event.mentioned_user()
        actor = event.actor_of(target) if target else event.actor
        selected = self.accounts.selected(actor, "gs")
        if not selected:
            await reply(
                at_reply(target, "还没有绑定并登录原神账号。")
                if target
                else "请先绑定并登录原神账号。"
            )
            return True
        uid = selected["uid"]
        try:
            if furnishing:
                result = await self.gateway.query(
                    actor, "gs", uid, "furnishings", {"code": furnishing[1]}
                )
                if result["retcode"] != 0:
                    await reply(result["message"])
                    return True
                body = result["data"]
                rows = body.get("furnishings", body.get("list", []))
                await reply(
                    "尘歌壶材料\n"
                    + (
                        "\n".join(
                            f"{row.get('name', row.get('id', '材料'))} × {row.get('amount', row.get('num', row.get('cnt', '未知')))}"
                            for row in rows
                        )
                        or "没有返回材料明细。"
                    )
                )
            elif birthday:
                roles = await self.birthday(
                    actor, uid, claim=bool(birthday_claim)
                )
                if not roles:
                    await reply("活动接口确认今天没有可查询的生日角色。")
                for role in roles:
                    await reply(
                        role["name"]
                        + (
                            " · 已领取"
                            if role["claimed"]
                            else " · 未执行领取；需要时发送 #领取生日留影"
                        )
                    )
                    picture = role.get("picture")
                    if isinstance(picture, str) and picture.startswith("https://"):
                        await reply({"type": "image", "file": picture})
            elif transaction:
                if not event.private:
                    await reply(
                        "消费/道具流水仅私聊查询，请附带包含官方流水链接的 TXT 文件。"
                    )
                    return True
                server = game_server("gs", uid)
                client = self.gateway.factory(
                    self.accounts.credentials(actor, "gs", uid) or {},
                    "gs",
                    uid,
                    server,
                )
                files = [
                    row
                    for row in event.segments
                    if row.get("type") == "file" and row.get("url")
                ]
                if files:
                    token = authkey_from_file(
                        await attachment(files[0]["url"], limit=65536)
                    )
                elif server not in {"cn_gf01", "cn_qd01"}:
                    token = await client.fetch_authkey(int(uid), auth_appid="csc")
                else:
                    await reply(
                        "请在私聊附带官方流水链接的 TXT 文件；抽卡链接与消费流水链接的授权范围不同。"
                    )
                    return True
                kind = {
                    "原石": "primogem",
                    "结晶": "crystal",
                    "树脂": "resin",
                    "圣遗物": "artifact",
                    "武器": "weapon",
                }[transaction[1] or "原石"]
                rows = [
                    row
                    async for row in client.transaction_log(
                        kind=kind, authkey=token, limit=50
                    )
                ]
                await reply(
                    "最近道具流水（最多 50 条）\n"
                    + (
                        "\n".join(
                            f"{row.time:%Y-%m-%d %H:%M} · {row.reason} · {row.amount:+d}"
                            for row in rows
                        )
                        or "接口没有返回流水。"
                    )
                )
            else:
                roster = await self.gateway.query(actor, "gs", uid, "character")
                if roster["retcode"] != 0:
                    await reply(roster["message"])
                    return True
                ids = [
                    row.get("id", (row.get("base") or {}).get("id"))
                    for row in roster["data"].get("list", [])
                ]
                if not ids:
                    await reply("没有取得角色列表，未生成武器背包。")
                    return True
                detail = await self.gateway.query(
                    actor, "gs", uid, "characterDetail", {"character_ids": ids}
                )
                if detail["retcode"] != 0:
                    await reply(detail["message"])
                    return True
                rows = detail["data"]["list"]
                overview = build_weapon_overview(rows, rarities=weapon_rarities)
                # The card may fail to render; the text fallback shows the masked
                # UID only.  The query above still used the real UID.
                fallback = format_weapon_overview(
                    mask_uid(uid), overview, rarities=weapon_rarities
                )
                view = weapon_overview_view(uid, overview, weapon_rarities)
                await send_card(
                    self.engine, event, "weapon-overview", view, reply, fallback
                )
        except ValueError as error:
            await reply(str(error))
        except Exception:
            await reply("工具查询未完成，原账号和存档均保留；请稍后重试。")
        return True
