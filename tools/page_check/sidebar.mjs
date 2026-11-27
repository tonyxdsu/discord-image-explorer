// The sidebar, on a demo library of several chats: it lists the chats, narrows the timeline and
// a search to one, goes back to all, and folds. It takes screenshots, so run it on the demo only.
// usage: node sidebar.mjs <app url> <folder for screenshots> [width] [height] [scale]
import { waitForBrowser, newPage, sleep } from "./cdp.mjs";

const [base, shots, width = "1500", height = "950", scale = "1.5"] = process.argv.slice(2);
await waitForBrowser(9333);
const page = await newPage(9333);
const problems = [];
page.on((m) => {
  if (m.method === "Runtime.exceptionThrown") problems.push("exception: " + (m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
});
await page.send("Emulation.setDeviceMetricsOverride", { width: +width, height: +height, deviceScaleFactor: +scale, mobile: false });
await page.send("Page.navigate", { url: base + "/?dev=1" });
await page.waitFor("window.explorer && window.explorer.items.length > 0", 15000, "the timeline");
await page.waitFor("document.querySelectorAll('#chats .chat').length > 0", 5000, "the sidebar");
await page.eval("localStorage.removeItem('sidebar')");
const rows = await page.eval(`[...document.querySelectorAll('#chats .chat')].map((b) => ({ id: b.dataset.chat,
  name: b.querySelector('.name').textContent, detail: b.querySelector('.detail').textContent, mark: b.querySelector('.avatar').textContent }))`);
const look = () => page.eval(`({ open: document.body.classList.contains('side-open'), folded: document.body.classList.contains('side-folded'),
  width: Math.round(document.getElementById('sidebar').getBoundingClientRect().width), gridLeft: Math.round(document.getElementById('results').getBoundingClientRect().left),
  chosen: [...document.querySelectorAll('#chats .chat[aria-current=true]')].map((b) => b.querySelector('.name').textContent).join('|'),
  where: document.getElementById('where').textContent, title: document.title })`);
console.log("rows:", JSON.stringify(rows.map((r) => `${r.mark}|${r.name}|${r.detail}`)));
console.log("at the start:", JSON.stringify(await look()));
const all = await page.eval("window.explorer.total");
await sleep(400);
await page.screenshot(`${shots}/sidebar-1-all-chats.png`);

const choose = async (id) => {
  await page.clickSelector(`#chats .chat[data-chat="${id}"]`);
  await page.waitFor(`window.explorer.chat === ${JSON.stringify(id)} && window.explorer.items.length > 0`, 5000, "the narrowed results");
  await sleep(300);
};
const chats = await page.eval("window.explorer.chats");
let sum = 0;
for (const chat of chats) {
  await choose(chat.id);
  const seen = await page.eval(`({ total: window.explorer.total, loaded: window.explorer.items.length, inChat: window.explorer.items.filter((i) => i.chat === ${JSON.stringify(chat.name)}).length })`);
  sum += seen.total;
  if (seen.loaded !== seen.inChat || seen.total !== chat.images) problems.push(`chat ${chat.id}: ${JSON.stringify(seen)} against ${chat.images} listed`);
  console.log(`  ${chat.name}: ${seen.total} images, ${seen.inChat} of the ${seen.loaded} loaded are from this chat`);
}
console.log(`the chats add up to the whole library: ${sum} of ${all}`);
console.log("one chat chosen:", JSON.stringify(await look()));
await page.screenshot(`${shots}/sidebar-2-one-chat.png`);

await page.waitFor("window.explorer.model === 'ready'", 40000, "the model");
await page.eval("(() => { const q = document.getElementById('query'); q.focus(); q.select(); })()");
await page.type("a boss fight", 60);
await page.waitFor("window.explorer.query === 'a boss fight'", 5000, "the narrowed search");
await sleep(400);
const last = chats[chats.length - 1];
console.log("a search inside the last chat:", JSON.stringify(await page.eval(`({ total: window.explorer.total, loaded: window.explorer.items.length,
  inChat: window.explorer.items.filter((i) => i.chat === ${JSON.stringify(last.name)}).length, status: document.getElementById('status').textContent })`)));
await page.screenshot(`${shots}/sidebar-3-search-in-chat.png`);

await page.clickSelector("#fold");
await sleep(300);
console.log("folded:", JSON.stringify(await look()));
await page.screenshot(`${shots}/sidebar-4-folded.png`);
if (chats.length > 1) {
  await choose("");
  console.log("back to all chats, same search:", await page.eval("window.explorer.total"), "results;", JSON.stringify(await look()));
}
await page.clickSelector("#fold");
await sleep(200);
console.log("opened again:", JSON.stringify(await look()));
console.log(problems.length ? "PROBLEMS:\n" + [...new Set(problems)].join("\n") : "no problems");
page.close();
