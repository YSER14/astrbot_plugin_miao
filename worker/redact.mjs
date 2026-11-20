/** 日志脱敏：worker 写到 stderr 的文本里不许出现凭据。
 * 调用示例：
 *   import { redactSecrets } from './redact.mjs'
 *   console.error(redactSecrets(message))
 *   redactSecrets('GET https://h/p?authkey=abc')   // 'GET https://h/p?<REDACTED>'
 *   redactSecrets('Cookie: ltoken=abc')            // 'Cookie: <REDACTED>'
 *
 * main.mjs 的 diagnostic（console.* 全部指向它）和 runtime.mjs 的 logs 都过这一层。
 * miao/engine.py 的 redact_secrets 是同一套规则的 Python 兜底：worker 漏掉的明文
 * 也进不了日志。两边的 SECRET_KEYS 和行长度上限必须一起改。
 */

export const REDACTED = '<REDACTED>';
// 单行长度上限：上游 console.log(err) 会把整个异常对象打出来，不限长会刷满日志。
export const MAX_LINE = 200;
// 这些 key 的值一律替换成 <REDACTED>；与 miao/engine.py 的 SECRET_KEYS 一致。
// 顺序按长度倒序，保证 cookie_token 先于 cookie、stoken_v2 先于 stoken 命中。
const SECRET_KEYS = [
  'authkey',
  'login_ticket',
  'stoken',
  'stoken_v2',
  'cookie_token',
  'cookie_token_v2',
  'ltoken',
  'ltoken_v2',
  'ltuid',
  'cookies',
  'cookie',
  'account_id',
  'set-cookie',   // 只在 "key: value" 头形态里用得到，query/JSON 里不会出现
].sort((left, right) => right.length - left.length);
const KEY_SET = new Set(SECRET_KEYS);
const KEY_TEXT = SECRET_KEYS.join('|');

const URL_PATTERN = /\bhttps?:\/\/[^\s"'<>`]+/gi;
// "authkey":"abc" / 'authkey': 123 两种引号都认，未加引号的值也一起换掉。
const JSON_PAIR = new RegExp(
  `(["'])(${KEY_TEXT})\\1(\\s*:\\s*)("[^"]*"|'[^']*'|[^,}\\s]+)`, 'gi',
);
// Cookie: xxx / authkey: xxx 这种头形态，冒号后面到行尾都算值。
const HEADER = new RegExp(`(?<![\\w"'])(${KEY_TEXT})\\s*:\\s*[^\\n]*`, 'gi');
// key=value 形态，值到 & 空白 引号 逗号 分号 为止，后面的其它参数保留。
const PLAIN_PAIR = new RegExp(`(?<!\\w)(${KEY_TEXT})\\s*=\\s*([^&\\s"',;]+)`, 'gi');

/** 判断 query 里是否有敏感参数；key 大小写不敏感，允许 ; 当分隔符。 */
function hasSecretQuery(query) {
  return query.split(/[&;]/).some((pair) => KEY_SET.has(pair.split('=')[0].trim().toLowerCase()));
}

/** 带敏感参数的 URL 只留 host + path，query 整段标注已脱敏；其余 URL 原样保留。 */
function redactUrl(url) {
  const mark = url.indexOf('?');
  if (mark < 0) return url;                                  // 没有 query，不可能带凭据
  if (!hasSecretQuery(url.slice(mark + 1))) return url;      // 普通参数（分页、语言）留着
  return `${url.slice(0, mark)}?${REDACTED}`;
}

/** 保留 JSON 的引号形态，只把值换成占位符。 */
function redactJsonPair(match, quote, key, separator, value) {
  const quoted = value.startsWith('"') || value.startsWith("'");
  const kept = quoted ? `${value[0]}${REDACTED}${value[0]}` : `"${REDACTED}"`;
  return `${quote}${key}${quote}${separator}${kept}`;
}

/** 单行脱敏 + 截断；超过上限时补 … 提示后面还有内容。 */
function redactLine(line) {
  let text = line.replace(URL_PATTERN, redactUrl);                    // 先整条 URL，避免把 URL 拆散
  text = text.replace(JSON_PAIR, redactJsonPair);                     // 再 JSON 引号键值
  text = text.replace(HEADER, (match, name) => `${name}: ${REDACTED}`);   // 再 Cookie/xxx: 头
  text = text.replace(PLAIN_PAIR, (match, name) => `${name}=${REDACTED}`); // 最后 key=value
  const characters = [...text];
  return characters.length > MAX_LINE
    ? characters.slice(0, MAX_LINE).join('') + '…'
    : text;
}

/**
 * 抹掉一行或多行诊断文本里的凭据值，并按行截断。
 * @param {*} text 任意要写进 stderr 的内容，通常是一行日志或异常文本。
 * @returns {string} 可直接写日志的文本；非字符串按 String() 处理。
 */
export function redactSecrets(text) {
  return String(text).split('\n').map(redactLine).join('\n');
}
