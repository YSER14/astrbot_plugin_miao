/** Render original art-template pages with a single owned browser page at a time. */
import fs from 'node:fs/promises';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { randomUUID } from 'node:crypto';
import template from 'art-template';
import puppeteer from 'puppeteer-core';
import { createCloser, closePage } from './browser-close.mjs';
import { createQueue } from './render-queue.mjs';
import { PANEL_CARD, panelCardParameters } from './uid-mask.mjs';
import { callPlatform, scope } from './main.mjs';

// 关停预算：engine.py 的 close() 只等 5s，超时就杀进程。实测优雅关闭 165–226ms，
// 也出现过 8.6s，所以给 3s（约为正常值的 15 倍），余下约 1.9s 留给协议应答和进程退出。
const CLOSE_LIMIT_MS = 3000;
// 页面清理：正常 10–50ms，2s 足够；到点只放弃这一张页，不结束任何进程。
const PAGE_CLOSE_LIMIT_MS = 2000;
const closer = createCloser({ limitMs: CLOSE_LIMIT_MS });

let browser;
let branding;
const allowedPlugins = new Set(['miao-plugin', 'mora-plugin', 'liangshi-calc', 'yunzai-genshin']);

function launch(settings, profile) {
  return puppeteer.launch({
    executablePath: settings.browser_executable,
    headless: true,
    userDataDir: profile,
    args: ['--disable-dev-shm-usage', ...(settings.browser_no_sandbox ? ['--no-sandbox'] : [])],
    handleSIGINT: false, handleSIGTERM: false, handleSIGHUP: false,
  });
}

async function openPage() {
  if (closer.closing) throw new Error('Render is closing');   // 关停开始后不再拉起新浏览器
  const root = process.cwd();
  const settings = JSON.parse(await fs.readFile(path.join(root, 'runtime-settings.json'), 'utf8'));
  if (!settings.browser_executable) throw new Error('Browser is not configured');
  if (!browser?.connected) {
    try {
      browser = await launch(settings, path.join(root, 'temp', 'browser-profile'));
    } catch (error) {
      // 重载插件时上一个 worker 的 Chromium 会活下来继续占着共享 profile，之后
      // 每次启动都报 "The browser is already running"，所有面板一起变成不出图。
      // 这种情况下退回本进程私有的 profile，渲染自己恢复，不用人工去杀进程。
      if (!/already running|SingletonLock|ProcessSingleton/i.test(String(error?.message || ''))) throw error;
      const fallback = path.join(root, 'temp', 'browser-profile-' + process.pid);
      await fs.rm(fallback, { recursive: true, force: true });
      browser = await launch(settings, fallback);
      console.error('Render browser fell back to a private profile:', path.basename(fallback));
    }
  }
  return browser.newPage();
}

// 队列：同一时刻只放行一个页面操作；槽位在 finally 里放行，页面清理失败或超时都不例外。
const queue = createQueue({
  capacity: 8,
  open: openPage,
  cleanup: (page) => closePage(page, { limitMs: PAGE_CLOSE_LIMIT_MS }),
});

/** Serialize OCR and screenshots through the same owned browser and page limit. */
export async function withPage(run, signal) {
  return queue.run(async (open, cleanup) => {
    if (signal?.aborted) throw new Error('Request was cancelled');
    const page = await open();
    const cancel = () => { void cleanup().catch(() => {}); };   // 取消时先放掉页面，不等业务返回
    signal?.addEventListener('abort', cancel, { once: true });
    try {
      if (signal?.aborted) throw new Error('Request was cancelled');
      return await run(page);
    } finally {
      signal?.removeEventListener('abort', cancel);
    }
  });
}

