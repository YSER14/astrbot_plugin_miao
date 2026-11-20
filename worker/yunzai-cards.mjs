/** Render data already fetched by AstrBot in the pinned Yunzai-genshin templates.
 * Example: await renderYunzaiCard(event, 'daily-note', view, models).
 * Returns null when there is no applicable template or the optional assets are absent.
 */
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { render } from './render.mjs';
import { maskUid } from './uid-mask.mjs';

const resources = path.resolve('plugins/yunzai-genshin/resources');
const miaoResources = path.resolve('plugins/miao-plugin/resources');
const notes = { gs: 'html/player/daily-note-gs', sr: 'html/player/daily-note-sr', zzz: 'ZZZero/html/dailyNote/note' };
const blank = '—';
const invisible = 'data:image/gif;base64,R0lGODlhAQABAIAAAP///wAAACH5BAEAAAAALAAAAAABAAEAAAICRAEAOw==';
const shanghai = { timeZone: 'Asia/Shanghai' };

function localAsset(root, relative) {
  if (!relative) return invisible;
  const file = path.join(root, relative);
  return fs.existsSync(file) ? pathToFileURL(file).href : invisible;
}

// Both templates prepend _miao_path themselves. Keep resolved paths relative to that root.
function relativeArt(relative) {
  return relative && localAsset(miaoResources, relative) !== invisible ? relative : '';
}

function metric(rows, label) {
  return rows.get(label)?.split('/') || [blank, blank];
}

