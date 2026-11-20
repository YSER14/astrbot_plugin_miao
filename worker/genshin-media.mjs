/**
 * 把原版小游戏、米游社 COS 与小花火语音接到本插件的消息段。
 * 在现有 worker 中调用 genshinMedia({ event, action, ... })，返回 replies 和游戏剩余秒数。
 */

import fs from 'node:fs/promises';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import { scope } from './main.mjs';
import { trustedBytes, voiceYaml } from './genshin-media-compat.mjs';

const root = process.cwd();
const vendor = name => pathToFileURL(path.join(root, 'plugins', name)).href;
const media = vendor('genshin-media');
const artifacts = vendor('xiaoye-plugin');
const output = path.join(root, 'output');
const keyed = values => createHash('sha256').update(JSON.stringify(values)).digest('hex');
const queues = new Map();
const voiceCache = new Map();
let officialRoles;
const forward = async nodes => ({ type: 'forward', nodes });

// 同一玩家的强化存档和同一群的作答需要按消息顺序完成。
async function serial(key, run) {
  const tail = queues.get(key) || Promise.resolve();
  const next = tail.catch(() => {}).then(() => {
    if (scope.getStore()?.signal.aborted) throw new Error('Request was cancelled');
    return run();
  });
  queues.set(key, next);
  try {
    return await next;
  } finally {
    if (queues.get(key) === next) queues.delete(key);
  }
}

let artifactApps;
async function artifactsCommand(event) {
  artifactApps ||= Promise.all(['syw', 'save', 'set'].map(name => import(`${artifacts}/apps/${name}.js`)));
  for (const module of await artifactApps) {
    const Type = Object.values(module)[0];
    const app = new Type();
    const rule = app.rule.find(rule => new RegExp(rule.reg).test(event.msg));
    if (!rule) continue;
    if (/^set/.test(rule.fnc) && !event.isMaster) {
      return event.reply('由机器人主人设置圣遗物模拟概率。');
    }
    try {
      return await app[rule.fnc](event);
    } catch (error) {
      if (/每类概率/.test(error.message)) return event.reply(error.message);
      throw error;
    }
  }
}

let guessApp;
async function guessing(event) {
  const core = await import(`${media}/guess/apps/core.js`);
  if (event.isPrivate) {
    await event.reply('猜角色请在群里开始。');
    return 0;
  }
  guessApp ||= import(`${media}/guess/apps/guess.js`).then(({ default: Guess }) => new Guess());
  const app = await guessApp;
  app.e = event;
  const rule = app.rule.find(rule => new RegExp(rule.reg).test(event.msg));
  if (rule) await app[rule.fnc](event);
  const game = core.games.get(event.group_id);
  if (!game) return 0;
  const remaining = Math.max(0, Math.ceil((game.startedAt + core.GAME_TIMEOUT - Date.now()) / 1000));
  // 依旧用原版超时状态，并在没有后续群消息时释放原版游戏缓存。
  if (!game.expiry) {
    game.expiry = setTimeout(() => {
      if (core.games.get(event.group_id) === game) core.cleanPuzzleGame(event.group_id);
    }, (remaining + 1) * 1000);
    game.expiry.unref();
  }
  return remaining;
}

/** Convert original plugin image buffers into the files AstrBot already knows to send. */
async function localize(message) {
  if (Array.isArray(message)) return await Promise.all(message.flat(Infinity).filter(Boolean).map(localize));
  if (message?.type === 'forward') {
    const nodes = await Promise.all(message.nodes.map(async node => ({ ...node, message: await localize(node.message) })));
    return { type: 'forward', nodes };
  }
  if (message?.type !== 'image') return message;
  const file = message.file;
  if (typeof file === 'string' && !path.isAbsolute(file)) return message;
  const bytes = Buffer.isBuffer(file) ? file : await fs.readFile(file);
  if (bytes.length > 8 * 1024 * 1024) throw new Error('Game image exceeds delivery limit');
  const extension = bytes.subarray(8, 12).toString('ascii') === 'WEBP' ? '.webp' :
    bytes.subarray(0, 3).equals(Buffer.from([255, 216, 255])) ? '.jpg' : '.png';
  return { type: 'image', file: await saveOutput(bytes, extension) };
}

