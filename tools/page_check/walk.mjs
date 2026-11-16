// Walk through the page the way a person would. For the DEMO library only, because it takes
// screenshots: the timeline, typing a query, the large view, marking, scrolling for more.
// usage: node walk.mjs <app url> <output folder> [width] [height] [scale]
import { waitForBrowser, newPage, sleep } from "./cdp.mjs";

const [url, out, width = "1500", height = "950", scale = "1"] = process.argv.slice(2);
await waitForBrowser(9333);
const page = await newPage(9333);
const problems = [];
page.on((m) => {
  if (m.method === "Runtime.exceptionThrown") problems.push("exception: " + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
  if (m.method === "Runtime.consoleAPICalled" && ["error", "warning"].includes(m.params.type)) problems.push(`console.${m.params.type}: ` + m.params.args.map((a) => a.value ?? a.description).join(" "));
  if (m.method === "Log.entryAdded" && ["error", "warning"].includes(m.params.entry.level)) problems.push(`log.${m.params.entry.level}: ${m.params.entry.text} ${m.params.entry.url || ""}`);
});
await page.send("Log.enable");
await page.send("Emulation.setDeviceMetricsOverride", { width: +width, height: +height, deviceScaleFactor: +scale, mobile: false });
await page.send("Page.navigate", { url });
await page.waitFor("document.querySelectorAll('.tile img.loaded').length >= 8", 15000, "thumbnails");
await page.waitFor("window.explorer && window.explorer.model === 'ready'", 30000, "the model");
await sleep(300);

const grid = () => page.eval(`(() => {
  const tiles = [...document.querySelectorAll('.tile')];
  const rows = new Map();
  for (const t of tiles) { const r = t.getBoundingClientRect(); const k = Math.round(r.top + scrollY); rows.set(k, (rows.get(k) || 0) + 1); }
  const heights = [...new Set(tiles.slice(0, 40).map((t) => Math.round(t.getBoundingClientRect().height)))];
  const visible = tiles.filter((t) => { const r = t.getBoundingClientRect(); return r.bottom > 70 && r.top < innerHeight; }).length;
  return { tiles: tiles.length, visible, perRow: [...rows.values()].slice(0, 6).join(","), rowHeights: heights.slice(0, 6).join(","), status: document.getElementById('status').textContent };
})()`);
const names = (n) => page.eval(`window.explorer.items.slice(0, ${n}).map((i) => i.name.split(' ').pop().replace(/\\.[a-z]+$/, '')).join(', ')`);

console.log("timeline:", JSON.stringify(await grid()));
await page.screenshot(`${out}/1-timeline.png`);

// Type a query like a person and measure from the last key to the new results being drawn.
async function typeQuery(text) {
  await page.eval("(() => { const q = document.getElementById('query'); q.focus(); q.select(); })()");
  const before = await page.eval("window.explorer.request");
  if (await page.eval("document.getElementById('query').value !== ''")) {
    await page.key("Backspace", "Backspace", 8);
    await page.waitFor(`window.explorer.query === ''`, 5000, "the timeline after clearing");
  }
  await page.type(text, 60);
  await page.waitFor(`window.explorer.query === ${JSON.stringify(text)} && window.explorer.timing && window.explorer.request > ${before}`, 5000, `results for ${text}`);
  await sleep(60);
  const t = await page.eval("window.explorer.timing");
  return { query: text, serverMs: t.server, sinceLastKeyMs: Math.round(t.sinceKey), top: await names(5) };
}

const timings = [];
for (const q of ["damage meter", "character creation screen", "guild group photo after a raid kill", "Jin'rokh the Breaker", "fishing", "a mount flying over a city at night"]) {
  const r = await typeQuery(q);
  timings.push(r.sinceLastKeyMs);
  console.log(`typed ${JSON.stringify(r.query)}: results drawn ${r.sinceLastKeyMs} ms after the last key (server ${r.serverMs} ms) -> ${r.top}`);
  if (q === "damage meter") { await sleep(500); console.log("search:", JSON.stringify(await grid())); await page.screenshot(`${out}/2-search.png`); }
}
console.log(`last key to results: ${Math.min(...timings)}-${Math.max(...timings)} ms over ${timings.length} queries`);

// A superseded query must never be shown: type, and keep typing before the pause is over.
await page.eval("(() => { const q = document.getElementById('query'); q.focus(); q.select(); })()");
await page.key("Backspace", "Backspace", 8);
await page.type("raid", 60);
await sleep(120);
await page.type(" boss kill", 60);
await page.waitFor("window.explorer.query === 'raid boss kill'", 5000, "the final query");
console.log("after typing 'raid' then ' boss kill' without pausing: on screen is", JSON.stringify(await page.eval("window.explorer.query")), "->", await names(3));

// The large view.
await page.clickSelector(".tile");
await page.waitFor("!document.getElementById('viewer').hidden", 3000, "the viewer");
await page.waitFor("document.getElementById('large').src.includes('/image/')", 8000, "the original image");
await sleep(300);
const details = () => page.eval(`(() => { const g = (id) => document.getElementById(id); const L = g('large').getBoundingClientRect();
  return { rank: g('rank').hidden ? null : g('rank').textContent, author: g('author').textContent, time: g('time').textContent, text: g('text').hidden ? null : g('text').textContent,
           name: g('name').textContent, size: g('size').textContent, chat: g('chat').textContent, openChat: g('open-chat').hidden ? null : g('open-chat').getAttribute('href').slice(0, 60) + '...',
           mark: g('mark').hidden ? null : g('mark').textContent, shown: Math.round(L.width) + 'x' + Math.round(L.height), natural: g('large').naturalWidth + 'x' + g('large').naturalHeight }; })()`);
console.log("viewer:", JSON.stringify(await details()));
await page.screenshot(`${out}/3-viewer.png`);
await page.key("ArrowRight", "ArrowRight", 39);
await sleep(400);
console.log("after right arrow:", JSON.stringify(await page.eval("({ open: window.explorer.open, rank: document.getElementById('rank').textContent, name: document.getElementById('name').textContent })")));
await page.clickSelector("#mark");
await page.waitFor("document.getElementById('mark').classList.contains('done')", 3000, "the mark to be saved");
console.log("mark button now reads:", await page.eval("document.getElementById('mark').textContent"));
await page.key("Escape", "Escape", 27);
await sleep(150);
console.log("after Esc: viewer hidden", await page.eval("document.getElementById('viewer').hidden"), "| focus back on tile", await page.eval("document.activeElement.dataset.index"));

// Back to the timeline, and scroll: more must load until every image is there.
await page.clickSelector("#clear");
await page.waitFor("window.explorer.query === '' && window.explorer.items.length > 0", 5000, "the timeline");
let loaded = 0;
for (let i = 0; i < 60; i++) {
  await page.eval("window.scrollTo(0, document.documentElement.scrollHeight)");
  await sleep(150);
  loaded = await page.eval("window.explorer.items.length");
  if (loaded >= (await page.eval("window.explorer.total"))) break;
}
console.log(`after scrolling to the end: ${loaded} of ${await page.eval("window.explorer.total")} images in the page, ${await page.eval("document.querySelectorAll('.month').length")} month headings, last: ${await page.eval("[...document.querySelectorAll('.month')].pop().textContent")}`);
await sleep(500);
await page.screenshot(`${out}/4-end-of-timeline.png`);
console.log(problems.length ? "PROBLEMS:\n" + [...new Set(problems)].join("\n") : "no console errors or warnings");
page.close();
