"use strict";

// Discord Image Explorer: one page, plain JavaScript, no build step.
// The server does the ranking. This file shows one page of results at a time, asks for the
// next when the end comes near, and opens an image large when it is clicked.

const PAGE_SIZE = 60;
const TYPING_PAUSE_MS = 250;  // a search starts this long after the last keystroke
const DEV = new URLSearchParams(location.search).get("dev") === "1";  // shows the mark button and timings

const byId = (id) => document.getElementById(id);
const el = {
  bar: document.querySelector(".bar"), query: byId("query"), clear: byId("clear"), status: byId("status"),
  side: byId("sidebar"), chats: byId("chats"), fold: byId("fold"), where: byId("where"), allMark: byId("all-mark"),
  results: byId("results"), more: byId("more"), empty: byId("empty"),
  viewer: byId("viewer"), stage: byId("stage"), large: byId("large"),
  close: byId("close"), previous: byId("previous"), next: byId("next"),
  rank: byId("rank"), author: byId("author"), time: byId("time"), text: byId("text"),
  name: byId("name"), size: byId("size"), chat: byId("chat"), openChat: byId("open-chat"), mark: byId("mark"),
};

const state = {
  query: "",          // the query whose results are on screen; "" is the timeline
  chat: "",           // the chat the results are narrowed to; "" is every chat. Lasts until the app is closed
  chats: [],          // the library's chats that hold images, the most recently active first
  items: [],          // the images loaded so far, in the order shown
  seen: new Set(),    // their ids
  total: 0,           // how many results the server has for this query
  request: 0,         // counts searches, so that an answer to an older one can be dropped
  abort: null,        // cancels the search in flight
  loadingMore: false,
  model: "loading",   // loading | ready | failed
  modelError: "",
  waiting: null,      // a query typed before the model was ready; it runs when the model is
  typedAt: 0,         // when the last key was pressed
  timing: null,       // { server, sinceKey } in ms, for the newest results
  open: -1,           // index of the image in the large view, or -1
  marked: new Set(),  // "query\nid" pairs already sent to the search log
  grid: null,         // the row container that new tiles go into
  month: null,        // the month that container belongs to (timeline only)
};
if (DEV) window.explorer = state;

const monthFormat = new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric" });
const timeFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

// ------------------------------------------------------------------ talking to the server

async function getPage(query, offset, signal) {
  const address = `/api/images?q=${encodeURIComponent(query)}&offset=${offset}&limit=${PAGE_SIZE}&chat=${state.chat}`;
  const response = await fetch(address, { signal });
  if (response.status === 202 || response.status === 503) return null;  // the model is loading, or failed to
  if (!response.ok) throw new Error(`the app answered ${response.status}`);
  return response.json();
}

async function search(query) {
  const request = ++state.request;
  const typedAt = state.typedAt;  // 0 when this search was not started by typing
  state.typedAt = 0;
  if (state.abort) state.abort.abort();
  state.abort = new AbortController();
  let page;
  try {
    page = await getPage(query, 0, state.abort.signal);
  } catch (error) {
    if (error.name !== "AbortError") showStatus("Could not reach the app. Is it still running?");
    return;
  }
  if (request !== state.request) return;  // a newer search has started since; drop this answer
  if (page === null) {
    state.waiting = query;
    showStatus();
    return;
  }
  state.waiting = null;
  state.query = query;
  state.total = page.total;
  state.items = [];
  state.seen = new Set();
  state.grid = state.month = null;
  if (state.open >= 0) closeViewer();
  el.results.replaceChildren();
  append(page.images);
  el.empty.hidden = !(query === "" && page.total === 0);
  window.scrollTo(0, 0);
  requestAnimationFrame(() => {  // the frame in which the new results are drawn
    state.timing = { server: page.ms, sinceKey: typedAt ? performance.now() - typedAt : null };
    showStatus();
    watchForMore();
  });
}

async function loadMore() {
  if (state.loadingMore || state.items.length >= state.total) return;
  state.loadingMore = true;
  const request = state.request;
  try {
    const page = await getPage(state.query, state.items.length);
    if (request === state.request && page) {
      const before = state.items.length;
      state.total = page.total;
      append(page.images);
      if (state.items.length === before) state.total = before;  // nothing new came: stop asking
      if (state.open >= 0) showArrows();
    }
  } catch (error) {
    showStatus("Could not load more images.");
  } finally {
    state.loadingMore = false;
  }
  if (request === state.request) watchForMore();
}

