// The page on a private library, checked by counts only: no screenshot, no text, no names.
// usage: node private_page.mjs <app url>
import { waitForBrowser, newPage, sleep } from "./cdp.mjs";

const [base] = process.argv.slice(2);
const scrub = (s) => String(s).replace(/https?:\/\/[^\s'"]+/g, "<address>").replace(/[A-Za-z]:\\[^\s'"]+/g, "<path>").slice(0, 140);
await waitForBrowser(9333);
const page = await newPage(9333);
const problems = [];
page.on((m) => {
  if (m.method === "Runtime.exceptionThrown") problems.push("exception: " + scrub(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === "Log.entryAdded" && ["error", "warning"].includes(m.params.entry.level)) problems.push(`${m.params.entry.source}/${m.params.entry.level}: ${scrub(m.params.entry.text)}`);
});
await page.send("Log.enable");
await page.send("Emulation.setDeviceMetricsOverride", { width: 1500, height: 950, deviceScaleFactor: 1.5, mobile: false });
await page.send("Page.navigate", { url: base + "/?dev=1" });
await page.waitFor("window.explorer && window.explorer.items.length > 0", 15000, "the timeline");
await page.waitFor("window.explorer.model === 'ready'", 40000, "the model");
for (let i = 0; i < 30; i++) { await page.eval("window.scrollTo(0, document.documentElement.scrollHeight)"); await sleep(150); if (await page.eval("window.explorer.items.length >= window.explorer.total")) break; }
await page.eval("window.scrollTo(0, 0)");
await sleep(800);
// Lazy thumbnails load only near the window, so bring each row into view once.
const total = await page.eval("window.explorer.total");
for (let y = 0; y < 60; y++) { await page.eval(`window.scrollBy(0, innerHeight * 0.8)`); await sleep(120); if (await page.eval("innerHeight + scrollY >= document.documentElement.scrollHeight - 2")) break; }
await sleep(600);
console.log("timeline:", JSON.stringify(await page.eval(`(() => { const imgs = [...document.querySelectorAll('.tile img')];
  const ratios = window.explorer.items.map((i) => i.width / i.height);
  return { total: window.explorer.total, tiles: imgs.length, thumbnailsLoaded: imgs.filter((i) => i.complete && i.naturalWidth > 0).length, thumbnailsFailed: imgs.filter((i) => i.complete && i.naturalWidth === 0).length,
           monthHeadings: document.querySelectorAll('.month').length, gifBadges: document.querySelectorAll('.badge').length,
           widest: Math.max(...ratios).toFixed(2), tallest: Math.min(...ratios).toFixed(2), clampedTiles: ratios.filter((r) => r > 3 || r < 0.5).length,
           smallestImage: Math.min(...window.explorer.items.map((i) => Math.min(i.width, i.height))), largestImage: Math.max(...window.explorer.items.map((i) => Math.max(i.width, i.height))),
           authors: new Set(window.explorer.items.map((i) => i.author)).size, withText: window.explorer.items.filter((i) => i.text).length, withChatLink: window.explorer.items.filter((i) => i.chat_url).length }; })()`)));

// Open every image large: the original must load and the details must be filled in.
await page.eval("window.scrollTo(0, 0)");
let originals = 0, failed = [], details = 0, slowest = 0;
for (let i = 0; i < total; i++) {
  const r = await page.eval(`(async () => {
    const t0 = performance.now();
    const tile = document.querySelector('.tile[data-index="${i}"]'); tile.click();
    const large = document.getElementById('large');
    for (let n = 0; n < 200; n++) { if (large.src.includes('/image/') && large.complete) break; await new Promise((r) => setTimeout(r, 25)); }
    const ok = large.src.includes('/image/') && large.naturalWidth > 0;
    const g = (id) => document.getElementById(id).textContent;
    const filled = g('author').length > 0 && g('time').length > 0 && g('name').length > 0 && g('size').includes('\\u00d7') && g('chat').length > 0;
    document.getElementById('close').click();
    return { ok, filled, ms: Math.round(performance.now() - t0), id: window.explorer.items[${i}].id };
  })()`);
  originals += r.ok; details += r.filled; slowest = Math.max(slowest, r.ms);
  if (!r.ok) failed.push(r.id);
}
console.log(`large view: ${originals} of ${total} originals loaded, details filled in for ${details}, slowest ${slowest} ms` + (failed.length ? `, FAILED ids: ${failed.join(", ")}` : ""));

await page.eval("(() => { const q = document.getElementById('query'); q.focus(); q.select(); })()");
await page.type("a screenshot", 60);
await page.waitFor("window.explorer.query === 'a screenshot'", 5000, "results");
await sleep(100);
console.log("a query:", JSON.stringify(await page.eval("({ results: window.explorer.total, onPage: window.explorer.items.length, distinct: new Set(window.explorer.items.map((i) => i.id)).size, drawnMsAfterLastKey: Math.round(window.explorer.timing.sinceKey), serverMs: window.explorer.timing.server })")));
console.log(problems.length ? `${problems.length} console problems: ` + [...new Set(problems)].slice(0, 5).join(" | ") : "no console errors or warnings");
page.close();
