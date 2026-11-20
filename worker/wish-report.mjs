/** Recalculate Genshin wish history. buildWishReport(account, banners, item, now) accepts owned UIGF rows and pinned banner metadata. */
import { inflateSync } from 'node:zlib';
import { maskUid } from './uid-mask.mjs';

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const POOLS = [
  { id: '301', label: '角色池', hard: 90, banner: 'char5' },
  { id: '302', label: '武器池', hard: 80, banner: 'weapon5' },
  { id: '200', label: '常驻池', hard: 90 },
  { id: '500', label: '集录池', hard: 90 },
  { id: '100', label: '新手池', hard: 90 },
];
const PAGE_SIZE = 108;
const dateNumber = time => Date.parse(time.replace(' ', 'T') + 'Z');
const blank = '—';
const ratio = (sum, count, decimals = 0) => count ? (sum / count).toFixed(decimals) : blank;
const percent = (wins, count) => count ? ratio(100 * wins, count, 1) + '%' : blank;
const namedPool = pool => pool === '400' ? '301' : pool; // 双角色池抽取不同 UP，保底计数共用。

function lastYear(now, zone) {
  const local = new Date(now + zone * HOUR);
  const month = local.getUTCMonth();
  local.setUTCFullYear(local.getUTCFullYear() - 1);
  if (local.getUTCMonth() !== month) local.setUTCDate(0); // 2 月 29 日对应上年 2 月末。
  return +local - zone * HOUR;
}

function bannerHistory(banners, zone) {
  const first = new Map();
  const windows = banners.map(banner => ({
    ...banner,
    // 维护开服的 06:00 是国服资料时间。常规换池按各区服的当地钟点。
    start: dateNumber(banner.from) - (banner.from.endsWith('06:00:00') ? 8 : zone) * HOUR,
    end: dateNumber(banner.to) - zone * HOUR,
  })).sort((a, b) => a.start - b.start);
  for (const window of windows) {
    for (const name of window.char5 || []) if (!first.has(name)) first.set(name, window.start);
  }
  return { windows, first };
}

function pullOrder(a, b) {
  // 保留雪花 ID 的十进制精度。时间相同的十连也按实际出卡顺序结算。
  return a.at - b.at || a.id.length - b.id.length || a.id.localeCompare(b.id);
}

function readPulls(account, item, cutoff, now) {
  const items = new Map();
  const seen = new Set();
  const rows = [];
  for (const [id, pool, time, itemId, rank, rawName] of account.rows) {
    const at = dateNumber(time) - account.timezone * HOUR;
    if (at < cutoff || at > now || seen.has(id)) continue;
    seen.add(id);
    if (!items.has(itemId) && (!rank || rank === '5')) items.set(itemId, item(itemId));
    const meta = items.get(itemId);
    rows.push({
      id, at, time, pool: namedPool(pool), star: /^[345]$/.test(rank) ? Number(rank) : meta?.star || 0,
      name: meta?.name || rawName, image: meta?.image || '',
    });
  }
  return rows.sort(pullOrder);
}

function upResult(pull, key, history) {
  if (!key || !pull.name) return null;
  const window = history.windows.findLast(phase => phase.start <= pull.at && pull.at <= phase.end);
  const names = window?.[key];
  if (!names?.length) return null; // 卡池资料缺失，UP 和小保底留空。
  return names.includes(pull.name);
}