// The search model takes a few seconds to load after the app starts. The timeline works
// meanwhile; a query typed in that time is held and runs as soon as the model is ready.
async function watchModel() {
  for (;;) {
    try {
      const status = await (await fetch("/api/status")).json();
      state.model = status.model;
      state.modelError = status.error || "";
    } catch (error) {
      state.model = "loading";
    }
    if (state.model === "ready" && state.waiting !== null) search(state.waiting);
    else showStatus();
    if (state.model !== "loading") return;
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
}

function showStatus(problem) {
  let text = problem || "";
  let title = "";
  if (!text && state.waiting !== null) {
    if (state.model === "failed") {
      problem = text = "Search is unavailable. Run the index command, then restart.";
      title = state.modelError;
    } else {
      text = "Getting search ready…";
    }
  }
  if (!text) {
    text = `${state.total.toLocaleString()} ${state.total === 1 ? "image" : "images"}`;
    if (DEV && state.timing) {
      // From the last keystroke to the results being drawn, and the server's share of that.
      const server = `server ${Math.round(state.timing.server)} ms`;
      text += state.timing.sinceKey === null ? ` · ${server}`
        : ` · shown in ${Math.round(state.timing.sinceKey)} ms (${server})`;
    } else if (state.query) {
      text += ", best match first";
    }
  }
  el.status.textContent = text;
  el.status.title = title;
  el.status.classList.toggle("problem", Boolean(problem));
}

// ------------------------------------------------------------------ the grid

function append(images) {
  for (const item of images) {
    if (state.seen.has(item.id)) continue;
    state.seen.add(item.id);
    if (state.query === "") {
      // The timeline is grouped by month, in the viewer's own time zone.
      const date = new Date(item.time);
      const month = date.getFullYear() * 12 + date.getMonth();
      if (month !== state.month) {
        state.month = month;
        const heading = document.createElement("h2");
        heading.className = "month";
        heading.textContent = monthFormat.format(date);
        state.grid = newGrid();
        const section = document.createElement("section");
        section.append(heading, state.grid);
        el.results.append(section);
      }
    } else if (!state.grid) {
      state.grid = newGrid();
      el.results.append(state.grid);
    }
    state.grid.append(tile(item, state.items.length));
    state.items.push(item);
  }
}

function newGrid() {
  const grid = document.createElement("div");
  grid.className = "grid";
  return grid;
}

function tile(item, index) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "tile";
  button.dataset.index = index;
  // The stored size gives the tile its shape before the thumbnail arrives, so nothing jumps.
  // A tile is never wider than 3:1 or taller than 1:2. An image beyond that, such as a
  // cropped strip of chat or a long phone screenshot, is shown whole inside its tile
  // instead of being cropped to fill it.
  const ratio = item.width / item.height;
  const shown = Math.min(3, Math.max(0.5, ratio));
  button.style.setProperty("--ratio", shown.toFixed(4));
  if (shown !== ratio) button.classList.add("whole");
  button.setAttribute("aria-label", `Image from ${item.author}, ${timeFormat.format(new Date(item.time))}`);
  const image = document.createElement("img");
  image.alt = "";
  image.loading = "lazy";
  image.decoding = "async";
  image.draggable = false;
  image.src = item.thumb;
  button.append(image);
  if (item.animated) {
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = "GIF";
    button.append(badge);
  }
  return button;
}

const nearEnd = new IntersectionObserver(
  (entries) => { if (entries.some((entry) => entry.isIntersecting)) loadMore(); },
  { rootMargin: "1500px 0px" });

// Observing again makes the observer report once more, which loads the next page if the
// end is still close after the last one arrived.
function watchForMore() {
  nearEnd.unobserve(el.more);
  nearEnd.observe(el.more);
}

// ------------------------------------------------------------------ the large view

function openViewer(index) {
  const item = state.items[index];
  if (!item) return;
  state.open = index;
  el.viewer.hidden = false;
  document.body.classList.add("viewing");

  // The thumbnail is already here, so it shows at once; the original replaces it on arrival.
  el.large.style.maxWidth = `${item.width}px`;
  el.large.style.maxHeight = `${item.height}px`;
  el.large.src = item.thumb;
  const original = new Image();
  original.addEventListener("load", () => {
    if (state.items[state.open] === item) el.large.src = original.src;
  });
  original.src = `/image/${item.id}`;

  el.rank.hidden = state.query === "";
  el.rank.textContent = `Result ${(index + 1).toLocaleString()} of ${state.total.toLocaleString()}`;
  el.author.textContent = item.author;
  el.time.textContent = timeFormat.format(new Date(item.time));
  el.time.dateTime = item.time;
  el.text.textContent = item.text;
  el.text.hidden = item.text === "";
  el.name.textContent = item.name;
  el.size.textContent = `${item.width} × ${item.height}`;
  el.chat.textContent = item.chat;
  el.openChat.hidden = !item.chat_url;
  if (item.chat_url) el.openChat.href = item.chat_url;
  el.mark.hidden = !(DEV && state.query !== "");
  showMark(item);
  showArrows();
  if (index >= state.items.length - 5) loadMore();
}