async function saveOutput(bytes, extension) {
  const file = path.join(output, randomUUID() + extension);
  await fs.mkdir(output, { recursive: true });
  await fs.writeFile(file, bytes, { flag: 'wx' });
  return file;
}

async function cosplay(event) {
  const { default: Mys } = await import(`${media}/cos/model/mys.js`);
  const feed = await new Mys().getCosData('ys');
  // 保留闲心的原神 COS 板块和随机选帖，发送时加上原帖及作者。
  const candidates = feed.filter(post => mediaUrl(post.images?.[0] || post.cover) && /^https:\/\/bbs\.mihoyo\.com\/ys\/article\/\d+$/.test(post.url));
  const result = candidates[Math.floor(Math.random() * candidates.length)];
  if (!result) return event.reply('米游社 COS 板块暂时没有可展示的原神作品。');
  const title = plain(result.title);
  const author = plain(result.nickname);
  const summary = [title, author ? `作者 ${author}` : '', result.url].filter(Boolean).join('\n');
  return event.reply([{ type: 'image', file: mediaUrl(result.images?.[0] || result.cover) }, summary]);
}

function mediaUrl(input) {
  try {
    const url = new URL(input);
    if (url.protocol !== 'https:' || !['upload-bbs.miyoushe.com', 'upload-bbs.mihoyo.com'].includes(url.hostname) ||
        (url.port && url.port !== '443') || url.username || url.password ||
        !/^\/upload\/.*\.(?:jpe?g|png|webp)$/i.test(url.pathname)) return '';
    return url.href;
  } catch {
    return '';
  }
}

const plain = value => String(value || '').replace(/<br\\?\/>/gi, '\n').replace(/<[^>]*>/g, '').trim();
const voiceLabels = { cn: '中文', jp: '日语', en: '英语', kr: '韩语' };
const officialTabs = { cn: '汉语', jp: '日语', en: '英语', kr: '韩语' };

async function officialJson(host, pathname, query) {
  const url = new URL(`https://${host}${pathname}`);
  url.search = new URLSearchParams({ app_sn: 'ys_obc', ...query });
  const bytes = await trustedBytes(url, host, 12 * 1024 * 1024);
  const body = JSON.parse(bytes.toString('utf8'));
  if (body.retcode !== 0) throw new Error('Official role wiki unavailable');
  return body.data;
}

async function roleIndex() {
  if (officialRoles?.expires > Date.now()) return officialRoles.roles;
  const roles = new Map();
  // BookDex uses channel 25. Today it has two pages; stop at its first short page.
  for (let page = 1; page <= 20; page++) {
    const result = await officialJson('act-api-takumi.mihoyo.com', '/common/blackboard/ys_obc/v1/content/selector', {
      channel_id: '25', page: String(page), page_size: '100',
    });
    const list = result?.list || [];
    for (const role of list) {
      if (/^\d+$/.test(role.id) && role.title) roles.set(role.title, role.id);
    }
    if (list.length < 100) break;
  }
  officialRoles = { roles, expires: Date.now() + 86400000 };
  return roles;
}

async function officialCatalog(name) {
  const roles = await roleIndex();
  const id = roles.get(name) || [...roles].find(([title]) => title.startsWith(name + '·'))?.[1];
  if (!id) return [];
  const result = await officialJson('act-api-takumi-static.mihoyo.com', '/hoyowiki/genshin/wapi/entry_page', { entry_page_id: id });
  const { parseRoleVoices } = await import(`${media}/official-voices/parse.mjs`);
  return parseRoleVoices(result?.page);
}

