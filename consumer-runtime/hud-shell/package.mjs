import { createRequire } from 'node:module';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.dirname(fileURLToPath(import.meta.url));
const companionNM = path.resolve(root, '..', 'RIICHI-LIVE-COMPANION', 'node_modules');
const require = createRequire(path.join(root, '..', 'RIICHI-LIVE-COMPANION', 'package.json'));
const { packager } = require('@electron/packager');

const electronPkg = JSON.parse(fs.readFileSync(path.join(companionNM, 'electron', 'package.json'), 'utf8'));
const electronVersion = electronPkg.version;
const cacheRoot = path.resolve(root, '..', '.cache', 'electron');
const iconSrc = path.resolve(root, '..', 'RIICHI-LIVE-COMPANION', 'assets', 'icon.ico');
const iconPngSrc = path.resolve(root, '..', 'RIICHI-LIVE-COMPANION', 'assets', 'icon.png');
if (fs.existsSync(iconPngSrc) && !fs.existsSync(path.join(root, 'icon.png'))) {
  fs.copyFileSync(iconPngSrc, path.join(root, 'icon.png'));
}

const keep = [/^\/package\.json$/, /^\/main\.cjs$/, /^\/preload\.cjs$/, /^\/overlay_layout\.cjs$/, /^\/icon\.png$/];
const [appDir] = await packager({
  dir: root,
  out: path.join(root, 'release'),
  name: 'RiichiHudOverlay',
  executableName: 'RiichiHudOverlay',
  platform: 'win32',
  arch: 'x64',
  electronVersion,
  appVersion: '1.0.0',
  buildVersion: '1.0.0',
  icon: fs.existsSync(iconSrc) ? iconSrc : undefined,
  asar: true,
  overwrite: true,
  prune: false,
  derefSymlinks: true,
  download: { cacheRoot },
  ignore: (p) => p !== '' && !keep.some((re) => re.test(p.replace(/\\/g, '/'))),
  win32metadata: {
    CompanyName: 'AImajon',
    FileDescription: 'Riichi Live HUD Overlay',
    ProductName: 'RiichiHudOverlay',
    InternalName: 'RiichiHudOverlay',
    OriginalFilename: 'RiichiHudOverlay.exe',
  },
});

const locDir = path.join(appDir, 'locales');
if (fs.existsSync(locDir)) {
  for (const f of fs.readdirSync(locDir)) {
    if (!/^(zh-CN|en-US)\.pak$/.test(f)) fs.unlinkSync(path.join(locDir, f));
  }
}

console.log('PACKAGED_EXE:', path.join(appDir, 'RiichiHudOverlay.exe'));
