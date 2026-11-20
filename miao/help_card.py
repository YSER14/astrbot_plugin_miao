"""The one help list: groups of (command line, what it answers).

Example:
    from .help_card import groups
    for name, entries in groups:
        print(name, [title for title, _desc in entries])

Two surfaces read this module, so a command is described exactly once:

* ``miao/addons.py`` renders ``#喵喵帮助`` through ``worker/templates/addon-help.html``;
* ``scripts/gen_miao_help.py`` renders ``worker/help-config.js``, the overlay that
  appends our groups after the upstream card in miao-plugin's own ``help.js``.

Only commands that were actually measured belong here. A user reads the card
before typing, so an entry that does not answer is worse than a shorter card.

Titles are what the user types, descriptions say what comes back. Neither may
contain a single quote, a backslash or a newline: the generated JavaScript writes
them inside single quotes with no escaping (``gen_miao_help.py`` refuses them).
"""

# Each item is (group title, [(command line, what it answers), ...]).
groups = [
    (
        "账号 · 签到 · 账本",
        [
            ("#扫码登录 #绑定 <UID>", "扫码登录后自动绑定三款游戏的国服 UID"),
            ("#uid #切换 <序号>", "看当前用哪个 UID / 换成同账号的另一个"),
            ("#我的ck #删除ck", "查看或删除已保存的米游社凭据"),
            ("#签到 #签到记录 #签到状态", "手动签一次 / 看今天签没签上"),
            ("#账本 [月份] #账本历史 #原石统计", "札记收入（只原神），历史只读本地表"),
            ("#便笺 #今日素材 #原图", "实时便笺、今日天赋素材；#原图 要引用一张卡片"),
        ],
    ),
    (
        "抽卡记录",
        [
            (
                "#喵喵抽卡记录 #喵喵抽卡全部记录",
                "本人的抽卡记录图；短写 #抽卡记录 #角色记录 #武器记录 #常驻记录 #光锥记录 都认，星铁前面加 #星铁",
            ),
            ("#喵喵抽卡统计 #抽卡记录状态", "抽卡统计；#抽卡记录状态 只看本地存了多少条"),
            (
                "#更新抽卡记录 #全量更新抽卡记录",
                "私聊把链接存成 TXT 一并发来（只收 TXT 附件）；全量版从头重拉",
            ),
            (
                "#导入抽卡记录 #迁入旧抽卡记录",
                "UIGF 的 JSON / 原喵喵旧档跟指令一起发，只读你这条消息的附件",
            ),
            (
                "#抽卡帮助 #导出记录",
                "文字教程：更新、导入、导出、群文件清单都在这里",
            ),
        ],
    ),
    (
        "角色面板与群榜",
        [
            ("#更新面板 #面板 #角色面板 #角色伤害", "同步米游社展柜后看面板与伤害"),
            ("#角色圣遗物 #角色武器 #角色天赋", "单角色的圣遗物评分、武器与天赋"),
            ("#武器 飞雷 #飞雷之弦振 #雾切", "单把武器的资料卡：满级基础攻击、副属性、精炼、突破材料"),
            ("@群友 #<角色>面板", "查被 @ 那个人的面板，用他自己的缓存"),
            ("#<角色>排名 #最强<角色> #角色评分排名", "本群同角色的伤害 / 评分排名"),
            ("#刷新排名 #面板练度统计", "重建本群榜单（主人或管理员）、看全群练度"),
        ],
    ),
    (
        "星铁",
        [
            ("#星铁面板 #星铁更新面板", "星铁角色面板与展柜更新"),
            ("#星铁绑定 <UID> #星铁签到 #星铁体力", "单绑一个星铁 UID、签到、实时便笺"),
            ("*养成计算 流萤 80 80 6 10 10 10", "星铁角色与光锥的养成材料"),
            ("*混沌 *虚构 *末日 *异相仲裁", "星铁深渊战绩；另有 *模拟宇宙 *货币战争"),
            ("#星铁兑换码 #星铁抽卡记录", "星铁兑换码；抽卡记录短写会自动补成 #星铁喵喵抽卡记录"),
        ],
    ),
    (
        "预设与扩展计算",
        [
            ("#极限<角色> #核爆<角色> #辅助<角色>", "梁氏预设面板；写 #玛薇卡极限面板 也认"),
            ("#平民<角色> #毕业<角色> #试用<角色>", "同一套写法的另外几个关键词"),
            ("#梁氏预设版本 [序号] #刷新预设面板", "看或切换预设版本、覆盖写入模拟预设（主人）"),
            ("#预设面板 #生成原神预设面板 参数", "预设面板用法、生成一份模拟面板"),
            (
                "#分享原神角色面板 #分享星铁角色面板 #导入面板 分享码",
                "导出或导入面板分享码",
            ),
            ("#米游扩展状态 #计算反馈", "扩展是否就绪、计算问题去哪反馈"),
        ],
    ),
    (
        "攻略 · 深渊",
        [
            ("#角色攻略 *角色攻略 %角色攻略", "原神 / 星铁 / 绝区零的角色攻略"),
            ("#角色配队 #角色参考面板 #角色收益曲线", "配队、参考面板与收益曲线"),
            ("#角色复刻 #角色复刻表", "复刻日程；#胡桃复刻 这类写法也认"),
            ("#版本深渊 #历代12层 #版本阵容参考", "版本深渊阵容与历史 12 层"),
            (
                "#深渊 #深渊组队 #剧诗 #幽境 #幽境排名 #更新幽境记录",
                "深渊、剧诗、幽境的阵容与统计；本群幽境榜读本地快照",
            ),
        ],
    ),
    (
        "七圣 · 活动 · 设置",
        [
            (
                "#七圣卡组 #七圣卡牌 <牌名> #七圣召唤查询角色牌",
                "七圣召唤卡组与卡牌查询",
            ),
            ("#兑换码 #星铁兑换码 #活动", "最新直播兑换码、进行中的活动"),
            ("#原生功能 #喵喵设置", "本插件原生指令清单与开关面板"),
            ("#摩拉更新 #梁氏更新 #更新摩拉资源", "更新扩展资源（主人）"),
            ("#喵喵api #喵喵开发状态", "内核版本与开发状态（主人）"),
        ],
    ),
]

# 同一份清单的另一种取法：计划里写的是 GROUPS，导入方不用猜大小写。
GROUPS = groups
