"use strict";

/* Everything drawn on the page goes through h(), which sets text and never
   markup, so a player's or a streamer's name cannot become part of the page. */
const TOKEN = document.querySelector("meta[name=otherpov-token]").content;
const root = document.getElementById("app");
const REGIONS = [["eu", "Europe"], ["na", "North America"], ["ap", "Asia Pacific"], ["kr", "Korea"], ["latam", "Latin America"], ["br", "Brazil"]];
const QUEUES = [["competitive", "Competitive"], ["unrated", "Unrated"], ["premier", "Premier"], ["any", "All modes"]];
const LEAD = 8;

const S = {
  status: null, view: "", accounts: [], key: "", groups: [], pick: "", tab: "best",
  round: null, now: null, ticket: "", job: null, trouble: null, loaded: false, player: null,
};

function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "style") Object.assign(el.style, v);
    else if (k === "value" || k === "checked" || k === "disabled") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(3)) if (kid !== null && kid !== undefined && kid !== false) el.append(kid);
  return el;
}

async function call(path, body) {
  const opts = { headers: { "X-OtherPOV": TOKEN } };
  if (body) { opts.method = "POST"; opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
  let resp, data;
  try { resp = await fetch(path, opts); data = await resp.json(); }
  catch { throw Object.assign(new Error("OtherPOV has stopped. Close it and open it again."), { kind: "dead" }); }
  if (!resp.ok) throw Object.assign(new Error(data.error || "Something went wrong."), { kind: data.kind || "" });
  return data;
}

let toastTimer;
function toast(text) {
  document.querySelector(".toast")?.remove();
  const el = h("div", { class: "toast", role: "status" }, text);
  document.body.append(el);
  clearTimeout(toastTimer); toastTimer = setTimeout(() => el.remove(), 3200);
}

const rno = n => n + 1;
const clock = s => {
  s = Math.max(0, Math.round(s));
  const p = n => String(n).padStart(2, "0");
  return `${Math.floor(s / 3600)}:${p(Math.floor(s % 3600 / 60))}:${p(s % 60)}`;
};
const stamp = s => { s = Math.max(0, Math.round(s)); return `${Math.floor(s / 3600)}h${Math.floor(s % 3600 / 60)}m${s % 60}s`; };
const day = t => {
  const d = new Date(t * 1000), midnight = new Date(); midnight.setHours(0, 0, 0, 0);
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const ago = Math.ceil((midnight - d) / 864e5);
  if (ago <= 0) return "Today " + time;
  if (ago === 1) return "Yesterday " + time;
  return d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" }) + " " + time;
};
const outcome = g => g.won === true ? "won" : g.won === false ? "lost" : "";
const plural = (n, one, many) => `${n} ${n === 1 ? one : many || one + "s"}`;

/* ---------------------------------------------------------------- setup */

function field(o) {
  const input = o.options
    ? h("select", { id: o.id }, o.options.map(([v, t]) => h("option", { value: v }, t)))
    : h("input", { id: o.id, type: o.secret ? "password" : "text", placeholder: o.placeholder, autocomplete: "off", spellcheck: "false" });
  if (o.value) input.value = o.value;
  const bad = h("div", { class: "bad", role: "alert", hidden: true });
  const el = h("div", { class: "field" }, h("label", { for: o.id }, o.label), input, bad, o.hint && h("div", { class: "hint" }, o.hint));
  el.input = input;
  el.wrong = text => { bad.textContent = text || ""; bad.hidden = !text; el.classList.toggle("wrong", !!text); };
  input.addEventListener("input", () => el.wrong(""));
  return el;
}

function keyFields(st) {
  const kept = "Saved. Leave blank to keep it.";
  const f = {
    henrik_key: field({ id: "henrik_key", label: "HenrikDev key", secret: true, placeholder: st.saved.henrik_key ? kept : "HDEV-…",
      hint: ["Free. Get a Basic key from the ", h("a", { href: "https://api.henrikdev.xyz/dashboard/", target: "_blank", rel: "noopener" }, "HenrikDev dashboard"), "."] }),
    twitch_id: field({ id: "twitch_id", label: "Twitch Client ID", value: st.twitch_id,
      hint: ["Register an app in the ", h("a", { href: "https://dev.twitch.tv/console/apps", target: "_blank", rel: "noopener" }, "Twitch console"), " with the redirect URL http://localhost."] }),
    twitch_secret: field({ id: "twitch_secret", label: "Twitch Client Secret", secret: true, placeholder: st.saved.twitch_secret ? kept : "", hint: "In the same place, under Manage, then New Secret." }),
  };
  return f;
}
function serverFields(st) {
  return {
    server_url: field({ id: "server_url", label: "Server address", placeholder: "192.168.1.50:8765", value: st.server_url }),
    server_password: field({ id: "server_password", label: "Password", secret: true, placeholder: st.saved.server_password ? "Saved. Leave blank to keep it." : "", hint: "The one set on the server. On a plain http address it's sent unencrypted, so only use it on your home network." }),
  };
}
const read = fields => Object.fromEntries(Object.entries(fields).map(([k, f]) => [k, f.input.value.trim()]));

async function checkAndSave(kind, fields, extra, msg, button) {
  Object.values(fields).forEach(f => f.wrong(""));
  const label = button.textContent;
  button.disabled = true; button.textContent = "Checking…"; msg.className = "msg"; msg.textContent = "";
  try {
    const values = { ...read(fields), ...extra() };
    const got = await call("/app/test/" + kind, values);
    const bad = kind === "server" ? [got] : [got.henrik, got.twitch];
    let clean = true;
    for (const b of bad) if (!b.ok) { clean = false; (fields[b.field] || { wrong: t => { msg.className = "msg bad"; msg.textContent = t; } }).wrong(b.message); }
    if (!clean) return false;
    const save = { mode: kind, ...values };
    if (kind === "pc") {
      const region = REGIONS.some(r => r[0] === got.henrik.region) ? got.henrik.region : values.region;
      const rest = S.status.settings.accounts.filter(a => a.riot_id.toLowerCase() !== values.riot_id.toLowerCase());
      save.accounts = [{ riot_id: values.riot_id, region }, ...rest];
      delete save.riot_id; delete save.region;
    }
    S.status = await call("/app/settings", save);
    return true;
  } catch (e) { msg.className = "msg bad"; msg.textContent = e.message; return false; }
  finally { button.disabled = false; button.textContent = label; }
}

function setup(step) {
  const st = S.status.settings;
  const page = (...kids) => root.replaceChildren(h("main", { class: "setup" }, h("div", {}, kids)));
  const mark = h("img", { class: "mark", src: "/ui/icon.png", alt: "" });
  if (!step) {
    page(mark, h("h1", {}, "See your plays from the other side"),
      h("p", { class: "lede" }, "OtherPOV finds the streamers in your Valorant matches and jumps to the moment you met them. Where should it do the looking?"),
      h("div", { class: "choice" },
        h("button", { type: "button", onclick: () => setup("pc") }, h("b", {}, "On this PC"),
          h("span", {}, "Runs here in the background. You add your own keys, and it scans while the app is open.")),
        h("button", { type: "button", onclick: () => setup("server") }, h("b", {}, "On a server"),
          h("span", {}, "Your server does the scanning, even with this PC off. You need its address and password."))));
    return;
  }
  const back = h("button", { class: "link", type: "button", onclick: () => setup() }, "Back");
  const msg = h("p", { class: "msg", role: "status" });
  const go = h("button", { class: "btn main", type: "submit" }, step === "pc" ? "Check and start" : "Connect");
  let fields, form;
  if (step === "pc") {
    const acct = st.accounts[0] || {};
    fields = { riot_id: field({ id: "riot_id", label: "Riot ID", placeholder: "Name#TAG", value: acct.riot_id }), ...keyFields(st) };
    const region = field({ id: "region", label: "Region", options: REGIONS, value: acct.region || "eu" });
    form = [h("div", { class: "pair" }, fields.riot_id, region), fields.henrik_key, fields.twitch_id, fields.twitch_secret];
    fields.region = region;
  } else { fields = serverFields(st); form = Object.values(fields); }
  page(h("h1", {}, step === "pc" ? "Set up scanning on this PC" : "Connect to your server"),
    h("p", { class: "lede" }, step === "pc" ? "Your keys are kept in Windows Credential Manager and only sent to the services they belong to." : "The scanner has to be running there already."),
    h("form", { class: "form", onsubmit: async ev => {
      ev.preventDefault();
      if (await checkAndSave(step, fields, () => ({}), msg, go)) { await enter(); if (step === "pc" && !S.groups.length) scan(); }
    } }, form, h("div", { class: "acts" }, go, back), msg));
  form[0].querySelector("input").focus();
}

/* ------------------------------------------------------------- settings */

function settings() {
  S.view = "settings"; stopPlayer();
  const st = S.status.settings, pc = st.mode === "pc";
  const save = async (body, note) => {
    try { S.status = await call("/app/settings", body); toast(note || "Saved"); return true; }
    catch (e) { toast(e.message); return false; }
  };
  const toggle = (key, title, sub, value) => h("label", { class: "toggle" },
    h("input", { type: "checkbox", checked: value ?? st[key], onchange: ev => save({ [key]: ev.target.checked }) }),
    h("span", {}, title, sub && h("span", {}, sub)));
  const pick = (id, label, options, value, cast = v => v) => {
    const f = field({ id, label, options, value: String(value) });
    f.input.addEventListener("change", () => save({ [id]: cast(f.input.value) }));
    return f;
  };
  const section = (title, ...body) => h("section", {}, h("h2", {}, title), h("div", { class: "body" }, body));

  const other = pc ? "server" : "pc";
  const msg = h("p", { class: "msg", role: "status" });
  const fields = pc ? keyFields(st) : serverFields(st);
  const check = h("button", { class: "btn", type: "button", onclick: async () => {
    const acct = st.accounts[0] || {};
    if (await checkAndSave(st.mode, fields, () => pc ? { riot_id: acct.riot_id, region: acct.region } : {}, msg, check)) {
      msg.className = "msg good"; msg.textContent = "Working. Saved.";
      Object.entries(fields).forEach(([k, f]) => { if (f.input.type === "password") f.input.value = ""; });
    }
  } }, "Check and save");

  const accts = pc && (() => {
    const id = field({ id: "new_id", label: "Add an account", placeholder: "Name#TAG" });
    const region = field({ id: "new_region", label: "Region", options: REGIONS, value: st.accounts[0]?.region });
    const change = async accounts => { if (await save({ accounts })) settings(); };
    return [
      h("div", {}, st.accounts.map((a, i) => h("div", { class: "acct" }, a.riot_id, h("span", {}, a.region.toUpperCase()),
        st.accounts.length > 1 && h("button", { class: "link", type: "button", "aria-label": "Remove " + a.riot_id, onclick: () => change(st.accounts.filter((_, n) => n !== i)) }, "Remove")))),
      h("div", { class: "pair" }, id, region),
      h("button", { class: "btn", type: "button", onclick: () => change([...st.accounts, { riot_id: id.input.value, region: region.input.value }]) }, "Add account"),
    ];
  })();

  shell(h("div", { class: "settings" },
    h("header", {}, h("h1", {}, "Settings"), h("button", { class: "btn", type: "button", onclick: enter }, "Done")),
    section("Scanner", h("p", {}, pc ? "Scanning runs on this PC while OtherPOV is open." : `Scanning runs on ${st.server_url}.`),
      h("button", { class: "btn", type: "button", onclick: () => setup(other) }, pc ? "Use a server instead" : "Use this PC instead")),
    pc && section("Accounts", accts),
    section(pc ? "Keys" : "Connection", Object.values(fields), check, msg),
    section("Scanning",
      h("div", { class: "pair" }, pick("queue", "Matches to check", QUEUES, st.queue),
        pick("days", "Look back", [[3, "3 days"], [7, "7 days"], [14, "14 days"]], st.days, Number)),
      pc && pick("every_hours", "Scan automatically", [[0, "Never"], [3, "Every 3 hours"], [6, "Every 6 hours"], [12, "Every 12 hours"], [24, "Once a day"]], st.every_hours, Number),
      !pc && h("p", {}, "The server decides when to scan on its own. These apply when you press Scan now."),
      pc && toggle("pause_in_game", "Wait while Valorant is open", "Automatic scans start after you close the game."),
      pc && toggle("light_cpu", "Go easy on the processor", "Uses up to 2 cores. Scans take longer.")),
    section("App",
      S.status.can_autostart && toggle("autostart", "Start with Windows", "Opens in the tray.", S.status.autostart),
      toggle("keep_in_tray", "Keep running when I close the window", "Quit from the tray icon instead."),
      pc && toggle("notify", "Tell me when clips are found", "A Windows notification after an automatic scan.")),
    section("About", h("p", {}, `OtherPOV ${S.status.version}. Built on clipsvalorant by Omer Khawar, used under the MIT licence.`),
      h("p", {}, "OtherPOV isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Clips belong to the streamers who made them."),
      h("details", { ontoggle: async ev => {
        const box = ev.target; if (!box.open || box.dataset.done) return; box.dataset.done = "1";
        for (const l of await call("/app/licences")) box.append(h("h3", {}, l.name), h("pre", {}, l.text));
      } }, h("summary", {}, "Licences")))));
}

/* ----------------------------------------------------------------- main */

function shell(content) {
  const st = S.status.settings;
  const list = S.groups.map(g => h("button", { class: "match " + outcome(g), type: "button", "aria-current": String(S.view === "main" && g.id === S.pick), onclick: () => choose(g.id) },
    h("i"), h("b", {}, g.map), h("b", { class: "sc" }, g.score),
    h("span", {}, g.channel_name), h("span", { class: "n" }, g.verdict === "confirmed" ? plural(g.playable, "highlight") : "Not certain")));
  const names = known();
  root.replaceChildren(h("div", { class: "shell" },
    h("aside", { class: "side" },
      h("div", { class: "brand" }, h("img", { src: "/ui/icon.png", alt: "" }), "OtherPOV",
        h("button", { class: "btn", type: "button", onclick: settings }, "Settings")),
      h("div", { class: "who" },
        names.length > 0 && h("select", { "aria-label": "Account", onchange: ev => { S.key = ev.target.value; S.pick = ""; loadClips(); } },
          names.map(a => h("option", { value: a.key, selected: a.key === S.key }, a.riot_id))),
        st.mode === "server" && (() => {
          const box = h("input", { type: "text", placeholder: "Scan a Riot ID, Name#TAG", "aria-label": "Riot ID to scan", id: "scan_id" });
          return h("form", { onsubmit: ev => { ev.preventDefault(); scan(box.value); } }, box);
        })(),
        h("div", { class: "scan", id: "scan" })),
      h("div", { class: "listhead" }, h("span", {}, "Streams found"), h("span", {}, S.groups.length || "")),
      h("nav", { class: "list", "aria-label": "Streams found" }, list)),
    h("main", { class: "stage", id: "stage" },
      S.trouble && h("div", { class: "bar", role: "alert" }, S.trouble.message,
        S.trouble.kind === "password"
          ? h("button", { class: "btn", type: "button", onclick: settings }, "Open Settings")
          : h("button", { class: "btn", type: "button", onclick: enter }, "Try again")),
      content)));
  drawScan();
}

/* The accounts to offer: the ones set up here, plus any the scanner already
   has matches for. */
function known() {
  const out = S.accounts.map(a => ({ key: a.key, riot_id: a.riot_id, region: "" }));
  if (S.status.settings.mode === "pc") for (const a of S.status.settings.accounts) {
    const have = out.find(o => o.riot_id.toLowerCase() === a.riot_id.toLowerCase());
    if (have) { have.region = a.region; have.mine = true; } else out.push({ key: "new:" + a.riot_id, riot_id: a.riot_id, region: a.region, mine: true });
  }
  return S.status.settings.mode === "pc" ? out.filter(o => o.mine) : out;
}

async function enter() {
  S.view = "main";
  try {
    S.status = await call("/app/status");
    if (!S.status.settings.ready) { setup(); return; }
    const st = await call("/api/state");
    S.trouble = null; S.accounts = st.accounts || [];
    S.busyNow = (st.queue && st.queue.running) || [];
    const names = known();
    if (!names.some(a => a.key === S.key)) S.key = names[0]?.key || "";
    await loadClips();
  } catch (e) {
    if (e.kind === "setup") { setup(); return; }
    S.trouble = e; S.loaded = true; main();
  }
}

async function loadClips() {
  S.view = "main"; S.round = null; S.now = null;
  try {
    const got = S.key && !S.key.startsWith("new:") ? await call("/api/clips?key=" + encodeURIComponent(S.key)) : { groups: [] };
    S.groups = (got.groups || []).slice().sort((a, b) => b.started - a.started);
    S.summary = got.summary || {}; S.trouble = null;
  } catch (e) { S.trouble = e; }
  S.loaded = true;
  if (!S.groups.some(g => g.id === S.pick)) S.pick = S.groups[0]?.id || "";
  main();
}

function choose(id) { S.pick = id; S.round = null; S.now = null; main(); }

function main() {
  S.view = "main"; stopPlayer();
  const g = S.groups.find(x => x.id === S.pick);
  if (!g) { shell(empty()); return; }
  const rel = g.same_team ? "your team" : "the enemy team";
  const me = g.me || {};
  shell([
    h("div", { class: "top" },
      h("div", {}, h("h1", {}, g.map), h("p", {}, `${g.channel_name} on ${rel} · ${g.mode} · ${day(g.started)}`)),
      h("div", { class: "res " + outcome(g) }, h("b", {}, g.score), h("span", {}, g.won === true ? "Won" : g.won === false ? "Lost" : ""),
        me.kills !== undefined && ` · ${me.kills}/${me.deaths}/${me.assists}`)),
    h("div", { class: "watch" },
      h("div", { class: "screen" }, h("div", { class: "player", id: "player" }), h("div", { class: "under", id: "under" })),
      h("div", { class: "plays" }, h("div", {},
        h("div", { class: "tabs" }, [["best", "Highlights"], ["all", "Everything"]].map(([k, t]) =>
          h("button", { type: "button", "aria-pressed": String(S.tab === k), onclick: ev => {
            S.tab = k; ev.target.parentNode.childNodes.forEach(b => b.setAttribute("aria-pressed", String(b === ev.target))); drawPlays(g);
          } }, t))),
        h("div", { class: "plist", id: "plays" })))),
    h("div", { class: "rounds", id: "rounds" }),
    h("div", { class: "lower" },
      h("div", {}, h("h2", {}, "Scoreboard"), board(g)),
      h("div", {}, h("h2", {}, "Where it happened", h("span", { id: "maplabel" })), map(g))),
    h("p", { class: "why" }, g.verdict === "confirmed" ? "Confirmed as your match. " : "Probably your match, but not confirmed. ",
      (g.reasons || []).map(t => t[0].toUpperCase() + t.slice(1) + ".").join(" "), g.timing === "measured" ? "" : " Times are estimated and can be a few seconds out."),
  ]);
  drawPlays(g); drawRounds(g); paintMap(g); mount(g);
}

function empty() {
  if (!S.loaded) return h("div", { class: "empty" });
  if (S.trouble) return h("div", { class: "empty" }, h("h1", {}, "Can't load your clips"), h("p", {}, "They're still saved where the scanner is. They'll show here once it answers."));
  if (S.job && ["queued", "running"].includes(S.job.state)) return h("div", { class: "empty" }, h("h1", {}, "Looking for streamers in your matches"),
    h("p", {}, "The first scan is the slowest, because it has to check every match. You can close the window and it'll carry on."), h("div", { class: "log", id: "log" }));
  const looked = S.summary && S.summary.matches;
  return h("div", { class: "empty" }, h("h1", {}, looked ? "No streams found yet" : "Ready for the first scan"),
    h("p", {}, looked ? `${plural(looked, "match", "matches")} checked. Nobody in them was found streaming, or their stream has been deleted.`
      : "Scan your recent matches to find the ones a streamer was in."),
    known().length > 0 && h("button", { class: "btn main", type: "button", onclick: () => scan() }, "Scan now"));
}

const tell = (label, sub) => h("div", {}, h("b", {}, label), " ", sub);
function plays(g) {
  if (S.tab === "best") return g.clips.map(c => ({ key: "c" + c.offset + c.label, label: c.label, sub: "Round " + rno(c.round), off: c.offset, ok: c.playable, why: c.why_not, round: c.round, cls: "" }));
  const out = [];
  for (const r of g.rounds) {
    const row = r.kills.map(k => ({ at: k.at, label: k.victim || "Kill", sub: k.weapon || "Kill", off: k.offset, ok: k.playable, why: k.why_not, cls: "" }));
    if (r.died !== null && r.died !== undefined) {
      const ok = r.died >= 0 && (!g.vod_duration || r.died <= g.vod_duration);
      const by = (g.positions || []).find(p => p.kind === "death" && p.round === r.round);
      row.push({ at: r.died, label: "You died", sub: by && by.killer ? "To " + by.killer : "Death", off: Math.max(0, r.died - LEAD), ok, why: "outside the stream", cls: "death" });
    }
    row.sort((a, b) => a.at - b.at).forEach((p, i) => out.push({ ...p, round: r.round, key: "r" + r.round + "." + i, head: i === 0 }));
  }
  return out;
}
function drawPlays(g) {
  const box = document.getElementById("plays"); if (!box) return;
  const items = plays(g).filter(p => S.round === null || p.round === S.round);
  if (!items.length) {
    box.replaceChildren(h("p", { class: "round-h" }, S.round !== null ? `Nothing ${S.tab === "best" ? "highlighted" : "of yours"} in round ${rno(S.round)}.` : "No highlights in this match. Your kills and deaths are under Everything."));
    return;
  }
  box.replaceChildren(...items.flatMap(p => [
    p.head && h("div", { class: "round-h" }, "Round " + rno(p.round)),
    h("button", { class: "play " + p.cls, type: "button", disabled: !p.ok, title: p.ok ? null : p.why, "data-key": p.key, "aria-current": String(S.now?.key === p.key), onclick: () => play(p) },
      h("b", {}, p.label), h("span", {}, p.sub), h("span", { class: "t" }, p.ok ? clock(p.off) : "Not in stream"))].filter(Boolean)));
}

function drawRounds(g) {
  const box = document.getElementById("rounds");
  box.replaceChildren(...g.rounds.map(r => h("button", {
    class: "rnd " + (r.winner ? (r.won ? "won" : "lost") : ""), type: "button", "aria-pressed": String(S.round === r.round),
    title: `Round ${rno(r.round)}${r.result ? ", " + r.result : ""}${r.playable ? "" : ", not in the stream"}`,
    "aria-label": `Round ${rno(r.round)}, ${r.winner ? (r.won ? "won" : "lost") : "result unknown"}, ${plural(r.kills.length, "kill")}`,
    onclick: () => {
      S.round = S.round === r.round ? null : r.round;
      drawRounds(g); drawPlays(g); paintMap(g);
      if (S.round !== null && r.playable) play({ key: "round" + r.round, label: "Round " + rno(r.round), sub: "From the start", off: r.offset });
    },
  }, String(rno(r.round)), h("u", {}, r.kills.slice(0, 5).map(() => h("s"))), h("i"))));
}

function board(g) {
  const mine = (g.me || {}).team, rows = (g.scoreboard || []).slice().sort((a, b) => (a.team === mine ? 0 : 1) - (b.team === mine ? 0 : 1) || b.score - a.score);
  if (!rows.length) return h("p", { class: "why" }, "No scoreboard was stored for this match.");
  let last = rows[0].team;
  return h("table", {}, h("thead", {}, h("tr", {}, ["Player", "K", "D", "A", "Damage", "HS"].map(t => h("th", { scope: "col" }, t)))),
    h("tbody", {}, rows.flatMap(p => {
      const gap = p.team !== last && h("tr", { class: "gap" }, h("td", { colspan: 6 })); last = p.team;
      const face = p.agent_id && h("img", { src: `/api/icon/agent/${encodeURIComponent(p.agent_id)}.png`, alt: "", loading: "lazy", onerror: ev => ev.target.remove() });
      return [gap, h("tr", { class: p.mine ? "me" : "" }, h("td", {}, h("div", { class: "p" }, face, h("span", {}, p.name, " ", h("em", {}, p.agent)))),
        h("td", {}, p.kills), h("td", {}, p.deaths), h("td", {}, p.assists), h("td", {}, p.damage || ""), h("td", {}, p.hs === null ? "" : p.hs + "%"))].filter(Boolean);
    })));
}

function map(g) {
  if (!g.minimap || !(g.positions || []).length) return h("p", { class: "why" }, "No map for this match.");
  return [h("div", { class: "map" }, h("img", { src: `/api/icon/map/${encodeURIComponent(g.map_id)}.png`, alt: g.map + " from above" }),
    g.positions.map(p => {
      const text = `${p.killer || "Someone"} killed ${p.victim || "someone"}${p.weapon ? " with " + p.weapon : ""}, round ${rno(p.round)}`;
      return h("button", { class: "dot " + p.kind, type: "button", "data-round": p.round, title: text, "aria-label": text, tabindex: p.kind === "other" ? -1 : null, disabled: !p.playable,
        style: { left: p.mx * 100 + "%", top: p.my * 100 + "%" }, onclick: () => play({ key: "", label: `${p.killer} killed ${p.victim}`, sub: "Round " + rno(p.round), off: p.offset }) }, h("i"));
    })),
    h("div", { class: "key" }, h("span", { class: "m" }, h("i"), "Your kills"), h("span", { class: "d" }, h("i"), "Your deaths"), h("span", {}, h("i"), "Everyone else"))];
}
function paintMap(g) {
  document.querySelectorAll(".dot").forEach(d => d.classList.toggle("hide", S.round !== null && Number(d.dataset.round) !== S.round));
  const l = document.getElementById("maplabel"); if (l) l.textContent = S.round === null ? "" : "Round " + rno(S.round);
}

/* --------------------------------------------------------------- player */

let twitchReady;
function twitch() {
  twitchReady ||= new Promise((ok, no) => {
    const s = h("script", { src: "https://embed.twitch.tv/embed/v1.js" });
    s.onload = () => window.Twitch?.Player ? ok() : no(); s.onerror = no;
    setTimeout(no, 12000); document.head.append(s);
  }).catch(() => { twitchReady = null; throw new Error("no player"); });
  return twitchReady;
}
function stopPlayer() { S.player = null; }

function mount(g) {
  const first = plays(g).find(p => p.ok) || g.rounds.find(r => r.playable);
  const at = first ? (first.off ?? first.offset) : 0;
  under(g, first && first.label ? first : null);
  twitch().then(() => {
    const host = document.getElementById("player");
    if (!host || S.pick !== g.id || S.view !== "main") return;
    host.replaceChildren();
    const p = new Twitch.Player("player", { video: g.vod_id, time: stamp(S.now ? S.now.off : at), width: "100%", height: "100%", parent: [location.hostname], autoplay: !!S.now });
    S.player = p;
    /* Twitch's own pick for a small player is often a 30 fps one. Ask for the
       source once, on first play, and then leave the viewer's choice alone. */
    let picked = false;
    p.addEventListener(Twitch.Player.PLAYING, () => {
      if (picked) return;
      const qs = p.getQualities() || [], best = qs.find(q => q.group === "chunked") || qs.find(q => /p60/.test(q.group));
      if (best) { picked = true; p.setQuality(best.group); }
    });
  }).catch(() => {
    const host = document.getElementById("player");
    if (host) host.replaceChildren(h("div", { class: "off" }, h("p", {}, "Twitch's player didn't load. Check your connection, or watch it on Twitch."),
      h("button", { class: "btn", type: "button", onclick: () => mount(g) }, "Try again")));
  });
}
function under(g, p) {
  const at = p ? p.off : 0;
  document.getElementById("under").replaceChildren(p ? tell(p.label, p.sub) : h("div", {}, "Pick a moment to watch."),
    h("a", { href: `https://www.twitch.tv/videos/${encodeURIComponent(g.vod_id)}?t=${stamp(at)}`, target: "_blank", rel: "noopener" }, "Open on Twitch"));
}
function play(p) {
  S.now = p;
  const g = S.groups.find(x => x.id === S.pick);
  under(g, p);
  document.querySelectorAll(".play").forEach(b => b.setAttribute("aria-current", String(b.dataset.key === p.key)));
  if (S.player) { S.player.seek(p.off); S.player.play(); }
}

/* ------------------------------------------------------------- scanning */

async function scan(typed) {
  const st = S.status.settings, cur = known().find(a => a.key === S.key);
  const riot_id = (typed || cur?.riot_id || "").trim();
  if (!riot_id) return;
  try {
    const job = await call("/api/search", { riot_id, region: cur?.region || "eu" });
    S.ticket = job.id; S.job = job; S.scanning = riot_id;
    if (!S.groups.length && S.view === "main") main(); else drawScan();
    poll();
  } catch (e) { toast(e.message); }
}
let pollTimer;
async function poll() {
  clearTimeout(pollTimer);
  if (!S.ticket) return;
  try { S.job = await call("/api/job?ticket=" + encodeURIComponent(S.ticket)); }
  catch { pollTimer = setTimeout(poll, 5000); return; }
  if (["queued", "running"].includes(S.job.state)) { drawScan(); pollTimer = setTimeout(poll, 1200); return; }
  const job = S.job; S.ticket = "";
  if (job.state === "error") toast("The scan failed. " + friendly(job.error));
  const before = new Set(S.groups.map(g => g.id));
  S.status = await call("/app/status").catch(() => S.status);
  if (S.view === "main") {
    const fresh = await call("/api/state").catch(() => null);
    if (fresh) S.accounts = fresh.accounts || [];
    const mine = known().find(a => a.riot_id.toLowerCase() === (S.scanning || "").toLowerCase());
    if (mine) S.key = mine.key;
    /* Never pull the player out from under somebody who is watching. */
    if (S.now) {
      const got = await call("/api/clips?key=" + encodeURIComponent(S.key)).catch(() => null);
      const n = got ? got.groups.filter(g => !before.has(g.id)).length : 0;
      S.job = null; drawScan(n ? h("button", { class: "btn wide", type: "button", onclick: loadClips }, `Show ${plural(n, "new stream")}`) : null);
      return;
    }
    S.job = null; await loadClips();
    const n = S.groups.filter(g => !before.has(g.id)).length;
    if (job.state === "done") toast(n ? `Found ${plural(n, "new stream")}` : "Scan finished. Nothing new.");
  }
}
const friendly = t => /401/.test(t) ? "HenrikDev rejected the key. Update it in Settings." : /429/.test(t) ? "Out of requests for now. Try again in a few minutes." : t || "";

function drawScan(extra) {
  const box = document.getElementById("scan"); if (!box) return;
  const j = S.job, busy = j && ["queued", "running"].includes(j.state);
  if (busy) {
    const pct = j.total ? Math.round(j.done / j.total * 100) : 0;
    const text = j.state === "queued" ? "Waiting for another scan to finish" : j.phase === "resolve" && j.total ? `Checking match ${Math.min(j.done + 1, j.total)} of ${j.total}` : "Getting your matches";
    box.replaceChildren(h("div", { class: "state", role: "status" }, text), h("div", { class: "track" + (j.total && j.phase === "resolve" ? "" : " busy") }, h("i", { style: { width: pct + "%" } })),
      h("button", { class: "btn wide", type: "button", onclick: async () => { await call("/api/cancel", { ticket: S.ticket }).catch(e => toast(e.message)); poll(); } }, "Stop"));
    const log = document.getElementById("log");
    if (log) { log.replaceChildren(...(j.lines || []).slice(-60).map(l => h("div", {}, l))); log.scrollTop = log.scrollHeight; }
    return;
  }
  const next = S.status.next_scan, st = S.status.settings;
  let note = "";
  if (st.mode === "pc") note = S.status.waiting_for_game ? "Next scan starts when you close Valorant" : next ? "Next scan " + (next * 1000 < Date.now() + 6e4 ? "in a moment" : day(next).replace("Today ", "at ")) : "Automatic scans are off";
  box.replaceChildren(...[extra, (S.key || st.mode === "pc") && h("button", { class: "btn wide" + (S.groups.length ? "" : " main"), type: "button", disabled: !S.key || !!S.trouble, onclick: () => scan() }, "Scan now"),
    note && h("div", { class: "state" }, note)].filter(Boolean));
}

/* Automatic scans finish without this page having asked for them. */
setInterval(async () => {
  if (S.view !== "main" || S.ticket || !S.status?.settings.ready) return;
  try {
    S.status = await call("/app/status");
    const st = await call("/api/state");
    const stale = (st.accounts || []).some(a => { const b = S.accounts.find(x => x.key === a.key); return !b || b.confirmed !== a.confirmed; });
    const wasDown = S.trouble; S.trouble = null;
    if (wasDown || stale) { S.accounts = st.accounts; if (!S.now) await loadClips(); } else drawScan();
  } catch (e) { if (!S.trouble && !S.now) { S.trouble = e; main(); } }
}, 30000);

enter();
