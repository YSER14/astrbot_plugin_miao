# 幽境难度徽记（worker/templates/medals）

`medal_1.png` 到 `medal_6.png`，以及 `medal_6_plus.png`，是《原神》幽境危战的难度徽记。
群幽境榜每一行用它们标难度。文件取自 [ark-plugin](https://github.com/NotIvny/ark-plugin)
`resources/character/img/`（MIT，Copyright (c) 2025 NotIvny）。图像版权归米哈游所有，
本仓库不为其重新授权。`miao/prepare.py` 重建运行目录时，把它们复制到
`plugins/miao-plugin/resources/astrbot/medals/`。

# 角色立绘补充图（character-art）

`character-art/<角色名>/` 是本插件为喵喵本体没有图的角色补的卡片立绘，落点与
miao-plugin 自带的 `resources/character-img/<角色名>/` 相同（`CharImg.getCardImg`
直接从运行目录读），由 `miao/prepare.py` 的 `copy_character_art()` 在每次重建运行
目录时搬回 runtime。

- 来源：米哈游《原神》官方角色立绘，经 bilibili 原神 wiki 公开图库取用，例如
  `https://wiki.biligame.com/ys/Special:FilePath/丝柯克抽卡立绘.png`（2026-11-19 取）。
  透明立绘按角色配色合成一张背景并转成 webp，只为适配卡片尺寸；批量补图脚本是
  仓库根目录的 `scripts/fetch_character_art.py`。
- 版权归米哈游所有；本仓库不为其重新授权，与原版 miao-plugin 的图片资源同等对待。

# 预设面板数据（worker/presets）

`worker/presets/<game>/<uid>.json` 是「理论极限/核爆/辅助/平民/毕业/试用」预设玩家数据，
取自 liangshi-calc（MIT）`replace/data/1/PlayerData/`：
https://gitee.com/liangshi233/liangshi-calc （固定提交 `0e10d4f56b991e194d3595aedfeeed91cf08dbfa`）

只做格式搬运，不改数值；缺数据的预设（原神「毕业」、星铁除极限外）不随包分发。
按 MIT 要求保留原作者版权与许可声明，见 liangshi-calc 仓库 LICENSE。

# Reviewed upstream add-ons

- Yunzai-genshin: https://github.com/TimeRainStarSky/Yunzai-genshin at
  `0290a17cd42c52671e3130fe4a0a5aa38a64faa4`. `miao/prepare_yunzai.py` reads a
  separate source archive and installs the selected, unmodified templates and
  assets into the private runtime. The checkout has no verified license notice.
  The plugin package contains the adapter and does not include those assets.

`prepare_addons.py` installs the following pinned source trees with their original
LICENSE and README files. Compatibility patches are recorded by that preparer;
the original Yunzai startup/update scripts are not executed.

- Mora: https://gitee.com/Rrrrrrray/mora-plugin, commit
  `e75e320de71d3743bfabae77504ce7c0928aca84`, GPL-3.0. The installed source includes
  its full GPL license. Public guide assets are from its resource repository at
  `85231a2a1dc2ea0c1c67568a97ac3e144e734b72`; its README credits and image-source
  notices are retained. Images do not receive a new license from this adapter.
- Liangshi: https://gitee.com/liangshi233/liangshi-calc, commit
  `0e10d4f56b991e194d3595aedfeeed91cf08dbfa`, MIT, copyright (c) 2024 liangshi.
  This includes the preset data above. The MIT text reproduced below applies.
- Retired achievement resources (withdrawn at the user's request on 2026-11-04,
  no registered handler or new-install dependency): https://github.com/zolay-poi/achievements-plugin, commit
  `256671815c0467284ef34ddc8c7a2db6100ad405`, MIT, copyright (c) 2022 zolay.
  Its catalog/templates and README notices are retained. The MIT text below applies.

The retired achievement adapter used Cocogoat's public browser scanner protocol,
rather than copying or replacing its OCR engine. It is no longer registered.
Protocol reference:
https://github.com/YuehaiTeam/cocogoat/tree/06e2e0081888b49393d9fafb37a9a3a9e286d7c4
(BSD-3-Clause). UIAF interchange format:
https://uigf.org/zh/standards/uiaf.html

# Snap Hutao device compatibility profile

`record-device-profile.json` and the registration payload in `record_device.py`
adapt the pinned `UserFingerprintService.cs` and `HoyolabOptions.cs` from:
https://github.com/SnapHutaoRemasteringProject/Snap.Hutao.Remastered/tree/3b7475ed3eca4aedf9cb81d94741bfbe6fa189f5

MIT License

Copyright (c) 2022-2025 DGP Studio
Copyright (c) 2026 DGP Studio (Snap.Nicole)
Copyright (c) 2026 Snap.HutaoRemasteringProject

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
