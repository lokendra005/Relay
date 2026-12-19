// Renders each scene to its own file (temporary name, renamed on success), using the local Playwright headless shell.
// Usage: node scripts/render.mjs [sceneIndex ...]   (no arguments: every scene)
// Stills: node scripts/render.mjs --still <sceneIndex> <seconds> <out.png>
import {bundle} from '@remotion/bundler';
import {renderMedia, renderStill, selectComposition} from '@remotion/renderer';
import fs from 'node:fs';
import path from 'node:path';

const root = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..');
const browserExecutable = process.env.REMOTION_BROWSER ||
  '/opt/pw-browsers/chromium_headless_shell-1243/chrome-headless-shell-linux64/chrome-headless-shell';
const data = JSON.parse(fs.readFileSync(path.join(root, 'src/data.json'), 'utf8'));
const serveUrl = await bundle({entryPoint: path.join(root, 'src/index.ts'), publicDir: path.join(root, 'public')});
const args = process.argv.slice(2);
const id = (i) => `scene-${i}-${data.scenes[i].name}`;

if (args[0] === '--thumbnail') {
  const composition = await selectComposition({serveUrl, id: 'thumbnail', browserExecutable});
  await renderStill({composition, serveUrl, output: path.join(root, 'output/thumbnail.png'), frame: 0, browserExecutable, imageFormat: 'png'});
  console.log('thumbnail output/thumbnail.png');
  process.exit(0);
}
if (args[0] === '--still') {
  const [, i, sec, out] = args;
  const composition = await selectComposition({serveUrl, id: id(+i), browserExecutable});
  await renderStill({composition, serveUrl, output: out, frame: Math.round(+sec * data.fps), browserExecutable, imageFormat: 'png'});
  console.log('still', out);
  process.exit(0);
}
const which = args.length ? args.map(Number) : data.scenes.map((_, i) => i);
const outDir = path.join(root, 'output/scenes');
fs.mkdirSync(outDir, {recursive: true});
for (const i of which) {
  const composition = await selectComposition({serveUrl, id: id(i), browserExecutable});
  const final = path.join(outDir, `${String(i).padStart(2, '0')}-${data.scenes[i].name}.mp4`);
  const tmp = final.replace(/\.mp4$/, '.part.mp4');
  const t0 = Date.now();
  await renderMedia({composition, serveUrl, codec: 'h264', crf: 18, x264Preset: 'veryfast', pixelFormat: 'yuv420p',
    outputLocation: tmp, muted: true, browserExecutable, concurrency: 2, chromiumOptions: {gl: 'swangle'}});
  fs.renameSync(tmp, final);
  console.log(`scene ${i} ${data.scenes[i].name}: ${((Date.now() - t0) / 1000).toFixed(0)}s`);
}
