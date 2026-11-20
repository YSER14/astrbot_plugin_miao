/** Overlay Liangshi weapon/artifact formulas onto Miao Meta buffs.
 * Character damage-rule selection stays in liangshi.mjs; scoring (artisLiang) stays off.
 * Reads plugins/liangshi-calc/damage/liangshi-{game}/weapon|artifact when present.
 * Missing or broken files leave the original Miao formulas for that file in place.
 */
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

export const EQUIP_WEAPON_TYPES = ['sword', 'claymore', 'polearm', 'bow', 'catalyst'];

const step = function (start, stride = 0) {
  if (!stride) stride = start / 4;
  const ret = [];
  for (let idx = 0; idx <= 5; idx++) ret.push(start + stride * idx);
  return ret;
};

const attr = function (key, start, stride) {
  const refine = {};
  refine[key] = step(start, stride);
  return { title: `${key}提高[key]`, isStatic: true, refine };
};

export function liangshiWeaponCalcPath(vendorRoot, type, game = 'gs') {
  return path.join(vendorRoot, 'damage', `liangshi-${game}`, 'weapon', type, 'calc.js');
}

export function liangshiArtifactCalcPath(vendorRoot, game = 'gs') {
  return path.join(vendorRoot, 'damage', `liangshi-${game}`, 'artifact', 'calc.js');
}

function resolveMeta(models) {
  return models?.Meta?.create ? models.Meta : null;
}

function isPlainObject(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function warn(options, detail, error) {
  const reason = error && typeof error === 'object' && error.message ? error.message : String(error);
  const message = `Liangshi formula unavailable (${detail}): ${reason}`;
  const logger = options?.logger || globalThis.logger;
  if (logger && typeof logger.warn === 'function') logger.warn(message);
  else console.warn(message);
  return message;
}

async function loadWeaponOverlay(vendorRoot, game, options) {
  const overlay = {};
  const loaded = [];
  const skipped = [];
  for (const type of EQUIP_WEAPON_TYPES) {
    const file = liangshiWeaponCalcPath(vendorRoot, type, game);
    if (!fs.existsSync(file)) continue;
    const label = `weapon/${type}`;
    try {
      const module = await import(pathToFileURL(file).href);
      const factory = module.default;
      if (typeof factory !== 'function') {
        skipped.push({ file: label, reason: 'invalid-export', message: warn(options, label, 'invalid export') });
        continue;
      }
      const produced = factory(step, attr);
      if (!isPlainObject(produced)) {
        skipped.push({ file: label, reason: 'invalid-export', message: warn(options, label, 'invalid export') });
        continue;
      }
      Object.assign(overlay, produced);
      loaded.push(label);
    } catch (error) {
      skipped.push({ file: label, reason: 'load-error', message: warn(options, label, error) });
    }
  }
  return { overlay, loaded, skipped };
}

async function loadArtifactOverlay(vendorRoot, game, options) {
  const file = liangshiArtifactCalcPath(vendorRoot, game);
  if (!fs.existsSync(file)) return { overlay: null, loaded: [], skipped: [] };
  const label = 'artifact';
  try {
    const module = await import(pathToFileURL(file).href);
    const buffs = module.default;
    if (!isPlainObject(buffs)) {
      return { overlay: null, loaded: [], skipped: [{ file: label, reason: 'invalid-export', message: warn(options, label, 'invalid export') }] };
    }
    return { overlay: buffs, loaded: [label], skipped: [] };
  } catch (error) {
    return { overlay: null, loaded: [], skipped: [{ file: label, reason: 'load-error', message: warn(options, label, error) }] };
  }
}

export async function applyLiangshiEquipment(models, options = {}) {
  const Meta = resolveMeta(models);
  if (!Meta) return { applied: false, loaded: [], reason: 'no-meta' };
  const vendorRoot = options.vendor || path.join(process.cwd(), 'plugins/liangshi-calc');
  const game = options.game || 'gs';
  try {
    const weapons = await loadWeaponOverlay(vendorRoot, game, options);
    if (Object.keys(weapons.overlay).length) {
      const meta = Meta.create(game, 'weapon');
      const current = meta.getMeta('weaponBuffs') || {};
      meta.addMeta({ weaponBuffs: { ...current, ...weapons.overlay } });
    }
    const artifacts = await loadArtifactOverlay(vendorRoot, game, options);
    if (artifacts.overlay) {
      for (const kind of ['arti', 'artiSet']) {
        const meta = Meta.create(game, kind);
        const current = meta.getMeta('artiBuffs') || {};
        meta.addMeta({ artiBuffs: { ...current, ...artifacts.overlay } });
      }
    }
    const loaded = [...weapons.loaded, ...artifacts.loaded];
    const skipped = [...weapons.skipped, ...artifacts.skipped];
    return { applied: loaded.length > 0, loaded, skipped, vendor: vendorRoot, game };
  } catch (error) {
    warn(options, 'equipment', error);
    return { applied: false, loaded: [], skipped: [{ file: 'equipment', reason: 'load-error', message: String(error && error.message || error) }], vendor: vendorRoot, game };
  }
}
