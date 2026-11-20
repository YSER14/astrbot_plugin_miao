/** Original Miao settings, using its schema and persistence instead of a second config.
 * readSettings() returns the original groups; changeSetting('面板服务332') validates
 * a trusted owner's chat input before CfgData writes config/cfg.js.
 */
import path from 'node:path'; // Resolve the single upstream configuration owner.
import { pathToFileURL } from 'node:url'; // Keep Windows and Linux imports identical.

async function original() {
  const file = path.join(process.cwd(), 'plugins/miao-plugin/components/Cfg.js'); // The running kernel owns these values.
  return (await import(pathToFileURL(file).href)).default; // Reuse its live module and save operation.
}

export async function readSettings() {
  const config = await original(); // Read the same object used by calculations.
  return { schema: Object.values(config.getCfgSchema()), values: config.getCfg() }; // Preserve original descriptions and value types.
}

export async function changeSetting(text) {
  const config = await original(); // One source for validation and persistence.
  const entries = Object.values(config.getCfgSchemaMap()).sort((a, b) => b.key.length - a.key.length); // Match the longest Chinese setting name first.
  const item = entries.find(value => text.startsWith(value.key)); // Unknown names belong to AstrBot settings.
  if (!item) return null; // Let the caller try the existing native switch table.
  if (item.miao) return { ok: false, reason: '此项由喵喵兼容运行时固定开启。' }; // The kernel explicitly forces these capabilities on.
  const supplied = text.slice(item.key.length).trim(); // Accept both spaced and original compact commands.
  let value;
  if (item.type === 'num') {
    if (!/^-?\d+(?:\.\d+)?$/.test(supplied)) return { ok: false, reason: '请提供有效数字。' }; // Reject NaN before the upstream coercion.
    value = Number(supplied); // Keep numeric settings numeric on the card.
  } else if (item.type === 'str') {
    if (!supplied || supplied.length > 100 || /['"\\\r\n]/.test(supplied)) return { ok: false, reason: '设置值无效。' }; // CfgData serializes these into a JS string literal.
    if (['profileServer', 'srProfileServer'].includes(item.cfgKey) && !/^[0-4]{1,3}$/.test(supplied)) return { ok: false, reason: '面板服务请填 0–4，或三位分区配置。' }; // Follow the source's service enumeration.
    value = supplied; // Preserve a three-region selection such as 332.
  } else {
    if (supplied && !/^(?:开|开启|打开|启用|是|true|1|关|关闭|禁用|否|false|0)$/i.test(supplied)) return { ok: false, reason: '开关请填开启或关闭。' }; // Avoid treating a typo as permission to enable.
    value = !/^(?:关|关闭|禁用|否|false|0)$/i.test(supplied); // Original empty-value syntax enables the setting.
  }
  if (item.input) value = item.input(value); // Reuse upstream limits for scale, count and precision.
  config.set(item.cfgKey, value); // Persist through the original owner and update the live module.
  return { ok: true, key: item.key, value }; // Report the actual clamped value.
}