function showArrows() {
  el.previous.disabled = state.open <= 0;
  el.next.disabled = state.open >= state.items.length - 1;
}

function showMark(item) {
  const done = state.marked.has(`${state.query}\n${item.id}`);
  el.mark.textContent = done ? "Saved to the search log" : "This is the one I wanted";
  el.mark.classList.toggle("done", done);
}

function closeViewer() {
  const index = state.open;
  state.open = -1;
  el.viewer.hidden = true;
  document.body.classList.remove("viewing");
  el.large.removeAttribute("src");
  const tileShown = el.results.querySelector(`.tile[data-index="${index}"]`);
  if (tileShown) {
    tileShown.scrollIntoView({ block: "nearest" });
    tileShown.focus({ preventScroll: true });
  }
}

function step(by) {
  const index = state.open + by;
  if (index >= 0 && index < state.items.length) openViewer(index);
}

async function mark() {
  const item = state.items[state.open];
  const key = `${state.query}\n${item.id}`;
  if (state.marked.has(key)) return;
  const response = await fetch("/api/mark", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    // The id stays a string: it is a 64-bit number, which JavaScript would round.
    body: JSON.stringify({ query: state.query, image_id: item.id, rank: state.open + 1 }),
  });
  if (response.ok) state.marked.add(key);
  if (state.items[state.open] === item) showMark(item);
}

// ------------------------------------------------------------------ wiring

let typingTimer = 0;

function searchNow() {
  clearTimeout(typingTimer);
  search(el.query.value.trim());
}

el.query.addEventListener("input", () => {
  state.typedAt = performance.now();
  el.clear.hidden = el.query.value === "";
  clearTimeout(typingTimer);
  // An emptied box goes back to the timeline at once; there is nothing to wait for.
  typingTimer = setTimeout(searchNow, el.query.value.trim() === "" ? 0 : TYPING_PAUSE_MS);
});

// ------------------------------------------------------------------ the sidebar

// The sidebar lists the library's chats, the most recently active first, with "All chats"
// above them once there is more than one. Choosing a row narrows the timeline and the search
// to that chat. Folded, it shows each chat's mark only, and the bar still names the chat.
async function loadChats() {
  try {
    state.chats = (await (await fetch("/api/chats")).json()).chats;
  } catch (error) {
    return;  // the sidebar is a convenience; the page works without it
  }
  const rows = state.chats.map((chat) => chatRow(chat));
  if (state.chats.length > 1) rows.unshift(chatRow(null));
  el.chats.replaceChildren(...rows);
  el.side.hidden = el.where.hidden = state.chats.length === 0;
  showChosenChat();
  foldSidebar();
}

// What a row and the bar say about a chat. `null` is every chat together.
function describeChat(chat) {
  const images = (count) => `${count.toLocaleString()} ${count === 1 ? "image" : "images"}`;
  if (!chat) {
    const total = state.chats.reduce((sum, each) => sum + each.images, 0);
    return { name: "All chats", detail: `${state.chats.length} chats`, images: images(total) };
  }
  return { name: chat.server ? `# ${chat.channel}` : chat.channel, detail: chat.server || "", images: images(chat.images) };
}

function chatRow(chat) {
  const said = describeChat(chat);
  const mark = document.createElement("span");
  mark.className = "avatar";
  if (chat) {
    // The initial of the server, or of the chat itself, on a colour worked out from the id.
    const letter = [...(chat.server || chat.channel)].find((each) => /[\p{L}\p{N}]/u.test(each));
    mark.textContent = letter ? letter.toUpperCase() : "#";
    // A server's channels share its colour. Multiplying by 137 puts ids that are close
    // together far apart on the colour wheel.
    const mixed = [...(chat.server || chat.id)].reduce((sum, each) => (sum * 31 + each.codePointAt(0)) % 3600, 7);
    mark.style.setProperty("--hue", (mixed * 137) % 360);
    mark.classList.toggle("server", Boolean(chat.server));
  } else {
    mark.classList.add("all");
    mark.append(el.allMark.content.cloneNode(true));
  }
  const line = (className, text) => Object.assign(document.createElement("span"), { className, textContent: text });
  const lines = line("lines", "");
  lines.append(line("name", said.name), line("detail", [said.detail, said.images].filter(Boolean).join(" · ")));
  const button = document.createElement("button");
  button.type = "button";
  button.className = "chat";
  button.dataset.chat = chat ? chat.id : "";
  button.title = [said.name, said.detail].filter(Boolean).join(" · ");  // read when the sidebar is folded
  button.append(mark, lines);
  const row = document.createElement("li");
  row.append(button);
  return row;
}

