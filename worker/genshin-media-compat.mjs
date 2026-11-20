/**
 * 原版媒体插件需要的几个 Yunzai 接口。
 * 原模块通过准备脚本导入 Plugin、YAML 或固定来源 fetch。
 */

import fs from 'node:fs';
import path from 'node:path';
import YAML from 'yaml';
import { scope } from './main.mjs';

export default class Plugin {
  constructor(options) {
    Object.assign(this, options);
  }
}

// 配置写入必须仍可随机抽样，防止把所有权重设为零后拖住原版抽取。
export function validateOdds(data) {
  for (const weights of Object.values(data).filter(Array.isArray)) {
    if (!weights.every(value => Number.isFinite(value) && value >= 0) ||
        !weights.some(value => value > 0)) {
      throw new Error('每类概率的权重必须为非负数，且至少一项大于零。');
    }
  }
}

export const voiceYaml = {
  get(file) {
    const name = path.basename(file);
    if (!/^gs_(?:en_id|js_names)\.yaml$/.test(name)) return {};
    const folder = path.join(process.cwd(), 'plugins/genshin-media/voices/system/default');
    return YAML.parse(fs.readFileSync(path.join(folder, name), 'utf8'));
  },
};

/** Download bounded bytes only from a named known host, with no cross-host redirect. */
export async function trustedBytes(input, host, limit, options = {}) {
  const url = new URL(input);
  if (url.protocol !== 'https:' || url.hostname !== host || (url.port && url.port !== '443') ||
      url.username || url.password) throw new Error('Unknown media source');
  const timeout = AbortSignal.timeout(8000);
  const own = scope.getStore()?.signal;
  const signal = own ? AbortSignal.any([timeout, own]) : timeout;
  const response = await fetch(url, { redirect: 'error', signal, ...options });
  if (!response.ok || !response.body || Number(response.headers.get('content-length')) > limit) {
    await response.body?.cancel();
    throw new Error(`Media source unavailable (HTTP ${response.status})`);
  }
  const data = [];
  let total = 0;
  for await (const chunk of response.body) {
    total += chunk.byteLength;
    if (total > limit) throw new Error('Media source returned an oversized response');
    data.push(chunk);
  }
  return Buffer.concat(data);
}

export async function voiceFetch(url) {
  const data = await trustedBytes(url, 'gensh.honeyhunterworld.com', 10 * 1024 * 1024);
  return { text: () => data.toString('utf8') };
}

export async function cosFetch(url) {
  const data = await trustedBytes(url, 'bbs-api.mihoyo.com', 2 * 1024 * 1024);
  return { json: () => JSON.parse(data.toString('utf8')) };
}
