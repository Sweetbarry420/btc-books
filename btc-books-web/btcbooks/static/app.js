"use strict";
// BTC Books browser UI. No frameworks, nothing loaded from the internet.
// Amounts arrive as strings of integer msat and are formatted with BigInt,
// so nothing is ever rounded.

const TOKEN = document.querySelector('meta[name="btcbooks-token"]').content;
const main = document.getElementById("main");
let UNIT = "sats";
let ACCOUNTS = [];          // GL accounts cache for pickers

// ------------------------------------------------------------------ helpers
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const BRIDGE = window.BTCBOOKS_BRIDGE || null;   // set by the no-install browser version
let MODE = "server";

async function api(path, body) {
  if (BRIDGE) return BRIDGE.call(path, body);
  const opt = { headers: { "X-BTCBooks-Token": TOKEN } };
  if (body !== undefined) {
    opt.method = "POST";
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  let data;
  try { data = await r.json(); } catch { data = { error: `HTTP ${r.status}` }; }
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}
const dl = (path) => `${path}${path.includes("?") ? "&" : "?"}token=${encodeURIComponent(TOKEN)}`;

function ask(msg, okLabel = "Yes") {
  return new Promise((resolve) => {
    const d = document.createElement("div");
    d.className = "modal";
    d.innerHTML = `<div class="modal-box" role="dialog" aria-modal="true"><p></p>
      <div class="btns"><button class="secondary" data-r="0">Cancel</button><button data-r="1"></button></div></div>`;
    d.querySelector("p").textContent = msg;
    d.querySelector("[data-r='1']").textContent = okLabel;
    d.addEventListener("click", (e) => {
      const b = e.target.closest("[data-r]");
      if (!b && e.target !== d) return;
      d.remove();
      resolve(b ? b.dataset.r === "1" : false);
    });
    document.body.appendChild(d);
    d.querySelector("[data-r='1']").focus();
  });
}

function toast(msg, bad = false) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.className = "toast" + (bad ? " bad" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), bad ? 7000 : 3000);
}

function group(s) { return s.replace(/\B(?=(\d{3})+(?!\d))/g, ","); }

