/** Resolve and copy Liangshi simulation presets inside replace/data only. */
import fs from 'node:fs';
import path from 'node:path';

export const DEFAULT_PANEL_MODEL = '1';
export const PRESET_NAME = /^[A-Za-z0-9_-]+$/;

export function presetDataRoot(vendorRoot) {
  return path.resolve(vendorRoot, 'replace', 'data');
}

function staysInside(base, candidate) {
  const relative = path.relative(base, candidate);
  return Boolean(relative) && !relative.startsWith('..') && !path.isAbsolute(relative);
}

export function listPresetModels(vendorRoot) {
  const base = presetDataRoot(vendorRoot);
  if (!fs.existsSync(base) || !fs.statSync(base).isDirectory()) return [];
  const names = [];
  for (const entry of fs.readdirSync(base, { withFileTypes: true })) {
    if (!entry.isDirectory() || !PRESET_NAME.test(entry.name)) continue;
    const resolved = path.resolve(base, entry.name);
    if (!staysInside(base, resolved)) continue;
    names.push(entry.name);
  }
  return names.sort();
}

export function resolvePanelModel(requested, available, fallback = DEFAULT_PANEL_MODEL) {
  const raw = String(requested ?? '').trim();
  const defaultModel = available.includes(fallback) ? fallback : (available[0] || fallback);
  if (!PRESET_NAME.test(raw)) {
    return { model: defaultModel, fallback: true, reason: 'invalid-name' };
  }
  if (!available.includes(raw)) {
    return { model: defaultModel, fallback: true, reason: 'missing-dir' };
  }
  return { model: raw, fallback: false, reason: '' };
}

export function presetPlayerDir(vendorRoot, model, game) {
  if (!['gs', 'sr'].includes(game)) return null;
  if (!PRESET_NAME.test(String(model))) return null;
  const base = presetDataRoot(vendorRoot);
  const folder = path.resolve(base, String(model), 'PlayerData', game);
  if (!staysInside(base, folder)) return null;
  if (folder !== path.resolve(base, String(model), 'PlayerData', game)) return null;
  return folder;
}

export function presetPlayerFile(vendorRoot, model, game, uid) {
  if (!/^\d{9,10}$/.test(String(uid))) return null;
  const folder = presetPlayerDir(vendorRoot, model, game);
  if (!folder) return null;
  const file = path.resolve(folder, `${uid}.json`);
  if (path.dirname(file) !== folder) return null;
  return file;
}

export function currentPanelModel(options = {}) {
  if (options.panelmodel != null && String(options.panelmodel) !== '') return options.panelmodel;
  return DEFAULT_PANEL_MODEL;
}

export function refreshPresets(event, options = {}) {
  if (event && event.isMaster === false) {
    return { ok: false, copied: 0, reason: 'master-required' };
  }
  const vendor = options.vendor || path.join(process.cwd(), 'plugins/liangshi-calc');
  const available = listPresetModels(vendor);
  const resolved = resolvePanelModel(currentPanelModel(options), available);
  const destRoot = options.dataRoot || (typeof globalThis.miaoDataRoot === 'function'
    ? globalThis.miaoDataRoot()
    : path.join(process.cwd(), 'instances', 'system'));
  let copied = 0;
  for (const game of ['gs', 'sr']) {
    const sourceDir = presetPlayerDir(vendor, resolved.model, game);
    if (!sourceDir || !fs.existsSync(sourceDir) || !fs.statSync(sourceDir).isDirectory()) continue;
    const destDir = path.resolve(destRoot, 'data', 'PlayerData', game);
    fs.mkdirSync(destDir, { recursive: true });
    for (const name of fs.readdirSync(sourceDir)) {
      if (!/^\d+\.json$/.test(name)) continue;
      const from = path.resolve(sourceDir, name);
      const to = path.resolve(destDir, name);
      if (path.dirname(from) !== sourceDir || path.dirname(to) !== destDir) continue;
      fs.copyFileSync(from, to);
      copied += 1;
    }
  }
  return {
    ok: true,
    copied,
    model: resolved.model,
    fallback: resolved.fallback,
    reason: resolved.reason,
    available,
  };
}
