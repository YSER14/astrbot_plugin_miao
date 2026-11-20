/** Let one page operation run at a time and always hand the turn to the next one.
 *
 * Example:
 *   const queue = createQueue({ open: openPage, cleanup: closePage });
 *   const image = await queue.run(async (open) => { const page = await open(); ... });
 *   queue.waiting   // requests holding or waiting for a turn; 0 when idle
 *
 * Why this file exists: the same bookkeeping used to live inside both render()
 * and withPage(), and both released the turn only after `await page.close()`.
 * A page close that threw or never finished skipped that release, so the next
 * request waited on a promise nothing would resolve, every later request queued
 * behind it, and the worker stayed up with cards and OCR answering nothing.
 *
 * Here the turn is released in a finally that cannot be skipped, and the release
 * ignores a second call, so one request can neither wedge the queue nor count
 * twice.
 */

const DEFAULT_CAPACITY = 8;

/**
 * Build the one queue a renderer process uses for its whole life.
 *
 * @param {object} options
 * @param {number} [options.capacity] Requests allowed to hold or wait for a turn.
 * @param {() => Promise<any>} options.open Creates this request's page on demand.
 * @param {(resource: any) => Promise<any>} options.cleanup Disposes of it. Must be
 *   bounded and must not throw; a violation is logged and still releases the turn.
 * @param {(message: string) => void} [options.log]
 * @returns {{ waiting: number, run(work: Function): Promise<any> }}
 */
export function createQueue({ capacity = DEFAULT_CAPACITY, open, cleanup, log = console.error }) {
  let waiting = 0;                     // 持有或等待槽位的请求数，空闲时必须回到 0
  let tail = Promise.resolve();        // 上一位持槽者的放行承诺

  // --- 取槽位：超出容量立即失败，不排队 ---
  function takeTurn() {
    if (++waiting > capacity) { waiting -= 1; throw new Error('Render capacity exceeded'); }
    const previous = tail;             // 先记住前一位的放行承诺
    let pass;
    tail = new Promise((resolve) => { pass = resolve; });
    let released = false;
    return {
      previous,
      release() {
        if (released) return;          // 每个请求恰好放行一次：重复调用不改计数
        released = true;
        waiting -= 1;
        pass();
      },
    };
  }

  return {
    get waiting() { return waiting; },

    /**
     * Take a turn, run `work`, then release the turn whatever happened inside.
     *
     * `work` receives `open()` (creates the page at most once, may be skipped)
     * and `cleanup()` (closes it; bound to the same page, callable early when a
     * request is cancelled).
     */
    async run(work) {
      const turn = takeTurn();
      let resource;
      let opened;
      let closing;
      const openOnce = () => (opened ??= Promise.resolve()
        .then(() => open())
        .then((value) => { resource = value; return value; }));
      // 页面还没打开时，这次调用直接返回；页面随后才打开的话，收尾时仍会关一次。
      const cleanupOnce = () => {
        if (!opened) return Promise.resolve();
        return (closing ??= (async () => {
          await opened.catch(() => {});   // 打开失败就没有资源可清
          return cleanup(resource);
        })());
      };
      try {
        await turn.previous;
        return await work(openOnce, cleanupOnce);
      } finally {
        try {
          await cleanupOnce();         // cleanup 的约定是有界且不抛错
        } catch (error) {
          // 清理自己违约也不能挡住后面排队的人：记下来，然后照常放行。
          log(`render queue cleanup failed: ${String(error?.message || error).slice(0, 160)}`);
        }
        turn.release();
      }
    },
  };
}
