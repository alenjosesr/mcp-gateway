// Renders the logo and the GitHub social preview to PNG with the installed Chrome.
// Run from ui/:  node scripts/render-brand.mjs
import { chromium } from "@playwright/test";
import { readFileSync } from "node:fs";
import path from "node:path";

const images = path.resolve(import.meta.dirname, "../../docs/images");
const logo = readFileSync(path.join(images, "logo.svg"), "utf8");
const browser = await chromium.launch({ channel: "chrome" });
const page = await browser.newPage({ deviceScaleFactor: 1 });

for (const size of [512, 128]) {
  await page.setViewportSize({ width: size, height: size });
  await page.setContent(`<style>html,body{margin:0;background:transparent}svg{width:${size}px;height:${size}px;display:block}</style>${logo}`);
  await page.screenshot({ path: path.join(images, `logo-${size}.png`), omitBackground: true });
}

// 1280x640 is GitHub's social preview size (Settings > General > Social preview).
await page.setViewportSize({ width: 1280, height: 640 });
await page.setContent(`
<style>
  html,body{margin:0;width:1280px;height:640px;background:#0a0c0b;overflow:hidden;
    font-family:"Archivo","Inter",system-ui,sans-serif;color:#f2f5ec}
  .grid{position:absolute;inset:0;background-image:linear-gradient(#ffffff08 1px,transparent 1px),
    linear-gradient(90deg,#ffffff08 1px,transparent 1px);background-size:40px 40px}
  .glow{position:absolute;width:900px;height:900px;left:-200px;top:-300px;border-radius:50%;
    background:radial-gradient(circle,#b6ff4a22,transparent 60%)}
  .glow2{position:absolute;width:800px;height:800px;right:-250px;bottom:-400px;border-radius:50%;
    background:radial-gradient(circle,#5fe0d21f,transparent 60%)}
  .wrap{position:absolute;inset:0;display:flex;align-items:center;gap:64px;padding:0 96px}
  svg{width:300px;height:300px;flex:none;filter:drop-shadow(0 30px 60px #000a)}
  h1{font-size:92px;font-weight:800;letter-spacing:-3px;margin:0;line-height:1}
  h1 span{color:#b6ff4a}
  p{font-size:30px;color:#d7dccf;margin:24px 0 0;line-height:1.35;max-width:640px}
  .tags{margin-top:34px;display:flex;gap:12px}
  .tags b{font:600 18px "JetBrains Mono",ui-monospace,monospace;color:#5fe0d2;
    border:1px solid #5fe0d255;background:#5fe0d214;padding:8px 14px;border-radius:999px}
</style>
<div class="grid"></div><div class="glow"></div><div class="glow2"></div>
<div class="wrap">${logo}<div>
  <h1>mcp<span>-</span>gateway</h1>
  <p>One address for all your MCP servers. Approved tools only, signed in for every app.</p>
  <div class="tags"><b>registry</b><b>gateway</b><b>FastMCP</b><b>Podman</b></div>
</div></div>`);
await page.screenshot({ path: path.join(images, "social-preview.png") });
await browser.close();
console.log("wrote", images);
