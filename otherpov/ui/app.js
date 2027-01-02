"use strict";

/* Everything drawn on the page goes through h(), which sets text and never
   markup, so a player's or a streamer's name cannot become part of the page. */
const TOKEN = document.querySelector("meta[name=otherpov-token]").content;
/* In a browser, from a server: Twitch's player refuses to load inside a page
   on a plain address, so clips open on Twitch, and this PC's own settings
   have nothing to act on. */
const WEB = document.querySelector("meta[name=otherpov-web]")?.content === "1";
document.body.classList.toggle("web", WEB && location.protocol !== "https:");
/* Over https the player does load, so it plays here as it does in the app. */
const LINKS = WEB && location.protocol !== "https:";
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
  catch { throw Object.assign(new Error(WEB ? "Can't reach your server. Check you're on your home network." : "OtherPOV has stopped. Close it and open it again."), { kind: "dead" }); }
  if (WEB && resp.status === 401) { location.reload(); return new Promise(() => {}); }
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

async function copy(text, said = "Copied " + text) {
  try { await navigator.clipboard.writeText(text); }
  catch {
    const box = h("textarea", { style: { position: "fixed", opacity: 0 } }); box.value = text;
    document.body.append(box); box.select(); const ok = document.execCommand("copy"); box.remove();
    if (!ok) return toast("Couldn't copy it");
  }
  toast(said);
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
    server_password: field({ id: "server_password", label: "Password", secret: true, placeholder: st.saved.server_password ? "Saved. Leave blank to keep it." : "", hint: "The installer showed it at the end. On a plain http address it's sent unencrypted, so only use it on your home network." }),
  };
}
const read = fields => Object.fromEntries(Object.entries(fields).map(([k, f]) => [k, f.input.value.trim()]));

/* kind: "server" for the connection, "pc" for keys. `here` means this PC is
   taking over the scanning, wherever it happens now. */
