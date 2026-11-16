// "Open in chat", checked by numbers only, so that it is safe on a private export:
// no screenshot, no text and no address is ever printed.
// usage: node chatcheck.mjs <app url> [how many images to try]
import { waitForBrowser, newPage, sleep } from "./cdp.mjs";

const [base, count = "3"] = process.argv.slice(2);
const scrub = (s) => String(s).replace(/https?:\/\/[^\s'"]+/g, "<address>").replace(/[A-Za-z]:\\[^\s'"]+/g, "<path>").slice(0, 160);
await waitForBrowser(9333);
const listing = await (await fetch(`${base}/api/images?limit=200`)).json();
const withChat = listing.images.filter((i) => i.chat_url);
console.log(`${listing.total} images, ${withChat.length} of the first ${listing.images.length} have an "Open in chat" link`);
const picks = [withChat[0], withChat[Math.floor(withChat.length / 2)], withChat[withChat.length - 1]].slice(0, +count);

for (const item of picks) {
  const page = await newPage(9333);
  const problems = [];
  page.on((m) => {
    if (m.method === "Runtime.exceptionThrown") problems.push("exception: " + scrub(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text));
    if (m.method === "Log.entryAdded" && ["error", "warning"].includes(m.params.entry.level)) problems.push(`${m.params.entry.source}/${m.params.entry.level}: ${scrub(m.params.entry.text)}`);
  });
  await page.send("Log.enable");
  await page.send("Emulation.setDeviceMetricsOverride", { width: 1100, height: 900, deviceScaleFactor: 1, mobile: false });
  const started = Date.now();
  await page.send("Page.navigate", { url: base + item.chat_url });
  await page.waitFor("document.readyState === 'complete'", 60000);
  const loadMs = Date.now() - started;
  await sleep(1200);
  const facts = await page.eval(`(() => {
    const target = document.getElementById(location.hash.slice(1));
    const rect = target ? target.getBoundingClientRect() : null;
    const images = [...document.images];
    const near = images.filter((i) => { const r = i.getBoundingClientRect(); return r.bottom > -200 && r.top < innerHeight + 200; });
    return {
      origin: window.origin,
      messages: document.querySelectorAll('[id^="chatlog__message-container-"]').length,
      targetFound: Boolean(target),
      targetTop: rect ? Math.round(rect.top) : null,
      targetInView: rect ? rect.top >= -5 && rect.top < innerHeight : false,
      scrolled: Math.round(scrollY), pageHeight: document.documentElement.scrollHeight,
      imagesOnPage: images.length, imagesNearView: near.length,
      brokenNearView: near.filter((i) => i.complete && i.naturalWidth === 0).length,
      targetHasImage: target ? target.querySelectorAll('img').length : 0,
      targetImageLoaded: target ? [...target.querySelectorAll('img')].filter((i) => i.complete && i.naturalWidth > 0).length : 0,
      fonts: document.fonts.size, fontErrors: [...document.fonts].filter((f) => f.status === 'error').length, fontsLoaded: [...document.fonts].filter((f) => f.status === 'loaded').length,
      stylesheets: document.styleSheets.length, scripts: document.scripts.length,
      background: getComputedStyle(document.body).backgroundColor,
    };
  })()`);
  let canReadLibrary;
  try {
    canReadLibrary = await page.eval(`fetch(${JSON.stringify(base + "/api/images?limit=1")}).then((r) => r.json()).then((d) => 'YES, it read ' + d.total + ' images').catch((e) => 'no: ' + e.name)`);
  } catch (e) { canReadLibrary = "no: " + scrub(e.message); }
  console.log(JSON.stringify({ loadMs, ...facts, exportPageCanReadLibraryApi: canReadLibrary }));
  console.log(problems.length ? `  ${problems.length} console problems: ` + [...new Set(problems)].slice(0, 6).join(" | ") : "  no console errors or warnings");
  page.close();
}