// The chat the results are narrowed to. A library of one chat is always showing that chat.
function chosenChat() {
  return state.chats.length === 1 ? state.chats[0] : state.chats.find((chat) => chat.id === state.chat) || null;
}

function showChosenChat() {
  const chosen = chosenChat();
  for (const button of el.chats.querySelectorAll(".chat")) {
    button.setAttribute("aria-current", String(button.dataset.chat === (chosen ? chosen.id : "")));
  }
  const said = describeChat(chosen);
  el.where.querySelector(".name").textContent = said.name;
  el.where.querySelector(".detail").textContent = said.detail;
  document.title = chosen ? `${said.name} - Discord Image Explorer` : "Discord Image Explorer";
}

// Open by default once there is more than one chat to choose from. The button's last use
// outlasts that default for as long as the web engine keeps what the page stores.
function foldSidebar(choice) {
  try {
    if (choice) localStorage.setItem("sidebar", choice);
    else choice = localStorage.getItem("sidebar");
  } catch (error) { /* storage is off: the default applies */ }
  const folded = choice ? choice === "folded" : state.chats.length < 2 || window.innerWidth < 900;
  const shown = state.chats.length > 0;
  document.body.classList.toggle("side-open", shown && !folded);
  document.body.classList.toggle("side-folded", shown && folded);
  el.fold.setAttribute("aria-expanded", String(!folded));
  el.fold.title = folded ? "Show chat names" : "Hide chat names";
  el.fold.setAttribute("aria-label", el.fold.title);
}

el.fold.addEventListener("click", () => {
  foldSidebar(document.body.classList.contains("side-folded") ? "open" : "folded");
});

el.chats.addEventListener("click", (event) => {
  const clicked = event.target.closest(".chat");
  if (!clicked || clicked.dataset.chat === state.chat) return;
  state.chat = clicked.dataset.chat;
  showChosenChat();
  searchNow();
});

el.query.addEventListener("keydown", (event) => {
  if (event.key === "Enter") searchNow();
  if (event.key === "Escape" && el.query.value !== "") clearSearch();
});

function clearSearch() {
  el.query.value = "";
  el.clear.hidden = true;
  el.query.focus();
  searchNow();
}
el.clear.addEventListener("click", clearSearch);

el.results.addEventListener("click", (event) => {
  const clicked = event.target.closest(".tile");
  if (clicked) openViewer(Number(clicked.dataset.index));
});
// "load" does not bubble, so it is caught on the way down: one listener fades in every thumbnail.
el.results.addEventListener("load", (event) => event.target.classList.add("loaded"), true);

el.close.addEventListener("click", closeViewer);
el.previous.addEventListener("click", () => step(-1));
el.next.addEventListener("click", () => step(1));
el.stage.addEventListener("click", (event) => { if (event.target === el.stage) closeViewer(); });
el.mark.addEventListener("click", mark);

el.openChat.addEventListener("click", (event) => {
  // Inside the app, the chat opens in a second window of the app. In a browser tab the
  // link is left alone and opens a new tab.
  const api = window.pywebview && window.pywebview.api;
  const item = state.items[state.open];
  if (api && api.open_chat && item) {
    event.preventDefault();
    api.open_chat(item.chat_url, item.chat);
  }
});

document.addEventListener("keydown", (event) => {
  if (state.open >= 0) {
    if (event.key === "Escape") closeViewer();
    if (event.key === "ArrowLeft") step(-1);
    if (event.key === "ArrowRight") step(1);
  } else if (event.key === "/" && document.activeElement !== el.query) {
    event.preventDefault();
    el.query.focus();
    el.query.select();
  }
});

window.addEventListener("scroll", () => el.bar.classList.toggle("scrolled", window.scrollY > 0), { passive: true });

(async function start() {
  const asked = (new URLSearchParams(location.search).get("q") || "").trim();
  await search("");  // the timeline needs no model, so it is on screen first
  watchModel();
  loadChats();
  if (asked) {
    el.query.value = asked;
    el.clear.hidden = false;
    search(asked);
  }
})();