async function checkAndSave(kind, fields, extra, msg, button, here) {
  Object.values(fields).forEach(f => f.wrong(""));
  const label = button.textContent;
  button.disabled = true; button.textContent = "Checking…"; msg.className = "msg"; msg.textContent = "";
  try {
    const values = { ...read(fields), ...extra() };
    const got = await call("/app/test/" + kind, here ? { ...values, here } : values);
    const bad = kind === "server" ? [got] : [got.henrik, got.twitch];
    let clean = true;
    for (const b of bad) if (!b.ok) { clean = false; (fields[b.field] || { wrong: t => { msg.className = "msg bad"; msg.textContent = t; } }).wrong(b.message); }
    if (!clean) return false;
    const save = kind === "server" || here ? { mode: kind, ...values } : { ...values };
    if (kind === "pc") {
      const region = REGIONS.some(r => r[0] === got.henrik.region) ? got.henrik.region : values.region;
      const rest = (here && S.status.settings.mode === "server" ? [] : S.status.settings.accounts).filter(a => a.riot_id.toLowerCase() !== values.riot_id.toLowerCase());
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
  if (!step && WEB) step = "keys";
  if (!step) {
    page(mark, h("h1", {}, "See your plays from the other side"),
      h("p", { class: "lede" }, "OtherPOV finds the streamers in your Valorant matches and jumps to the moment you met them. Where should it do the looking?"),
      h("div", { class: "choice" },
        h("button", { type: "button", onclick: () => setup("pc") }, h("b", {}, "On this PC"),
          h("span", {}, "Runs here in the background. You add your own keys, and it scans while the app is open.")),
        h("button", { type: "button", onclick: () => setup("server") }, h("b", {}, "On a server"),
          h("span", {}, "Your server does the work, even with this PC off. The README has a one-line install for Proxmox or Linux."))));
    return;
  }
  const theirs = step === "keys";     // the server's own keys, typed here
  const back = h("button", { class: "link", type: "button", onclick: () => setup(theirs ? "server" : undefined) }, "Back");
  const msg = h("p", { class: "msg", role: "status" });
  const go = h("button", { class: "btn main", type: "submit" }, step === "server" ? "Connect" : "Check and start");
  let fields, form;
  if (step !== "server") {
    const acct = st.accounts[0] || {};
    fields = { riot_id: field({ id: "riot_id", label: "Riot ID", placeholder: "Name#TAG", value: acct.riot_id }), ...keyFields(st) };
    const region = field({ id: "region", label: "Region", options: REGIONS, value: acct.region || "eu" });
    form = [h("div", { class: "pair" }, fields.riot_id, region), fields.henrik_key, fields.twitch_id, fields.twitch_secret];
    fields.region = region;
  } else { fields = serverFields(st); form = Object.values(fields); }
  if (WEB) back.hidden = true;
  page(h("h1", {}, theirs ? "Set up your server" : step === "pc" ? "Set up scanning on this PC" : "Connect to your server"),
    h("p", { class: "lede" }, step === "pc" ? "Your keys are kept in Windows Credential Manager and only sent to the services they belong to." : theirs ? "Your keys go to your server over your home network, and are kept there." : "OtherPOV has to be installed on it already. The README has the one line that does it."),
    h("form", { class: "form", onsubmit: async ev => {
      ev.preventDefault();
      if (await checkAndSave(theirs ? "pc" : step, fields, () => ({}), msg, go, step === "pc")) { await enter(); if (step !== "server" && S.view === "main" && !S.groups.length) scan(); }
    } }, form, h("div", { class: "acts" }, go, back), msg));
  form[0].querySelector("input").focus();
}

/* A server with nothing on it yet: bring what this PC has, or start afresh. */
function serverSetup() {
  if (!S.status.movable) { setup("keys"); return; }
  const said = h("p", { class: "msg", role: "status" });
  const go = h("button", { class: "btn main", type: "button", onclick: async () => {
    go.disabled = true; said.className = "msg";
    try {
      S.status = await call("/app/move", {});
      while (S.status.moving?.state === "running") {
        said.textContent = S.status.moving.text + "…";
        await new Promise(r => setTimeout(r, 700)); S.status = await call("/app/status");
      }
      if (S.status.moving?.state !== "done") throw new Error(S.status.moving?.text || "That didn't work. Try again.");
      toast("Your server has taken over"); await enter(); return;
    } catch (e) { said.className = "msg bad"; said.textContent = e.message; }
    go.disabled = false;
  } }, "Move everything over");
  root.replaceChildren(h("main", { class: "setup" }, h("div", {},
    h("h1", {}, "Move everything to your server?"),
    h("p", { class: "lede" }, "Your accounts, keys, matches, clips and search progress are copied across, and the server carries on from there. Your keys travel over your home network unencrypted, so do this at home. This PC keeps its own copy."),
    h("div", { class: "acts" }, go, h("button", { class: "link", type: "button", onclick: () => setup("keys") }, "Start fresh instead")), said)));
}

/* ------------------------------------------------------------- settings */

function settings() {
  S.view = "settings"; stopPlayer();
  const st = S.status.settings, pc = st.mode === "pc", up = !S.status.offline;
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
  const fields = keyFields(st);
  const check = h("button", { class: "btn", type: "button", onclick: async () => {
    const acct = st.accounts[0] || {};
    if (await checkAndSave("pc", fields, () => ({ riot_id: acct.riot_id, region: acct.region }), msg, check)) {
      msg.className = "msg good"; msg.textContent = "Working. Saved.";
      Object.entries(fields).forEach(([k, f]) => { if (f.input.type === "password") f.input.value = ""; });
    }
  } }, "Check and save");

  const linkMsg = h("p", { class: "msg", role: "status" }), link = serverFields(st);
  const relink = h("button", { class: "btn", type: "button", onclick: async () => {
    if (await checkAndSave("server", link, () => ({}), linkMsg, relink)) { toast("Connected"); await enter(); }
  } }, "Check and save");

  const accts = up && (() => {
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
    !WEB && section("Scanner", h("p", {}, pc ? "Scanning runs on this PC while OtherPOV is open." : `Scanning runs on your server, ${st.server_url.replace(/^https?:\/\//, "")}, even with this PC off.${S.status.server_version ? " It has version " + S.status.server_version + "." : ""}`),
      !up && h("p", { class: "msg bad" }, S.status.offline),
      up && S.status.server_version && S.status.server_version !== S.status.version && h("p", {}, "Your server and this app are on different versions. To update the server, run its install line again, or turn on automatic updates below."),
      h("button", { class: "btn", type: "button", onclick: () => setup(other) }, pc ? "Use a server instead" : "Use this PC instead")),
    !pc && section("Connection", Object.values(link), relink, linkMsg),
    up && section("Accounts", accts),
    up && section("Keys", Object.values(fields), check, msg),
    up && section("Scanning",
      h("div", { class: "pair" }, pick("queue", "Matches to check", QUEUES, st.queue),
        pick("days", "Look back", [[3, "3 days"], [7, "7 days"], [14, "14 days"], [30, "30 days"]], st.days, Number)),
      pick("every_hours", "Scan automatically", [[0, "Never"], [1, "Every hour"], [3, "Every 3 hours"], [6, "Every 6 hours"], [12, "Every 12 hours"], [24, "Once a day"]], st.every_hours, Number),
      h("p", {}, "It also scans about 10 minutes after each match you finish, unless this is set to Never."),
      pick("record", "Find streamers who use another name", [["often", "Check live streams every 5 minutes"], ["always", "Check live streams every 10 minutes"], ["off", "Off"]], st.record),
      h("p", {}, "Keeps the scoreboard from live streams and compares it with your matches once they finish. Every 5 minutes finds a few more, but uses twice the data: very roughly 400 MB an hour on a busy evening, against 200 MB."),
      toggle("older", "Search saved streams", "Finds streamers in matches OtherPOV wasn't open for, including ones from before you installed it. The first search can take hours and use tens of GB."),
      toggle("one_at_a_time", "Search one stream at a time", "Slower, but lighter on the connection. Try it if the search affects your game."),
      toggle("light_cpu", "Go easy on the processor", "Uses up to 2 cores. Scans take longer.")),
    !WEB && section("App",
      S.status.can_autostart && toggle("autostart", "Start with Windows", "Opens in the tray.", S.status.autostart),
      toggle("keep_in_tray", "Keep running when I close the window", "Quit from the tray icon instead."),
      toggle("notify", "Tell me when clips are found", "A Windows notification after an automatic scan.")),
    !WEB && section("Updates", toggle("check_updates", "Check for updates every day", "Asks GitHub for the latest version."),
      toggle("auto_update", "Install updates automatically", "Waits until the window is closed to the tray and nothing is being scanned, then opens again in the tray."), (() => {
      const said = h("p", { role: "status" });
      const b = h("button", { class: "btn", type: "button", onclick: async () => {
        b.disabled = true; said.textContent = "Checking…";
        try { await call("/app/settings", { skip_version: "" }); S.status = await call("/app/update/check", {}); drawUpdate(); said.textContent = S.status.update.version ? `Version ${S.status.update.version} is available. Use the button in the sidebar.` : `You have the latest version, ${S.status.version}.`; }
        catch (e) { said.textContent = e.message; }
        b.disabled = false;
      } }, "Check now");
      return [b, said];
    })()),
    (WEB || !pc) && up && st.update_server !== undefined && section("Server updates",
      toggle("update_server", "Update the server automatically", "Checks GitHub every hour. It lets clips, streamer checks and the match being scanned finish first, waiting up to 30 minutes, then carries on where it left off.")),
    section("About", h("p", {}, `OtherPOV ${S.status.version}. Built on clipsvalorant by Omer Khawar, used under the MIT licence.`),
      h("button", { class: "btn", type: "button", onclick: async () => { try { const { text } = await call("/app/log"); text ? copy(text, "Copied the log") : toast("The log is empty."); } catch (e) { toast(e.message); } } }, "Copy log"),
      h("p", {}, "If something isn't working, this copies what the app has been doing. Your keys are left out."),
      h("p", {}, "OtherPOV isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Clips belong to the streamers who made them."),
      h("details", { ontoggle: async ev => {
        const box = ev.target; if (!box.open || box.dataset.done) return; box.dataset.done = "1";
        for (const l of await call("/app/licences")) box.append(h("h3", {}, l.name), h("pre", {}, l.text));
      } }, h("summary", {}, "Licences")))));
}

/* ----------------------------------------------------------------- main */

function drawList() {
  const list = S.groups.map(g => h("button", { class: "match " + outcome(g), type: "button", "aria-current": String(S.view === "main" && g.id === S.pick), onclick: () => choose(g.id) },
    h("i"), h("b", {}, g.map), h("b", { class: "sc" }, g.score),
    h("span", {}, g.channel_name), h("span", { class: "n " + (g.same_team ? "ally" : "foe") }, g.same_team ? "Your team" : "Enemy team"),
    h("span", {}, day(g.started)), h("span", { class: "n" }, g.verdict === "confirmed" ? plural(g.playable, "highlight") : "Not certain")));
  document.getElementById("streams").replaceChildren(
    h("div", { class: "listhead" }, h("span", {}, "Streams found"), h("span", {}, S.groups.length || "")),
    h("nav", { class: "list", "aria-label": "Streams found" }, list));
}

function shell(content) {
  const st = S.status.settings;
  const names = known();
  root.replaceChildren(h("div", { class: "shell" + (S.view === "settings" || S.open ? " open" : "") },
    h("aside", { class: "side" },
      h("div", { class: "brand" }, h("img", { src: "/ui/icon.png", alt: "" }), "OtherPOV",
        h("button", { class: "btn", type: "button", onclick: settings }, "Settings")),
      h("nav", { class: "places", "aria-label": "Pages" }, [["best", "Best plays", bestPlays], ["saved", "Saved clips", () => savedClips()]].map(([v, t, go]) =>
        h("button", { class: "btn", type: "button", "aria-current": String(S.view === v), onclick: () => { S.open = true; go(); } }, t))),
      h("div", { class: "who" },
        names.length > 0 && h("select", { "aria-label": "Account", onchange: ev => { S.key = ev.target.value; S.pick = ""; loadClips(); lookFirst(); } },
          names.map(a => h("option", { value: a.key, selected: a.key === S.key }, a.riot_id))),
        (WEB || st.mode === "server") && (() => {
          const box = h("input", { type: "text", placeholder: "Scan a Riot ID, Name#TAG", "aria-label": "Riot ID to scan", id: "scan_id" });
          return h("form", { onsubmit: ev => { ev.preventDefault(); scan(box.value); } }, box);
        })(),
        h("div", { class: "scan", id: "scan" })),
      h("div", { id: "streams" }),
      h("div", { id: "ask" }),
      h("div", { id: "update" })),
    h("main", { class: "stage", id: "stage" },
      S.view !== "settings" && h("button", { class: "btn back", type: "button", onclick: () => { S.open = false; root.firstChild.classList.remove("open"); } }, "All streams"),
      S.trouble && h("div", { class: "bar", role: "alert" }, S.trouble.message,
        S.trouble.kind === "password"
          ? h("button", { class: "btn", type: "button", onclick: settings }, "Open Settings")
          : h("button", { class: "btn", type: "button", onclick: enter }, "Try again")),
      content)));
  drawList(); drawScan(); drawAsk(); drawUpdate();
}

/* Somebody who knows who was streaming can say so, and skip the search. */
function drawAsk() {
  const box = document.getElementById("ask"); if (!box) return;
  const a = S.status.asked || {}, busy = a.state === "running";
  if (!S.asking && !busy) {
    box.replaceChildren(h("button", { class: "link", type: "button", onclick: () => { S.asking = true; drawAsk(); document.getElementById("ask_login")?.focus(); } }, "Check a streamer by name"));
    return;
  }
  const input = h("input", { id: "ask_login", type: "text", placeholder: "Twitch name", autocomplete: "off", spellcheck: "false", disabled: busy, value: busy ? a.login || "" : "" });
  const said = h("div", { class: "state", role: "status" }, a.text ? a.text + (busy ? "…" : "") : "Looks for them in all your matches.");
  box.replaceChildren(h("form", { onsubmit: async ev => {
    ev.preventDefault(); if (!input.value.trim()) return;
    try { S.status = await call("/app/ask", { login: input.value }); drawAsk(); watchAsk(); } catch (e) { said.textContent = e.message; }
  } }, h("label", { for: "ask_login" }, "Check a streamer"), h("div", { class: "row" }, input, h("button", { class: "btn", type: "submit", disabled: busy }, "Check")), said));
}
async function watchAsk() {
  if (S.askWatched) return;
  S.askWatched = true;
  try {
    while (S.status.asked?.state === "running") {
      await new Promise(r => setTimeout(r, 1200));
      S.status = await call("/app/status"); drawAsk();
    }
    const st = await call("/api/state"); S.accounts = st.accounts;
    if (S.view === "main" && !S.now) await loadClips();
  } catch { /* the page says so by itself */ } finally { S.askWatched = false; }
}
function drawUpdate() {
  const box = document.getElementById("update"), u = WEB ? null : S.status.update; if (!box) return;
  if (!u || !u.version || u.version === S.status.settings.skip_version) { box.replaceChildren(); return; }
  const working = ["downloading", "installing"].includes(u.state);
  box.replaceChildren(h("div", { class: "update", role: "status" },
    h("b", {}, working ? (u.state === "installing" ? "Installing. OtherPOV will reopen." : `Downloading ${u.version}, ${u.percent}%`) : `Version ${u.version} is available`),
    u.state === "failed" && h("span", {}, u.message),
    !working && (u.can_install ? h("button", { class: "btn main wide", type: "button", onclick: update }, u.state === "failed" ? "Try again" : "Update")
      : h("a", { class: "btn wide", href: u.page, target: "_blank", rel: "noopener" }, "Get it on GitHub")),
    !working && h("button", { class: "link", type: "button", onclick: async () => { S.status = await call("/app/settings", { skip_version: u.version }).catch(() => S.status); drawUpdate(); } }, "Not now")));
}
async function update() {
  try { S.status = await call("/app/update/install", {}); } catch (e) { toast(e.message); return; }
  const tick = async () => {
    drawUpdate();
    if (!["downloading", "installing"].includes(S.status.update.state)) return;
    setTimeout(async () => { try { S.status = await call("/app/status"); tick(); } catch { /* it has closed to be replaced */ } }, 700);
  };
  tick();
}

/* The accounts to offer: the ones set up here, plus any the scanner already
   has matches for. */
function known() {
  const out = S.accounts.map(a => ({ key: a.key, riot_id: a.riot_id, region: "" }));
  for (const a of S.status.settings.accounts) {
    const have = out.find(o => o.riot_id.toLowerCase() === a.riot_id.toLowerCase());
    if (have) { have.region = a.region; have.mine = true; } else out.push({ key: "new:" + a.riot_id, riot_id: a.riot_id, region: a.region, mine: true });
  }
  return S.status.offline ? out : out.filter(o => o.mine);
}

async function enter() {
  S.view = "main"; if (S.status) S.open = false;
  try {
    S.status = await call("/app/status");
    if (!S.status.settings.ready) { S.status.settings.mode === "server" ? serverSetup() : setup(); return; }
    const st = await call("/api/state");
    S.trouble = null; S.accounts = st.accounts || [];
    S.busyNow = (st.queue && st.queue.running) || [];
    const names = known();
    if (!names.some(a => a.key === S.key)) S.key = names[0]?.key || "";
    await loadClips();
  } catch (e) {
    if (e.kind === "setup") { S.status.settings.mode === "server" ? serverSetup() : setup(); return; }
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

/* An uncertain stream is settled by the one person who knows. */
function drawMine(g) {
  const sure = g.verdict === "confirmed";
  document.getElementById("mine")?.replaceChildren(...(sure ? [] : [h("div", { class: "unsure" },
    h("span", {}, "OtherPOV isn't certain this is your match. Is it?"),
    h("button", { class: "btn", type: "button", onclick: ev => saySo(g, true, ev.target) }, "Yes, this is my match"))]));
  document.getElementById("why")?.replaceChildren(
    g.said ? "You confirmed this is your match. " : sure ? "Confirmed as your match. " : "Probably your match, but not confirmed. ",
    g.said ? "" : (g.reasons || []).map(t => t[0].toUpperCase() + t.slice(1) + ".").join(" "),
    g.timing === "measured" ? "" : " Times are estimated and can be a few seconds out. ",
    g.said ? h("button", { class: "link small", type: "button", onclick: ev => saySo(g, false, ev.target) }, "Undo") : "");
}
async function saySo(g, yes, button) {
  button.disabled = true;
  try { S.status = await call("/app/mine", { key: S.key, id: g.id, yes }); } catch (e) { button.disabled = false; toast(e.message); return; }
  g.said = yes; g.verdict = yes ? "confirmed" : "likely";
  drawList();
  if (S.view === "main" && S.pick === g.id) drawMine(g);
  if (!yes || S.status.asked?.state !== "running") return;
  drawAsk(); await watchAsk();
  if (S.status.asked?.text && S.status.asked.state !== "running") toast(S.status.asked.text);
}

function choose(id, at) { S.open = true; S.pick = id; S.round = null; S.now = at || null; if (S.tab === "chat" || at) S.tab = "best"; main(); }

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
    h("div", { id: "mine" }),
    h("div", { class: "watch" },
      h("div", { class: "screen" }, h("div", { class: "player", id: "player" }), h("div", { class: "under", id: "under" }), h("div", { id: "clip" })),
      h("div", { class: "plays" }, h("div", {},
        h("div", { class: "tabs" }, [["best", "Highlights"], ["all", "Everything"], ["chat", "Chat"]].map(([k, t]) =>
          h("button", { type: "button", "aria-pressed": String(S.tab === k), onclick: ev => {
            S.tab = k; ev.target.parentNode.childNodes.forEach(b => b.setAttribute("aria-pressed", String(b === ev.target))); drawPlays(g);
          } }, t))),
        h("div", { class: "plist", id: "plays" })))),
    h("div", { class: "rounds", id: "rounds" }),
    h("div", { class: "lower" },
      h("div", {}, h("h2", {}, "Who was in the match"), board(g)),
      h("div", {}, h("h2", {}, "Where it happened", h("span", { id: "maplabel" })), map(g))),
    h("p", { class: "why", id: "why" }),
  ]);
  drawMine(g); drawPlays(g); drawRounds(g); paintMap(g); mount(g);
}

function empty() {
  if (!S.loaded) return h("div", { class: "empty" });
  if (S.trouble) return h("div", { class: "empty" }, h("h1", {}, "Can't load your clips"), h("p", {}, "They're still saved where the scanner is. They'll show here once it answers."));
  if (S.job && ["queued", "running"].includes(S.job.state)) return h("div", { class: "empty" }, h("h1", {}, "Looking for streamers in your matches"),
    h("p", {}, "The first scan is the slowest, because it has to check every match. You can close the window and it'll carry on."), h("div", { class: "log", id: "log" }));
  const sum = S.summary || {}, looked = sum.checked ?? sum.matches;
  if (S.failed) return h("div", { class: "empty" }, h("h1", {}, "The last scan didn't finish"), h("p", {}, S.failed), h("button", { class: "btn main", type: "button", onclick: () => scan() }, "Try again"));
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
  if (S.tab === "chat") { if (LINKS || !box.querySelector(".chat")) streamChat(g, box); return; }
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

/* A rank as Riot writes it, "Diamond 2", beside Riot's own icon for it.
   Icons are numbered from Iron 1 at 3, three to a tier. */
const TIERS = ["iron", "bronze", "silver", "gold", "platinum", "diamond", "ascendant", "immortal"];
function rank(text) {
  const [name, step] = String(text || "").toLowerCase().split(" "), at = TIERS.indexOf(name);
  const n = name === "radiant" ? 27 : at >= 0 ? 3 + at * 3 + Math.min(2, Math.max(0, (Number(step) || 1) - 1)) : 0;
  return h("span", { class: "rank" + (n ? "" : " none") },
    h("img", { src: `/icon/rank/${n}.png`, alt: "", onerror: ev => ev.target.remove() }), h("span", {}, n ? text : "Unranked"));
}

function board(g) {
  const mine = (g.me || {}).team, rows = (g.scoreboard || []).slice().sort((a, b) => (a.team === mine ? 0 : 1) - (b.team === mine ? 0 : 1) || b.score - a.score);
  if (!rows.length) return h("p", { class: "why" }, "No scoreboard was stored for this match.");
  const plain = t => String(t || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  const alike = p => { const [a, b] = [plain(p.name), plain(g.channel_name)].sort((x, y) => x.length - y.length); return a.length >= 4 && b.startsWith(a); };
  const near = g.riot_id ? [] : rows.filter(p => !p.mine && (p.team === mine) === !!g.same_team && alike(p));
  const named = p => g.riot_id ? `${p.name}#${p.tag}`.toLowerCase() === g.riot_id.toLowerCase() : near.length === 1 && near[0] === p;
  const found = rows.some(named), [won, lost] = String(g.score || "").split("-");
  const side = ours => {
    const team = rows.filter(p => (p.team === mine) === ours);
    return team.length > 0 && h("tbody", { class: ours ? "ours" : "theirs" },
      h("tr", { class: "team" }, h("th", { colspan: 7, scope: "rowgroup" }, ours ? "Your team" : "Enemy team", h("b", {}, (ours ? won : lost) || ""),
        !found && ours === g.same_team && h("span", {}, `${g.channel_name} streamed from this team`))),
      team.map(p => h("tr", { class: p.mine ? "me" : "" },
        h("td", {}, h("div", { class: "p" },
          p.agent_id && h("img", { src: `/api/icon/agent/${encodeURIComponent(p.agent_id)}.png`, alt: "", loading: "lazy", onerror: ev => ev.target.remove() }),
          h("span", {}, p.name && p.tag ? h("button", { class: "copy", type: "button", title: `Copy ${p.name}#${p.tag}`, onclick: () => copy(`${p.name}#${p.tag}`) }, p.name) : p.name, " ", h("em", {}, p.agent)), named(p) && h("span", { class: "tag" }, "Streamer"))),
        h("td", { class: "r" }, rank(p.tier)),
        h("td", {}, p.kills), h("td", {}, p.deaths), h("td", {}, p.assists), h("td", {}, p.damage || ""), h("td", {}, p.hs === null ? "" : p.hs + "%"))));
  };
  return h("table", { class: "board" }, h("thead", {}, h("tr", {}, ["Player", "Rank", "K", "D", "A", "Damage", "HS"].map(t => h("th", { scope: "col", class: t === "Rank" ? "r" : null }, t)))), side(true), side(false));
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

const onTwitch = (g, at) => `https://www.twitch.tv/videos/${encodeURIComponent(g.vod_id)}?t=${stamp(at)}`;

function mount(g) {
  const first = plays(g).find(p => p.ok) || g.rounds.find(r => r.playable);
  const at = first ? (first.off ?? first.offset) : 0;
  under(g, S.now || (first && first.label ? first : null));
  if (LINKS) return;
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
  if (LINKS) {
    document.getElementById("player").replaceChildren(h("div", { class: "off" }, p && tell(p.label, p.sub),
      h("a", { class: "btn main", href: onTwitch(g, at), target: "_blank", rel: "noopener" }, `Watch on Twitch from ${clock(at)}`)));
    document.getElementById("under").replaceChildren(h("div", {}, "Pick a moment and it opens on Twitch, at the right second."),
      h("button", { class: "btn", type: "button", onclick: () => clipper(g, p) }, "Save a clip"));
    if (S.clip) drawClip();
    return;
  }
  document.getElementById("under").replaceChildren(p ? tell(p.label, p.sub) : h("div", {}, "Pick a moment to watch."),
    h("a", { href: onTwitch(g, at), target: "_blank", rel: "noopener" }, "Open on Twitch"),
    h("button", { class: "btn", type: "button", onclick: () => clipper(g, p) }, "Save a clip"));
  if (S.clip) drawClip();
}
/* ------------------------------------------------------ saving a clip */

const LONGEST = 300, SHORTEST = 3;
const seconds = text => {           // 1:02:51, 62:51 or 3771
  const parts = String(text).trim().split(":");
  if (!parts.length || parts.length > 3 || parts.some(x => !/^\d+$/.test(x.trim()))) return null;
  return parts.reduce((a, b) => a * 60 + Number(b), 0);
};
function clipper(g, p) {
  const box = document.getElementById("clip"); if (!box) return;
  const making = S.clip && ["waiting", "running"].includes(S.clip.state);
  if (making) { drawClip(); return; }
  const at = Math.round(p ? p.off : 0), end = g.vod_duration || Infinity;
  const c = { start: at, end: Math.min(at + 30, end) };
  const from = h("input", { id: "clip_from", type: "text", inputmode: "text", autocomplete: "off" });
  const to = h("input", { id: "clip_to", type: "text", inputmode: "text", autocomplete: "off" });
  const said = h("div", { class: "state", role: "status" });
  const go = h("button", { class: "btn main", type: "submit" }, "Save as MP4");
  const show = () => {
    from.value = clock(c.start); to.value = clock(c.end);
    const n = Math.round(c.end - c.start), bad = n > LONGEST ? "A clip can be up to 5 minutes long." : n < SHORTEST ? "The end has to be at least 3 seconds after the start." : "";
    said.textContent = bad || `${n >= 60 ? Math.floor(n / 60) + " min " + (n % 60 ? n % 60 + " s" : "") : n + " seconds"} long`;
    said.classList.toggle("bad", !!bad); go.disabled = !!bad;
  };
  const set = (k, v) => { c[k] = Math.max(0, Math.min(v, end)); show(); };
  const typed = (k, el) => () => { const v = seconds(el.value); v === null ? show() : set(k, v); };
  from.addEventListener("change", typed("start", from)); to.addEventListener("change", typed("end", to));
  const side = (k, label, el) => h("div", { class: "edge" }, h("label", { for: el.id }, label), h("div", { class: "nudge" },
    h("button", { class: "btn", type: "button", "aria-label": `${label} 5 seconds earlier`, onclick: () => set(k, c[k] - 5) }, "−5"), el,
    h("button", { class: "btn", type: "button", "aria-label": `${label} 5 seconds later`, onclick: () => set(k, c[k] + 5) }, "+5")),
    !LINKS && h("button", { class: "link small", type: "button", onclick: () => S.player ? set(k, Math.round(S.player.getCurrentTime())) : toast("The player hasn't loaded yet.") }, "Use where the video is now"));
  box.replaceChildren(h("form", { class: "clipper", onsubmit: ev => { ev.preventDefault(); makeClip(g, p, c); } },
    side("start", "Start", from), side("end", "End", to),
    h("div", { class: "lengths" }, [[15, "15 s"], [30, "30 s"], [60, "1 min"], [180, "3 min"], [300, "5 min"]].map(([n, t]) => h("button", { class: "btn", type: "button", onclick: () => set("end", c.start + n) }, t))),
    saveTo(true),
    h("div", { class: "acts" }, go, h("button", { class: "link", type: "button", onclick: () => box.replaceChildren() }, "Cancel"), said)));
  show();
}
async function makeClip(g, p, c) {
  const when = new Date(g.started * 1000), label = p && p.label ? p.label + " " : "";
  const name = `${g.map} ${label}- ${g.channel_name} ${when.getFullYear()}-${String(when.getMonth() + 1).padStart(2, "0")}-${String(when.getDate()).padStart(2, "0")}`;
  const about = { channel: g.channel_name, map: g.map, label: p?.label || "", score: g.score, started: Math.round(g.started) };
  await follow(() => call("/app/clip", { vod: g.vod_id, start: c.start, end: c.end, name, keep: keeping(), about }));
}

/* Where clips go. One choice, remembered, wherever a clip is made. */
const HERE = () => WEB ? "This device" : "This PC";
const THERE = () => WEB || S.status.settings.mode === "server" ? "Server" : "OtherPOV";
function keeping(set) {
  try { if (set !== undefined) localStorage.setItem("keep", set ? "1" : "0"); } catch { /* it just isn't remembered */ }
  if (set !== undefined) S.keep = set;
  if (S.keep === undefined) { try { S.keep = localStorage.getItem("keep") !== "0"; } catch { S.keep = true; } }
  return S.keep;
}
function saveTo(chat) {
  const note = h("span", { class: "state" });
  const say = () => { note.textContent = keeping() ? `Kept in Saved clips${THERE() === "Server" ? ", to watch on any device" : ""}${chat ? ", with its chat" : ""}.` : WEB ? "Downloads to this device." : "Goes in Downloads, OtherPOV."; };
  const pick = (keep, text) => h("label", {}, h("input", { type: "radio", name: "save_to", checked: keeping() === keep, onchange: () => { keeping(keep); say(); } }), h("span", {}, text));
  say();
  return h("div", { class: "saveto", role: "radiogroup", "aria-label": "Save to" }, h("span", { class: "lead" }, "Save to"), h("div", { class: "seg" }, pick(true, THERE()), pick(false, HERE())), note);
}

/* Start something that makes a clip, and stay with it until it's done. */
async function follow(start) {
  if (S.clip && ["waiting", "running"].includes(S.clip.state)) { toast("One clip is being made already. Wait for it to finish."); return; }
  try { S.clip = await start(); } catch (e) { toast(e.message); return; }
  drawClip();
  let lost = 0;
  try {
    while (["waiting", "running"].includes(S.clip.state)) {
      await new Promise(r => setTimeout(r, lost ? 4000 : 900));
      /* An update takes the server away for a moment, and the clip comes back with it. */
      try { S.clip = await call("/app/clip?id=" + S.clip.id); lost = 0; }
      catch (e) { if (!["dead", "offline"].includes(e.kind) || ++lost > 15) throw e; }
      drawClip();
    }
    if (S.clip.state !== "done") return;
    if (S.clip.keep) { if (S.view === "saved" && !S.watching && !S.picking) savedClips(); }
    else if (!WEB) { S.clip = { ...S.clip, saved: await call("/app/clip/save", { id: S.clip.id }) }; drawClip(); }
    else document.getElementById("clip_file")?.click();
  } catch (e) { S.clip = { ...S.clip, state: "failed", text: e.message }; drawClip(); }
}
const megabytes = n => n >= 1073741824 ? (n / 1073741824).toFixed(1) + " GB" : Math.max(1, Math.round(n / 1048576)) + " MB";
function drawClip() {
  const box = document.getElementById("clip"), c = S.clip; if (!box || !c) return;
  const close = h("button", { class: "link", type: "button", onclick: () => { S.clip = null; box.replaceChildren(); } }, "Close");
  const size = c.size ? ` (${megabytes(c.size)})` : "";
  const card = (text, ...acts) => box.replaceChildren(h("div", { class: "clipper" }, h("div", { class: "state", role: "status" }, text), h("div", { class: "acts" }, ...acts, close)));
  if (["waiting", "running"].includes(c.state)) box.replaceChildren(h("div", { class: "clipper" }, h("div", { class: "state", role: "status" }, `${c.text}${c.percent ? `, ${c.percent}%` : "…"}`),
    h("div", { class: "track" + (c.percent ? "" : " busy") }, h("i", { style: { width: c.percent + "%" } }))));
  else if (c.state === "failed") box.replaceChildren(h("div", { class: "clipper" }, h("div", { class: "state bad", role: "alert" }, c.text), close));
  else if (c.keep) card(`Saved: ${c.name.replace(/\.mp4$/, "")}${size}`, h("button", { class: "btn main", type: "button", onclick: () => { const id = c.clip; S.clip = null; S.open = true; savedClips(id); } }, "Watch it"));
  else if (WEB) card("Your clip is ready. It downloads by itself, or tap the button.", h("a", { class: "btn main", id: "clip_file", href: `/app/clip/${c.id}.mp4`, download: c.name }, "Download" + size));
  else card(c.saved ? `Saved in Downloads, OtherPOV: ${c.saved.name}${size}` : "Saving…", c.saved?.can_show && h("button", { class: "btn", type: "button", onclick: () => call("/app/clip/show", {}) }, "Show in folder"));
}

function play(p) {
  S.now = p;
  const g = S.groups.find(x => x.id === S.pick);
  under(g, p);
  if (S.tab === "chat" && LINKS) drawPlays(g);
  document.querySelectorAll(".play").forEach(b => b.setAttribute("aria-current", String(b.dataset.key === p.key)));
  if (LINKS) { window.open(onTwitch(g, p.off), "_blank", "noopener"); return; }
  if (S.player) { S.player.seek(p.off); S.player.play(); }
}

/* ----------------------------------------------------------------- chat */

const EMOTE = id => `https://static-cdn.jtvnw.net/emoticons/v2/${encodeURIComponent(id)}/default/dark/1.0`;
const said = (m, when) => h("p", {}, when && h("time", {}, when), h("b", { style: { color: m.colour || "" } }, m.name), ": ",
  m.parts.map(p => p.emote ? h("img", { src: EMOTE(p.emote), alt: p.text, title: p.text, loading: "lazy" }) : p.text));

/* Draws what has been said up to now, and keeps up. `between` gives the
   messages for a stretch of time, `now` says where the video is. */
function liveChat(box, now, between) {
  const list = h("div", { class: "chat", tabindex: 0, "aria-label": "Chat" }), note = h("p", { class: "round-h" }, "Loading chat…");
  box.replaceChildren(note, list);
  let shown = -1, last = -1, busy = false, quiet = 0;
  const tick = async () => {
    if (!list.isConnected) { clearInterval(timer); return; }
    const t = now();
    if (t === null || busy || Date.now() < quiet) return;
    busy = true;
    try {
      const jumped = t < last - 1 || t > last + 20, from = jumped ? Math.max(-1, t - 45) : shown;
      const got = (await between(from, t)).filter(m => m.at > from && m.at <= t);
      if (!list.isConnected) return;
      if (jumped) list.replaceChildren();
      const low = list.scrollHeight - list.scrollTop - list.clientHeight < 60;
      list.append(...got.map(m => said(m)));
      while (list.childElementCount > 200) list.firstChild.remove();
      if (low || jumped) list.scrollTop = list.scrollHeight;
      last = shown = t;
      note.textContent = "Nobody has said anything yet."; note.hidden = list.childElementCount > 0;
    } catch (e) { note.textContent = e.message; note.hidden = false; quiet = Date.now() + 15000; }
    finally { busy = false; }
  };
  const timer = setInterval(tick, 500); tick();
}
/* Old chat by the minute, so that skipping about doesn't ask twice. */
const minutes = new Map();
async function chatBetween(vod, from, to) {
  const out = [];
  for (let n = Math.floor(Math.max(0, from) / 60); n <= Math.floor(to / 60); n++) {
    const key = vod + "." + n;
    if (!minutes.has(key)) {
      if (minutes.size > 300) minutes.clear();
      minutes.set(key, call(`/app/chat?vod=${encodeURIComponent(vod)}&from=${n * 60}&to=${n * 60 + 60}`).then(r => r.messages));
    }
    try { out.push(...await minutes.get(key)); } catch (e) { minutes.delete(key); throw e; }
  }
  return out;
}
function streamChat(g, box) {
  if (!LINKS) {
    liveChat(box, () => S.player ? S.player.getCurrentTime() : null, (a, b) => {
      chatBetween(g.vod_id, b + 20, b + 21).catch(() => {});      // the next minute, before it's needed
      return chatBetween(g.vod_id, a, b);
    });
    return;
  }
  /* The stream plays on Twitch, so there's no saying where it is. Show what
     was said around the moment that was picked. */
  const p = S.now || plays({ ...g }).find(x => x.ok) || g.clips.find(c => c.playable), at = Math.round(p ? p.off ?? p.offset : 0);
  const note = h("p", { class: "round-h" }, "Loading chat…"), list = h("div", { class: "chat still" });
  box.replaceChildren(note, list);
  chatBetween(g.vod_id, at, at + 60).then(all => {
    const some = all.filter(m => m.at >= at && m.at <= at + 60);
    note.textContent = some.length ? `The minute from ${clock(at)}${p?.label ? ", " + p.label : ""}` : `Nobody said anything in the minute from ${clock(at)}.`;
    list.replaceChildren(...some.map(m => said(m, clock(m.at))));
  }).catch(e => { note.textContent = e.message; });
}

/* ----------------------------------------------------------- best plays */

const WORTH = { ace: 100, quadra: 80, clutch: 70, triple: 50, multi: 20, clutch_lost: 10 };
const SORTS = [["", "All"], ["ace", "Aces"], ["quadra", "4Ks"], ["clutch", "Clutches"], ["triple", "3Ks"]];
function bestPlays() {
  S.view = "best"; stopPlayer();
  const all = S.groups.flatMap(g => g.clips.filter(c => c.playable).map(c => ({ g, c, worth: (WORTH[c.kind] || 0) + (c.kind === "clutch" ? Number((/1v(\d)/i.exec(c.label) || [])[1] || 1) * 5 : 0) + (c.won ? 2 : 0) })))
    .sort((a, b) => b.worth - a.worth || b.g.started - a.g.started);
  const kinds = SORTS.filter(([k]) => !k || all.some(x => x.c.kind === k));
  if (!kinds.some(([k]) => k === S.kind)) S.kind = "";
  const list = h("div", { class: "best" });
  const draw = () => list.replaceChildren(...all.filter(x => !S.kind || x.c.kind === S.kind).slice(0, 200).map(({ g, c }) =>
    h("button", { class: "bp " + (c.kind === "ace" ? "ace" : ""), type: "button", onclick: () => choose(g.id, { key: "c" + c.offset + c.label, label: c.label, sub: "Round " + rno(c.round), off: c.offset }) },
      h("b", {}, c.label), h("span", {}, `${g.map}, round ${rno(c.round)}`), h("span", {}, g.channel_name), h("span", {}, day(g.started)))));
  draw();
  shell(h("div", { class: "page" }, h("header", {}, h("h1", {}, "Best plays"), h("p", {}, all.length ? `${plural(all.length, "highlight")} from ${plural(new Set(all.map(x => x.g.match_id)).size, "match", "matches")}, best first.` : "")),
    all.length ? [h("div", { class: "seg wide" }, kinds.map(([k, t]) => h("label", {}, h("input", { type: "radio", name: "kind", checked: S.kind === k, onchange: () => { S.kind = k; draw(); } }), h("span", {}, t)))), list]
      : h("p", { class: "soft" }, "Your aces, clutches and multi-kills show here once a streamer is found in one of your matches.")));
}

/* ---------------------------------------------------------- saved clips */

const short_ = s => { s = Math.round(s || 0); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
const bare = name => name.replace(/\.mp4$/, "");
async function savedClips(watch) {
  S.view = "saved"; stopPlayer(); S.watching = ""; S.picking = null;
  shell(h("div", { class: "page" }, h("h1", {}, "Saved clips")));
  let lib, local = { clips: [] };
  try { [lib, local] = await Promise.all([call("/app/saved"), WEB ? local : call("/app/local")]); }
  catch (e) { if (S.view === "saved") shell(h("div", { class: "page" }, h("h1", {}, "Saved clips"), h("p", { class: "soft" }, e.message), h("button", { class: "btn", type: "button", onclick: () => savedClips() }, "Try again"))); return; }
  if (S.view !== "saved") return;
  S.lib = lib; S.local = local;
  const found = watch && lib.clips.find(c => c.id === watch);
  found ? watchClip(found) : shelf();
}
const film = c => `/app/${c.local ? "local" : "saved"}/${c.id}.mp4`;
function shelf() {
  S.watching = "";
  const { lib, local } = S, server = WEB || S.status.settings.mode === "server";
  const card = c => {
    const at = S.picking ? S.picking.indexOf(c.id) : -1;
    return h("button", { class: "card" + (at >= 0 ? " picked" : ""), type: "button", disabled: !!(S.picking && c.local), "aria-pressed": S.picking ? String(at >= 0) : null, onclick: () => {
      if (!S.picking) { watchClip(c); return; }
      at >= 0 ? S.picking.splice(at, 1) : S.picking.push(c.id); shelf();
    } },
      h("div", { class: "pic" }, c.local ? h("video", { src: film(c) + "#t=1", preload: "metadata", muted: true, tabindex: -1 }) : h("img", { src: `/app/saved/${c.id}.jpg`, alt: "", loading: "lazy", onerror: ev => ev.target.remove() }),
        c.length && h("span", { class: "len" }, short_(c.length)), at >= 0 && h("span", { class: "num" }, String(at + 1))),
      h("b", {}, bare(c.name)), h("span", {}, [c.kind && c.kind !== "clip" ? c.kind[0].toUpperCase() + c.kind.slice(1) : "", megabytes(c.size), day(c.made)].filter(Boolean).join(" · ")));
  };
  const here = local.clips.map(c => ({ ...c, local: true }));
  const top = document.getElementById("stage")?.scrollTop || 0;
  shell(h("div", { class: "page" },
    h("header", {}, h("div", { class: "head" }, h("h1", {}, "Saved clips"),
      lib.clips.length > 1 && h("button", { class: "btn", type: "button", onclick: () => { S.picking = S.picking ? null : []; shelf(); } }, S.picking ? "Cancel" : "Make a montage")),
      h("p", {}, `${megabytes(lib.used || 0).replace(/^1 MB$/, lib.used ? "1 MB" : "0 MB")} of ${megabytes(lib.room)} used ${server ? "on your server" : "in OtherPOV"}.`)),
    h("div", { id: "clip" }),
    S.picking && montageBar(),
    lib.clips.length ? h("div", { class: "cards" }, lib.clips.map(card))
      : h("p", { class: "soft" }, `Nothing here yet. Open a match, click Save a clip and choose ${THERE()}.`),
    here.length > 0 && [h("h2", {}, "On this PC"), h("p", { class: "soft" }, "From Downloads, OtherPOV. These only play here."), h("div", { class: "cards" }, here.map(card))]));
  document.getElementById("stage").scrollTop = top;
  drawClip();
}
function montageBar() {
  const picked = S.picking.map(id => S.lib.clips.find(c => c.id === id)), long = picked.reduce((a, c) => a + c.length, 0);
  const name = h("input", { type: "text", id: "montage_name", "aria-label": "Name", placeholder: "Name, such as Best of December", value: S.montageName || "", oninput: ev => { S.montageName = ev.target.value; } });
  const wrong = picked.length > 20 ? "A montage can have up to 20 clips." : long > 900 ? "A montage can be up to 15 minutes long." : "";
  return h("div", { class: "clipper" },
    h("div", { class: "state" + (wrong ? " bad" : ""), role: "status" }, wrong || (picked.length ? `${plural(picked.length, "clip")}, ${short_(long)}. They play in the order you pick them.` : "Pick the clips you want, in the order they should play.")),
    h("div", { class: "full" }, name), saveTo(),
    h("div", { class: "acts" }, h("button", { class: "btn main", type: "button", disabled: picked.length < 2 || !!wrong, onclick: () => {
      const ids = S.picking; S.picking = null; shelf();
      follow(() => call("/app/saved/montage", { ids, name: S.montageName || "Montage", keep: keeping() }));
    } }, "Make it")));
}
function watchClip(c) {
  S.watching = c.id;
  const video = h("video", { src: film(c), controls: true, playsinline: true, preload: "metadata", poster: c.local ? null : `/app/saved/${c.id}.jpg` });
  const tall = c.height > c.width, talk = h("div", { class: "plist" });
  const act = (text, onclick, cls = "btn") => h("button", { class: cls, type: "button", onclick }, text);
  const redo = async (what, more) => { try { S.lib = await call("/app/saved/" + what, { id: c.id, ...more }); return true; } catch (e) { toast(e.message); return false; } };
  const edit = h("div", { id: "edit" });
  const rename = () => {
    const box = h("input", { type: "text", "aria-label": "New name", value: bare(c.name) });
    edit.replaceChildren(h("form", { class: "clipper", onsubmit: async ev => { ev.preventDefault(); if (box.value.trim() && await redo("rename", { name: box.value })) watchClip(S.lib.clips.find(x => x.id === c.id)); } },
      h("div", { class: "full" }, box), h("div", { class: "acts" }, h("button", { class: "btn main", type: "submit" }, "Rename"), act("Cancel", () => edit.replaceChildren(), "link"))));
    box.focus(); box.select();
  };
  const remove = () => edit.replaceChildren(h("div", { class: "clipper" }, h("div", { class: "state" }, "Delete this clip for good? It goes from every device."),
    h("div", { class: "acts" }, act("Delete", async () => { video.removeAttribute("src"); video.load(); if (await redo("delete")) { toast("Deleted"); shelf(); } }), act("Keep it", () => edit.replaceChildren(), "link"))));
  const screen = h("div", { class: "film" + (tall ? " tall" : "") }, video);
  shell(h("div", { class: "page" },
    h("header", {}, act("All saved clips", () => savedClips(), "link"), h("h1", {}, bare(c.name)),
      h("p", {}, [c.map && c.channel ? `${c.channel} on ${c.map}` : "", c.started ? day(c.started) : "", c.length ? short_(c.length) : "", megabytes(c.size)].filter(Boolean).join(" · "))),
    h("div", { class: c.chat ? "watch" : "" }, h("div", { class: "screen" }, screen,
      h("div", { class: "acts tools" },
        c.local ? S.local.can_show && act("Show in folder", () => call("/app/clip/show", { id: c.id })) : [
          WEB ? h("a", { class: "btn", href: film(c) + "?download=1", download: c.name }, "Download")
            : act("Save to this PC", async ev => { ev.target.disabled = true; try { toast("Saved in Downloads, OtherPOV: " + (await call("/app/clip/save", { id: c.id, saved: true })).name); } catch (e) { toast(e.message); } ev.target.disabled = false; }),
          !tall && act("Make it vertical", () => frameIt(c, video, screen, edit)),
          act("Rename", rename), act("Delete", remove)]),
      edit, h("div", { id: "clip" })),
      c.chat && h("div", { class: "plays" }, h("div", {}, h("div", { class: "tabs" }, h("span", { class: "lead" }, "Chat")), talk)))));
  document.getElementById("stage").scrollTop = 0;
  drawClip();
  if (c.chat) {
    const all = call("/app/saved/chat?id=" + c.id).then(r => r.messages);
    liveChat(talk, () => video.currentTime, () => all);
  }
}

/* Making a clip vertical: draw round the streamer's camera once, and it's
   remembered for everything of theirs. */
function frameIt(c, video, screen, edit) {
  const faces = S.lib.faces || {}, who = (c.channel || "").toLowerCase();
  let box = who in faces ? faces[who] : [0.02, 0.05, 0.22, 0.22];
  if (screen.querySelector(".draw")) return;
  video.pause(); video.controls = false;
  const mark = h("i"), pad = h("div", { class: "draw" }, mark), view = h("canvas", { width: 270, height: 480, "aria-label": "How it will look" });
  const none = h("input", { type: "checkbox", checked: box === null, onchange: ev => { box = ev.target.checked ? null : (faces[who] || [0.02, 0.05, 0.22, 0.22]); draw(); } });
  const cover = (ctx, sx, sy, sw, sh, dy, dh) => {
    const k = Math.max(270 / sw, dh / sh), w = 270 / k, high = dh / k;
    ctx.drawImage(video, sx + (sw - w) / 2, sy + (sh - high) / 2, w, high, 0, dy, 270, dh);
  };
  const draw = () => {
    mark.hidden = !box;
    if (box) Object.assign(mark.style, { left: box[0] * 100 + "%", top: box[1] * 100 + "%", width: box[2] * 100 + "%", height: box[3] * 100 + "%" });
    const W = video.videoWidth, H = video.videoHeight, ctx = view.getContext("2d"); if (!W || !pad.isConnected) return;
    const top = box ? Math.min(215, Math.max(120, 270 * box[3] * H / (box[2] * W))) : 0;
    if (box) cover(ctx, box[0] * W, box[1] * H, box[2] * W, box[3] * H, 0, top);
    cover(ctx, 0, 0, W, H, top, 480 - top);
  };
  const at = ev => { const r = pad.getBoundingClientRect(), lim = v => Math.min(1, Math.max(0, v)); return [lim((ev.clientX - r.left) / r.width), lim((ev.clientY - r.top) / r.height)]; };
  let from = null;
  pad.addEventListener("pointerdown", ev => { ev.preventDefault(); from = at(ev); pad.setPointerCapture(ev.pointerId); });
  pad.addEventListener("pointermove", ev => {
    if (!from) return;
    const [x, y] = at(ev), next = [Math.min(x, from[0]), Math.min(y, from[1]), Math.abs(x - from[0]), Math.abs(y - from[1])];
    if (next[2] >= 0.03 && next[3] >= 0.03) { box = next; none.checked = false; draw(); }
  });
  for (const e of ["pointerup", "pointercancel"]) pad.addEventListener(e, () => { from = null; });
  const seen = () => draw();
  video.addEventListener("seeked", seen); video.addEventListener("loadeddata", seen);
  const done = () => { video.removeEventListener("seeked", seen); video.removeEventListener("loadeddata", seen); pad.remove(); video.controls = true; edit.replaceChildren(); };
  screen.append(pad);
  edit.replaceChildren(h("div", { class: "clipper framing" }, view,
    h("div", { class: "side_" }, h("p", {}, "Drag a box around the streamer's camera on the video. It goes on top, with the game underneath."),
      h("label", { class: "tick" }, none, "No camera, just the game"),
      who && h("p", { class: "state" }, `Remembered for ${c.channel}'s clips.`), saveTo(),
      h("div", { class: "acts" }, h("button", { class: "btn main", type: "button", onclick: () => { const b = box; done(); faces[who] = b; follow(() => call("/app/saved/vertical", { id: c.id, box: b, keep: keeping() })); } }, "Make it"),
        h("button", { class: "link", type: "button", onclick: done }, "Cancel")))));
  if (video.readyState < 2) video.preload = "auto";
  if (!video.currentTime) video.currentTime = Math.min(1, (c.length || 2) / 2);
  draw();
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
  S.failed = job.state === "error" ? friendly(job.error) || "Something went wrong." : "";
  if (S.failed) toast("The scan failed. " + S.failed);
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
    const text = j.phase === "paused" ? "Updating. This scan carries on afterwards" : j.state === "queued" ? "Waiting for another scan to finish" : j.phase === "resolve" && j.total ? `Checking match ${Math.min(j.done + 1, j.total)} of ${j.total}` : j.phase === "scores" ? `Comparing scoreboards, match ${Math.min(j.done + 1, j.total)} of ${j.total}` : "Getting your matches";
    const known_ = j.total && ["resolve", "scores"].includes(j.phase);
    box.replaceChildren(h("div", { class: "state", role: "status" }, text), h("div", { class: "track" + (known_ ? "" : " busy") }, h("i", { style: { width: pct + "%" } })),
      h("button", { class: "btn wide", type: "button", onclick: async () => { await call("/api/cancel", { ticket: S.ticket }).catch(e => toast(e.message)); poll(); } }, "Stop"));
    const log = document.getElementById("log");
    if (log) { log.replaceChildren(...(j.lines || []).slice(-60).map(l => h("div", {}, l))); log.scrollTop = log.scrollHeight; }
    return;
  }
  const next = S.status.next_scan, st = S.status.settings;
  let note = "";
  if (!S.status.offline) note = next ? "Next scan " + (next * 1000 < Date.now() + 6e4 ? "in a moment" : day(next).replace("Today ", "at ") + ", or after your next match") : "Automatic scans are off";
  if (S.status.updating) note = S.status.updating;
  const off = !S.status.offline && st.record === "off";
  box.replaceChildren(...[extra, h("button", { class: "btn wide" + (S.groups.length ? "" : " main"), type: "button", disabled: !S.key || !!S.trouble || !!S.status.updating, onclick: () => scan() }, "Scan now"),
    note && h("div", { class: "state" }, note),
    S.status.streams > 0 && h("div", { class: "state" }, `Watching the score in ${S.status.streams.toLocaleString()} live streams`),
    off && h("div", { class: "state warn", role: "status" }, "Live watching is off, so streamers who use another name are found much later."),
    off && h("button", { class: "link small", type: "button", onclick: async () => {
      try { S.status = await call("/app/settings", { record: "often" }); toast("Live watching is on"); drawScan(); } catch (e) { toast(e.message); }
    } }, "Turn it on"),
    ...searchLines()].filter(Boolean));
}

/* The search through saved streams: what it's doing, for whom, and a way to
   stop it for one account without stopping it for the rest. */
const chosen = () => known().find(a => a.key === S.key)?.riot_id || "";
const short = id => id.split("#")[0];
function searchLines() {
  const st = S.status.settings; if (S.status.offline || !st.older) return [];
  const me = chosen(), now = S.status.looking_for || "", off = id => st.not_searched.includes(id.toLowerCase());
  const line = text => h("div", { class: "state" }, text), out = [];
  const act = (label, id, on) => h("button", { class: "link small", type: "button", onclick: () => searchFor(id, on) }, label);
  if (me && off(me)) out.push(line(`Not searching saved streams for ${short(me)}.`), act(`Search for ${short(me)}`, me, true));
  if (now && !off(now)) {
    out.push(line((now === me ? "" : short(now) + ": ") + (S.status.looking || "Searching saved streams")), act(`Stop searching for ${short(now)}`, now, false));
  } else if (me && !off(me)) {
    const done = (S.status.looked || {})[me.toLowerCase()];
    if (S.status.asked?.state === "running") out.push(line("Searching saved streams carries on after this check"));
    else if (done?.bad && done.again * 1000 < Date.now()) out.push(line("Searching saved streams starts again in a moment"));
    else if (done) out.push(line(`${done.text}. ${done.bad ? "Trying again" : "Finished"} ${day(done.again || done.when).replace("Today ", "at ")}.`));
  }
  return out;
}
async function searchFor(id, on) {
  const rest = S.status.settings.not_searched.filter(x => x !== id.toLowerCase());
  try { S.status = await call("/app/settings", { not_searched: on ? rest : [...rest, id.toLowerCase()], ...(on ? { search_first: id } : {}) }); toast(on ? `Searching for ${short(id)} next` : `Stopped searching for ${short(id)}. What it found is kept.`); drawScan(); }
  catch (e) { toast(e.message); }
}
async function lookFirst() {
  const id = chosen();
  if (id) S.status = await call("/app/settings", { search_first: id }).catch(() => S.status);
  drawScan();
}

/* What the sidebar says, kept up to date on every page that has one. */
setInterval(async () => {
  if (S.ticket || S.trouble || !S.status?.settings.ready || !document.getElementById("scan")) return;
  try { S.status = await call("/app/status"); drawScan(); drawUpdate(); } catch { /* the check below says so */ }
}, 8000);

/* Automatic scans finish without this page having asked for them. */
setInterval(async () => {
  if (S.view !== "main" || S.ticket || !S.status?.settings.ready) return;
  try {
    S.status = await call("/app/status");
    const st = await call("/api/state");
    const stale = (st.accounts || []).some(a => { const b = S.accounts.find(x => x.key === a.key); return !b || b.confirmed !== a.confirmed; });
    drawUpdate();
    const wasDown = S.trouble; S.trouble = null;
    if (wasDown || stale) { S.accounts = st.accounts; if (!S.now) await loadClips(); } else drawScan();
  } catch (e) { if (!S.trouble && !S.now) { S.trouble = e; main(); } }
}, 30000);

/* Scrolling past a dropdown that was just used shouldn't change it. */
document.addEventListener("wheel", ev => { if (ev.target.matches?.("select") && ev.target === document.activeElement) ev.target.blur(); }, { passive: true });

enter();
