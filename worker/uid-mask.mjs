/** Display-only UID masking for the upstream templates, worker replies and logs.
 * prepare.py copies worker/*.mjs to the owned runtime's bridge/ directory.
 * Example:
 *   import { maskDisplayText, panelCardParameters, rememberUid, resolveMaskedUids } from './uid-mask.mjs'
 *   rememberUid(event.uid)                        // this request resolved that account id
 *   const image = renderer.render(event, plugin, relative, panelCardParameters(relative, data), options)
 *   event.reply(maskDisplayText(reply))           // display text masked; a copied command still runs
 */

export const PANEL_CARD = 'character/profile-detail';
// --- 模板显示字段 ---
// 只登记“显示用”的 uid 字段。查询、缓存、排名、save_id 和数据文件名仍拿原始值：
// panelCardParameters 只复制一份显示副本，调用方的对象一个字段都不改。
const UID_CARDS = new Set([
  PANEL_CARD,
  'character/profile-list',
  'character/artis-mark',
  'character/character-card',
  'character/artis-list',
  'character/avatar-list',
  'character/profile-stat',
  'gacha/gacha-detail',      // Gacha.js:69/132 传 {{uid}}（+ face.name 昵称）
  'gacha/gacha-stat',
  'stat/abyss-summary',      // stat/*.html 顶部 UID:{{uid}}
  'stat/hard-summary',
  'stat/role-card',
  'stat/role-summary',
  'stat/role-card-exchange',
  'wiki/character-grow',     // wiki/*.html 顶部 UID: {{uid}}
  'wiki/today-material',
  'astrbot/growth-sr',       // 原生卡片：python 已打码，这里再兜一层显示副本
  'astrbot/daily-note',
  'astrbot/weapon-overview',
]);
// 这些模板每一行还显示一个账号 id（群排名、圣牌交换的群成员列表）。
const UID_ROW_CARDS = new Set([
  'character/rank-profile-list',
  'stat/role-card-exchange',
]);
// 上游在没有昵称时把 face.name 填成 "#<uid>"，只有这条派生显示值要打码。
const NICKNAME_CARDS = new Set(['character/avatar-list', 'character/profile-stat']);
// 原生战绩卡的副标题是 python 拼好的 "<uid> · 本期"，按本次请求已知的 id 打码。
const SUBTITLE_CARDS = new Set(['astrbot/game-report']);
// Python str.strip includes C0 separators and NEL, and preserves the BOM.
const EDGE_SPACE = /^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/g;

/**
 * Match miao/cards.py mask_uid for strings and safe integer inputs.
 * Count Unicode code points like Python. Integers outside JS's safe range must
 * arrive as strings, since Number has already lost precision before this call.
 * @param {string|number|null} uid Display value, never a query or cache key.
 * @returns {string} First/last three code points with a masked middle, or ***.
 */
export function maskUid(uid) {
  const text = Array.from(uid ? String(uid).replace(EDGE_SPACE, '') : '');
  if (text.length <= 6) return '***';
  return text.slice(0, 3).join('') + '*'.repeat(text.length - 6) + text.slice(-3).join('');
}

// --- 已知 UID 登记表 ---
// 只打码本次请求真正解析出来的账号 id。第二轮把每一段 9/10 位数字都改写，连 QQ 号、
// 消息 id、时间戳、伤害值和文件名一起改掉，还让按钮命令失效，属于过度打码。
const knownUids = new Set();

/**
 * Remember one raw account id that the current request resolved.
 * @param {string|number|null} uid Raw UID, before any masking.
 */
export function rememberUid(uid) {
  const text = uid ? String(uid).replace(EDGE_SPACE, '') : '';
  if (text) knownUids.add(text);
}

/** Drop the previous request's ids; dispatch() calls this before a command runs. */
export function forgetUids() {
  knownUids.clear();
}

/** @returns {string[]} Raw account ids the current request resolved. */
export function knownUidList() {
  return [...knownUids];
}

const escapePattern = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/**
 * Mask known account ids inside display text, and nothing else.
 * @param {string} text Display text or a formatted log line.
 * @param {Iterable<string>} [uids] Ids to mask; defaults to this request's ids.
 * @returns {string} Text with those exact ids masked by the shared rule.
 */
export function maskKnownUids(text, uids = knownUids) {
  let output = String(text);
  for (const uid of [...uids].sort((a, b) => b.length - a.length)) {
    output = output.replace(new RegExp(`(?<!\\d)${escapePattern(uid)}(?!\\d)`, 'g'), maskUid(uid));
  }
  return output;
}

// --- 打码 id 的还原（复制回来的命令仍能跑） ---
// QQ 没有原生按钮，用户常常直接复制文字里的命令。显示层把 id 打成 "120***789"，
// 这里在匹配指令之前把它还原成本次请求已知的那个真实 id：只有唯一命中才还原，
// 未知或撞车的掩码原样保留，不会猜错账号。
const MASKED_UID = /\d{1,3}\*{2,}\d{1,3}/;