async function voice(event, { name, number, page, language }) {
  const aliases = voiceYaml.get('gs_js_names.yaml');
  name = Object.entries(aliases).find(([, names]) => Array.isArray(names) && names.includes(name))?.[0] || name;
  let cached = voiceCache.get(name);
  if (!cached || cached.expires < Date.now()) {
    // 小花火仍负责别名和原版目录支持。HoneyHunter 当前常返回 403，优先使用
    // BookDex 原版的米游社配音展示；未收录时才尝试原版小花火的公共目录。
    const tabs = await officialCatalog(name).catch(() => []);
    if (tabs.length) {
      cached = { tabs, expires: Date.now() + 3600000 };
    } else {
      const { default: source } = await import(`${media}/voices/system/yyjson.js`);
      const catalog = await source.gs_other_download(name).catch(() => null);
      if (!catalog?.list?.length) return event.reply('原版语音来源暂时没有这个角色的配音。');
      cached = { catalog, expires: Date.now() + 3600000 };
    }
    voiceCache.set(name, cached);
  }
  const base = cached.tabs?.find(tab => tab.lang === officialTabs.cn) || cached.tabs?.[0];
  const list = base?.items || cached.catalog?.list || [];
  if (!number) {
    const count = Math.ceil(list.length / 24);
    if (page > count) return event.reply(`${name}的语音列表共 ${count} 页。`);
    const offset = (page - 1) * 24;
    const options = list.slice(offset, offset + 24).map((item, index) => `${offset + index + 1}. ${plain(item.title || item.name)}`);
    return event.reply([`${name}语音 ${page}/${count}`, ...options, `播放示例 #${name}语音1日语\n翻页示例 #${name}语音第2页`].join('\n'));
  }
  const row = list[number - 1];
  if (!row || !Object.hasOwn(voiceLabels, language)) return event.reply('该角色没有这个语音编号。');
  let bytes;
  if (cached.tabs) {
    const choices = cached.tabs.find(tab => tab.lang === officialTabs[language])?.items || [];
    const clip = choices.find(item => item.name === row.name)?.audioUrl;
    if (!clip) return event.reply('米游社没有收录这个片段的所选语言。');
    const url = new URL(clip);
    if (!['uploadstatic.mihoyo.com', 'act-upload.mihoyo.com', 'upload-bbs.miyoushe.com'].includes(url.hostname)) {
      throw new Error('Unknown official voice CDN');
    }
    bytes = await trustedBytes(url, url.hostname, 8 * 1024 * 1024);
  } else {
    const clip = row.id + language + '.ogg';
    const referer = `https://gensh.honeyhunterworld.com/${cached.catalog.id}/`;
    bytes = await trustedBytes(clip, 'gensh.honeyhunterworld.com', 8 * 1024 * 1024, {
      headers: { referer, accept: 'audio/ogg' },
    });
  }
  const magic = bytes.subarray(0, 4).toString('ascii');
  const ext = magic === 'OggS' ? '.ogg' : magic === 'RIFF' ? '.wav' :
    magic.startsWith('ID3') || (bytes[0] === 255 && (bytes[1] & 224) === 224) ? '.mp3' : '';
  if (!ext) return event.reply('语音来源没有返回可播放的音频。');
  const file = await saveOutput(bytes, ext);
  await event.reply(`${name} · ${plain(row.title || row.name)}（${voiceLabels[language]}）\n${plain(row.dec || row.text)}`);
  return event.reply({ type: 'audio', file });
}

export async function genshinMedia(params) {
  const packet = params.event;
  const replies = [];
  const state = scope.getStore();
  const bot = [packet.platform, packet.self_id];
  if (state) {
    state.event = packet;
    state.botOwner = keyed(bot);
  }
  const sender = keyed([...bot, packet.user_id]);
  const room = keyed([...bot, packet.group_id]);
  const event = {
    msg: params.text, user_id: packet.user_id, self_id: packet.self_id,
    group_id: packet.group_id ? room : '', isGroup: Boolean(packet.group_id),
    isPrivate: !packet.group_id, isMaster: packet.is_master,
    group: { makeForwardMsg: forward }, friend: { makeForwardMsg: forward },
    reply: async message => { replies.push(message); },
  };
  let remaining = 0;
  if (params.action === 'artifacts') {
    // 原版用 user_id 作 Redis / 存图目录键，替换的是储存身份；猜谜 @ 仍保留真实发送者。
    await serial('artifact',
      () => artifactsCommand({ ...event, user_id: sender }));
  } else if (params.action === 'guess') {
    remaining = await serial(`guess:${room}`, () => guessing(event));
  } else if (params.action === 'voice') {
    await voice(event, params);
  } else if (params.action === 'cos') {
    await cosplay(event);
  } else {
    throw new Error('Unknown Genshin media action');
  }
  return { replies: await Promise.all(replies.filter(Boolean).map(localize)), remaining };
}
