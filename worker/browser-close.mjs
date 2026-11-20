/** Close the page or browser this renderer owns, without running past a deadline.
 *
 * Example:
 *   const closer = createCloser({ limitMs: 3000 });
 *   await closer.close(browser);     // { outcome: 'graceful', closeMs: 173, pid: null, reason: '' }
 *   await closer.close(browser);     // the same settled result; the browser closes once
 *   await closer.close(undefined);   // { outcome: 'nothing-to-close', closeMs: 0, pid: null, reason: '' }
 *   await closePage(page, { limitMs: 2000 });   // { outcome: 'closed', ms: 14, reason: '' }
 *
 * Why this file exists: puppeteer's browser.close() waits for the Chromium process
 * to exit with no deadline. One measured worker shutdown sat in that wait for
 * 8.6 s, while engine.py allows 5 s for the whole shutdown, so the Python side
 * killed a worker that was only waiting. page.close() has no such wait, but it
 * can throw once the browser is going away, and the render queue waits on it.
 *
 * What may be terminated: browser.process() is the ChildProcess that
 * puppeteer-core itself started for this worker. A forced cleanup calls kill() on
 * exactly that handle. Nothing here matches processes by image name, so a browser
 * started by the user or by another task is never touched. A missing handle means
 * "cannot prove ownership", and then nothing is terminated at all. Closing a page
 * never terminates a process.
 */

const DEFAULT_LIMIT_MS = 3000;
const DEFAULT_PAGE_LIMIT_MS = 2000;
const NOTHING = Object.freeze({ outcome: 'nothing-to-close', closeMs: 0, pid: null, reason: '' });

/**
 * Build the one closer a worker uses for its whole life.
 *
 * @param {object} [options]
 * @param {number} [options.limitMs] Graceful-close deadline in milliseconds.
 * @param {(message: string) => void} [options.log] Receives one line per non-graceful close.
 * @returns {{ closing: boolean, close(browser: object|undefined): Promise<object> }}
 *   `close()` may be called repeatedly or concurrently; every call returns the
 *   first call's settled result and closes nothing twice.
 */
export function createCloser({ limitMs = DEFAULT_LIMIT_MS, log = console.error } = {}) {
  let pending;                                          // 一次关闭的结果，重复与并发调用共用
  return {
    get closing() { return pending !== undefined; },    // 关闭已开始，不再允许开新页面
    close(browser) {
      pending ??= browser ? closeBrowser(browser, { limitMs, log }) : Promise.resolve(NOTHING);
      return pending;
    },
  };
}

/**
 * Close one owned browser: wait up to `limitMs`, then stop the process if needed.
 *
 * @param {object} browser A browser this worker launched (needs close() and process()).
 * @param {object} [options]
 * @param {number} [options.limitMs]
 * @param {(message: string) => void} [options.log]
 * @returns {Promise<{outcome: 'graceful'|'forced'|'unknown', closeMs: number, pid: number|null, reason: string}>}
 *   `outcome` says what happened to the browser, never what was hoped for:
 *   'graceful' means browser.close() finished on its own, 'forced' means the owned
 *   process handle was terminated, 'unknown' means the close did not finish and
 *   nothing was terminated (see `reason`).
 */
export async function closeBrowser(browser, { limitMs = DEFAULT_LIMIT_MS, log = console.error } = {}) {
  const started = performance.now();
  let failure = null;
  try {
    await within(browser.close(), limitMs, 'browser.close');   // 正常关闭：给浏览器自己退出的时间
  } catch (error) {
    failure = error;                                    // 超时或 close() 直接失败，都看能否安全收尾
  }
  const closeMs = Math.round(performance.now() - started);
  if (!failure) return { outcome: 'graceful', closeMs, pid: null, reason: '' };
  return stopOwned(browser, { closeMs, limitMs, failure, log });
}

/**
 * Close one page: bounded, never throws, and it never touches a process.
 *
 * @param {object|null} page The page this request opened; null skips the work.
 * @param {object} [options]
 * @param {number} [options.limitMs]
 * @param {(message: string) => void} [options.log]
 * @returns {Promise<{outcome: 'closed'|'already-closed'|'nothing-to-close'|'timeout'|'failed', ms: number, reason: string}>}
 *   'timeout' means the page was given up on after the deadline (it will go away
 *   with the browser); 'failed' means page.close() rejected.
 */
export async function closePage(page, { limitMs = DEFAULT_PAGE_LIMIT_MS, log = console.error } = {}) {
  if (!page) return { outcome: 'nothing-to-close', ms: 0, reason: '' };
  const started = performance.now();
  let failure = null;
  try {
    if (page.isClosed()) return { outcome: 'already-closed', ms: Math.round(performance.now() - started), reason: '' };
    await within(page.close(), limitMs, 'page.close');
  } catch (error) {
    failure = error;                                    // 超时或 close() 失败：只放弃这张页，不动进程
  }
  if (!failure) return { outcome: 'closed', ms: Math.round(performance.now() - started), reason: '' };
  const reason = describe(failure);
  const outcome = failure?.timedOut ? 'timeout' : 'failed';
  log(`render page close ${outcome}: ${reason}`);
  return { outcome, ms: Math.round(performance.now() - started), reason };
}

// --- 有界等待 ---
// 到点就 reject；原 promise 之后无论是完成还是失败，都由这里接住，
// 所以“迟到完成 / 迟到拒绝”不会变成未处理异常。
function within(work, limitMs, what) {
  const timeout = new Error(`${what} did not finish within ${limitMs} ms`);
  timeout.timedOut = true;                              // 让调用方把“超时”和“真的失败”分开记
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(timeout), limitMs);
    Promise.resolve(work).then(
      (value) => { clearTimeout(timer); resolve(value); },
      (error) => { clearTimeout(timer); reject(error); },
    );
  });
}

// --- 只终止自己拉起的那一个进程 ---
function stopOwned(browser, { closeMs, failure, log }) {
  const reason = describe(failure);
  const child = ownedProcess(browser);
  if (!child) {
    log(`render browser close not graceful: ${reason}; no owned process handle, browser left alone`);
    return { outcome: 'unknown', closeMs, pid: null, reason: `${reason}; no owned process handle` };
  }
  if (child.exitCode !== null || child.signalCode !== null) {
    log(`render browser close not graceful: ${reason}; owned pid ${child.pid} had already exited`);
    return { outcome: 'unknown', closeMs, pid: child.pid, reason: `${reason}; pid ${child.pid} had already exited` };
  }
  let killed = false;
  try { killed = child.kill() === true; } catch { killed = false; }   // 句柄坏了按“没杀成”处理
  if (!killed) {
    log(`render browser close not graceful: ${reason}; kill of owned pid ${child.pid} failed`);
    return { outcome: 'unknown', closeMs, pid: child.pid, reason: `${reason}; kill of pid ${child.pid} failed` };
  }
  log(`render browser close FORCED: ${reason}; killed owned pid ${child.pid}`);
  return { outcome: 'forced', closeMs, pid: child.pid, reason };
}

// 只有本进程 launch 出来的浏览器才有这个句柄；connect 出来的返回 null。
function ownedProcess(browser) {
  try {
    return browser.process?.() ?? null;
  } catch {
    return null;                                          // 句柄本身坏了，等同“没有句柄”
  }
}

function describe(failure) {
  const message = String(failure?.message ?? failure ?? '').replace(/\s+/g, ' ').trim();
  return (message || 'browser.close failed').slice(0, 160);
}