/**
 * @param {string} text Incoming command or message text.
 * @returns {boolean} Whether the text carries an id shape this module produces.
 */
export function hasMaskedUid(text) {
  return MASKED_UID.test(String(text));
}

/**
 * Restore a masked account id that a user copied back out of display text.
 * @param {string} text Incoming command or message text.
 * @param {Iterable<string>} uids Account ids this request already knows.
 * @returns {string} Text with copied masks replaced by the single matching id.
 */
export function resolveMaskedUids(text, uids) {
  const known = [...uids].map((uid) => String(uid));
  return String(text).replace(new RegExp(MASKED_UID.source, 'g'), (token) => {
    const matches = known.filter((uid) => maskUid(uid) === token);
    return matches.length === 1 ? matches[0] : token;   // 唯一命中才还原，宁可不改也不猜
  });
}

/** Mask a button label; callback/input/link stay untouched because users run them. */
function maskButtonLabel(button) {
  if (!button || typeof button !== 'object') return button;
  const display = { ...button };
  if (typeof display.text === 'string') display.text = maskKnownUids(display.text);
  if (typeof display.label === 'string') display.label = maskKnownUids(display.label);
  return display;
}

/**
 * Mask the display parts of one outgoing worker message, keeping it sendable.
 * Strings, `text` segments, button labels and forwarded node text are display
 * text. A button callback/input/link is what the user sends or clicks, so it is
 * copied unchanged: upstream matches an optional 9/10 digit id on
 * "#删除面板<id>", and a masked id in a callback would be a dead click.
 * Plain text captions are masked too; resolveMaskedUids() restores a copied one.
 * A forwarded node's own `user_id`/`nickname` are QQ identity, not a game id.
 * @param {*} value One worker reply payload, before serialization.
 * @returns {*} A display copy with known account ids masked.
 */
export function maskDisplayText(value) {
  if (typeof value === 'string') return maskKnownUids(value);
  if (Array.isArray(value)) return value.map(maskDisplayText);
  if (!value || typeof value !== 'object') return value;
  if (value.type === 'text' && typeof value.text === 'string') return { ...value, text: maskKnownUids(value.text) };
  if (value.type === 'buttons' && Array.isArray(value.rows)) {
    return { ...value, rows: value.rows.map(row => Array.isArray(row) ? row.map(maskButtonLabel) : maskButtonLabel(row)) };
  }
  if (value.type === 'forward' && Array.isArray(value.nodes)) {
    return { ...value, nodes: value.nodes.map(node => ({ ...node, message: maskDisplayText(node.message ?? node.content ?? []) })) };
  }
  return value;
}

/**
 * Mask the display name ProfileStat.js derives when a player has no nickname.
 * @param {string} name `face.name` from the render data.
 * @param {string} rawUid Unmasked account id of the same render data.
 * @returns {string} A real nickname unchanged, or "#" plus the masked id.
 */
export function maskNickname(name, rawUid) {
  return rawUid && name === `#${rawUid}` ? `#${maskUid(rawUid)}` : name;
}

/**
 * Copy only display fields immediately before template evaluation.
 * @param {string} relative Resource path, optionally ending in .html.
 * @param {object} parameters Raw caller-owned render data.
 * @returns {object} Display copy. Save IDs, profiles, ranking sources and file data stay raw.
 */
export function panelCardParameters(relative, parameters) {
  const template = relative.replace(/\.html$/, '');
  if (!parameters || typeof parameters !== 'object') return parameters;
  if (!UID_CARDS.has(template) && !UID_ROW_CARDS.has(template) && !SUBTITLE_CARDS.has(template)) return parameters;
  const display = { ...parameters };
  if (UID_CARDS.has(template)) {
    const raw = parameters.uid;
    display.uid = maskUid(raw);   // 模板里 {{uid}} / UID:{{uid}} 只用于显示
    if (typeof parameters.changeProfile === 'string') {
      display.changeProfile = maskKnownUids(parameters.changeProfile, raw ? [...knownUids, String(raw)] : knownUids);
    }
    if (NICKNAME_CARDS.has(template)) {
      // 只有上游的 "#<uid>" 兜底昵称需要打码，真实昵称保持原样；复制而不改调用方的数据。
      const nickname = maskNickname(parameters.face?.name, raw && String(raw));
      if (nickname !== parameters.face?.name) display.face = { ...parameters.face, name: nickname };
    }
  }
  if (UID_ROW_CARDS.has(template) && Array.isArray(parameters.list)) {
    // 每行只换显示用的 uid（{{ds.uid}} / {{item.uid}}），行里其它字段原样。
    display.list = parameters.list.map(row => ({ ...row, uid: maskUid(row?.uid) }));
  }
  if (SUBTITLE_CARDS.has(template) && typeof parameters.subtitle === 'string') {
    display.subtitle = maskKnownUids(parameters.subtitle);   // 副标题里的账号 id 只在这里出现
  }
  return display;
}