function analyzePool(pulls, pool, history) {
  const gold = [];
  const stats = { fiveUsed: 0, fourUsed: 0, fours: 0, upNum: 0, upUsed: 0,
    smallNum: 0, smallWin: 0, winStreak: 0, lossStreak: 0, debut: 0, rerun: 0, unknown: 0 };
  let previousUp = null;
  let win = 0;
  let loss = 0;
  let upStart = 0;
  let upKnown = true;
  for (const [index, pull] of pulls.entries()) {
    const pos = index + 1;
    if (!pull.star) stats.unknown += 1;
    if (pull.star === 4) {
      stats.fourUsed = pos;
      stats.fours += 1;
    }
    if (pull.star !== 5) continue;
    const up = upResult(pull, pool.banner, history);
    const pity = pos - stats.fiveUsed;
    stats.fiveUsed = pos;
    gold.push({ name: pull.name || '未知物品', image: pull.image, pity, time: pull.time, up });
    if (!pool.banner) continue;
    if (up === null) {
      upKnown = false;
      win = loss = 0;
    } else if (previousUp === true) {
      stats.smallNum += 1;
      stats.smallWin += Number(up);
      win = up ? win + 1 : 0;
      loss = up ? 0 : loss + 1;
      stats.winStreak = Math.max(stats.winStreak, win);
      stats.lossStreak = Math.max(stats.lossStreak, loss);
    } else if (previousUp === false && up === false) {
      // 连续两次歪意味着存档可能断过；两段连续小保底样本不能接在一起。
      win = loss = 0;
    }
    if (up) {
      if (upKnown) {
        stats.upNum += 1;
        stats.upUsed += pos - upStart;
      }
      upStart = pos;
      upKnown = true;
      const first = history.first.get(pull.name);
      if (pool.id === '301' && first !== undefined) {
        const debut = history.windows.some(phase => phase.start === first && first <= pull.at && pull.at <= phase.end);
        stats[debut ? 'debut' : 'rerun'] += 1;
      }
    }
    previousUp = up;
  }
  return { ...pool, ...stats, gold: gold.reverse(), total: pulls.length,
    from: pulls[0].time.slice(0, 16), to: pulls.at(-1).time.slice(0, 16) };
}

function poolMetrics(pool) {
  const { total, gold, fiveUsed, fourUsed, fours, smallWin, smallNum, upUsed, upNum } = pool;
  let min = Infinity;
  let max = 0;
  for (const { pity } of gold) {
    min = Math.min(min, pity);
    max = Math.max(max, pity);
  }
  return [
    ['未出五星', total - fiveUsed], ['五星平均', ratio(fiveUsed, gold.length)],
    ...(pool.banner ? [['小保底不歪', percent(smallWin, smallNum)]] : [['五星个数', gold.length]]),
    ['最非', gold.length ? max : blank],
    ['未出四星', total - fourUsed],
    ...(pool.banner
      ? [['UP 平均', ratio(upUsed, upNum, 1)], ['UP 平均原石', ratio(160 * upUsed, upNum)]]
      : [['四星平均', ratio(fourUsed, fours)], ['四星个数', fours]]),
    ['最欧', gold.length ? min : blank],
  ].map(([label, value]) => ({ label, value }));
}

function groupCards(cards, hard) {
  const years = new Map();
  for (const card of cards) {
    const year = card.time.slice(0, 4);
    const tone = card.pity <= 10 ? 'early' : card.pity < hard * .5 ? 'green' : card.pity < hard * .83 ? 'violet' : 'late';
    if (!years.has(year)) years.set(year, []);
    years.get(year).push({ ...card, tone, date: card.time.slice(5, 10) });
  }
  return [...years].map(([year, cards]) => ({ year, cards }));
}

