/** Use the pinned Lolomi engine for Genshin panel and damage views only.
 * Call installLolomi(models) after loading the existing damage extensions.
 */
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { scope } from './main.mjs';

const vendor = path.resolve('plugins/lolomi-calc');
const ruleRoot = path.join(vendor, 'damage/lolomi-gs');
const fromVendor = (file) => import(pathToFileURL(path.join(vendor, file)).href);
let engine;

async function loadEngine() {
  const { default: config } = await fromVendor('components/Config.js');
  const settings = config.getConfig('user', 'config');
  if (!settings.lolomicalc) return null;
  const [{ default: metadata }, { default: Calculator }, { default: comparison }] = await Promise.all([
    fromVendor('llm-models/LlmDataIndex.js'),
    fromVendor('llm-models/ProfileDmgLite.js'),
    fromVendor('components/Constellation.js'),
  ]);
  await metadata.init();
  return { metadata, Calculator, comparison, compare: settings.conscompare };
}

function findRule(name) {
  const file = path.join(ruleRoot, name, 'calc_llm.js');
  if (!file.startsWith(ruleRoot + path.sep) || !fs.existsSync(file)) return null;
  return { path: file, createdBy: 'lolomi-calc' };
}

async function addConstellations(engine, result, profile, rule, name, enemyLv) {
  const current = Number(profile.cons);
  const compared = await engine.comparison.getConsComparison(name, current, {
    ...rule, ruleSnapshot: rule, enemyLv,
  }, profile);
  if (!compared?.comparisons.length) return;
  const title = rule.details[compared.targetIdx]?.title;
  const label = typeof title === 'function' ? title({ cons: current }) : title;
  const row = (title, dmg, avg) => ({ title, dmg: Math.floor(dmg), avg: Math.floor(avg) });
  result.ret.push(row(`命座对比 ${label || rule.consDmgKey || '伤害'}`, compared.currentDmg, compared.currentAvg));
  for (const item of compared.comparisons) {
    if (item.cons === 0) continue;
    const pct = item.percentageChange.replace(/^[+-]/, '');
    const title = item.cons < current ? `对比 ${item.cons} 命提升 ${pct}` : `${item.cons} 命预计提升 ${pct}`;
    result.ret.push(row(title, item.dmg, item.avg));
  }
  if (current > 0 && compared.zeroConsAvg > 0) {
    const pct = engine.comparison.calcPctChange(compared.zeroConsAvg, compared.currentAvg).replace(/^\+/, '');
    result.ret.push(row(`对比 0 命总提升 ${pct}`, compared.zeroConsDmg, compared.zeroConsAvg));
  }
}

async function calculate(name, profile, params) {
  const loaded = await (engine ??= loadEngine().catch((error) => {
    logger.warn('Lolomi engine unavailable; keeping previous damage engine: ' + error.message);
    return null;
  }));
  if (!loaded?.metadata.hasCharDetail(name)) return null;
  const calculator = new loaded.Calculator(profile, 'gs');
  calculator.resolveRule = findRule;
  const result = await calculator.calcData(params);
  if (!result?.ret?.some((row) => Number.isFinite(row.dmg)) ||
      result.ret.some((row) => row.type !== 'text' && (!Number.isFinite(row.avg) ||
        (row.dmg !== undefined && !Number.isFinite(row.dmg))))) return null;
  if (params.mode === 'profile' && loaded.compare && calculator.ruleSnapshot?.defDmgIdx >= 0) {
    try { await addConstellations(loaded, result, profile, calculator.ruleSnapshot, name, result.enemyLv); }
    catch (error) { logger.warn('Lolomi constellation comparison unavailable: ' + error.message); }
  }
  return result;
}

export function installLolomi(models) {
  if (!fs.existsSync(path.join(vendor, 'components/Config.js'))) return;
  const prototype = models.ProfileDmg.prototype;
  const fallback = prototype.calcData;
  prototype.calcData = async function (params) {
    if (this.game === 'gs' && ['profile', 'dmg'].includes(params?.mode) && !scope.getStore()?.rankUids && this.char) {
      const name = this.char.name;
      const ruleName = [10000005, 10000007, 20000000].includes(Number(this.char.id)) ? '旅行者/' + this.profile.elem : name;
      const original = models.ProfileDmg.dmgRulePath(ruleName, 'gs');
      if (original?.createdBy !== '自定义伤害' && findRule(ruleName)) {
        try {
          const result = await calculate(name, this.profile, params);
          if (result) return result;
        } catch (error) {
          if (error?.constructor?.name === 'MiaoError') throw error;
          logger.warn('Lolomi calculation unavailable; keeping previous damage engine: ' + name + ': ' + error.message);
        }
      }
    }
    return fallback.call(this, params);
  };
}
