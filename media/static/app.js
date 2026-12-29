"use strict";
// The PS5 browser sends the D-pad as arrow keys, Cross as Enter, Circle as browser back,
// and L1, R1, L2, R2 as F5, F6, F7, F8 (key codes 116-119).
const KEY = { L1: 116, R1: 117, L2: 118, R2: 119 };
const $ = (id) => document.getElementById(id);
const view = $("view"), menu = $("menu"), video = $("video"), player = $("player");
const SECTIONS = [["", "Hem"], ["movies", "Filmer"], ["shows", "Serier"], ["music", "Musik"], ["photos", "Bilder"],
  ["search", "Sök"], ["settings", "Inställningar"]];
const SKIP_SERIES_END = 0.94;
let lib = { items: [], progress: {}, ready: false }, byId = new Map();
const lastFocus = {};
let route = null, observer = null;

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (key.startsWith("data-")) node.setAttribute(key, value); else node[key] = value;
  }
  children.forEach((c) => c !== null && c !== undefined && node.append(c));
  return node;
}

async function api(path, body) {
  const response = await fetch("/api/" + path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Något gick fel");
  return data;
}

let toastTimer;
function toast(message) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 6000);
}

const go = (hash) => { location.hash = hash; };
const sortText = (a, b) => a.localeCompare(b, "sv", { numeric: true });
const byTitle = (a, b) => sortText(a.title, b.title);
const byAdded = (a, b) => b.added - a.added;
const byEpisode = (a, b) => a.season - b.season || a.episode - b.episode || byTitle(a, b);
const watched = (item) => { const p = lib.progress[item.id]; return !!p && p.pos > p.dur * SKIP_SERIES_END; };
const resumeAt = (item) => { const p = lib.progress[item.id]; return p && p.pos > 30 && !watched(item) ? p.pos : 0; };
const code = (item) => "S" + String(item.season).padStart(2, "0") + "E" + String(item.episode).padStart(2, "0");

function clock(seconds) {
  const s = Math.max(0, Math.floor(seconds || 0)), h = Math.floor(s / 3600);
  const mm = String(Math.floor(s / 60) % 60), ss = String(s % 60).padStart(2, "0");
  return h ? h + ":" + mm.padStart(2, "0") + ":" + ss : mm + ":" + ss;
}

function groups(items, key) {
  const map = new Map();
  for (const item of items) {
    const k = key(item);
    if (!map.has(k)) map.set(k, []);
    map.get(k).push(item);
  }
  return map;
}
const showKey = (item) => item.show.toLowerCase();
const ofType = (type) => lib.items.filter((i) => i.type === type);
const shows = () => [...groups(ofType("episode"), showKey)].map(([key, list]) => ({
  key, title: list[0].show, list: list.sort(byEpisode), added: Math.max(...list.map((i) => i.added)),
}));
const albums = (type) => [...groups(ofType(type), (i) => i.folder)].map(([key, list]) => ({
  key, title: list[0].album, list: list.sort(byTitle), added: Math.max(...list.map((i) => i.added)),
}));

// --- Views ---

function picture(id, title) {
  const image = el("img", { alt: "" });
  image.dataset.src = "/thumb/" + id;
  image.onerror = () => image.remove();
  observer.observe(image);
  return el("span", { className: "pic" }, el("span", { className: "letter", textContent: title.charAt(0).toUpperCase() }), image);
}

function card(options) {
  const pic = picture(options.thumb, options.title);
  const p = options.item && lib.progress[options.item.id];
  if (p && watched(options.item)) pic.append(el("span", { className: "seen", textContent: "Sedd" }));
  else if (p) {
    const bar = el("span", { className: "bar" });
    bar.style.width = Math.min(100, 100 * p.pos / p.dur) + "%";
    pic.append(bar);
  }
  return el("button", { className: "card" + (options.square ? " square" : ""), onclick: () => go(options.to), "data-key": options.to },
    pic, el("span", { className: "name", textContent: options.title }),
    el("span", { className: "sub", textContent: options.sub || "\u00a0" }));
}

const videoCard = (item) => card({ item, thumb: item.id, to: "item/" + item.id,
  title: item.type === "episode" ? item.show : item.title,
  sub: item.type === "episode" ? code(item) + " " + item.title : item.year });
const showCard = (show) => card({ thumb: show.list[0].id, title: show.title, to: "show/" + encodeURIComponent(show.key),
  sub: show.list.length + " avsnitt" });
