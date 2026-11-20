/** Dispatch Atlas, BookDex and Nanoka without starting Yunzai.
 * handleEncyclopedia('bookdex', event, signal) serves a chat command.
 * From the runtime root, node bridge/genshin-encyclopedia.mjs seed-bookdex fills its wiki cache.
 */
import fs from 'node:fs/promises';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { fileURLToPath, pathToFileURL } from 'node:url';

const root = process.cwd();
const run = promisify(execFile);
const atlasRoot = path.resolve(root, 'plugins/Atlas');
const atlasResources = path.join(atlasRoot, 'Genshin-Atlas');
const bookdexRoot = path.resolve(root, 'plugins/bookdex-plugin');
const nanokaRoot = path.resolve(root, 'plugins/gi-nanoka-plugin');
const assetRef = '3cfb3a3a09a01d00dea99b8d5501c303b58e988b';
const atlasMirrors = [
  'https://raw.githubusercontent.com/Nwflower/Genshin-Atlas/' + assetRef + '/',
  'https://gitee.com/Nwflower/genshin-atlas/raw/2a8beaaa0f41f8fa36dab183a7c061c379297b8f/',
];
const atlasRedirect = 'raw.giteeusercontent.com';
const atlasIndexes = new Map();
const maxAssetSize = 12 * 1024 * 1024;
let atlasInit;
let catalog;
let catalogLoading;
let bookdexLoading;
let bookdexRetryAfter = 0;
let screenshots = Promise.resolve();

const moduleAt = (directory, relative) => import(pathToFileURL(path.join(directory, relative)).href);
const senderKey = (event) => createHash('sha256').update(JSON.stringify([
  event.platform, event.self_id, event.group_id || '', event.user_id,
])).digest('hex');

/** Fetch only a relative Atlas resource already resolved through the original index. */
export async function atlasAsset(filename) {
  const resolved = path.resolve(filename);
  const relative = path.relative(atlasResources, resolved);
  if (relative.startsWith('..') || path.isAbsolute(relative) || !/\.(png|jpe?g|webp)$/i.test(relative)) return null;
  if (await fs.stat(resolved).then((stat) => stat.isFile(), () => false)) return resolved;
  const encoded = relative.split(path.sep).map(encodeURIComponent).join('/');
  let response;
  for (const base of atlasMirrors) {
    const signal = AbortSignal.timeout(7_000);
    response = await fetch(base + encoded, { signal, redirect: 'manual' }).catch(() => null);
    if (response?.status === 302) {
      const location = response.headers.get('location');
      await response.body?.cancel();
      const next = location ? new URL(location, base) : null;
      response = next?.protocol === 'https:' && next.hostname === atlasRedirect
        ? await fetch(next, { signal, redirect: 'error' }).catch(() => null) : null;
    }
    if (response?.ok && response.headers.get('content-type')?.startsWith('image/')) break;
    await response?.body?.cancel();
    response = null;
  }
  if (!response) return null;
  const chunks = [];
  let size = 0;
  for await (const chunk of response.body) {
    size += chunk.length;
    if (size > maxAssetSize) return null;
    chunks.push(chunk);
  }
  if (!size) return null;
  await fs.mkdir(path.dirname(resolved), { recursive: true });
  const temporary = resolved + '.' + randomUUID() + '.tmp';
  try {
    await fs.writeFile(temporary, Buffer.concat(chunks));
    await fs.rename(temporary, resolved);
    return resolved;
  } finally {
    await fs.rm(temporary, { force: true });
  }
}

/** Preserve the loaded Yunzai class API while sending forward messages via AstrBot. */
export async function atlasForward(event, messages, title) {
  const lines = messages.map((message) => typeof message === 'string'
    ? message.replace('请直接发送数字序号或对应指令', '请回复本条索引发送数字序号，或发送对应指令') : message);
  const nodes = lines.map((message) => ({ user_id: event.self_id, nickname: '喵喵', message }));
  const receipt = await event.reply({ type: 'forward', title, nodes });
  return receipt?.message_id ? receipt : event.reply(lines.join('\n'));
}

/** Render Atlas's own index when QQ declines a forwarded message. */
export async function atlasIndexImage(_name, data) {
  const { default: template } = await import('art-template');
  const { withPage } = await import('./render.mjs');
  const directory = path.join(root, 'temp', 'atlas', 'index');
  const html = path.join(directory, randomUUID() + '.html');
  const origin = path.join(atlasRoot, 'resource', 'massage', 'text.html');
  await fs.mkdir(directory, { recursive: true });
  try {
    await fs.writeFile(html, template(origin, data));
    const image = await withPage(async (page) => {
      await page.goto(pathToFileURL(html).href, { waitUntil: 'networkidle0', timeout: 12_000 });
      return page.screenshot({ fullPage: true, type: 'jpeg', quality: 84 });
    });
    return segment.image('base64://' + Buffer.from(image).toString('base64'));
  } finally {
    await fs.rm(html, { force: true });
  }
}

