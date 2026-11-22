// The chat filter, on a demo library of several chats: it lists the chats, narrows the timeline
// and a search to one, and goes back to all. It takes screenshots, so run it on the demo only.
// usage: node chat_filter.mjs <app url> <folder for screenshots>
import { waitForBrowser, newPage, sleep } from "./cdp.mjs";

const [base, shots] = process.argv.slice(2);
await waitForBrowser(9333);
const page = await newPage(9333);
await page.send("Emulation.setDeviceMetricsOverride", { width: 1500, height: 950, deviceScaleFactor: 1.5, mobile: false });
await page.send("Page.navigate", { url: base + "/?dev=1" });
await page.waitFor("window.explorer && window.explorer.items.length > 0", 15000, "the timeline");
await page.waitFor("document.getElementById('chats').options.length > 1", 5000, "the chat filter");
const options = await page.eval("[...document.getElementById('chats').options].map((o) => ({ value: o.value, text: o.textContent }))");
console.log("filter shown:", !(await page.eval("document.getElementById('chats').hidden")), "options:", JSON.stringify(options.map((o) => o.text)));
const all = await page.eval("window.explorer.total");
await page.screenshot(`${shots}/filter-1-all-chats.png`);

const choose = async (value) => {
  await page.eval(`(() => { const s = document.getElementById('chats'); s.value = ${JSON.stringify(value)}; s.dispatchEvent(new Event('change')); })()`);
  await page.waitFor(`window.explorer.chat === ${JSON.stringify(value)} && window.explorer.items.length > 0`, 5000, "the narrowed results");
  await sleep(300);
};
let sum = 0, problems = 0;
for (const option of options.slice(1)) {
  await choose(option.value);
  const name = option.text.replace(/ \([\d,.\s]+\)$/, "");
  const seen = await page.eval(`({ total: window.explorer.total, loaded: window.explorer.items.length, inChat: window.explorer.items.filter((i) => i.chat === ${JSON.stringify(name)}).length })`);
  sum += seen.total;
  problems += seen.loaded !== seen.inChat || !option.text.endsWith(`(${seen.total.toLocaleString()})`);
  console.log(`  ${option.text}: ${seen.total} images, ${seen.inChat} of the ${seen.loaded} loaded are from this chat`);
}
console.log(`the chats add up to the whole library: ${sum} of ${all}` + (problems ? `  (${problems} PROBLEMS)` : ""));
await page.screenshot(`${shots}/filter-2-one-chat.png`);

await page.waitFor("window.explorer.model === 'ready'", 40000, "the model");
await page.eval("(() => { const q = document.getElementById('query'); q.focus(); q.select(); })()");
await page.type("a boss fight", 60);
await page.waitFor("window.explorer.query === 'a boss fight'", 5000, "the narrowed search");
await sleep(400);
const last = options[options.length - 1];
const narrowed = await page.eval(`({ total: window.explorer.total, inChat: window.explorer.items.filter((i) => i.chat === ${JSON.stringify(last.text.replace(/ \([\d,.\s]+\)$/, ""))}).length, loaded: window.explorer.items.length, status: document.getElementById('status').textContent })`);
console.log("a search inside the last chat:", JSON.stringify(narrowed));
await page.screenshot(`${shots}/filter-3-search-in-chat.png`);
await choose("");
console.log("back to all chats, same search:", await page.eval("window.explorer.total"), "results");
page.close();