// The default layout prints {{copyright}}; only upstream's Common.render sets it.
// Pages rendered through e.runtime.render would otherwise end with "undefined".
async function copyright() {
  if (branding !== undefined) return branding;
  const root = process.cwd();
  const runtime = JSON.parse(await fs.readFile(path.join(root, 'package.json'), 'utf8'));
  let version = '';
  try {
    const log = await fs.readFile(path.join(root, 'plugins', 'miao-plugin', 'CHANGELOG.md'), 'utf8');
    version = (/^# (\S+)/m.exec(log) || [])[1] || '';
  } catch {
    version = '';
  }
  branding = `Created By AstrBot<span class="version">${runtime.astrbotVersion || runtime.version}</span>`
    + (version ? `&amp; Miao-Plugin ${version}` : '');
  return branding;
}

export async function render(event, plugin, relative, parameters = {}, options = {}) {
  if (!allowedPlugins.has(plugin) || /(^|[\\/])\.\.([\\/]|$)/.test(relative) || path.isAbsolute(relative)) throw new Error('Unknown template scope');
  const templateName = relative.replace(/\.html$/, '');
  // 公开榜先取数，避免在等待网络时占用唯一的 Chromium 页面。
  const context = scope.getStore();
  const charId = Number(event?.avatar);
  const drawRanking = plugin === 'miao-plugin' && templateName === PANEL_CARD
    && parameters.game === 'gs' && parameters.mode === 'profile' && Number.isSafeInteger(charId)
    && context?.id && !context.rankUids && !event._profile && !event._simulation;
  let charts;
  if (drawRanking) {
    try {
      charts = await callPlatform('panel_global_rank', { char_id: charId, uid: parameters.uid });
    } catch {
      // 榜单不可用时仍照常出面板。
    }
  }
  return queue.run(async (open) => {
    const root = process.cwd();
    const resources = path.join(root, 'plugins', plugin, 'resources');
    const filename = path.join(resources, templateName + '.html');
    const base = pathToFileURL(resources + path.sep).href;
    const yunzai = plugin === 'yunzai-genshin';
    const layouts = path.join(resources, yunzai ? 'html/layout' : 'common/layout');
    const mark = await copyright();
    let data = {
      copyright: mark, sys: { scale: 1 }, ...parameters, pluResPath: base, _res_path: base,
      _miao_path: yunzai ? pathToFileURL(path.join(root, 'plugins/miao-plugin/resources') + path.sep).href : base,
      _tpl_path: path.join(resources, 'common', 'tpl') + '/',
      defaultLayout: path.join(layouts, 'default.html'),
      elemLayout: path.join(layouts, 'elem.html'),
      genshinLayout: path.join(layouts, 'genshin.html'),
      tplFile: filename,
    };
    if (options.beforeRender) data = options.beforeRender({ data }) || data;
    // Hooks and source profiles keep raw UIDs. Only the final template view is copied.
    if (plugin === 'miao-plugin') data = panelCardParameters(relative, data);
    let html = template(filename, data);
    if (charts?.length) {
      // 小图排在原角色内容与喵喵页脚之间，随面板一起截图。
      const footer = '<div class="copyright">';
      try {
        html = html.replace(footer, () =>
          template(path.join(resources, 'astrbot', 'panel-global-rank.html'), { charts }) + footer);
      } catch (error) {
        console.warn('Miao panel ranking render skipped:', error?.message);
      }
    }
    const identity = randomUUID();
    const output = path.join(root, 'output', identity);
    await fs.mkdir(path.dirname(output), { recursive: true });
    await fs.writeFile(output + '.html', html);
    const page = await open();   // 模板出错时不会白开一张页
    await page.setViewport({ width: 1200, height: 900, deviceScaleFactor: 1.5 });
    await page.goto(pathToFileURL(output + '.html').href, { waitUntil: 'load', timeout: 20000 });
    if (plugin === 'miao-plugin' && templateName === 'astrbot/hard-rank') {
      // QQ 头像可能慢或不可用，单独限制等待时间，超时仍截出昵称首字。
      await page.evaluate(async () => {
        const avatars = Array.from(document.querySelectorAll('img[data-avatar]'));
        for (const avatar of avatars) avatar.src = avatar.dataset.avatar;
        let timer;
        try {
          await Promise.race([
            Promise.allSettled(avatars.map(avatar => avatar.decode())),
            new Promise(resolve => { timer = setTimeout(resolve, 2200); }),
          ]);
        } finally {
          clearTimeout(timer);
        }
        for (const avatar of avatars) if (!avatar.complete || !avatar.naturalWidth) avatar.remove();
      });
    }
    if (yunzai && options.decorate) await page.evaluate(options.decorate, options.view);
    await page.evaluate(async () => { await document.fonts.ready; });
    const size = await page.evaluate(() => {
      const element = document.querySelector('#miao-render') || document.querySelector('#container') || document.body;
      const box = element.getBoundingClientRect();
      return { width: Math.ceil(Math.max(box.width, element.scrollWidth)), height: Math.ceil(Math.max(box.height, element.scrollHeight)) };
    });
    if (!size.width || !size.height || size.width > 4000 || size.height > 30000) throw new Error('Invalid template dimensions');
    await page.setViewport({ width: size.width, height: Math.min(size.height, 2000), deviceScaleFactor: 1.5 });
    // 老模板（mora 的使用率/队伍）一屏能到 4800×2700，PNG 有 12MB，QQ 上传多半失败。
    // 上游 Yunzai 本来就用 jpeg，这里跟它对齐；miao 自己的卡片仍走 PNG。
    const jpeg = Boolean(options.jpeg);
    const file = output + (jpeg ? '.jpg' : '.png');
    const format = jpeg ? { type: 'jpeg', quality: 90 } : {};
    if (yunzai) {
      // 原版几张卡对 body 用了 transform: scale，截整个网页会把空白也放大。
      const card = await page.$('#miao-render, #container');
      await card.screenshot({ path: file, ...format });
    } else {
      await page.screenshot({ path: file, fullPage: true, ...format });
    }
    const image = { type: 'image', file: pathToFileURL(file).href };
    if (options.retType === 'base64') return image;
    const sent = await event.reply(image);
    return options.retType === 'msgId' ? sent : true;
  });
}

/** Close the browser this worker launched; safe to call repeatedly or concurrently. */
export function close() {
  const owned = browser;   // 本 worker 自己 launch 的浏览器，可能是 undefined
  browser = undefined;     // 之后 openPage 不会再把页开在它身上
  return closer.close(owned);
}
