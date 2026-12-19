// The console screenshots the docs need beyond the README's, in both themes, from a demo.
// Most pages use the README's own screenshots (docs/images/screens/, made by
// ui/scripts/screenshots.mjs); site/src/components/Screenshot.astro looks there first.
//
//   make demo            (or your own stack with scripts/seed_demo.py)
//   cd ui && npm ci      (Playwright, with your installed Google Chrome)
//   cd site && DEMO_URL=http://localhost:8080 node scripts/screenshots.mjs
//
// Writes src/assets/screens/<name>-dark.webp and -light.webp at 1440 x 900. Pages that
// show a full app key are left out on purpose. Demo data only: never point it at a real
// installation.
import { createRequire } from 'node:module';
import { mkdirSync } from 'node:fs';
import path from 'node:path';
import sharp from 'sharp';

const require = createRequire(path.resolve(import.meta.dirname, '../../ui/package.json'));
const { chromium } = require('@playwright/test');

const BASE = process.env.DEMO_URL ?? 'http://localhost:8080';
const PASSWORD = process.env.DEMO_PASSWORD ?? 'mcp-gateway-demo';
const OUT = path.resolve(import.meta.dirname, '../src/assets/screens');
const ONLY = process.argv.slice(2);
mkdirSync(OUT, { recursive: true });

const SHOTS = [
	['apps', '/apps'],
	['settings', '/settings'],
];

const browser = await chromium.launch({ channel: 'chrome' });
for (const theme of ['dark', 'light']) {
	const context = await browser.newContext({
		baseURL: BASE,
		viewport: { width: 1440, height: 900 },
		deviceScaleFactor: 1,
		colorScheme: theme,
		reducedMotion: 'reduce',
	});
	const page = await context.newPage();
	await page.goto('/');
	await page.getByLabel('Password').fill(PASSWORD);
	await page.getByRole('button', { name: 'Log in' }).click();
	await page.getByRole('heading', { name: 'Overview' }).waitFor();
	for (const [name, url, prepare] of SHOTS) {
		if (ONLY.length && !ONLY.includes(name)) continue;
		await page.goto(url);
		await page.waitForLoadState('networkidle');
		await page.waitForTimeout(600);
		const target = prepare ? await prepare(page) : null;
		await page.waitForTimeout(300);
		const png = target ? await target.screenshot() : await page.screenshot();
		const file = path.join(OUT, `${name}-${theme}.webp`);
		await sharp(png).webp({ quality: 82 }).toFile(file);
		console.log('wrote', path.relative(process.cwd(), file));
	}
	await context.close();
}
await browser.close();
