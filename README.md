<h1 align="center">喵喵 · 米哈游游戏</h1>

<p align="center">在 AstrBot 里查原神、星穹铁道与绝区零的面板、战绩和抽卡记录。</p>

<p align="center">
  <a href="https://github.com/AstrBotDevs/AstrBot"><img alt="AstrBot 4.28 至 4.x" src="https://img.shields.io/badge/AstrBot-4.28%E2%80%934.x-7761C5?style=flat-square"></a>
  <a href="requirements.txt"><img alt="Python 3.12 或更高" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square"></a>
  <a href="worker/package.json"><img alt="Node.js 22.12 或更高" src="https://img.shields.io/badge/Node.js-22.12%2B-32805B?style=flat-square"></a>
  <a href="LICENSE"><img alt="MIT 许可证" src="https://img.shields.io/badge/License-MIT-C68939?style=flat-square"></a>
</p>

<p align="center">
  <a href="#功能一览">功能一览</a> ·
  <a href="#安装与运行">安装与运行</a> ·
  <a href="#指令速查">指令速查</a> ·
  <a href="#使用边界">使用边界</a> ·
  <a href="#源码导航">源码导航</a>
</p>

AstrBot 承接 QQ 消息、权限、账号和定时任务，独立的 Node 进程复用 [miao-plugin](https://github.com/yoimiya-kokomi/miao-plugin) 的计算、资源和出图模板。沿用 AstrBot 现有的 OneBot（`aiocqhttp`）连接即可运行。

> [!IMPORTANT]
> 公开版本仍在开发，默认关闭。准备好 Redis、Chromium 和隔离运行目录后，先在测试会话启用。

## 功能一览

| 游戏 | 主要功能 | 从这里开始 |
| --- | --- | --- |
| **原神** | 角色面板、伤害计算、圣遗物评分、武器卡、深渊、剧诗、幽境危战、群排名 | `#更新面板` · `#玛薇卡面板` · `#幽境排名` |
| **崩坏：星穹铁道** | 开拓力、角色养成、末日幻影、虚构叙事、混沌回忆、各类战绩 | `*开拓力` · `*混沌` · `*末日` |
| **绝区零** | 电量、邦布、式舆防卫战、危局强袭战、零号空洞等战绩 | `%电量` · `%邦布` · `%式舆` |

三款游戏共用账号管理、便笺、账本、签到和直播兑换码入口。插件也提供抽卡记录导入导出、模拟抽卡、抽卡概率计算与订阅提醒。原神和星铁的全服角色排行使用 [Ark 社区面板样本](https://github.com/NotIvny/ark-plugin)。

## 安装与运行

**系统依赖** · [AstrBot 4.28 至 4.x](metadata.yaml)、Python 3.12+、Node.js 22.12+、专用 Redis、可无界面运行的 Chromium 和 Git。容器安装时，Node 和 Chromium 需要在 AstrBot 容器内可执行。

### 1. 安装插件依赖

把本仓库放在 AstrBot 的 `data/plugins/astrbot_plugin_miao`。用 AstrBot 所在的 Python 环境安装依赖。

```bash
python -m pip install -r requirements.txt
```

### 2. 准备喵喵运行目录

从本仓库根目录运行以下命令，把示例路径替换为实际路径。默认运行目录为 AstrBot 插件数据目录下的 `runtime`，也可通过插件配置的 `runtime_root` 指定。

```bash
git clone https://github.com/yoimiya-kokomi/miao-plugin.git /path/to/miao-plugin
git -C /path/to/miao-plugin checkout --detach 7d550cf762be7e9c42af803c6da5109e5e43d37c

python miao/prepare.py --source /path/to/miao-plugin --dest /path/to/runtime
npm --prefix /path/to/runtime ci --ignore-scripts --no-audit --no-fund
```

[上游锁定文件](upstreams.lock.json)记录了提交版本。准备脚本会校验上游工作树，并在运行目录生成 `runtime-receipt.json`。

### 3. 配置 Redis、出图和使用范围

在运行目录创建 `runtime-settings.json`，填写 AstrBot 可以访问的 Redis 地址和 Chromium 可执行文件路径。

```json
{
  "redis_url": "redis://127.0.0.1:6379/0",
  "browser_executable": "/usr/bin/chromium"
}
```

在 AstrBot 配置中启用插件的 `enabled` 开关，填写允许使用的 `groups` 或 `private_users`，然后重载并发送 `#喵喵帮助`。Node 路径可通过 `node_executable` 指定。[插件配置项](./_conf_schema.json)

<details>
<summary><strong>原版帮助卡、Yunzai-genshin 素材与更新</strong></summary>

扩展指令从运行目录下的 `plugins/miao-plugin/config/help.js` 追加，随仓库提供 [帮助卡配置](worker/help-config.js)。重建运行目录前可保存自己的帮助卡配置。日常更新使用主人命令 `#喵喵更新`，更新过程中会保留自定义配置和素材，加载失败时恢复旧内核。

下载固定提交的 Yunzai-genshin 源码归档后，可以在隔离目录安装选用的模板和素材。覆盖的卡片包括三游戏便笺、星铁养成、模拟抽卡、武器总览、原神探索与账号概况、绝区零邦布。[源码归档 tar.gz](https://github.com/TimeRainStarSky/Yunzai-genshin/archive/0290a17cd42c52671e3130fe4a0a5aa38a64faa4.tar.gz)

```bash
python miao/prepare_yunzai.py --archive /path/to/yunzai-genshin.tar.gz --dest /path/to/runtime
```

</details>

## 指令速查

原神用 `#`，星铁用 `*`，绝区零用 `%`。也可写成 `#星铁开拓力`、`#绝区零电量`。发送 `#原生功能` 查看完整指令，发送 `#喵喵帮助` 查看喵喵帮助卡。

| 想做的事 | 可直接发送 |
| --- | --- |
| 登录或切换账号 | `#扫码登录` · `#uid` · `#切换 序号` |
| 刷新并查看面板 | `#更新面板` · `#玛薇卡面板` · `@群友 #火神面板` |
| 看伤害、武器和排名 | `#玛薇卡伤害` · `#武器 飞雷` · `#火神排名` · `#全服排行 雷神 伤害 10` |
| 查账号日常 | `#树脂` · `*开拓力` · `%电量` · `#账本` · `#签到记录` |
| 处理抽卡记录 | 私聊 `#更新抽卡记录` · `#导入抽卡记录` · `#导出记录v4` |
| 模拟、计算和提醒 | `#模拟十连` · `#抽卡概率 帮助` · `#体力提醒 160` · `#订阅状态` |

<details>
<summary><strong>面板、战绩与排行</strong></summary>

| 类别 | 指令 |
| --- | --- |
| 角色与武器 | `#米游社更新面板` · `#极限玛薇卡` · `#飞雷之弦振` · `#雾切` |
| 群幽境排行 | `#幽境排名` · `#幽境排名 上期 单人 N6 2` · `#更新幽境记录` |
| Ark 样本排行 | `#全服统计 玛薇卡` · `#全服名次 雷神` · `#星铁全服排行 黄泉 评分` |
| 原神战绩 | `#喵喵深渊` · `#喵喵上期剧诗` · `#幽境` · `#月谕圣牌` · `#月谕圣牌交换` |
| 星铁战绩 | `*混沌` · `*虚构` · `*末日` · `*异相仲裁` · `*模拟宇宙` · `*蝗灾` · `*黄金机械` · `*不可知域` · `*差分宇宙` · `*货币战争` |
| 绝区零战绩 | `%式舆` · `%危局` · `%拟境` · `%零号空洞` · `%迷失之地` · `%临界推演` · `%漫行巡奏` · `%爬塔` · `%探索` · `%邦布` |

- 武器卡支持别名，展示立绘、满级基础攻击与副属性、精炼效果、突破材料，数据来自本地资源。
- 群幽境排行按 30 分钟节流补齐群内已绑定且登录的账号。每一行右侧的全服排名来自 Ark 公开名次，查不到或接口失败时显示横线。出图不可用时发送文字结果。
- 原神深渊、剧诗、幽境继续使用上游模板。星铁和绝区零新增玩法使用分页战绩卡。上期指令适用于官方接口支持周期切换的玩法。

</details>

<details>
<summary><strong>抽卡记录、模拟与资讯</strong></summary>

| 类别 | 指令 |
| --- | --- |
| 取得真实记录 | 私聊 `#更新抽卡记录` · `#全量更新抽卡记录`，可附官方抽卡链接 TXT |
| 导入与迁移 | `#导入抽卡记录`（UIGF 附件） · `#迁入旧抽卡记录`（旧 JSON） · `#抽卡文件` → `#导入抽卡文件 序号`（本人群根目录文件） |
| 导出和统计 | 私聊 `#导出记录v4` · 群内 `#强制导出记录` · `#喵喵抽卡记录` |
| 抽卡模拟 | `#模拟十连` · `#模拟十连2` · `#模拟十连武器` · `#模拟十连常驻` · `#模拟定轨 武器名` · `#模拟记录` · `#模拟规则` |
| 抽卡计算 | `#抽卡概率 帮助` · `#抽卡期望 角色 1 水位 35 大保底 预算 80` |
| 资讯 | `#公告` · `#资讯` · `#米游搜索 关键词` · `#米游帖子 帖子ID` · `#资源预估` |
| 直播兑换码 | `#兑换码` · `*兑换码` · `%兑换码`，查询官方发布的兑换码 |

海外抽卡记录可以通过 SDK 取得 authkey。抽卡模拟使用公开基础概率、硬保底和线性软保底模型，使用独立的模拟档案。概率计算展示期望、保底和预算达成率。

</details>

<details>
<summary><strong>便笺、订阅、账号与管理</strong></summary>

| 类别 | 指令 |
| --- | --- |
| 日常功能 | 三游戏均有 `账本 [月份]` · `账本历史` · `签到` · `签到记录` |
| 提醒与订阅 | `#订阅公告` · `#订阅活动提醒` · `#体力提醒 160` · `#派遣提醒` · `#提醒免打扰 23-8` · `#订阅状态` · `#取消全部订阅` |
| 游戏工具 | `#探索` · `#七圣概况` · `#武器背包` · `#尘歌壶 模数` · `#生日留影` · `#领取生日留影` · 私聊 `#消费记录`（官方流水链接 TXT） |
| 账号维护 | `#删除ck` · 私聊 `#账号关联 QQ` → 对方私聊 `#接受账号关联 QQ` · `#关联便笺 QQ` · `#解除账号关联 QQ` |
| 主人管理 | `#喵喵设置` · `#喵喵设置面板服务332` · `#喵喵更新` · `#喵喵更新图像` · `#喵喵api` · `#用户统计` · `#检查失效登录` · `#推送测试` |
| 公共查询授权 | 主人私聊 `#开放公共查询 UID` · `#关闭公共查询 UID` |

</details>

## 使用边界

- **账号隔离** · 凭据按平台、机器人、发送者、游戏和 UID 隔离。关联便笺由双方接受，公共查询只对明确授权的本人 UID 开放白名单内的只读接口。设备复用仅限同一用户、凭据一致的国服绑定。
- **抽卡数据** · authkey 的使用限于单次操作。所有分页完成且 UID 校验通过后才写入，UIGF ID 保持十进制字符串。导出以平台返回的真实文件 ID 为准。
- **任务与备份** · 自动签到、账本采集和签到成功推送默认关闭。订阅默认免打扰时间为 23:00 至次日 08:00。每日备份涵盖账号、账本、抽卡、订阅和模拟档。
- **验证范围** · 已用真实接口与隔离渲染验证部分原神、星铁、绝区零玩法。接口表现受账号和区服影响，圣牌多人交换、真实 QQ 文件交付、真实抽卡拉取和全角色数值差分仍需对应场景验收。

<details>
<summary><strong>接口限制与可选验证模块</strong></summary>

- 原神和星铁的账本依赖有效的账本授权。接口返回 `-100` 时，可通过官方重新登录刷新授权，战绩与历史数据依实际凭据状态读取。
- 部分米游社接口会返回 `1034`、`10035` 或 `10041`。可选的国服验证模块在插件数据目录中作为独立进程运行，收到验证回执后重试原游戏请求。遇到 `5003` 时按官方接口结果处理。
- 生日活动依赖对应登录权限，查询和领取分开。武器背包列出已装备武器，壶模数需要同区可访问的分享码。帖子详情受米游社接口验证影响，公告和搜索可独立使用。
- 当前公开功能范围以 [设置和指令定义](miao/settings.py) 为准。上游 65 个处理入口仅用于迁移核对。成就功能已撤下，旧档保留。

</details>

## 源码导航

| 位置 | 用途 |
| --- | --- |
| [`main.py`](main.py) · [`_conf_schema.json`](./_conf_schema.json) | AstrBot 入口、消息交付和插件配置 |
| [`miao/accounts.py`](miao/accounts.py) · [`miao/hoyolab.py`](miao/hoyolab.py) · [`miao/account_access.py`](miao/account_access.py) | 账号、米游社接口与授权 |
| [`miao/chronicle.py`](miao/chronicle.py) · [`miao/global_rank.py`](miao/global_rank.py) | 游戏战绩、样本榜单与名次查询 |
| [`miao/records.py`](miao/records.py) · [`miao/exports.py`](miao/exports.py) · [`miao/wishes.py`](miao/wishes.py) | 抽卡取得、导出与档案 |
| [`miao/subscriptions.py`](miao/subscriptions.py) · [`miao/maintenance.py`](miao/maintenance.py) | 提醒、固定版本更新与回滚 |
| [`worker/`](worker/) · [`worker/templates/`](worker/templates/) | Node 通讯桥、游戏计算与卡片模板 |

## 第三方与许可

适配层采用 [MIT 许可](LICENSE)。感谢 [miao-plugin](https://github.com/yoimiya-kokomi/miao-plugin) 及相关项目的作者。上游资源、Mora、梁氏扩展和可选验证码模块遵守各自许可，详见 [第三方声明](THIRD_PARTY_NOTICES.md)。
