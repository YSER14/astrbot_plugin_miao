/** Load optional Mora/Liangshi apps without taking down core Miao commands. */
export async function loadAddonsSafely(list, models, loader) {
  try {
    list.push(...await loader(models));
    return { ok: true };
  } catch (error) {
    const message = 'Addon extensions failed to load; core commands remain available: ' + (error && error.message);
    (globalThis.logger || console).warn(message);
    return { ok: false, message };
  }
}