function amt(msatStr, unit = UNIT) {
  let n = BigInt(msatStr || "0");
  const neg = n < 0n; if (neg) n = -n;
  let out;
  if (unit === "msats") out = group(n.toString()) + " msats";
  else if (unit === "btc") {
    const whole = n / 100000000000n, frac = (n % 100000000000n).toString().padStart(11, "0");
    out = group(whole.toString()) + "." + (frac.endsWith("000") ? frac.slice(0, 8) : frac) + " BTC";
  } else {
    const whole = n / 1000n, frac = n % 1000n;
    out = group(whole.toString()) + (frac ? "." + frac.toString().padStart(3, "0").replace(/0+$/, "") : "") + " sats";
  }
  return (neg ? "−" : "") + out;
}
const usd = (s) => {
  const n = Number(s);
  const neg = n < 0;
  return (neg ? "−$" : "$") + Math.abs(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
};
const yesno = (b, y = "Yes", n = "No") => b ? `<span class="ok">${y}</span>` : `<span class="notok">${n}</span>`;

function formData(form) {
  const d = {};
  for (const el of form.elements) {
    if (!el.name || el.disabled) continue;
    if (el.type === "checkbox") d[el.name] = el.checked;
    else d[el.name] = el.value.trim();
  }
  return d;
}

function accountOptions(filter = () => true, selected = "") {
  return ACCOUNTS.filter((a) => !a.group && a.active && filter(a))
    .map((a) => `<option value="${esc(a.code)}" ${a.code === selected ? "selected" : ""}>${esc(a.code)} ${esc(a.name)}</option>`).join("");
}
async function loadAccounts() { ACCOUNTS = await api("/api/gl/accounts"); }

// Export links: in the browser version files are made in the page, not by a server
document.addEventListener("click", async (ev) => {
  const a = ev.target.closest("a[href*='/api/export/']");
  if (!a || !BRIDGE) return;
  ev.preventDefault();
  try { await BRIDGE.download(a.getAttribute("href")); } catch (e) { toast(e.message, true); }
}, true);

// Delegated clicks: <button data-act="name" data-x="..."> -> ACTIONS.name(el)
const ACTIONS = {};
document.addEventListener("click", async (ev) => {
  const el = ev.target.closest("[data-act]");
  if (!el) return;
  ev.preventDefault();
  const fn = ACTIONS[el.dataset.act];
  if (!fn) return;
  el.disabled = true;
  try { await fn(el); } catch (e) { toast(e.message, true); } finally { el.disabled = false; }
});
// Delegated form submits: <form data-submit="name">
const SUBMITS = {};
document.addEventListener("submit", async (ev) => {
  const f = ev.target.closest("form[data-submit]");
  if (!f) return;
  ev.preventDefault();
  const btn = f.querySelector("button[type=submit]");
  if (btn) btn.disabled = true;
  try { await SUBMITS[f.dataset.submit](f, formData(f)); } catch (e) { toast(e.message, true); }
  finally { if (btn) btn.disabled = false; }
});

// ------------------------------------------------------------------- router
const PAGES = {};
async function route() {
  const page = (location.hash || "#overview").slice(1).split("/")[0];
  document.querySelectorAll("#nav a").forEach((a) => a.classList.toggle("active", a.getAttribute("href") === "#" + page));
  const fn = PAGES[page] || PAGES.overview;
  try { await fn(); } catch (e) { main.innerHTML = `<div class="note bad">${esc(e.message)}</div>`; }
  refreshBadge();
}
window.addEventListener("hashchange", route);
async function refreshBadge() {
  try {
    const s = await api("/api/gl/suspense");
    document.getElementById("badge-susp").textContent = s.length ? String(s.length) : "";
  } catch { /* ignore */ }
}

// ----------------------------------------------------------------- overview
PAGES.overview = async () => {
  const d = await api("/api/dashboard");
  const total = d.wallets.reduce((s, w) => s + BigInt(w.msat), 0n).toString();
  const r = d.realized;
  const last = d.last_sync ? `${new Date(d.last_sync.at * 1000).toLocaleString()} from ${esc(d.last_sync.source)} (block ${d.last_sync.tip})` : "never";
  main.innerHTML = `
  <h1>Overview</h1>
  ${d.watch_wallets === 0 ? `<div class="note warn">Start here: <a href="#wallets">add a wallet</a> with its xpub/zpub (public key only)${MODE === "browser" ? "" : ", then sync it"}.
     Or try it with made-up numbers first. <button data-act="loadDemo">Load demo data</button></div>` : ""}
  <div class="grid">
    <div class="card"><div class="label">Bitcoin in on-chain wallets (ledger)</div><div class="value">${amt(total)}</div></div>
    <div class="card"><div class="label">Items to categorize</div><div class="value">${d.suspense_open}</div>
      <div class="small muted">${amt(d.suspense_msat)} net in Suspense</div></div>
    <div class="card"><div class="label">Flagged for review / alerts</div><div class="value">${d.review_count} / ${d.alert_count}</div></div>
    <div class="card"><div class="label">Books balance?</div><div class="value">${yesno(d.balanced && d.equation_holds)}</div>
      <div class="small muted">${d.entry_count} ledger entries</div></div>
    <div class="card"><div class="label">Realized gain/loss ${d.tax_year} (tax lots)</div>
      <div class="value">${r ? usd(r.net) : "$0.00"}</div>
      <div class="small muted">${r ? `short ${usd(r.short)} · long ${usd(r.long)}` : "no disposals recorded"}</div></div>
  </div>
  ${d.lots_error ? `<div class="note bad">Tax lot log has a problem: ${esc(d.lots_error)}</div>` : ""}
  <div class="two">
    <div class="panel"><h2>Wallet balances</h2>
      ${d.wallets.length ? `<table>${d.wallets.map((w) => `<tr><td>${esc(w.code)} ${esc(w.name)}</td><td class="num">${amt(w.msat)}</td></tr>`).join("")}</table>`
                         : `<p class="muted">No wallet activity in the ledger yet.</p>`}
    </div>
    <div class="panel"><h2>Totals by account type</h2><table>
      ${Object.entries(d.totals).map(([k, v]) => `<tr><td>${esc(k[0].toUpperCase() + k.slice(1))}</td><td class="num">${amt(v)}</td></tr>`).join("")}
      </table>
      ${d.suspense_open ? `<p class="small muted">Asset and revenue totals look off until the Suspense items are categorized.</p>` : ""}
      <p class="small muted">Last sync: ${last}</p>
      <div class="btns">${MODE === "browser" ? "" : `<a class="btn" href="#wallets">Sync now</a>`}<a class="btn secondary" href="#categorize">Categorize</a></div>
    </div>
  </div>`;
};

// ------------------------------------------------------------------ wallets
let pollTimer = null;
PAGES.wallets = async () => {
  const [ws, st] = await Promise.all([api("/api/wallets"), api("/api/status")]);
  const ls = st.settings.last_source || { source: "public", url: "" };
  main.innerHTML = `
  <h1>Wallets &amp; sync</h1>
  <div class="panel"><h2>Watch-only wallets</h2>
    ${ws.length ? `<div class="scroll"><table><tr><th>Name</th><th>Type</th><th>Key</th><th class="num">Balance</th><th class="num">UTXOs</th><th class="num">Used addresses</th><th class="num">Confs</th></tr>
      ${ws.map((w) => `<tr><td>${esc(w.name)}</td><td>${esc(w.script_type)} ${w.network === "test" ? '<span class="tag">testnet</span>' : ""}</td>
        <td class="mono">${esc(w.xpub_short)}</td><td class="num">${amt(w.msat)}</td><td class="num">${w.utxos}</td>
        <td class="num">${w.used_addresses}</td><td class="num">${w.min_conf}</td></tr>`).join("")}</table></div>`
      : `<p class="muted">No wallets yet. Add one below.</p>`}
  </div>
  <div class="two">
  <div class="panel"><h2>Add a wallet</h2>
    <p class="small muted">Paste the <b>account-level public key</b> (xpub, ypub or zpub) from your wallet app's settings or export screen.
      Never paste a seed phrase or a key starting with xprv/zprv: the app refuses them.</p>
    <form data-submit="previewWallet" id="wform">
      <div class="row"><label class="f wide">Extended public key<input name="xpub" required autocomplete="off" spellcheck="false"></label></div>
      <div class="row">
        <label class="f">Name<input name="name" required maxlength="40" placeholder="Operating"></label>
        <label class="f">Script type<select name="script_type"><option value="">auto from key</option>
          <option value="p2tr">p2tr (Taproot, BIP86)</option><option value="p2wpkh">p2wpkh</option>
          <option value="p2sh-p2wpkh">p2sh-p2wpkh</option><option value="p2pkh">p2pkh</option></select></label>
      </div>
      <div class="row">
        <label class="f">Confirmations before posting<input name="min_conf" type="number" min="1" value="6"></label>
        <label class="f">Gap limit<input name="gap" type="number" min="1" value="20"></label>
        <label class="f">First used (optional)<input name="birthday" type="date"></label>
      </div>
      <div class="btns"><button type="submit">Check addresses</button></div>
    </form>
    <div id="preview"></div>
  </div>
  ${MODE === "browser" ? `<div class="panel"><h2>Sync from the blockchain</h2>
    <div class="note warn">This no-install version can't reach the blockchain: the page it runs in isn't allowed to contact other websites.
      You can add a wallet and check its addresses here, try everything with <b>demo data</b>, and restore a backup made by the installed app.</div>
    <p class="small muted">To sync a real wallet, use the installed app (it also runs in your browser), then bring the books here with Backup &amp; data.</p>
    <div class="btns"><button data-act="loadDemo">Load demo data</button></div></div>` : `<div class="panel"><h2>Sync from the blockchain</h2>
    <form data-submit="sync" id="sform">
      <div class="row"><label class="f">Source<select name="source" id="src">
        <option value="public">Public APIs (no node needed)</option>
        ${MODE === "hosted" ? "" : `<option value="electrum">My Electrum server (Fulcrum/electrs)</option>
        <option value="core">My Bitcoin Core node</option>`}
        <option value="esplora">Custom Esplora URL(s)</option></select></label>
        <label class="f">Wallet<select name="wallet"><option value="">All wallets</option>${ws.map((w) => `<option>${esc(w.name)}</option>`).join("")}</select></label>
      </div>
      <div class="row" id="url-row"><label class="f wide"><span id="url-label">Server address</span><input name="url" autocomplete="off" spellcheck="false" value="${esc(ls.source !== "public" ? ls.url : "")}"></label></div>
      <div class="row" id="cookie-row"><label class="f wide">Bitcoin Core .cookie file path (optional, instead of user:pass)<input name="cookie" autocomplete="off"></label></div>
      <div id="src-note"></div>
      <div class="btns"><button type="submit" ${ws.length ? "" : "disabled"}>Sync now</button></div>
    </form>
    <h3>Progress</h3><div class="log" id="joblog">${esc((st.job.log || []).join("\n")) || "No sync run yet."}</div>
  </div>`}</div>`;
  const src = document.getElementById("src");
  if (!src) return;
  src.value = [...src.options].some((o) => o.value === ls.source) ? ls.source : "public";
  const notes = {
    public: `<div class="note warn"><b>Privacy trade-off:</b> mempool.space and blockstream.info will see this wallet's addresses and your IP address, and can link them as one owner. Your xpub is not sent. Every transaction is still checked locally (txid hash, merkle proof, proof-of-work), and the two sources must agree.</div>`,
    electrum: `<p class="small muted">Example: <span class="mono">ssl://my-node.local:50002</span> or <span class="mono">tcp://127.0.0.1:50001</span>. Use your own server: a public one learns all your addresses.</p>`,
    core: `<p class="small muted">Example: <span class="mono">http://user:pass@127.0.0.1:8332</span>. The password is used for this sync only and is never saved. Creates a watch-only wallet named btcacct-&lt;name&gt; on your node.</p>`,
    esplora: `<p class="small muted">One URL, or two separated by a comma to cross-check, e.g. <span class="mono">http://umbrel.local:3006/api</span>.</p>`,
  };
  const upd = () => {
    const v = src.value;
    document.getElementById("url-row").classList.toggle("hidden", v === "public");
    document.getElementById("cookie-row").classList.toggle("hidden", v !== "core");
    document.getElementById("src-note").innerHTML = notes[v];
  };
  src.addEventListener("change", upd); upd();
  if (st.job.state === "running") pollJob();
};
SUBMITS.previewWallet = async (f, d) => {
  const p = await api("/api/wallets/preview", d);
  document.getElementById("preview").innerHTML = `
    <div class="note good">Valid ${esc(p.script_type)} key on ${p.network === "main" ? "mainnet" : "testnet"}.</div>
    <p><b>Compare these with the first receive addresses your wallet app shows.</b> If they don't match, don't add it: the key or script type is wrong.</p>
    ${p.receive.map((a, i) => `<div class="addr">#${i} ${esc(a)}</div>`).join("")}
    <div class="btns"><button data-act="addWallet">They match. Add wallet</button></div>`;
};
ACTIONS.loadDemo = async () => {
  if (!(await ask("Replace the current books with the demo year (a made-up 2025 business)?", "Load demo"))) return;
  toast("Building the demo chain…");
  await api("/api/demo", {});
  toast("Demo loaded"); location.hash = "#overview"; route();
};
ACTIONS.eraseAll = async () => {
  if (!(await ask("Erase all books? This can't be undone unless you have a backup.", "Erase"))) return;
  await api("/api/reset", {}); toast("Erased"); location.hash = "#overview"; route();
};
ACTIONS.restore = async () => {
  const f = document.getElementById("restorefile").files[0];
  if (!f) throw new Error("Choose a backup zip first");
  if (!(await ask("Replace the current books with this backup?", "Restore"))) return;
  const buf = new Uint8Array(await f.arrayBuffer());
  let bin = ""; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
  await api("/api/restore", { b64: btoa(bin) });
  toast("Restored"); location.hash = "#overview"; route();
};
ACTIONS.addWallet = async () => {
  const d = formData(document.getElementById("wform"));
  await api("/api/wallets", d);
  toast(`Added ${d.name}. Now sync it.`);
  route();
};
SUBMITS.sync = async (f, d) => {
  if (MODE === "hosted") {
    const el = document.getElementById("joblog");
    if (el) el.textContent = "Syncing… a first sync of a busy wallet can take a few minutes. Keep this tab open.";
  }
  await api("/api/sync", d);
  toast(MODE === "hosted" ? "Sync finished" : "Sync started");
  pollJob();
};
function pollJob() {
  clearTimeout(pollTimer);
  const tick = async () => {
    const j = await api("/api/sync");
    const el = document.getElementById("joblog");
    if (el) { el.textContent = (j.log || []).join("\n"); el.scrollTop = el.scrollHeight; }
    if (j.state === "running") pollTimer = setTimeout(tick, 1500);
    else if (j.state === "done") { toast("Sync finished"); refreshBadge(); if (location.hash === "#wallets") setTimeout(route, 800); }
    else if (j.state === "failed") toast("Sync failed. See the log.", true);
  };
  tick();
}

// ------------------------------------------------------------- transactions
let txTab = "journal";
PAGES.transactions = async () => {
  const tabs = [["journal", "On-chain journal"], ["review", "Needs review"], ["utxos", "UTXOs"], ["alerts", "Alerts"]];
  let body = "";
  if (txTab === "journal" || txTab === "review") {
    const js = await api("/api/onchain/journal" + (txTab === "review" ? "?review=1" : ""));
    body = js.length ? js.map((j) => `
      <div class="panel"><div><b>${esc(j.kind)}</b> ${j.review ? '<span class="tag review">REVIEW</span>' : ""}
        <span class="muted small">block ${j.height} · ${esc(j.time)} · fee ${j.fee_sat ?? "?"} sats · verified: ${esc(j.verified)}</span></div>
        <div class="mono muted">${esc(j.txid)}</div>
        ${j.note ? `<div class="note warn small">${esc(j.note)}</div>` : ""}
        <table>${j.lines.map((l) => `<tr><td>Dr ${esc(l.debit)}</td><td>Cr ${esc(l.credit)}</td><td class="num">${amt(l.msat)}</td><td class="small muted">${esc(l.memo)}</td></tr>`).join("")}</table>
      </div>`).join("") : `<p class="muted">Nothing here yet.</p>`;
  } else if (txTab === "utxos") {
    const us = await api("/api/onchain/utxos");
    body = `<div class="panel scroll"><table><tr><th>Wallet</th><th>Outpoint</th><th>Address</th><th>Type</th><th class="num">Block</th><th class="num">Value</th></tr>
      ${us.map((u) => `<tr><td>${esc(u.wallet)}</td><td class="mono">${esc(u.outpoint)}</td><td class="mono">${esc(u.address)}</td><td>${esc(u.script_type)}</td><td class="num">${u.height}</td><td class="num">${amt(u.msat)}</td></tr>`).join("")}
      </table>${us.length ? "" : '<p class="muted">No unspent outputs.</p>'}</div>`;
  } else {
    const al = await api("/api/onchain/alerts");
    body = al.length ? al.map((a) => `<div class="note warn">[${esc(a.kind)}] ${esc(a.message)} <span class="small">${esc(a.at)}</span>
      <button class="secondary" data-act="resolveAlert" data-id="${a.id}">Mark resolved</button></div>`).join("")
      : `<p class="muted">No open alerts.</p>`;
  }
  main.innerHTML = `<h1>Transactions</h1>
    <div class="tabs">${tabs.map(([k, l]) => `<button class="${k === txTab ? "on" : ""}" data-act="txTab" data-k="${k}">${l}</button>`).join("")}
      <a class="btn secondary" href="${dl("/api/export/onchain.csv")}">Export CSV</a></div>${body}`;
};
ACTIONS.txTab = async (el) => { txTab = el.dataset.k; await PAGES.transactions(); };
ACTIONS.resolveAlert = async (el) => { await api("/api/onchain/alerts/resolve", { id: Number(el.dataset.id) }); await PAGES.transactions(); };

// --------------------------------------------------------------- categorize
PAGES.categorize = async () => {
  await loadAccounts();
  const items = await api("/api/gl/suspense");
  const inOpts = accountOptions((a) => ["revenue", "equity", "liability", "asset"].includes(a.type) && a.code !== "1950");
  const outOpts = accountOptions((a) => ["expense", "liability", "equity", "asset"].includes(a.type) && a.code !== "1950");
  main.innerHTML = `<h1>Categorize</h1>
    <p class="muted">The importer can't tell a customer payment from an owner deposit, so unexplained receipts and payments wait in
      <b>1950 Suspense</b>. Pick what each one was. This posts a reclassifying entry; the original stays untouched for the audit trail.</p>
    ${items.length ? items.map((e) => `
      <div class="panel"><form data-submit="reclass" class="row">
        <input type="hidden" name="id" value="${esc(e.id)}">
        <div class="f wide"><b>${e.direction === "in" ? "Received" : "Paid out"} ${amt(e.suspense_msat)}</b>
          <span class="small muted">${esc(e.date)} · block ${e.height ?? "—"}</span>
          <span class="mono small muted">${esc(e.reference)}</span></div>
        <label class="f">It was<select name="account" required><option value="">choose…</option>${e.direction === "in" ? inOpts : outOpts}</select></label>
        <label class="f">Note (customer, invoice, vendor…)<input name="memo" maxlength="200"></label>
        <button type="submit">Save</button>
      </form></div>`).join("") : `<div class="note good">Nothing waiting. Everything is categorized.</div>`}`;
};
SUBMITS.reclass = async (f, d) => { await api("/api/gl/reclassify", d); toast("Categorized"); await PAGES.categorize(); refreshBadge(); };

// ------------------------------------------------------------------- ledger
let glTab = "accounts";
PAGES.ledger = async () => {
  await loadAccounts();
  const tabs = [["accounts", "Chart of accounts"], ["entries", "Journal entries"], ["new", "New entry"], ["tb", "Trial balance"]];
  let body = "";
  if (glTab === "accounts") {
    body = `<div class="panel scroll"><table><tr><th>Account</th><th>Type</th><th>Flags</th><th class="num">Balance</th></tr>
      ${ACCOUNTS.map((a) => `<tr class="${a.group ? "group-row" : ""}"><td class="indent${Math.min(a.depth, 3)}">${esc(a.code)} ${esc(a.name)}</td>
        <td>${esc(a.type)}</td><td>${a.group ? '<span class="tag">group</span>' : ""} ${a.whole_sats ? '<span class="tag">whole sats</span>' : ""} ${a.active ? "" : '<span class="tag">closed</span>'}</td>
        <td class="num">${amt(a.msat)}</td></tr>`).join("")}</table></div>
      <div class="panel"><h2>Add an account</h2><form data-submit="addAccount"><div class="row">
        <label class="f">Code<input name="code" required placeholder="5250"></label>
        <label class="f">Name<input name="name" required placeholder="Software subscriptions"></label>
        <label class="f">Under<select name="parent">${ACCOUNTS.filter((a) => a.group).map((a) => `<option value="${esc(a.code)}">${esc(a.code)} ${esc(a.name)}</option>`).join("")}</select></label>
        <label class="f"><span><input type="checkbox" name="whole_sats"> on-chain (whole sats only)</span></label>
        <button type="submit">Add</button></div></form></div>`;
  } else if (glTab === "entries") {
    const es = await api("/api/gl/entries?limit=300");
    body = es.length ? es.map((e) => `<div class="panel">
      <div><b>#${e.seq}</b> ${esc(e.date)} <span class="tag">${esc(e.kind)}</span> ${e.reversed ? '<span class="tag">reversed</span>' : ""}
        <span class="muted">${esc(e.memo)}</span></div>
      ${e.reference ? `<div class="mono small muted">${esc(e.reference)}${e.height ? ` @ block ${e.height}` : ""}</div>` : ""}
      <table>${e.lines.map((l) => `<tr><td class="${l.side === "C" ? "indent1" : ""}">${esc(l.code)} ${esc(l.name)}</td>
        <td class="num">${l.side === "D" ? amt(l.msat) : ""}</td><td class="num">${l.side === "C" ? amt(l.msat) : ""}</td><td class="small muted">${esc(l.memo)}</td></tr>`).join("")}</table>
      ${!e.reversed && e.kind !== "reversal" ? `<div class="btns"><button class="danger" data-act="reverse" data-id="${esc(e.id)}">Reverse</button></div>` : ""}
    </div>`).join("") : `<p class="muted">No entries yet.</p>`;
    body = `<div class="btns"><a class="btn secondary" href="${dl("/api/export/gl.csv")}">Export ledger CSV</a></div><br>` + body;
  } else if (glTab === "new") {
    const today = new Date().toISOString().slice(0, 10);
    const line = (side) => `<div class="row jl">
      <label class="f">Account<select name="account"><option value="">—</option>${accountOptions()}</select></label>
      <label class="f">Side<select name="side"><option value="D" ${side === "D" ? "selected" : ""}>Debit</option><option value="C" ${side === "C" ? "selected" : ""}>Credit</option></select></label>
      <label class="f">Amount<input name="amount" inputmode="decimal" placeholder="0"></label>
      <label class="f">Unit<select name="unit"><option value="sats">sats</option><option value="btc">BTC</option><option value="msats">msats</option></select></label>
      <label class="f">Line memo<input name="lmemo"></label></div>`;
    body = `<div class="panel"><h2>Manual journal entry</h2>
      <p class="small muted">Debits must equal credits to the millisat. Posted entries can't be edited; fix mistakes with Reverse.</p>
      <form data-submit="postEntry" id="jeform"><div class="row">
        <label class="f">Date<input type="date" name="date" value="${today}" required></label>
        <label class="f">Reference (invoice, receipt…)<input name="reference"></label>
        <label class="f wide">Description<input name="memo" required></label></div>
        <div id="jlines">${line("D")}${line("C")}</div>
        <div class="btns"><button type="button" class="secondary" data-act="addLine">Add line</button><button type="submit">Post entry</button></div>
      </form></div>`;
    ACTIONS.addLine = async () => document.getElementById("jlines").insertAdjacentHTML("beforeend", line("D"));
  } else {
    const asOf = PAGES.ledger.asOf || "";
    const tb = await api("/api/gl/trial-balance" + (asOf ? `?as_of=${asOf}` : ""));
    body = `<div class="panel"><form data-submit="tbAsOf" class="row"><label class="f">As of (blank = today)<input type="date" name="as_of" value="${esc(asOf)}"></label><button type="submit">Show</button></form>
      <p>Debits = credits: ${yesno(tb.balanced)} · Assets = Liabilities + Equity + Revenue − Expenses: ${yesno(tb.equation_holds)}</p>
      <div class="scroll"><table><tr><th>Account</th><th>Type</th><th class="num">Debit</th><th class="num">Credit</th></tr>
      ${tb.rows.map((r) => `<tr><td>${esc(r.code)} ${esc(r.name)}</td><td>${esc(r.type)}</td><td class="num">${r.debit !== "0" ? amt(r.debit) : ""}</td><td class="num">${r.credit !== "0" ? amt(r.credit) : ""}</td></tr>`).join("")}
      <tr class="group-row"><td>Total</td><td></td><td class="num">${amt(tb.debits)}</td><td class="num">${amt(tb.credits)}</td></tr></table></div></div>`;
  }
  main.innerHTML = `<h1>Ledger</h1><div class="tabs">${tabs.map(([k, l]) => `<button class="${k === glTab ? "on" : ""}" data-act="glTab" data-k="${k}">${l}</button>`).join("")}</div>${body}`;
};
ACTIONS.glTab = async (el) => { glTab = el.dataset.k; await PAGES.ledger(); };
SUBMITS.addAccount = async (f, d) => { await api("/api/gl/accounts", d); toast("Account added"); await PAGES.ledger(); };
SUBMITS.tbAsOf = async (f, d) => { PAGES.ledger.asOf = d.as_of; await PAGES.ledger(); };
SUBMITS.postEntry = async (f, d) => {
  const lines = [...document.querySelectorAll("#jlines .jl")].map((r) => ({
    account: r.querySelector("[name=account]").value, side: r.querySelector("[name=side]").value,
    amount: r.querySelector("[name=amount]").value.trim(), unit: r.querySelector("[name=unit]").value,
    memo: r.querySelector("[name=lmemo]").value.trim(),
  })).filter((l) => l.account && l.amount);
  await api("/api/gl/entries", { date: d.date, reference: d.reference, memo: d.memo, lines });
  toast("Entry posted"); glTab = "entries"; await PAGES.ledger();
};
ACTIONS.reverse = async (el) => {
  if (!(await ask("Post a reversing entry that cancels this one?", "Reverse"))) return;
  await api("/api/gl/reverse", { id: el.dataset.id });
  toast("Reversed"); await PAGES.ledger();
};

// ----------------------------------------------------------------- tax lots
let lotTab = "summary", lotYear = "";
PAGES.lots = async () => {
  const s = await api("/api/lots");
  const tabs = [["summary", "Gains (Form 8949)"], ["lots", "Lots"], ["add", "Record an event"], ["events", "Event log"], ["setup", "Wallets & method"]];
  const wOpts = s.wallets.map((w) => `<option value="${esc(w.id)}">${esc(w.name)} (${esc(w.id)})</option>`).join("");
  let body = "";
  if (s.error) body += `<div class="note bad">The event log doesn't replay: ${esc(s.error)}. Fix or delete the event it names in the Event log tab.</div>`;
  if (!s.wallets.length) body += `<div class="note warn">Add your wallets and exchange accounts in <b>Wallets &amp; method</b> first.</div>`;
  if (lotTab === "summary" && !s.error) {
    const years = s.years || [];
    if (!lotYear && years.length) lotYear = String(years[0]);
    const sm = s.summary_by_year[lotYear];
    const rows = (s.rows || []).filter((r) => String(r.year) === lotYear);
    body += `<div class="panel"><div class="row">
      <label class="f">Tax year<select id="lot-year">${years.map((y) => `<option ${String(y) === lotYear ? "selected" : ""}>${y}</option>`).join("")}</select></label>
      <div class="btns"><a class="btn" href="${dl("/api/export/form8949.csv" + (lotYear ? `?year=${lotYear}` : ""))}">Download Form 8949 CSV</a>
      <a class="btn secondary" href="${dl("/api/export/lots.csv")}">Lots CSV</a></div></div>
      ${sm ? `<div class="grid"><div class="card"><div class="label">Short-term</div><div class="value">${usd(sm.short)}</div></div>
        <div class="card"><div class="label">Long-term</div><div class="value">${usd(sm.long)}</div></div>
        <div class="card"><div class="label">Net</div><div class="value">${usd(sm.net)}</div></div></div>
        <table><tr><th>Part</th><th>Box</th><th class="num">Proceeds</th><th class="num">Basis</th><th class="num">Gain/loss</th></tr>
        ${sm.boxes.map((b) => `<tr><td>${b.part}</td><td>${b.box}</td><td class="num">${usd(b.proceeds)}</td><td class="num">${usd(b.basis)}</td><td class="num">${usd(b.gain)}</td></tr>`).join("")}</table>`
        : `<p class="muted">No disposals recorded.</p>`}
      </div>
      ${s.warnings.length ? `<div class="note warn">${s.warnings.map((w) => `${esc(w.ref)}: ${esc(w.message)}`).join("<br>")}</div>` : ""}
      ${rows.length ? `<div class="panel scroll"><table><tr><th>Box</th><th>(a) Description</th><th>(b) Acquired</th><th>(c) Sold</th><th class="num">(d) Proceeds</th><th class="num">(e) Basis</th><th class="num">(h) Gain</th><th>Ref</th><th>Lot</th><th>Method</th></tr>
        ${rows.map((r) => `<tr><td>${r.box}</td><td>${esc(r.description)}</td><td>${r.acquired}</td><td>${r.sold}</td><td class="num">${usd(r.proceeds)}</td><td class="num">${usd(r.basis)}</td><td class="num">${usd(r.gain)}</td><td class="mono small">${esc(r.ref)}</td><td>${esc(r.lot_id)}</td><td>${esc(r.method)}</td></tr>`).join("")}</table></div>` : ""}`;
  } else if (lotTab === "lots" && !s.error) {
    body += `<div class="panel"><h2>Holdings by wallet</h2><table><tr><th>Wallet</th><th class="num">Amount</th><th class="num">Remaining basis</th></tr>
      ${s.holdings.map((h) => `<tr><td>${esc(h.wallet)}</td><td class="num">${amt(h.msat)}</td><td class="num">${usd(h.basis)}</td></tr>`).join("")}</table></div>
      <div class="panel scroll"><h2>Lots</h2><table><tr><th>Lot</th><th>Acquired</th><th>Origin</th><th>Ref</th><th class="num">Quantity</th><th class="num">Cost</th><th class="num">Remaining</th><th class="num">Basis left</th><th>Status</th></tr>
      ${s.lots.map((l) => `<tr><td>${esc(l.lot_id)}</td><td>${l.date}</td><td>${esc(l.origin)}</td><td class="mono small">${esc(l.ref)}</td><td class="num">${amt(l.qty_msat)}</td><td class="num">${usd(l.cost_usd)}</td><td class="num">${amt(l.remaining_msat)}</td><td class="num">${usd(l.remaining_basis)}</td><td>${esc(l.status)}</td></tr>`).join("")}</table></div>
      <details class="panel"><summary>Lot-to-UTXO mapping</summary><table><tr><th>Container</th><th>Wallet</th><th>Lot</th><th class="num">Amount</th></tr>
      ${s.mapping.map((m) => `<tr><td class="mono small">${esc(m.container)}</td><td>${esc(m.wallet)}</td><td>${esc(m.lot_id)}</td><td class="num">${amt(m.msat)}</td></tr>`).join("")}</table></details>`;
  } else if (lotTab === "add") {
    const kind = PAGES.lots.kind || "acquire";
    const k = (v, l) => `<button class="${kind === v ? "on" : ""}" data-act="lotKind" data-k="${v}">${l}</button>`;
    const methodSel = `<label class="f">Lot method<select name="method"><option value="">wallet default</option><option value="fifo">FIFO</option><option value="lifo">LIFO</option><option value="hifo">HIFO</option></select></label>`;
    const forms = {
      acquire: `<form data-submit="lotEvent" data-type="acquire"><div class="row">
        <label class="f">Date and time<input type="datetime-local" name="time" required></label>
        <label class="f">Wallet<select name="wallet" required>${wOpts}</select></label>
        <label class="f">How acquired<select name="origin"><option value="purchased">Purchased</option><option value="received">Received as payment</option><option value="mined">Mined</option><option value="earned">Earned (wages, rewards, routing)</option><option value="fee_refund">Fee refund</option><option value="opening">Opening balance</option></select></label></div>
        <div class="row"><label class="f">Amount (BTC)<input name="btc" required inputmode="decimal" placeholder="0.01"></label>
        <label class="f">Cost in USD (purchases, opening)<input name="cost_usd" inputmode="decimal"></label>
        <label class="f">Fee in USD<input name="fee_usd" inputmode="decimal"></label>
        <label class="f">or USD per BTC at receipt (income)<input name="usd_per_btc" inputmode="decimal"></label></div>
        <div class="row"><label class="f">Where it landed: txid<input name="txid" class="mono"></label><label class="f">vout<input name="vout" type="number" min="0"></label>
        <label class="f">or exchange account id<input name="container" placeholder="acct:exchange"></label>
        <label class="f">Reference (order #, invoice)<input name="ref"></label></div>
        <div class="row"><label class="f">Original acquisition date (opening lots)<input type="datetime-local" name="origin_date"></label><label class="f wide">Note<input name="note"></label></div>
        <button type="submit">Record acquisition</button></form>`,
      sell: `<form data-submit="lotEvent" data-type="sell"><div class="row">
        <label class="f">Date and time<input type="datetime-local" name="time" required></label>
        <label class="f">Exchange account<input name="container" required placeholder="acct:exchange"></label>
        <label class="f">Order / trade id<input name="ref" required></label></div>
        <div class="row"><label class="f">Amount sold (BTC)<input name="btc" required inputmode="decimal"></label>
        <label class="f">Proceeds USD (before fee)<input name="proceeds_usd" required inputmode="decimal"></label>
        <label class="f">Fee USD<input name="fee_usd" inputmode="decimal"></label>${methodSel}</div>
        <button type="submit">Record sale</button></form>`,
      withdraw: `<form data-submit="lotEvent" data-type="withdraw"><div class="row">
        <label class="f">Date and time<input type="datetime-local" name="time" required></label>
        <label class="f">From exchange account<input name="container" required placeholder="acct:exchange"></label>
        <label class="f">Withdrawal id<input name="ref" required></label></div>
        <div class="row"><label class="f">Amount received (BTC)<input name="btc" required inputmode="decimal"></label>
        <label class="f">Fee withheld (sats)<input name="fee_sats" inputmode="numeric" value="0"></label>
        <label class="f">USD per BTC at the time<input name="usd_per_btc" required inputmode="decimal"></label></div>
        <div class="row"><label class="f">To wallet<select name="to_wallet" required>${wOpts}</select></label>
        <label class="f">Arrived at (utxo:txid:vout)<input name="to_container" required class="mono" placeholder="utxo:txid:0"></label>${methodSel}</div>
        <button type="submit">Record withdrawal</button></form>`,
      standing_order: `<form data-submit="lotEvent" data-type="standing_order"><p class="small muted">A standing order sets the lot method for a wallet from a date forward. It must be recorded <b>before</b> the disposals it covers.</p><div class="row">
        <label class="f">Wallet<select name="wallet" required>${wOpts}</select></label>
        <label class="f">Method<select name="method"><option value="fifo">FIFO</option><option value="hifo">HIFO</option><option value="lifo">LIFO</option></select></label>
        <label class="f">Effective from<input type="datetime-local" name="effective_from" required></label></div>
        <button type="submit">Record standing order</button></form>`,
      json: `<form data-submit="lotJson"><p class="small muted">For on-chain spends (spend_tx) and anything the forms don't cover. Format: see lot-ledger/README.md and examples/sample_events.json.</p>
        <textarea name="json" spellcheck="false">{"type": "spend_tx", "time": "2025-08-05T13:00:00-05:00", "txid": "…", "wallet": "ops",
 "inputs": ["utxo:…:0"],
 "outputs": [{"vout": 0, "sats": 2900000, "kind": "external"}, {"vout": 1, "sats": 7348800, "kind": "change"}],
 "fee_sats": 1200, "usd_per_btc": "114500", "proceeds_usd": "3320.00", "memo": "paid contractor"}</textarea>
        <button type="submit">Add event</button></form>`,
    };
    body += `<div class="panel"><div class="tabs">${k("acquire", "Buy / receive")}${k("sell", "Sell on exchange")}${k("withdraw", "Withdraw from exchange")}${k("standing_order", "Standing order")}${k("json", "On-chain spend (JSON)")}</div>
      ${forms[kind]}<p class="small muted">Times are Twin Cities time (America/Chicago) unless you type an offset.</p></div>`;
  } else if (lotTab === "events") {
    body += `<div class="panel scroll"><table><tr><th>#</th><th>Type</th><th>Time</th><th>Details</th><th></th></tr>
      ${s.events.map((e) => { const { index, type, time, ...rest } = e; return `<tr><td>${index}</td><td>${esc(type)}</td><td class="small">${esc(time || rest.effective_from || "")}</td>
        <td class="mono small">${esc(JSON.stringify(rest))}</td><td><button class="danger" data-act="delEvent" data-i="${index}">Delete</button></td></tr>`; }).join("")}</table>
      ${s.events.length ? "" : '<p class="muted">No events yet.</p>'}</div>
      <div class="panel"><h2>Import / export</h2><p class="small muted">Replace the whole log with a JSON file (same format as lot-ledger examples). The old log is kept in the backups folder.</p>
      <div class="btns"><input type="file" id="lotfile" accept=".json,application/json"><button data-act="importLots">Import</button>
      <a class="btn secondary" href="${dl("/api/export/lots.json")}">Export log</a></div></div>`;
  } else if (lotTab === "setup") {
    body += `<div class="two"><div class="panel"><h2>Wallets and accounts</h2>
      <table><tr><th>Id</th><th>Name</th><th>Custody</th><th>1099-DA</th></tr>${s.wallets.map((w) => `<tr><td>${esc(w.id)}</td><td>${esc(w.name)}</td><td>${esc(w.custody || "self")}</td><td>${esc(w.form_1099da || "none")}</td></tr>`).join("")}</table>
      <form data-submit="lotWallet"><div class="row">
        <label class="f">Id<input name="id" required placeholder="cold"></label><label class="f">Name<input name="name" placeholder="Treasury cold wallet"></label></div>
        <div class="row"><label class="f">Custody<select name="custody"><option value="self">Self-custody</option><option value="broker">Exchange / custodian</option></select></label>
        <label class="f">Form 1099-DA<select name="form_1099da"><option value="none">None (self-custody) → box I/L</option><option value="basis_not_reported">Received, basis not reported → H/K</option><option value="basis_reported">Received, basis reported → G/J</option></select></label></div>
        <button type="submit">Add</button></form></div>
      <div class="panel"><h2>Lot identification</h2>
      <form data-submit="lotSettings"><label class="f">Scope<select name="id_scope">
        <option value="wallet" ${s.settings.id_scope !== "inputs" ? "selected" : ""}>Any lot in the same wallet (US rule from 2025, Treas. Reg. 1.1012-1(j))</option>
        <option value="inputs" ${s.settings.id_scope === "inputs" ? "selected" : ""}>Only lots on the coins actually spent (strict spec reading)</option></select></label><br>
        <button type="submit">Save</button></form>
      <p class="small muted">Default with no standing order is FIFO per wallet. Whether a HIFO/LIFO standing order counts as adequate identification for self-custody wallets is a question for your CPA.</p></div></div>`;
  }
  main.innerHTML = `<h1>Tax lots</h1><div class="tabs">${tabs.map(([k, l]) => `<button class="${k === lotTab ? "on" : ""}" data-act="lotTab" data-k="${k}">${l}</button>`).join("")}</div>${body}`;
  const ys = document.getElementById("lot-year");
  if (ys) ys.addEventListener("change", () => { lotYear = ys.value; PAGES.lots(); });
};
ACTIONS.lotTab = async (el) => { lotTab = el.dataset.k; await PAGES.lots(); };
ACTIONS.lotKind = async (el) => { PAGES.lots.kind = el.dataset.k; await PAGES.lots(); };
SUBMITS.lotEvent = async (f, d) => {
  const ev = { type: f.dataset.type, ...d };
  if (ev.vout !== undefined && ev.vout !== "") ev.vout = Number(ev.vout);
  if (ev.fee_sats !== undefined && ev.fee_sats !== "") ev.fee_sats = Number(ev.fee_sats);
  if (ev.container && ev.txid) delete ev.container;
  if (ev.type === "acquire" && !ev.txid && !ev.container) throw new Error("Say where the coins landed: a txid and vout, or an exchange account id");
  if (ev.container && !ev.container.includes(":")) ev.container = "acct:" + ev.container;
  await api("/api/lots/events", ev);
  toast("Recorded"); f.reset();
};
SUBMITS.lotJson = async (f, d) => {
  let ev;
  try { ev = JSON.parse(d.json); } catch (e) { throw new Error("That isn't valid JSON: " + e.message); }
  await api("/api/lots/events", ev); toast("Recorded");
};
ACTIONS.delEvent = async (el) => {
  if (!(await ask("Delete this event? The lots are rebuilt without it. A copy of the old log is kept.", "Delete"))) return;
  await api("/api/lots/events/delete", { index: Number(el.dataset.i) }); toast("Deleted"); await PAGES.lots();
};
ACTIONS.importLots = async () => {
  const file = document.getElementById("lotfile").files[0];
  if (!file) throw new Error("Choose a JSON file first");
  let doc;
  try { doc = JSON.parse(await file.text()); } catch (e) { throw new Error("Not valid JSON: " + e.message); }
  await api("/api/lots/import", doc); toast("Imported"); await PAGES.lots();
};
SUBMITS.lotWallet = async (f, d) => { await api("/api/lots/wallets", d); toast("Added"); await PAGES.lots(); };
SUBMITS.lotSettings = async (f, d) => { await api("/api/lots/settings", d); toast("Saved"); await PAGES.lots(); };

// ------------------------------------------------------------ backup & data
PAGES.backup = async () => {
  const s = await api("/api/status");
  const where = MODE === "browser"
    ? `<p>${esc(BRIDGE.whereSaved())}</p>`
    : `<p>Books are stored on this computer in:<br><span class="mono">${esc(s.data_dir)}</span></p>
       <p class="small muted">onchain.sqlite (wallets and imported transactions), ledger.sqlite (general ledger), lots.json (cost-basis event log). Nothing is sent anywhere except the address lookups you run in Sync.</p>`;
  main.innerHTML = `<h1>Backup &amp; data</h1>
  <div class="panel"><h2>Your data</h2>${where}
    <div class="btns"><a class="btn" href="${dl("/api/export/backup.zip")}">Download a full backup</a></div></div>
  <div class="panel"><h2>Restore or start over</h2>
    <p class="small muted">A backup zip from either version (installed app or browser) works in both. Restoring replaces the current books.</p>
    <div class="btns"><input type="file" id="restorefile" accept=".zip,application/zip"><button data-act="restore">Restore backup</button></div>
    <br><div class="btns"><button class="secondary" data-act="loadDemo">Load demo data</button><button class="danger" data-act="eraseAll">Erase all books</button></div></div>
  <div class="panel"><h2>About</h2><p>BTC Books ${esc(s.version)} · dates and tax years use ${esc(s.timezone)} time.</p></div>`;
};

// --------------------------------------------------------------------- boot
document.getElementById("unit-select").addEventListener("change", async (e) => {
  UNIT = e.target.value;
  try { await api("/api/settings", { unit: UNIT }); } catch (err) { toast(err.message, true); }
  route();
});
(async () => {
  try {
    const s = await api("/api/status");
    UNIT = s.settings.unit || "sats";
    MODE = s.mode || "server";
    document.getElementById("unit-select").value = UNIT;
    document.getElementById("version").textContent = "v" + s.version;
    document.getElementById("datadir").textContent = MODE === "browser" ? BRIDGE.whereSaved() : "Data: " + s.data_dir;
  } catch (e) { toast(e.message, true); }
  route();
})();