/** Build the report from the displayed time range. No saved row is modified. */
export function buildWishReport(account, banners, item, now = Date.now(), model = () => false) {
  const { full, only, page, timezone } = account;
  const cutoff = full ? -Infinity : lastYear(now, timezone);
  const pulls = readPulls(account, item, cutoff, now).filter(pull => !only || pull.pool === only);
  if (!pulls.length) return null;
  const history = bannerHistory(banners, timezone);
  const pools = POOLS.flatMap(pool => {
    const records = pulls.filter(row => row.pool === pool.id);
    return records.length ? [analyzePool(records, pool, history)] : [];
  });
  const chars = pools.find(pool => pool.id === '301');
  const weapons = pools.find(pool => pool.id === '302');
  const streakPool = chars || weapons;
  let gap = now - pulls.at(-1).at;
  for (let index = 1; index < pulls.length; index += 1) {
    gap = Math.max(gap, pulls[index].at - pulls[index - 1].at);
  }
  const days = Math.floor(gap / DAY);
  const upRate = chars ? percent(chars.smallWin, chars.smallNum) : blank;
  const first = chars ? percent(chars.debut, chars.debut + chars.rerun) : blank;
  const metrics = [
    ['总抽数', pulls.length], ['角色小保底不歪', upRate],
    ['UP 角色平均抽数', chars ? ratio(chars.upUsed, chars.upNum, 1) : blank],
    ['UP 武器平均抽数', weapons ? ratio(weapons.upUsed, weapons.upNum, 1) : blank],
    [chars ? '角色最多连 UP' : '最多连 UP', streakPool?.winStreak ?? blank],
    [chars ? '角色最多连歪' : '最多连歪', streakPool?.lossStreak ?? blank],
    ['最长未抽卡 / 天', days],
    ['首发 / 复刻出金比', first === blank ? blank : `${Math.round(parseFloat(first))}:${100 - Math.round(parseFloat(first))}`],
  ].map(([label, value]) => ({ label, value }));
  const rated = chars?.upNum && !chars.unknown && model({
    game: 'gs', type: 301, isUpPool: true, upNum: chars.upNum, upUsed: chars.upUsed,
    fiveNum: chars.gold.length, fiveUsed: chars.fiveUsed, smallNum: chars.smallNum, smallWin: chars.smallWin,
  });
  const pages = Math.max(1, Math.ceil(pools.reduce((sum, pool) => sum + pool.gold.length, 0) / PAGE_SIZE));
  if (page > pages) return { pages };
  let index = 0;
  const sections = pools.map(pool => {
    const from = Math.max(0, (page - 1) * PAGE_SIZE - index);
    const to = Math.max(0, page * PAGE_SIZE - index);
    index += pool.gold.length;
    return { ...pool, gold: undefined, metrics: poolMetrics(pool), years: groupCards(pool.gold.slice(from, to), pool.hard) };
  });
  const [firstSection, ...rest] = sections;
  const columns = firstSection.id === '301'
    ? [[firstSection], rest]
    : [sections.filter((_, index) => index % 2 === 0), sections.filter((_, index) => index % 2 === 1)];
  return {
    uid: maskUid(account.uid), page, pages, full, sections, metrics, rated,
    columns: columns.filter(column => column.length),
    unknown: pools.reduce((sum, pool) => sum + pool.unknown, 0),
  };
}

/** Resolve names and artwork by item ID, then render one bounded page. */
export async function wishReport(params, models, banners, model, render) {
  const { rows: packed, ...account } = params;
  account.rows = JSON.parse(inflateSync(Buffer.from(packed, 'base64'), { maxOutputLength: 48 * 1024 * 1024 }));
  const item = id => {
    const character = models.Character.get(Number(id), 'gs');
    const weapon = character ? null : models.Weapon.get(Number(id), 'gs');
    return character
      ? { name: character.name, star: character.star, image: character.imgs?.face || '' }
      : { name: weapon?.name, star: weapon?.star, image: weapon?.imgs?.icon || '' };
  };
  const view = buildWishReport(account, banners, item, Date.now(), model);
  if (!view) return { empty: true };
  if (!view.sections) return view;
  const lines = view.metrics.map(row => `${row.label} ${row.value}`);
  const text = [
    `原神祈愿记录 · UID ${view.uid} · ${view.full ? '全部已存' : '近一年'}`,
    ...lines,
    ...view.sections.map(pool => `${pool.label} ${pool.total} 抽 · 已出 ${pool.fiveUsed ? pool.metrics[1].value + ' 抽/五星' : '0 个五星'}`),
  ].join('\n');
  try {
    return { image: await render(view), text };
  } catch (error) {
    console.error('Wish report rendering failed:', error.message);
    return { text };
  }
}
