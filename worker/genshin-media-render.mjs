/**
 * 把 xiaoye-plugin 原版页面送进本插件现有的浏览器队列。
 * 原版保存逻辑接收 PNG 内容，普通回复接收同一张图的文件地址。
 */

import fs from 'node:fs/promises';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { render } from './render.mjs';

export default {
  async screenshot(name, data) {
    if (!['syw', 'set'].includes(name)) throw new Error('Unknown artifact card');
    const base = pathToFileURL(process.cwd() + path.sep).href.replace(/\/$/, '');
    const image = await render(null, 'xiaoye-plugin', `html/${name}/${name}`, data, {
      retType: 'base64',
      beforeRender: ({ data: parameters }) => ({ ...parameters, pluResPath: base }),
    });
    if (!data.imgType) return image;
    return { type: 'image', file: await fs.readFile(new URL(image.file)) };
  },
};
