// Build script: bundles Three.js + @modelcontextprotocol/ext-apps + workshop-app.mjs
// into a single self-contained offline HTML asset at novel-forge/assets/workshop-dashboard.html
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const assetsDir = path.resolve(__dirname, '..');
const entry = path.join(__dirname, 'workshop-app.mjs');
const tplPath = path.join(__dirname, 'template.html');
const outHtml = path.join(assetsDir, 'workshop-dashboard.html');

const nodeModulesDir = process.env.BUILD_NODE_MODULES || path.resolve(__dirname, 'node_modules');
const esbuildPkg = path.join(nodeModulesDir, 'esbuild', 'lib', 'main.js');
let esbuildMod;
try {
  // pathToFileURL 同时修正 Windows 反斜杠与 POSIX 分支的 file://// 双斜杠问题
  esbuildMod = await import(pathToFileURL(esbuildPkg).href);
} catch (err) {
  throw new Error(
    `无法加载 esbuild（尝试路径：${esbuildPkg}）。本插件目录不带 node_modules，两种解决方式任选其一：\n` +
    `  1. 在 assets/src 下安装依赖：npm i esbuild；\n` +
    `  2. 设置环境变量 BUILD_NODE_MODULES 指向一个已安装 esbuild 的 node_modules 目录。\n` +
    `原始错误：${err && err.message ? err.message : err}`
  );
}
const { build } = esbuildMod;

const res = await build({
  entryPoints: [entry],
  bundle: true,
  minify: true,
  format: 'iife',
  target: ['es2020'],
  write: false,
  nodePaths: [nodeModulesDir],
  legalComments: 'none',
});

const jsCode = res.outputFiles[0].text.replace(/<\/script>/gi, '<\\/script>');
const tpl = fs.readFileSync(tplPath, 'utf8');
const marker = '/*__WORKSHOP_BUNDLE_JS__*/';
if (!tpl.includes(marker)) {
  throw new Error('Missing bundle marker in template.html');
}
const finalHtml = tpl.replace(marker, () => jsCode);
fs.writeFileSync(outHtml, finalHtml, 'utf8');

const kb = (Buffer.byteLength(finalHtml, 'utf8') / 1024).toFixed(1);
console.log(`Built ${outHtml} (${kb} KB)`);
