// Build script: bundles Three.js + @modelcontextprotocol/ext-apps + workshop-app.mjs
// into a single self-contained offline HTML asset at novel-forge/assets/workshop-dashboard.html
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const assetsDir = path.resolve(__dirname, '..');
const entry = path.join(__dirname, 'workshop-app.mjs');
const tplPath = path.join(__dirname, 'template.html');
const outHtml = path.join(assetsDir, 'workshop-dashboard.html');

const nodeModulesDir = process.env.BUILD_NODE_MODULES || path.resolve(__dirname, 'node_modules');
const esbuildPkg = path.join(nodeModulesDir, 'esbuild', 'lib', 'main.js');
const { build } = await import('file:///' + esbuildPkg.replace(/\\/g, '/'));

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