const albumCard = (type) => (album) => card({ square: true, thumb: album.list[0].id, title: album.title,
  to: (type === "music" ? "album/" : "folder/") + encodeURIComponent(album.key),
  sub: album.list.length + (type === "music" ? " låtar" : " bilder") });

function rowOf(title, cards) {
  return cards.length ? [el("h2", { textContent: title }), el("div", { className: "row" }, ...cards)] : [];
}
function gridOf(title, cards, empty) {
  return [el("h1", { textContent: title }), cards.length ? el("div", { className: "grid" }, ...cards)
    : el("p", { className: "dim", textContent: empty })];
}

function continueList() {
  const videos = lib.items.filter((i) => (i.type === "movie" || i.type === "episode"));
  const seen = new Set(), list = [];
  const recent = videos.filter((i) => lib.progress[i.id]).sort((a, b) => lib.progress[b.id].at - lib.progress[a.id].at);
  for (const item of recent) {
    if (item.type === "movie") { if (resumeAt(item)) list.push(item); continue; }
    if (seen.has(showKey(item))) continue;
    seen.add(showKey(item));
    const next = watched(item) ? nextEpisode(item) : item;
    if (next && !watched(next)) list.push(next);
  }
  return list;
}

const nothing = () => lib.ready
  ? el("p", { className: "dim", textContent: "Inga mediefiler hittades. Kontrollera MEDIA_PATH på NAS:en och välj sedan Inställningar → Sök igenom biblioteket." })
  : el("p", { className: "dim", textContent: "Biblioteket läses in …" });