/** Reuse platform callbacks for upstream methods that issue asynchronous replies. */
function trackReplies(event, transform = (value) => value) {
  const pending = [];
  const ids = [];
  const wrapped = { ...event, reply(message, quote) {
    const sent = Promise.resolve(event.reply(transform(message), quote)).then((receipt) => {
      if (receipt?.message_id) ids.push(...[receipt.message_id].flat().map(String));
      return receipt;
    });
    // Some original handlers return before awaiting reply. Track sender failures immediately.
    void sent.catch(() => {});
    pending.push(sent);
    return sent;
  } };
  return { wrapped, pending, ids };
}

async function runAtlas(event, reply, picking) {
  const key = senderKey(event);
  const selection = atlasIndexes.get(key);
  const isAttribute = /^#原魔.*(?:生命值|攻击力)|(?:生命值|攻击力)$/.test(event.msg);
  if (picking && (!selection || selection.until <= Date.now() || !selection.ids.includes(String(event.reply_id)))) return false;
  const type = isAttribute ? 'EnemyValue' : 'atlas';
  const app = await moduleAt(atlasRoot, 'apps/' + type + '.js');
  const instance = new app[type]();
  if (!isAttribute && !atlasInit) {
    instance.init();
    atlasInit = true;
  }
  let msg = event.msg.replace(/^#敌人图鉴$/, '#原魔').replace(/^#七圣卡牌图鉴$/, '#七圣召唤');
  if (/^#七圣/.test(msg)) msg = msg.slice(1).replace(/图鉴$/, '');
  if (picking) msg = msg.replace(/^[#＃]/, '').trim();
  if (isAttribute && !msg.startsWith('#原魔')) msg = '#原魔' + msg.slice(1);
  instance.e = { ...reply.wrapped, user_id: isAttribute ? event.user_id : key, msg };
  const handled = isAttribute ? await instance.query() : await instance.atlas(instance.e);
  await Promise.all(reply.pending);
  if (isAttribute && !handled && !reply.pending.length) {
    await event.reply('Atlas 原魔资料中没有找到对应的怪物或属性。');
    return true;
  }
  if (reply.ids.length && (picking || /^(?:#原魔|七圣召唤|#武器索引|#圣遗物)/.test(msg))) {
    for (const [owner, item] of atlasIndexes) {
      if (item.until <= Date.now()) atlasIndexes.delete(owner);
    }
    atlasIndexes.set(key, { ids: reply.ids, until: Date.now() + 10 * 60_000 });
    if (atlasIndexes.size > 512) atlasIndexes.delete(atlasIndexes.keys().next().value);
  }
  return Boolean(handled || reply.pending.length > 0);
}

function bookdexSupport() {
  Bot.makeForwardArray ||= async (messages) => ({
    type: 'forward', nodes: messages.map((message) => ({ user_id: Bot.uin, nickname: '喵喵', message })),
  });
}

const bookdexReaders = {
  roleStoryRead: ['故事', 'loadStoryIndex', 'roles', 'updateOneRoleStoryByName'],
  voiceRead: ['语音', 'loadVoiceIndex', 'roles', 'updateOneVoiceByName'],
  plotRead: ['剧情', 'loadPlotIndex', 'items', 'updateOnePlotByName'],
  mapRead: ['地图文本', 'loadMapIndex', 'items', 'updateOneMapByName'],
  anecdoteRead: ['角色逸闻', 'loadAnecdoteIndex', 'items', 'updateOneAnecdoteByName'],
  relicRead: ['圣遗物', 'loadRelicIndex', 'sets', 'updateOneRelicByName'],
  weaponRead: ['武器故事', 'loadWeaponIndex', 'weapons', 'updateOneWeaponByName'],
  pickByTitle: ['书籍', 'loadIndex', 'books', 'updateOneBookByName'],
};
const bookdexChannels = {
  book: [68, '书籍'], role: [25, '故事'], relic: [218, '圣遗物'],
  weapon: [5, '武器故事'], voice: [25, '语音文本'], plot: [43, '剧情'],
  map: [251, '地图文本'], anecdote: [261, '角色逸闻'],
};
const bookdexSearch = {
  searchBooks: ['book'], searchRoleStories: ['role'], searchRelics: ['relic'],
  searchWeapons: ['weapon'], searchVoices: ['voice'], searchPlots: ['plot'],
  searchMaps: ['map'], searchAnecdotes: ['anecdote'], searchAll: Object.keys(bookdexChannels),
};
const selectorPages = new Map();

async function readSelector(channelId, page) {
  const key = channelId + ':' + page;
  const cached = selectorPages.get(key);
  if (cached?.until > Date.now()) return cached.result;
  const original = await moduleAt(bookdexRoot, 'lib/bookdex/core/crypto-api.js');
  const result = original.fetchSelectorPage({ channelId, page })
    .then((reply) => reply?.data?.list || [])
    .catch(() => { selectorPages.delete(key); return []; });
  selectorPages.set(key, { result, until: Date.now() + 20 * 60_000 });
  return result;
}

/** Search official titles while a category's original full-text index builds. */
async function findBookdexTitles(keyword, types, normalize) {
  const matches = new Set();
  const needle = normalize(keyword);
  if (needle.length < 2) return [];
  const pages = types.length === 1 ? 12 : 2;
  for (const type of types) {
    const [channelId, suffix] = bookdexChannels[type];
    for (let page = 1; page <= pages; page++) {
      const entries = await readSelector(channelId, page);
      if (!entries.length) break;
      for (const { title, name } of entries) {
        const value = String(title || name || '').trim();
        if (value && normalize(value).includes(needle)) matches.add('#' + value + suffix);
        if (matches.size >= 8) return [...matches];
      }
    }
  }
  return [...matches];
}

/** Fill only an explicitly requested title through BookDex's original single-item updater. */
async function fetchBookdexTitle(fnc, message) {
  const reader = bookdexReaders[fnc];
  if (!reader) return;
  const [suffix, readIndex, indexKey, update] = reader;
  const target = new RegExp('^#(.{1,40}?)' + suffix + '(?:详情)?(?:文本|图片)?$').exec(message)?.[1]?.trim();
  if (!target) return;
  const original = await moduleAt(bookdexRoot, 'lib/bookdex/core/index.js');
  const base = await moduleAt(bookdexRoot, 'lib/bookdex/base.js');
  const normalize = original.normalizeRoleName;
  const index = await base[readIndex]();
  if ((index[indexKey] || []).some((row) => [row.title, row.name, ...(row.alias || [])]
    .some((name) => name && normalize(name) === normalize(target)))) return;
  const loadingKey = update + ':' + normalize(target);
  if (bookdexLoading?.key === loadingKey) return bookdexLoading.promise;
  if (bookdexLoading || bookdexRetryAfter > Date.now()) return;
  // One writer avoids races in the upstream per-category JSON index directly read by commands.
  const promise = original[update](target).then((result) => {
    if (!result?.ok) bookdexRetryAfter = Date.now() + 7_000;
  }).catch((error) => {
    bookdexRetryAfter = Date.now() + 20_000;
    logger.warn('BookDex title refresh failed: ' + (error.name || 'network error'));
  }).finally(() => { bookdexLoading = undefined; });
  bookdexLoading = { key: loadingKey, promise };
  return promise;
}

async function runBookdex(event, reply, picking) {
  bookdexSupport();
  const { BookDex } = await moduleAt(bookdexRoot, 'apps/bookdex.js');
  const instance = new BookDex();
  instance.userKey = () => senderKey(event); // 原版的群会话键在群内共享，限定到当前发送者。
  instance.e = {
    ...reply.wrapped,
    msg: event.msg.replace(/^#原神百科搜索/, '#搜索').replace(/^(#.+)书籍(文本|图片)?$/, '$1$2'),
  };
  const rule = instance.rule.find(({ reg, fnc, permission }) =>
    !permission && (picking ? fnc === 'pickByIndex' : fnc !== 'pickByIndex') && new RegExp(reg).test(instance.e.msg));
  if (!rule) return false;
  const types = bookdexSearch[rule.fnc];
  const keyword = instance.e.msg.replace(/^#(?:搜书|[^\s#]*?搜索)\s*/, '').trim();
  if (types && keyword) {
    const original = await moduleAt(bookdexRoot, 'lib/bookdex/core/index.js');
    const cached = await original.runBookDexTextSearch(keyword, types);
    if (!cached.length) {
      const commands = await findBookdexTitles(keyword, types, original.normalizeRoleName);
      if (commands.length) {
        await event.reply(['米游社图鉴标题匹配，可用对应指令读取：', ...commands].join('\n'));
        return true;
      }
    }
    instance.runTextSearch = async () => cached;
  }
  if (!picking) await fetchBookdexTitle(rule.fnc, event.msg);
  const handled = await instance[rule.fnc]();
  await Promise.all(reply.pending);
  return Boolean(handled || reply.pending.length > 0);
}

function safeName(value) {
  // Match the original Python filename sanitizer before making catalog folders.
  return String(value).replace(/[<>:'/\\|?*]/g, '_').replace(/^[ .]+|[ .]+$/g, '');
}

async function loadNanokaCatalog() {
  if (catalog?.until > Date.now()) return catalog;
  if (!catalogLoading) catalogLoading = (async () => {
    const original = await moduleAt(nanokaRoot, 'apps/nanoka-cc-updater.js');
    const version = await original.fetchLatestVersion();
    const categories = await Promise.all(original.CATEGORIES.filter((item) => item.parseItems).map(async (category) => {
      const raw = await original.fetchJson(original.getCategoryApiUrl(version, category.name));
      const data = category.filterRawData ? category.filterRawData(raw) : raw;
      const items = Object.entries(data).map(([id, item]) => ({
        id, name: safeName(category.parseItems({ [id]: item })[0].name),
      })).filter(({ name }) => name && name !== '.' && name !== '..');
      await Promise.all(items.map(({ name }) => fs.mkdir(path.join(category.dataDir, name), { recursive: true })));
      return { ...category, items };
    }));
    catalog = { categories, until: Date.now() + 20 * 60_000 };
    return catalog;
  })().finally(() => { catalogLoading = undefined; });
  return catalogLoading;
}

async function runNanokaScript(script, args, signal) {
  const task = screenshots.catch(() => {}).then(async () => {
    signal?.throwIfAborted();
    const config = JSON.parse(await fs.readFile(path.join(nanokaRoot, 'bin/config.json'), 'utf8'));
    await run(config.python.path, [script, ...args], {
      cwd: path.dirname(script), signal, timeout: 70_000, maxBuffer: 1024 * 1024,
      env: {
        ...process.env,
        PATH: [path.join(nanokaRoot, 'bin/node_modules'), process.env.PATH].filter(Boolean).join(path.delimiter),
        PYTHONPATH: path.join(nanokaRoot, 'pydeps'),
      },
    });
  });
  screenshots = task;
  return task;
}

async function ensureNanokaScreenshot(category, item, signal) {
  const directory = path.join(category.dataDir, item.name);
  const existing = await fs.readdir(directory).catch(() => []);
  if (existing.some((name) => /\.(png|jpg)$/.test(name))) return;
  const filename = path.join(nanokaRoot, 'data', 'request-' + randomUUID() + '.json');
  const kind = path.basename(category.dataDir) + 's';
  await fs.writeFile(filename, JSON.stringify({ [kind]: [{ id: item.id }] }));
  try {
    await runNanokaScript(category.script, ['--update-list', filename], signal);
  } finally {
    await fs.rm(filename, { force: true });
  }
}

async function runNanoka(event, reply, signal) {
  const { NanokaQuery, _fuzzyMatch } = await moduleAt(nanokaRoot, 'apps/nanoka-query.js');
  const instance = new NanokaQuery();
  instance.e = reply.wrapped;
  const rule = instance.rule.find(({ reg, fnc }) => fnc !== 'refreshIllustrated' && new RegExp(reg).test(event.msg));
  if (!rule) return false;
  if (rule.fnc === 'queryLatestDiff') {
    const original = await moduleAt(nanokaRoot, 'apps/nanoka-cc-updater.js');
    await runNanokaScript(original.CATEGORIES.find(({ name }) => name === 'diff').script, [], signal);
  } else {
    const { categories } = await loadNanokaCatalog();
    const match = /^#(?:查看图鉴|查看精[1-5])\s*(.+)$/.exec(event.msg);
    if (match) {
      for (const category of categories) {
        if (rule.fnc === 'queryWeaponRefine' && category.name !== '武器') continue;
        const name = _fuzzyMatch(category.items.map((item) => item.name), match[1]);
        if (!name) continue;
        await ensureNanokaScreenshot(category, category.items.find((item) => item.name === name), signal);
        break;
      }
    }
  }
  const handled = await instance[rule.fnc]();
  await Promise.all(reply.pending);
  return Boolean(handled || reply.pending.length > 0);
}

/** Explicit routing leaves normal Miao and other game commands in their current handlers. */
export async function handleEncyclopedia(source, event, signal) {
  globalThis.plugin ||= (await moduleAt(root, 'lib/plugins/plugin.js')).default;
  const reply = trackReplies(event);
  if (source === 'atlas' || source === 'pick') {
    if (await runAtlas(event, reply, source === 'pick')) return { handled: true };
    if (source === 'atlas') return { handled: false };
  }
  if (source === 'bookdex' || source === 'pick') return { handled: await runBookdex(event, reply, source === 'pick') };
  if (source === 'nanoka') return { handled: await runNanoka(event, reply, signal) };
  return { handled: false };
}

// Initial data synchronization uses the original upstream update pipeline without opening BookDex WebUI.
if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url) && process.argv[2] === 'seed-bookdex') {
  globalThis.plugin = (await moduleAt(root, 'lib/plugins/plugin.js')).default;
  globalThis.logger = { ...console, mark: console.log };
  const { BookDex } = await moduleAt(bookdexRoot, 'apps/bookdex.js');
  const instance = new BookDex();
  instance.e = { reply: async (message) => console.log(message) };
  await instance.updateAllTexts(false);
}