function dailyNote(view) {
  const rows = new Map(view.rows.map(({ label, value }) => [label, String(value)]));
  const now = new Date();
  const day = now.toLocaleDateString('zh-CN', { ...shanghai, month: 'long', day: 'numeric', weekday: 'long' });
  const clock = now.toLocaleTimeString('zh-CN', { ...shanghai, hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  const data = { uid: view.uid, day, dayMb2: day, nowDay: clock };
  const shown = new Set();
  const extra = [];
  const omit = [];
  if (view.game === 'gs') {
    [data.current_resin, data.max_resin] = metric(rows, '树脂');
    [data.current_home_coin, data.max_home_coin] = metric(rows, '洞天宝钱');
    [data.finished_task_num, data.total_task_num] = metric(rows, '每日委托');
    [data.current_expedition_num, data.max_expedition_num] = metric(rows, '派遣');
    [data.remain_resin_discount_num, data.resin_discount_num_limit] = metric(rows, '周本减半');
    data.resinMaxTime = data.current_resin !== data.max_resin && rows.has('恢复') ? `${rows.get('恢复')}后` : '';
    data.coinTime = data.current_home_coin !== data.max_home_coin ? rows.get('宝钱回满') : '';
    data.is_extra_task_reward_received = rows.get('委托额外奖励') === '已领取' ? 1 : 0;
    data.expeditions = view.expeditions;
    const expedition = view.expeditions.find(item => item.status.startsWith('剩余'));
    data.remainedTime = expedition ? `${expedition.status.slice(2)}后` : '';
    const transformer = rows.get('参量质变仪');
    data.transformer = { obtained: !!transformer, reached: transformer === '可使用', recovery_time: transformer?.split('剩余')[1] || blank };
    const required = [
      ['树脂', '恢复'], ['洞天宝钱', '宝钱回满'], ['每日委托', '委托额外奖励'],
      ['派遣'], ['周本减半'], ['参量质变仪'],
    ];
    required.forEach((labels, index) => {
      if (labels.every(label => rows.has(label))) labels.forEach(label => shown.add(label));
      else omit.push(`#container > .item:nth-of-type(${index + 2})`);
    });
    if (!expedition && view.expeditions.some(item => item.status !== '已完成')) {
      omit.push('#container > .item:nth-of-type(5)');
      shown.delete('派遣');
    }
    extra.push(...view.expeditions.map(item => `${item.label} · ${item.status}`));
  } else if (view.game === 'sr') {
    [data.current_stamina, data.max_stamina] = metric(rows, '开拓力');
    [data.accepted_epedition_num, data.total_expedition_num] = metric(rows, '派遣');
    const progress = Number(data.current_stamina) / Number(data.max_stamina);
    data.bfStamina = `${Number.isFinite(progress) ? Math.min(100, Math.max(0, progress * 100)) : 0}%`;
    data.resinMaxTime = rows.get('恢复') || blank;
    data.stamina_recover_time = data.current_stamina !== data.max_stamina ? 1 : 0;
    data.expeditions = view.expeditions.map(item => ({
      name: item.label, remaining_time: item.status === '已完成' ? 0 : 1, dateTime: item.status,
      bfTime: item.status === '已完成' ? '100%' : '0%', avatars: [],
    }));
    omit.push('.uid_item:nth-child(2)', '.title_date .icon');
    if (!rows.has('开拓力')) omit.push('.subject');
    else ['开拓力', '恢复'].forEach(label => shown.add(label));
    if (!rows.has('派遣')) omit.push('.title_wt');
    else shown.add('派遣');
  } else {
    const [current, max] = metric(rows, '电量');
    const [vitality, vitalityMax] = metric(rows, '每日活跃');
    data.energy = { progress: { current, max } };
    data.vitality = { current: vitality, max: vitalityMax };
    data.card = rows.get('刮刮卡') || blank;
    data.sale_state = rows.get('录像店') || blank;
    data.resinMaxTime = data.resinMaxTimeMb2 = current !== max ? rows.get('恢复') || '' : '';
    if (!rows.has('恢复')) omit.push('.energy .status');
    ['电量', '恢复', '每日活跃', '刮刮卡', '录像店'].forEach(label => shown.add(label));
  }
  for (const [label, value] of rows) {
    if (!shown.has(label)) extra.push(`${label} ${value}`);
  }
  if (view.notice) extra.push(view.notice);
  return { data, omit, extra };
}

function simulation(view, models) {
  const list = view.items.map(item => {
    const character = models.Character.get(item.name, 'gs');
    const weapon = character ? null : models.Weapon.get(item.name, 'gs');
    return {
      type: character ? 'role' : 'weapon', star: item.rank, rand: item.rank === 5 ? 1 : 0,
      imgFile: relativeArt(character?.imgs?.gacha || character?.imgs?.splash || weapon?.imgs?.gacha || weapon?.imgs?.icon),
    };
  });
  const counts = [`${view.draw_count} 抽 · 五星 ${view.five_star_count}`];
  if (view.pity5 !== undefined) counts.push(`距上次五星 ${view.pity5} 抽`);
  if (view.progress) counts.push(`今日 ${view.progress}`);
  return {
    data: { name: '模拟抽卡', info: counts[0], nowFive: view.five_star_count, poolName: view.subtitle, list },
    omit: ['.times'],
    extra: [
      `${view.subtitle} · ${counts.join(' · ')}`,
      view.items.map(item => `${item.name} ${item.rank}★`).join('、'),
      view.notice,
    ].filter(Boolean),
  };
}

function weaponOverview(view, models) {
  const list = view.items.map(item => ({
    role_icon: relativeArt(models.Character.get(item.role_name, 'gs')?.imgs?.side),
    icon: relativeArt(models.Weapon.get(item.name, 'gs')?.imgs?.icon),
    showName: item.name,
    rarity: item.rarity, level: item.level ?? blank, affix_level: item.affix_level,
  }));
  const count = { ...view.counts, ...Object.fromEntries(view.types.map(row => [row.name, row.count])) };
  return {
    data: { uid: view.uid, list, count },
    extra: [
      view.subtitle,
      ...(!list.length ? ['没有可展示的已装备武器。'] : []),
      ...view.items.map(item => [item.role_name, item.name, item.level !== undefined && `Lv.${item.level}`, item.affix_level !== undefined && `精炼 ${item.affix_level}`].filter(Boolean).join(' · ')),
    ],
  };
}

function growth(view, models) {
  const { avatar, equipment } = view.body;
  const character = models.Character.get(view.character.name, 'sr');
  const dataCharacter = { name: view.character.name, level: avatar.cur_level, rarity: character?.star };
  if (equipment) {
    const weapon = models.Weapon.get(equipment.item_id, 'sr');
    dataCharacter.equip = { name: weapon?.name || '光锥', level: equipment.cur_level, rarity: weapon?.star, icon: localAsset(miaoResources, weapon?.imgs?.icon) };
  }
  const setSkill = [avatar.target_level, equipment?.target_level, ...view.traces.map(trace => trace.target)];
  const skillList = view.traces.slice(0, 4).map((trace, index) => ({
    anchor: `Point0${index + 1}`, cur_level: trace.current,
    item_url: localAsset(miaoResources, character?.imgs?.[['a', 'e', 'q', 't'][index]]),
  }));
  // The legacy material grids accept the aggregate rows through any one bucket.
  const materials = view.materials.map(item => ({
    item_name: item.name, num: item.amount,
    item_url: localAsset(miaoResources, models.Material.get(item.name, 'sr')?.icon),
  }));
  const stock = view.materials.filter(row => row.owned !== undefined).map(row => `${row.name} · 需要 ${row.amount} · 拥有 ${row.owned} · 还缺 ${row.lack}`);
  return {
    data: { uid: view.uid, dataCharacter, setSkill, skillList, computes: { avatar_consume: [], skill_consume: materials, equipment_consume: [] } },
    omit: ['.skillname .skillLv'],
    rename: { '.role_separate_line': '养成材料总计' },
    extra: [
      ...view.traces.slice(4).map(trace => `${trace.name} Lv.${trace.current} → Lv.${trace.target}`),
      ...stock,
      ...(view.unowned ? ['角色未出现在已拥有列表，起始等级以米游社返回为准。'] : []),
    ],
  };
}

function report(view) {
  const data = view.original;
  const uid = maskUid(data.uid);
  if (data.kind === 'buddy') {
    const list = data.list.map(item => ({ ...item, rarity: item.rarity === 4 ? 'A' : item.rarity === 5 ? 'S' : item.rarity }));
    return {
      data: { uid, list },
      extra: list.length ? [] : ['接口确认暂无已拥有邦布。'],
    };
  }
  return {
    data: {
      uid, gamename: data.nickname || view.title, gamelevel: data.level ?? blank,
      avatar: localAsset(resources, 'img/other/原神.png'), line: data.lines,
      explor: data.explorations,
    },
    omit: data.explorations.length ? [] : ['.explor_box'],
    extra: data.extra,
  };
}

// Insert missing fields as text after the original card, leaving the source HTML/CSS on disk byte-for-byte.
function decorate({ omit = [], rename = {}, extra = [] }) {
  const ignored = omit.flatMap(selector => Array.from(document.querySelectorAll(selector)));
  for (const node of ignored) node.remove();
  for (const [selector, text] of Object.entries(rename)) {
    const node = document.querySelector(selector);
    if (node) node.textContent = text;
  }
  for (const img of document.querySelectorAll('img')) {
    if (img.getAttribute('src')?.endsWith('/') || !img.naturalWidth) img.style.visibility = 'hidden';
  }
  if (!extra.length) return;
  const container = document.getElementById('container');
  const capture = document.createElement('div');
  capture.id = 'miao-render';
  capture.style.cssText = `display:flow-root;width:${container.offsetWidth}px`;
  container.before(capture);
  capture.append(container);
  const footer = document.createElement('div');
  footer.style.cssText = 'background:#f5f2ec;color:#3b3934;padding:10px 14px;font:14px/1.6 sans-serif;overflow-wrap:anywhere;clear:both';
  for (const line of extra) {
    const row = document.createElement('div');
    row.textContent = line;
    footer.append(row);
  }
  capture.append(footer);
}

const cards = {
  'daily-note': { template: view => notes[view.game], plan: dailyNote },
  'simulation-result': { template: () => 'html/gacha/gacha-trial', plan: simulation },
  'weapon-overview': { template: () => 'html/avatar/weapon', plan: weaponOverview },
  'growth-sr': { template: () => 'html/calculator/calculator-sr', plan: growth },
  'game-report': {
    template: view => view.original && (view.original.kind === 'buddy' ? 'ZZZero/html/buddy/buddy' : 'html/player/role-explore'),
    plan: report,
  },
};

/** Matching templates only. A source-only installation may omit Yunzai resources. */
export function hasYunzaiCard(card, view) {
  const template = cards[card]?.template(view);
  return Boolean(template && fs.existsSync(path.join(resources, template + '.html')));
}

export async function renderYunzaiCard(event, card, view, models) {
  if (!hasYunzaiCard(card, view)) return null;
  const { plan, template: chooseTemplate } = cards[card];
  const template = chooseTemplate(view);
  const presentation = plan(view, models);
  return render(event, 'yunzai-genshin', template, { ...presentation.data, yzName: 'AstrBot', yzVersion: '· Yunzai-genshin' },
    { retType: 'base64', decorate, view: { omit: presentation.omit, rename: presentation.rename, extra: presentation.extra } });
}