const VIEWS = {
  "": () => {
    const videos = lib.items.filter((i) => i.type === "movie" || i.type === "episode").sort(byAdded);
    const out = [
      ...rowOf("Fortsätt titta", continueList().slice(0, 20).map(videoCard)),
      ...rowOf("Senast tillagt", videos.slice(0, 20).map(videoCard)),
      ...rowOf("Serier", shows().sort(byAdded).slice(0, 20).map(showCard)),
      ...rowOf("Musik", albums("music").sort(byAdded).slice(0, 20).map(albumCard("music"))),
      ...rowOf("Bilder", albums("photo").sort(byAdded).slice(0, 20).map(albumCard("photo"))),
    ];
    return out.length ? out : [el("h1", { textContent: "NAS Media" }), nothing()];
  },
  movies: () => gridOf("Filmer", ofType("movie").sort(byTitle).map(videoCard), "Inga filmer i biblioteket."),
  shows: () => gridOf("Serier", shows().sort(byTitle).map(showCard), "Inga serier hittades. Filnamnen behöver innehålla till exempel S01E02."),
  music: () => gridOf("Musik", albums("music").sort(byTitle).map(albumCard("music")), "Ingen musik i biblioteket."),
  photos: () => gridOf("Bilder", albums("photo").sort(byTitle).map(albumCard("photo")), "Inga bilder i biblioteket."),
  search: () => {
    const results = el("div", {});
    const input = el("input", { type: "text", placeholder: "Titel, serie eller album", "data-key": "search", value: VIEWS.query || "" });
    input.setAttribute("aria-label", "Sök");
    const update = () => {
      VIEWS.query = input.value;
      const q = input.value.trim().toLowerCase();
      const hit = (x) => x.title.toLowerCase().includes(q);
      results.replaceChildren(...(q ? [
        ...rowOf("Filmer", ofType("movie").filter(hit).sort(byTitle).slice(0, 30).map(videoCard)),
        ...rowOf("Serier", shows().filter(hit).slice(0, 30).map(showCard)),
        ...rowOf("Avsnitt", ofType("episode").filter(hit).slice(0, 30).map(videoCard)),
        ...rowOf("Album", albums("music").filter(hit).slice(0, 30).map(albumCard("music"))),
        ...rowOf("Låtar", ofType("music").filter(hit).slice(0, 30).map((i) => card({ square: true, thumb: i.id, title: i.title, sub: i.album, to: "play/" + i.id }))),
        ...rowOf("Bildmappar", albums("photo").filter(hit).slice(0, 30).map(albumCard("photo"))),
      ] : []));
      if (q && !results.childNodes.length) results.append(el("p", { className: "dim", textContent: "Inga träffar." }));
    };
    input.oninput = update;
    update();
    return [el("h1", { textContent: "Sök" }), input, results];
  },
  show: (key) => {
    const show = shows().find((s) => s.key === key);
    if (!show) return missing();
    const out = [el("h1", { textContent: show.title })];
    for (const [season, list] of groups(show.list, (i) => i.season)) {
      out.push(...rowOf(season ? "Säsong " + season : "Specialavsnitt", list.map((item) => card({ item, thumb: item.id,
        title: item.episode + ". " + item.title, sub: code(item), to: "item/" + item.id }))));
    }
    const upcoming = show.list.find((i) => !watched(i));
    if (upcoming) out.initialKey = "item/" + upcoming.id;
    return out;
  },
  album: (key) => {
    const album = albums("music").find((a) => a.key === key);
    if (!album) return missing();
    return [el("h1", { textContent: album.title }), el("div", { className: "list" }, ...album.list.map((item, n) =>
      el("button", { onclick: () => go("play/" + item.id), "data-key": item.id },
        el("span", { className: "num", textContent: n + 1 }), el("span", { className: "what", textContent: item.title }))))];
  },
  folder: (key) => {
    const album = albums("photo").find((a) => a.key === key);
    if (!album) return missing();
    return gridOf(album.title, album.list.map((i) => card({ square: true, thumb: i.id, title: i.title, to: "photo/" + i.id })), "");
  },
  photo: (id) => {
    const item = byId.get(id);
    if (!item) return missing();
    const list = albums("photo").find((a) => a.key === item.folder).list;
    const at = list.indexOf(item);
    const step = (d) => location.replace("#/photo/" + list[(at + d + list.length) % list.length].id);
    const box = el("div", { id: "photo" }, el("img", { src: "/file/" + id, alt: item.title }),
      el("button", { className: "prev", textContent: "Föregående", onclick: () => step(-1) }),
      el("button", { className: "next", textContent: "Nästa", onclick: () => step(1), "data-key": "next" }));
    box.step = step;
    return [box];
  },
  item: (id) => {
    const item = byId.get(id);
    if (!item) return missing();
    const at = resumeAt(item), actions = el("div", { className: "actions" }), meta = el("p", { className: "dim" });
    const start = (from) => () => { playFrom = from; go("play/" + id); };
    if (at) actions.append(el("button", { className: "primary", textContent: "Fortsätt från " + clock(at), onclick: start(at) }));
    actions.append(el("button", { className: at ? "" : "primary", textContent: at ? "Spela från början" : "Spela", onclick: start(0) }));
    if (item.type === "episode") {
      actions.append(el("button", { textContent: "Alla avsnitt", onclick: () => go("show/" + encodeURIComponent(showKey(item))) }));
    }
    const art = el("img", { className: "art", src: "/thumb/" + id, alt: "" });
    art.onerror = () => art.remove();
    const base = item.type === "episode" ? code(item) + " " + item.title : item.year || "";
    meta.textContent = base;
    api("item/" + id).then((d) => {
      meta.textContent = [base, clock(d.duration), d.video, d.subs.length ? d.subs.length + (d.subs.length === 1 ? " undertext" : " undertexter") : null].filter(Boolean).join(" · ");
    }).catch((error) => { meta.textContent = error.message; });
    return [el("div", { className: "detail" }, art, el("div", { className: "info" },
      el("h1", { textContent: item.type === "episode" ? item.show : item.title }), meta, actions))];
  },
  settings: () => {
    const button = (text, action) => {
      const node = el("button", { textContent: text });
      node.onclick = async () => {
        if (node.busy) return;
        node.busy = true;
        node.textContent = "Arbetar …";
        try { toast(await action()); } catch (error) { toast(error.message); }
        node.textContent = text;
        node.busy = false;
      };
      return node;
    };
    const actions = el("div", { className: "actions" }, button("Sök igenom biblioteket", async () => {
      const result = await api("scan", {});
      await load();
      return result.count + " filer i biblioteket";
    }));
    if (lib.ps5) {
      actions.append(button("Lägg NAS Media på PS5:ans hemskärm", async () => (await api("install", {})).confirmed
        ? "NAS Media är installerad på PS5" : "Appen skickades. Kontrollera PS5:ans hemskärm."));
    }
    return [el("h1", { textContent: "Inställningar" }),
      el("p", { className: "dim", textContent: lib.items.length + " filer. Biblioteket läses om var tionde minut." }), actions,
      el("p", { className: "dim", textContent: "Hemskärmsikonen kräver att ELF-laddaren körs på PS5. Installera från dator eller mobil via NAS:ens IP-adress." + (lib.ps5 ? "" : " Ange PS5_HOST i .env för att aktivera knappen.") })];
  },
};
const missing = () => [el("h1", { textContent: "Finns inte längre" }), el("p", { className: "dim", textContent: "Filen har flyttats eller tagits bort." })];

function parse() {
  const [name = "", ...rest] = location.hash.replace(/^#?\/?/, "").split("/");
  let arg = rest.join("/");
  try { arg = decodeURIComponent(arg); } catch (error) { /* Keep the raw text. */ }
  return { name, arg, hash: location.hash.replace(/^#?\/?/, "") };
}

function render() {
  const previous = route;
  route = parse();
  if (previous && previous.name === "play") stopPlayer();
  if (route.name === "play") return play(byId.get(route.arg));
  if (observer) observer.disconnect();
  observer = new IntersectionObserver((entries) => entries.forEach((entry) => {
    if (entry.isIntersecting) { entry.target.src = entry.target.dataset.src; observer.unobserve(entry.target); }
  }), { rootMargin: "400px" });
  const section = { item: byId.get(route.arg) && byId.get(route.arg).type === "episode" ? "shows" : "movies", show: "shows", album: "music", folder: "photos", photo: "photos" }[route.name] || route.name;
  menu.replaceChildren(...SECTIONS.map(([key, title]) => el("button", {
    textContent: title, className: key === section ? "on" : "", onclick: () => go(key), "data-key": "menu-" + key })));
  const nodes = Object.prototype.hasOwnProperty.call(VIEWS, route.name) && typeof VIEWS[route.name] === "function" ? VIEWS[route.name](route.arg) : missing();
  view.replaceChildren(...nodes);
  scrollTo(0, 0);
  const wanted = lastFocus[route.hash] || nodes.initialKey;
  const all = [...document.querySelectorAll("button, input")];
  const target = all.find((n) => wanted && n.dataset.key === wanted) || view.querySelector("button, input") || menu.querySelector(".on") || menu.firstChild;
  focus(target);
}

async function load() {
  lib = await api("library");
  byId = new Map(lib.items.map((i) => [i.id, i]));
}

// --- Focus ---

function focus(node) {
  if (!node) return;
  node.focus({ preventScroll: true });
  if (!menu.contains(node)) node.scrollIntoView({ block: "center", inline: "center" });
}

function move(dx, dy) {
  const scope = $("photo") || document;
  const from = document.activeElement;
  if (!from || !from.matches("button, input")) return focus(view.querySelector("button, input") || menu.firstChild);
  const a = from.getBoundingClientRect(), ax = (a.left + a.right) / 2, ay = (a.top + a.bottom) / 2;
  let best = null, bestScore = Infinity;
  for (const node of scope.querySelectorAll("button, input")) {
    if (node === from || (node.closest("#player"))) continue;
    // The menu is fixed, so it is only reachable upwards from the first row.
    if (menu.contains(node) !== menu.contains(from) && (dx || (dy > 0) !== menu.contains(from))) continue;
    const b = node.getBoundingClientRect();
    if (!b.width) continue;
    const x = (b.left + b.right) / 2 - ax, y = (b.top + b.bottom) / 2 - ay;
    let score;
    if (dx) {
      if (x * dx <= 1 || b.bottom <= a.top + 2 || b.top >= a.bottom - 2) continue;
      score = Math.abs(x);
    } else {
      const toMenu = menu.contains(node);
      if (!toMenu && !menu.contains(from) && y * dy <= a.height / 3) continue;
      score = Math.abs(y) * 5 + Math.abs(x) + (toMenu ? 1e6 : 0) + (toMenu && !node.classList.contains("on") ? 1e5 : 0);
      if (menu.contains(from)) score = b.top * 5 + b.left;
    }
    if (score < bestScore) { best = node; bestScore = score; }
  }
  focus(best);
}

document.addEventListener("focusin", (event) => {
  if (route && event.target.dataset && event.target.dataset.key && !player.contains(event.target)) lastFocus[route.hash] = event.target.dataset.key;
});

document.addEventListener("keydown", (event) => {
  const key = event.keyCode;
  const typing = event.target.tagName === "INPUT";
  if (key === 27 || (key === 8 && !typing)) { event.preventDefault(); if (route.hash) history.back(); return; }
  if (route && route.name === "play") return playerKey(event, key);
  if ($("photo") && (key === 37 || key === 39)) { event.preventDefault(); return $("photo").step(key === 37 ? -1 : 1); }
  const direction = { 37: [-1, 0], 38: [0, -1], 39: [1, 0], 40: [0, 1] }[key];
  if (direction && !(typing && direction[0])) { event.preventDefault(); move(...direction); }
  if (key === KEY.L1 || key === KEY.R1) {
    event.preventDefault();
    const at = SECTIONS.findIndex((s) => s[0] === (menu.querySelector(".on") || { dataset: { key: "menu-" } }).dataset.key.slice(5));
    go(SECTIONS[(at + (key === KEY.R1 ? 1 : -1) + SECTIONS.length) % SECTIONS.length][0]);
  }
});

// --- Player ---

let now = null; // The current playback. Async work compares against it to notice that it is outdated.
let playFrom = null, hideTimer, seekTimer;
const hevc = !!window.MediaSource && MediaSource.isTypeSupported('video/mp4; codecs="hvc1.2.4.L150.B0"');

function siblings(item) {
  if (item.type === "music") return albums("music").find((a) => a.key === item.folder).list;
  if (item.type === "episode") return shows().find((s) => s.key === showKey(item)).list;
  return [item];
}
const neighbour = (item, d) => { const list = siblings(item); return list[list.indexOf(item) + d]; };
const nextEpisode = (item) => neighbour(item, 1);

async function play(item) {
  player.hidden = false;
  if (!item) { notice("Filen finns inte längre. Tryck ○ för att gå tillbaka."); return; }
  const music = item.type === "music";
  const start = music ? 0 : playFrom !== null ? playFrom : resumeAt(item);
  playFrom = null;
  const state = now = { item, music, level: 0, audio: 0, sub: -1, cues: [], offset: 0, session: "", duration: 0, details: null, target: null, saved: 0, retried: false };
  $("cover").hidden = !music;
  if (music) {
    $("coverart").hidden = false;
    $("coverart").onerror = () => { $("coverart").hidden = true; };
    $("coverart").src = "/thumb/" + item.id;
    $("covertitle").textContent = item.title;
  }
  $("nowplaying").textContent = item.type === "episode" ? item.show + " · " + code(item) + " " + item.title : music ? item.album : item.title;
  $("subs").textContent = "";
  notice("");
  $("spinner").hidden = false;
  drawButtons();
  wake();
  try {
    const details = await api("item/" + item.id);
    if (now !== state) return;
    state.details = details;
    state.duration = details.duration;
    const lang = localStorage.getItem("audio"), sub = localStorage.getItem("subs");
    state.audio = Math.max(0, details.audio.findIndex((a) => a.lang === lang));
    if (sub) selectSubs(details.subs.findIndex((s) => s.lang === sub), false);
    drawButtons();
    await open(start);
  } catch (error) {
    if (now === state) fail(error.message);
  }
}

async function open(position) {
  const state = now, ticket = state.ticket = {};
  detach();
  state.target = position;
  $("spinner").hidden = false;
  const source = await api("play", { id: state.item.id, position, audio: state.audio, level: state.level, hevc, session: state.session });
  if (now !== state || state.ticket !== ticket) {
    if (source.session) api("stop", { session: source.session }).catch(() => {});
    return;
  }
  state.session = source.session || "";
  state.offset = source.offset;
  state.mode = source.mode;
  if (source.mode !== "direct" && window.Hls && Hls.isSupported()) {
    const hls = state.hls = new Hls({ startPosition: 0, maxBufferLength: 40, maxMaxBufferLength: 60, backBufferLength: 60 });
    hls.on(Hls.Events.ERROR, (_, data) => { if (data.fatal && now === state && state.hls === hls) recover(data.type === Hls.ErrorTypes.NETWORK_ERROR); });
    hls.loadSource(source.url);
    hls.attachMedia(video);
  } else {
    video.src = source.url;
    if (source.mode === "direct" && position > 0) {
      video.addEventListener("loadedmetadata", () => { if (now === state) video.currentTime = position; }, { once: true });
    }
  }
  start();
}

function start() {
  const state = now;
  notice("");
  const promise = video.play();
  if (promise) promise.catch((error) => {
    if (now === state && error.name === "NotAllowedError") { $("spinner").hidden = true; notice("Tryck ✕ för att spela"); }
  });
}

function detach() {
  if (now && now.hls) { now.hls.destroy(); now.hls = null; }
  video.removeAttribute("src");
  video.load();
}

// A failed file is retried first as copied video in HLS, then fully converted.
function recover(network) {
  const at = position();
  if (network && !now.retried) now.retried = true;
  else if (now.level < 2) now.level = now.mode === "remux" ? 2 : now.level + 1;
  else return fail("Filen kunde inte spelas.");
  const state = now;
  open(at).catch((error) => { if (now === state) fail(error.message); });
}

function fail(message) {
  detach();
  $("spinner").hidden = true;
  notice(message + " Tryck ○ för att gå tillbaka.");
  wake();
}

function notice(message) {
  $("notice").textContent = message;
  $("notice").hidden = !message;
}

const position = () => !now ? 0 : now.target !== null ? now.target : now.offset + video.currentTime;

function seek(to) {
  if (!now || !now.duration || !now.details) return;
  now.target = Math.max(0, Math.min(now.duration - 2, to));
  wake();
  tick();
  clearTimeout(seekTimer);
  seekTimer = setTimeout(() => {
    const state = now;
    if (!state || state.target === null) return;
    const local = state.target - state.offset;
    let ready = state.mode === "direct";
    for (let n = 0; n < video.buffered.length; n++) ready = ready || (local >= video.buffered.start(n) && local < video.buffered.end(n) - 1);
    if (ready) { video.currentTime = local; return; }
    open(state.target).catch((error) => { if (now === state) fail(error.message); });
  }, 450);
}

function save(force) {
  const state = now;
  if (!state || state.music && !force && !state.session || !state.duration) return;
  const at = position();
  if (!force && Date.now() - state.saved < 10000) return;
  state.saved = Date.now();
  // Music sends no position, only a sign that the conversion is still in use.
  const body = { session: state.session };
  if (!state.music && at > 0) {
    Object.assign(body, { id: state.item.id, position: at, duration: state.duration });
    lib.progress[state.item.id] = { pos: at, dur: state.duration, at: Date.now() / 1000 };
  }
  return api("progress", body).catch(() => {});
}

function stopPlayer() {
  clearTimeout(seekTimer);
  clearTimeout(hideTimer);
  if (now) {
    if (now.target === null) save(true);
    if (now.session) api("stop", { session: now.session }).catch(() => {});
    detach();
  }
  now = null;
  player.hidden = true;
}

function skip(d) {
  const other = now && neighbour(now.item, d);
  if (!other) return false;
  playFrom = d > 0 && !now.music ? resumeAt(other) : 0;
  location.replace("#/play/" + other.id);
  return true;
}

function selectSubs(index, remember = true) {
  const state = now;
  state.sub = index;
  state.cues = [];
  $("subs").textContent = "";
  if (remember) localStorage.setItem("subs", index < 0 ? "" : state.details.subs[index].lang);
  drawButtons();
  if (index < 0) return;
  api("subs/" + state.item.id + "/" + index).then((cues) => {
    if (now === state && state.sub === index) state.cues = cues;
  }).catch((error) => { if (now === state) toast("Undertext: " + error.message); });
}

function selectAudio(index) {
  now.audio = index;
  localStorage.setItem("audio", now.details.audio[index].lang);
  drawButtons();
  const state = now;
  open(position()).catch((error) => { if (now === state) fail(error.message); });
}

function toggle() {
  if (video.paused) start(); else video.pause();
  wake();
}

function drawButtons() {
  const box = $("buttons");
  const focused = box.contains(document.activeElement) ? document.activeElement.dataset.key : "toggle";
  const button = (key, text, action) => el("button", { textContent: text, onclick: () => { action(); wake(); }, "data-key": key });
  const list = [button("toggle", video.paused ? "Spela" : "Pausa", toggle)];
  if (neighbour(now.item, -1)) list.push(button("prev", "Föregående", () => skip(-1)));
  if (neighbour(now.item, 1)) list.push(button("next", "Nästa", () => skip(1)));
  const d = now.details;
  if (d && d.audio.length > 1) list.push(button("audio", "Ljud: " + d.audio[now.audio].label, () => selectAudio((now.audio + 1) % d.audio.length)));
  if (d && d.subs.length) {
    list.push(button("subs", "Undertext: " + (now.sub < 0 ? "Av" : d.subs[now.sub].label),
      () => selectSubs(now.sub + 1 >= d.subs.length ? -1 : now.sub + 1)));
  }
  box.replaceChildren(...list);
  (list.find((b) => b.dataset.key === focused) || list[0]).focus({ preventScroll: true });
}

function wake() {
  player.classList.add("active");
  clearTimeout(hideTimer);
  if (now && !now.music) hideTimer = setTimeout(() => {
    if (video.paused || !now) return;
    player.classList.remove("active", "choosing");
    now.menu = false;
  }, 4000);
}

function tick() {
  if (!now) return;
  const at = position();
  $("fill").style.width = (now.duration ? Math.min(100, 100 * at / now.duration) : 0) + "%";
  $("now").textContent = clock(at);
  $("left").textContent = "−" + clock(now.duration - at);
  const text = now.cues.filter((c) => c[0] <= at && at < c[1]).map((c) => c[2]).join("\n");
  if ($("subs").textContent !== text) $("subs").textContent = text;
}

function playerKey(event, key) {
  if (!now) return;
  const active = player.classList.contains("active"), buttons = [...$("buttons").children];
  const at = buttons.indexOf(document.activeElement);
  const step = { 37: -1, 39: 1 }[key];
  if (step) {
    event.preventDefault();
    // Left and right seek until Down moves into the button row.
    if (active && now.menu) { const next = buttons[at + step]; if (next) focusButton(next); wake(); } else seek(position() + (step < 0 ? -10 : 30));
  } else if (key === 40 || key === 38) {
    event.preventDefault();
    now.menu = key === 40;
    player.classList.toggle("choosing", now.menu);
    wake();
    // Hidden buttons lose focus, so restore it once the controls are visible.
    if (!now.menu || at < 0) focusButton(buttons[0]);
  } else if (key === 13 || key === 32) {
    event.preventDefault();
    if (event.repeat) return;
    if (active && now.menu && at >= 0) buttons[at].click(); else toggle();
  } else if (key === KEY.L1 || key === KEY.R1) {
    event.preventDefault();
    seek(position() + (key === KEY.L1 ? -300 : 300));
  } else if (key === KEY.L2 || key === KEY.R2) {
    event.preventDefault();
    if (!event.repeat) skip(key === KEY.L2 ? -1 : 1);
  }
}
function focusButton(node) { node.focus({ preventScroll: true }); node.scrollIntoView({ block: "nearest", inline: "nearest" }); }

video.addEventListener("timeupdate", () => { if (now && now.target === null) { tick(); save(false); } });
video.addEventListener("playing", () => {
  if (!now) return;
  now.target = null;
  now.retried = false;
  $("spinner").hidden = true;
  drawButtons();
});
video.addEventListener("seeked", () => { if (now && !video.seeking && video.readyState > 1) { now.target = null; tick(); } });
video.addEventListener("waiting", () => { if (now) $("spinner").hidden = false; });
video.addEventListener("canplay", () => { $("spinner").hidden = true; });
video.addEventListener("pause", () => { if (now) { drawButtons(); wake(); if (now.target === null && video.currentTime) save(true); } });
video.addEventListener("error", () => { if (now && !now.hls && video.getAttribute("src")) recover(false); });
video.addEventListener("ended", () => {
  if (!now) return;
  if (!now.music) { now.target = now.duration; save(true); }
  if (!skip(1)) history.back();
});
video.addEventListener("click", toggle);
player.addEventListener("mousemove", wake);
$("track").addEventListener("click", (event) => {
  const box = $("track").getBoundingClientRect();
  seek(now.duration * (event.clientX - box.left) / box.width);
});
// Keeps the conversion alive while paused.
setInterval(() => { if (now && now.session && video.paused) api("progress", { session: now.session }).catch(() => {}); }, 30000);
addEventListener("pagehide", () => {
  if (now && now.session) navigator.sendBeacon("/api/stop", new Blob([JSON.stringify({ session: now.session })], { type: "application/json" }));
});

addEventListener("hashchange", render);
(async () => {
  for (;;) {
    try {
      await load();
      render();
      if (lib.ready) return;
    } catch (error) {
      if (!view.childNodes.length) view.append(el("h1", { textContent: "NAS Media" }), el("p", { className: "dim", textContent: "Servern svarar inte. Försöker igen …" }));
    }
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
})();
