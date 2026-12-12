// Hall Pass dashboard: polls /api/events and renders the story. Owned by feat/dashboard-story.
(() => {
  const $ = (id) => document.getElementById(id);
  let seq = 0;
  let run = 0;
  let passes = [];

  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const dollars = (c) => "$" + (c / 100).toFixed(2);

  function reset() {
    seq = 0; passes = []; seen.clear(); naughty.clear(); decoys.clear(); waiting.clear(); $("buzz").className = "buzz";
    $("buzz").innerHTML = PHONE_IDLE; narrate("Waiting for Christmas Eve to begin…"); setProgress(0);
    $("feed").innerHTML = ""; $("receipts").innerHTML = ""; $("cards").innerHTML = "";
    $("tree").innerHTML = '<p class="empty">No presents wrapped yet. Elves hold nothing until a job starts.</p>';
    $("approvals").innerHTML = '<p class="empty">Nothing waiting for Santa\'s seal. Gifts over $50 buzz his phone.</p>';
    $("grinch").innerHTML = '<p class="empty">The Grinch is lurking. He hasn\'t struck yet.</p>';
    document.body.classList.remove("saved", "grinch-time");
    $("grinch-panel").classList.remove("struck");
  }

  // ---------- story beats: narrator caption, act progress, title card ----------
  const PHONE_IDLE = '<div class="ntf idle">🔕 No requests. Gifts over the cap buzz here.</div>';
  function narrate(text, cls = "") {
    const n = $("narrator");
    $("narration").textContent = text;
    n.className = `narrator ${cls}`; void n.offsetWidth; n.classList.add("tick");
  }
  function setProgress(act) {
    document.querySelectorAll("#acts li").forEach((li) => {
      const n = Number(li.dataset.act);
      li.className = n < act ? "done" : n === act ? "now" : "";
    });
  }
  let tcTimer;
  function titleCard(ev) {
    const t = $("titlecard");
    const m = String(ev.title).match(/^(Act \d+|Epilogue):\s*(.*)$/);
    t.querySelector(".tc-num").textContent = m ? m[1] : `Act ${ev.act}`;
    t.querySelector(".tc-title").textContent = m ? m[2] : ev.title;
    t.querySelector(".tc-sub").textContent = ev.subtitle || "";
    t.className = `titlecard a${ev.act}`; void t.offsetWidth; t.classList.add("show");
    clearTimeout(tcTimer); tcTimer = setTimeout(() => t.classList.remove("show"), 2400);
  }

  function feed(html, cls = "") {
    const li = document.createElement("li");
    li.className = cls; li.innerHTML = html;
    $("feed").appendChild(li);
    $("feed").scrollTop = $("feed").scrollHeight;
    if (cls !== "actline") narrate([...li.childNodes].map((n) => n.textContent).join(" ").replace(/\s+/g, " ").trim(), cls);
  }

  // ---------- pass tree (SVG) ----------
  const SVGNS = "http://www.w3.org/2000/svg";
  const NODE_W = 262, NODE_H = 126, GAP_X = 26, GAP_Y = 64, PAD = 14;
  const seen = new Map(); // pass_id -> last status, to animate new nodes and status changes
  const decoys = new Map(); // pass_id -> planted | stolen | tripped
  const naughty = new Set(); // passes the Grinch alarm revoked (the rest were just grounded by Santa)
  const waiting = new Set(); // holders whose purchase is waiting on Santa's phone

  function svg(tag, attrs = {}, text) {
    const el = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    if (text !== undefined) el.textContent = text;
    return el;
  }

  function keyLine(p) {
    const parts = [];
    if (p.limits && p.limits.CARD) parts.push(`💳 CARD ≤ ${dollars(p.limits.CARD)}`);
    p.keys.filter((k) => !(k === "CARD" && p.limits && p.limits.CARD)).forEach((k) => parts.push(k));
    const line = parts.join(" · ") || "no keys";
    return line.length > 27 ? line.slice(0, 26) + "…" : line;
  }

  // Worst case if this elf were hijacked right now: what could the Grinch actually do?
  function worstCase(p) {
    if (p.status !== "active") return { text: "worst case: $0 (pass closed)", cents: 0 };
    const cap = p.limits && p.limits.CARD;
    const money = p.keys.includes("CARD") ? (cap ? cap : Infinity) : 0;
    const other = p.keys.filter((k) => k !== "CARD");
    const m = money === Infinity ? "unlimited $" : dollars(money);
    return { text: `worst case: ${m}${other.length ? " + " + other.join(", ").toLowerCase() : ""}`, cents: money };
  }

  function layout() {
    const kids = {};
    const ids = new Set(passes.map((p) => p.pass_id));
    passes.forEach((p) => { const parent = ids.has(p.parent_id) ? p.parent_id : "root"; (kids[parent] ||= []).push(p); });
    const pos = {}; let slot = 0, depthMax = 0;
    const place = (p, depth) => {
      depthMax = Math.max(depthMax, depth);
      const ch = kids[p.pass_id] || [];
      ch.forEach((c) => place(c, depth + 1));
      const x = ch.length ? (pos[ch[0].pass_id].x + pos[ch[ch.length - 1].pass_id].x) / 2 : slot++ * (NODE_W + GAP_X);
      pos[p.pass_id] = { x, y: depth * (NODE_H + GAP_Y) };
    };
    (kids.root || []).forEach((p) => place(p, 0));
    return { kids, pos, width: Math.max(slot, 1) * (NODE_W + GAP_X) - GAP_X, height: (depthMax + 1) * (NODE_H + GAP_Y) - GAP_Y };
  }

  function renderTree() {
    if (!passes.length) return;
    const { pos, width, height } = layout();
    const vbW = width + 2 * PAD;
    const root = svg("svg", { style: `max-width:${vbW}px`, viewBox: `${-PAD} ${-PAD} ${width + 2 * PAD} ${height + 2 * PAD}`, class: "tree-svg", role: "img",
      "aria-label": "Pass tree: each elf's pass hangs off the pass that hired it" });
    const edges = svg("g", { class: "edges" }), nodes = svg("g", { class: "nodes" });
    root.append(edges, nodes);

    passes.forEach((p) => {
      const parent = pos[p.parent_id]; const me = pos[p.pass_id];
      if (!parent || !me) return;
      const x1 = parent.x + NODE_W / 2, y1 = parent.y + NODE_H, x2 = me.x + NODE_W / 2, y2 = me.y, my = (y1 + y2) / 2;
      edges.append(svg("path", { d: `M${x1},${y1} C${x1},${my} ${x2},${my} ${x2},${y2}`, class: `edge ${p.status} ${p.status === "revoked" && !naughty.has(p.pass_id) ? "grounded" : ""}` }));
    });

    passes.forEach((p) => {
      const at = pos[p.pass_id]; if (!at) return;
      const prev = seen.get(p.pass_id);
      const cls = ["pnode", p.status, p.status === "active" && waiting.has(p.holder) ? "waiting" : "", p.status === "revoked" && !naughty.has(p.pass_id) ? "grounded" : "", prev === undefined ? "is-new" : "", prev && prev !== p.status ? "changed" : ""].join(" ");
      seen.set(p.pass_id, p.status);
      const g = svg("g", { class: cls, transform: `translate(${at.x},${at.y})` });
      const isRoot = !pos[p.parent_id];
      g.append(svg("rect", { class: "box", width: NODE_W, height: NODE_H, rx: 12 }));
      g.append(svg("rect", { class: "bar", width: 8, height: NODE_H, rx: 4 }));
      // ribbon: a pass is a wrapped present
      const bad = p.status === "revoked" && naughty.has(p.pass_id);
      const icon = p.status === "revoked" ? (bad ? "🪨" : "🔒") : p.status === "expired" ? "✅" : isRoot ? "🛷" : "🎁";
      g.append(svg("text", { class: "icon", x: 22, y: 38 }, icon));
      g.append(svg("text", { class: "who", x: 56, y: 32 }, p.holder.length > 15 ? p.holder.slice(0, 14) + "…" : p.holder));
      g.append(svg("text", { class: "pid", x: 56, y: 52 }, p.pass_id));
      g.append(svg("text", { class: "keys", x: 22, y: 82 }, keyLine(p)));
      const wc = worstCase(p);
      g.append(svg("line", { class: "sep", x1: 18, x2: NODE_W - 12, y1: 96, y2: 96 }));
      const wtxt = wc.text.length > 31 ? wc.text.slice(0, 30) + "…" : wc.text;
      g.append(svg("text", { class: `worst ${wc.cents === 0 ? "zero" : ""}`, x: 22, y: 115 }, "⚠ " + wtxt));
      const d = decoys.get(p.pass_id);
      if (d) {
        const badge = svg("g", { class: `decoy-badge ${d}`, transform: `translate(${NODE_W - 4},${NODE_H - 14})` });
        badge.append(svg("circle", { cx: -10, cy: -1, r: 12 }), svg("text", { x: -10, y: 4 }, d === "tripped" ? "🚨" : "🎣"));
        badge.append(svg("title", {}, d === "planted" ? "A unique fake card hidden in this pass. Hall Pass never uses it: any use means a leak from here."
          : d === "stolen" ? "The hijacked elf grabbed this decoy. The Grinch thinks it's Santa's card." : "The Grinch used the decoy. The store blocked it and named this pass as the leak."));
        g.append(badge);
      }
      if (p.status === "active" && waiting.has(p.holder)) g.append(svg("text", { class: "wait-txt", x: NODE_W / 2, y: -10 }, "⏳ WAITING FOR SANTA'S SEAL"));
      g.append(svg("title", {}, `${p.holder} (${p.pass_id}), ${p.status}. Keys: ${keyLine(p)}. ${wc.text}.`));
      g.setAttribute("data-testid", `pass-${p.pass_id}`);
      g.setAttribute("aria-label", `${p.holder} pass, ${p.status}, ${wc.text}`);
      if (p.status === "revoked") {
        const stamp = svg("g", { class: `stamp ${bad ? "" : "grounded"}`, transform: `translate(${NODE_W - 70},${NODE_H / 2}) rotate(-12)` });
        stamp.append(svg("rect", { x: -52, y: -16, width: 104, height: 30, rx: 4 }), svg("text", { x: 0, y: 6 }, bad ? "NAUGHTY" : "GROUNDED"));
        g.append(stamp);
      } else if (p.status === "expired") {
        g.append(svg("text", { class: "status-txt", x: NODE_W - 12, y: 24 }, "DELIVERED"));
      } else {
        const b = svg("g", { class: "revoke-btn", "data-pass": p.pass_id, role: "button", tabindex: 0,
          "aria-label": `Revoke ${p.holder}'s pass and every pass under it`, "data-testid": `revoke-${p.pass_id}`,
          transform: `translate(${NODE_W - 72},10)` });
        b.append(svg("rect", { width: 62, height: 22, rx: 6 }), svg("text", { x: 31, y: 15 }, "Revoke"));
        g.append(b);
      }
      nodes.append(g);
    });
    $("tree").replaceChildren(root);
  }

  // ---------- phone buzz ----------
  let buzzTimer;
  function buzz(ev) {
    clearTimeout(buzzTimer); // a quick second approval must not be hidden by the last one's fade-out
    const el = $("buzz");
    el.innerHTML = `<div class="ntf"><b>🎅 Santa's seal needed</b>
      ${esc(ev.holder)} wants <b>${esc(ev.item)}</b> for <b class="amt">${dollars(ev.amount_cents)}</b></div>
      <div class="buzz-label">📳 Buzzing…</div>`;
    el.className = "buzz show";
  }
  function unbuzz(decision) {
    const el = $("buzz");
    if (!el.classList.contains("show")) return;
    el.querySelector(".buzz-label").textContent =
      decision === "approve" ? "✅ Sealed: approved" : decision === "timeout" ? "⌛ No answer: not bought" : "🪨 Denied";
    el.classList.add(decision === "approve" ? "ok" : "no");
    buzzTimer = setTimeout(() => { el.className = "buzz"; el.innerHTML = PHONE_IDLE; }, 2600);
  }

  function showCard(ev) {
    const el = document.createElement("div");
    el.className = "card";
    el.innerHTML = `<div class="why">📜 From Santa's rulebook</div><div class="title">${esc(ev.title)}</div><p class="body">${esc(ev.body)}</p>`;
    $("cards").appendChild(el);
    while ($("cards").children.length > 3) $("cards").firstChild.remove();
    let left = 9000, started = Date.now(), timer;
    const go = () => { started = Date.now(); timer = setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 450); }, left); };
    el.addEventListener("mouseenter", () => { clearTimeout(timer); left -= Date.now() - started; el.classList.add("paused"); });
    el.addEventListener("mouseleave", () => { el.classList.remove("paused"); go(); });
    go();
  }

  const EMOJI = {
    pass_issued: "🎁", pass_expired: "✅", pass_revoked: "🪨", pass_denied: "🚫", key_request: "🔑",
    store_login: "🔐", purchase_request: "🛒", purchase: "🎁", purchase_denied: "🚫", purchase_failed: "⚠️",
    store_refused: "✋", approval_requested: "📳", approval_signed: "🔏", approval_granted: "🔏", approval_denied: "🙅",
    grinch_alarm: "🚨", key_rotated: "🎀", old_key_replayed: "🪨", track: "🛷", track_denied: "🚫", error: "⚠️",
  };
  const ALARM = new Set(["grinch_alarm", "pass_revoked", "pass_denied", "store_refused", "old_key_replayed", "key_rotated",
    "purchase_denied", "purchase_failed", "track_denied", "approval_denied", "error"]);
  const GOOD = new Set(["purchase", "approval_granted", "approval_signed", "store_login"]);

  function handle(ev) {
    switch (ev.type) {
      case "act": {
        const a = $("act");
        a.className = `act a${ev.act}`;
        a.innerHTML = `<div class="act-num">Act ${esc(ev.act)}</div><div class="act-title">${esc(ev.title)}</div><div class="act-sub">${esc(ev.subtitle)}</div>`;
        void a.offsetWidth; a.classList.add("flash");
        setProgress(Number(ev.act)); titleCard(ev); narrate(ev.subtitle || ev.title, "actnar");
        feed(esc(ev.title), "actline");
        document.body.classList.toggle("grinch-time", String(ev.title).toLowerCase().includes("grinch"));
        break;
      }
      case "log": {
        const cls = ALARM.has(ev.kind) ? "alarm" : GOOD.has(ev.kind) ? "good" : "";
        const em = EMOJI[ev.kind] || EMOJI[String(ev.kind || "").replace(/_.*$/, "")] || "•";
        feed(`<span class="em">${em}</span><span class="actor">${esc(ev.actor || "-")}</span>${esc(ev.msg)}`, cls);
        break;
      }
      case "card": showCard(ev); break;
      case "tree": passes = ev.passes; renderTree(); break;
      case "approval_pending":
        waiting.add(ev.holder); renderTree();
        narrate(`📳 ${ev.holder} wants ${ev.item} for ${dollars(ev.amount_cents)}: over the cap, so Santa's phone buzzes.`, "wait");
        $("approvals").innerHTML = `<div class="approval" id="apr-${esc(ev.req_id)}">
          <div><small>order ${esc(ev.order_id)} · request ${esc(ev.req_id)} · via ntfy</small></div>
          <div class="actions"><button class="approve" data-req="${esc(ev.req_id)}" data-d="approve">Approve</button>
          <button class="deny" data-req="${esc(ev.req_id)}" data-d="deny">Deny</button></div></div>`;
        buzz(ev);
        break;
      case "approval_resolved":
        waiting.clear(); renderTree();
        $("approvals").innerHTML = `<p class="empty">${esc(ev.req_id)}: <strong>${esc(ev.decision)}</strong> via ${esc(ev.via)}</p>`;
        unbuzz(ev.decision);
        break;
      case "purchase":
        // the "bought …" log line already hit the feed; here we close out the approval it needed (incl. an
        // elf's ask-first preapproval, where buy() reuses the order id and the phone isn't buzzed again)
        if (ev.approved_by) {
          $("approvals").innerHTML = `<p class="empty">🎁 <strong>${esc(ev.item)}</strong> bought for ${dollars(ev.amount_cents)}
            · order ${esc(ev.order_id)} · approved via ${esc(ev.approved_by)}</p>`;
        }
        break;
      case "grinch":
        (ev.revoked || []).forEach((id) => naughty.add(id)); renderTree();
        feed(`🚨 <strong>Grinch alarm</strong>: revoked ${esc((ev.revoked || []).join(", ") || "nothing")}; rotated ${esc((ev.rotated || []).join(", ") || "nothing")}`, "alarm");
        break;
      case "decoy":
        decoys.set(ev.pass_id, ev.state); renderTree();
        if (ev.state === "stolen") showDecoyButton(ev);
        if (ev.state === "tripped") decoyCaught(ev);
        break;
      case "config": showSettings(ev); break;
      case "grinch_view":
        $("grinch-panel").classList.add("struck");
        $("grinch").innerHTML = `<dl>
          <dt>Hijacked</dt><dd>${esc(ev.holder)}</dd>
          <dt>Got</dt><dd>${esc((ev.got || []).join("; "))}</dd>
          <dt>Keys usable</dt><dd>${(ev.keys_usable || []).length ? esc(ev.keys_usable.join(", ")) : "none"}</dd>
          <dt>Secret values</dt><dd class="zero">${esc(ev.secret_values)}</dd></dl>
          <div class="cancant"><div class="can"><div class="lbl">Stolen key CAN</div><ul>${(ev.keys_usable || []).length
            ? ev.keys_usable.map((k) => `<li>use ${esc(k)}</li>`).join("") : "<li>nothing at all</li>"}</ul></div>
          <div class="cant"><div class="lbl">Stolen key CAN'T</div><ul><li>read any secret value</li><li>spend past the cap</li>
            <li>reuse the old key (401, rotated)</li><li>reach any pass above it</li></ul></div></div>
          ${ev.secret_values === 0 && !(ev.keys_usable || []).length ? '<div class="coal">🪨 All the Grinch got was a lump of coal.</div>' : ""}
          ${blastRadius(ev)}
          <div id="decoy-slot">${decoys.get(ev.pass_id) === "stolen" ? decoyButtonHtml(ev.holder) : ""}</div>`;
        break;
      case "receipt_replay": {
        const li = document.createElement("li");
        li.textContent = ev.line; li.className = "flash";
        $("receipts").appendChild(li);
        $("receipts").scrollTop = $("receipts").scrollHeight;
        break;
      }
      case "story_done":
        feed(ev.ok ? "🎄 Christmas saved. Every check passed." : "Story finished with a failed check.", ev.ok ? "good" : "alarm");
        document.body.classList.remove("grinch-time");
        if (ev.ok) { document.body.classList.add("saved"); setTimeout(() => document.body.classList.remove("saved"), 6000); }
        $("run").disabled = false; $("run").textContent = "🛷 Run Christmas Eve again";
        break;
      default: // an event type this dashboard doesn't know yet: show it rather than drop it
        if (ev.msg) feed(`<span class="actor">${esc(ev.actor || ev.type)}</span>${esc(ev.msg)}`);
    }
  }

  // ---------- decoy (honeytoken) ----------
  function decoyButtonHtml(holder) {
    return `<button id="use-decoy" class="decoy-btn" data-testid="grinch-use-decoy"
      aria-label="Make the Grinch try the card he stole">💳 Make the Grinch use the card he stole from ${esc(holder)}</button>
      <p class="decoy-hint">He thinks it's Santa's card. It's a decoy only that elf's pass ever had.</p>`;
  }
  function showDecoyButton(ev) { const slot = $("decoy-slot"); if (slot) slot.innerHTML = decoyButtonHtml(ev.holder); }
  function decoyCaught(ev) {
    const slot = $("decoy-slot");
    const html = `<div class="caught"><div class="big">🎣 CAUGHT</div>
      The store blocked a <b>$999.99</b> sled upgrade paid with the decoy card.<br>
      Only <b>${esc(ev.holder)}</b>'s pass ever held that card, so that's exactly where the leak came from.</div>`;
    if (slot) slot.innerHTML = html;
    feed(`🎣 <strong>Decoy tripped</strong>: the leak came from ${esc(ev.holder)}'s pass`, "alarm");
  }

  // ---------- worst case: without vs with Hall Pass ----------
  function blastRadius(ev) {
    const cfgLimit = settingsNow.approval_limit_cents;
    return `<div class="blast"><div class="col bad"><div class="lbl">Without Hall Pass</div>
        <div class="amt">∞</div><div>Santa's card (no limit), store login, tracking. Forever.</div></div>
      <div class="col good"><div class="lbl">With Hall Pass</div>
        <div class="amt">$0</div><div>${ev.keys_usable.length ? esc(ev.keys_usable.join(", ")) : "No keys"}. Pass revoked, card rotated${cfgLimit ? `, spending capped at ${dollars(cfgLimit)}` : ""}.</div></div></div>`;
  }

  // ---------- Santa's Control Panel ----------
  let presets = null, settingsNow = {};
  const cp = () => $("control");
  function giftRow(g = { item: "", for: "", amount_cents: 2000 }) {
    const li = document.createElement("li");
    li.className = "gift-row";
    li.innerHTML = `<input class="g-item" list="gift-ideas" value="${esc(g.item)}" placeholder="gift" aria-label="Gift">
      <input class="g-for" value="${esc(g.for)}" placeholder="for" aria-label="Who it's for">
      <span class="dollar">$</span><input class="g-price" type="number" min="1" step="1" value="${Math.round(g.amount_cents / 100)}" aria-label="Price in dollars">
      <span class="needs"></span>
      <button class="ghost rm" aria-label="Remove gift" title="Remove">✕</button>`;
    return li;
  }
  function fillPanel(c) {
    $("wishlist").replaceChildren(...c.wishlist.map(giftRow));
    $("limit").value = c.approval_limit_cents / 100;
    $("budget").value = c.chief_budget_cents / 100;
    $("minutes").value = c.pass_minutes;
    $("note").value = c.grinch_note;
    $("decoys-on").checked = !!c.decoys;
    refreshPanel();
  }
  function readPanel() {
    return {
      wishlist: [...document.querySelectorAll(".gift-row")].map((r) => ({
        item: r.querySelector(".g-item").value.trim(), for: r.querySelector(".g-for").value.trim(),
        amount_cents: Math.round(parseFloat(r.querySelector(".g-price").value || "0") * 100) })).filter((g) => g.item),
      approval_limit_cents: Math.round(parseFloat($("limit").value) * 100),
      chief_budget_cents: Math.round(parseFloat($("budget").value) * 100),
      pass_minutes: parseInt($("minutes").value, 10),
      grinch_note: $("note").value,
      decoys: $("decoys-on").checked,
    };
  }
  function refreshPanel() {
    const c = readPanel();
    $("limit-val").textContent = dollars(c.approval_limit_cents);
    $("budget-val").textContent = dollars(c.chief_budget_cents);
    document.querySelectorAll(".gift-row").forEach((r) => {
      const cents = Math.round(parseFloat(r.querySelector(".g-price").value || "0") * 100);
      const over = cents > c.approval_limit_cents;
      const n = r.querySelector(".needs");
      n.textContent = over ? "📳 needs Santa's seal" : "✓ auto";
      n.className = "needs " + (over ? "over" : "ok");
    });
    if (presets) $("note-preview").textContent = `“${presets.grinch_notes[c.grinch_note] || ""}”`;
  }
  function showSettings(c) {
    settingsNow = c;
    $("settings-chips").innerHTML = [
      `limit ${dollars(c.approval_limit_cents)}`, `chief budget ${dollars(c.chief_budget_cents)}`,
      `passes last ${c.pass_minutes} min`, `${c.wishlist.length} gifts`, c.decoys ? "🎣 decoys on" : "decoys off",
    ].map((t) => `<span class="chip-s">${esc(t)}</span>`).join("");
  }
  async function loadPresets() {
    try {
      presets = await (await fetch("/api/demo/presets")).json();
      $("gift-ideas").innerHTML = presets.gift_ideas.map((g) => `<option value="${esc(g.item)}">`).join("");
      $("note").innerHTML = Object.keys(presets.grinch_notes).map((k) =>
        `<option value="${esc(k)}">${esc({ customs_fee: "Fake customs fee", fake_santa: "Fake message from Santa", refund_scam: "Fake refund" }[k] || k)}</option>`).join("");
      fillPanel(presets.defaults);
    } catch (e) { /* panel stays hidden-ish; run still works with defaults */ }
  }
  document.addEventListener("input", (e) => { if (e.target.closest("#control")) refreshPanel(); });

  async function poll() {
    try {
      const r = await fetch(`/api/events?since=${seq}`);
      const data = await r.json();
      if (data.run !== run) { run = data.run; reset(); return; }
      for (const ev of data.events) { seq = ev.seq; try { handle(ev); } catch (e) { console.error("event", ev.type, e); } }
    } catch (e) { /* broker restarting; keep polling */ }
    finally { setTimeout(poll, 400); }
  }

  document.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-pass], [data-req], #run, #replay, #use-decoy, #surprise, #defaults, #add-gift, .rm");
    if (!t) return;
    if (t.id === "run") {
      t.disabled = true; t.textContent = "🛷 Sleigh in the air…";
      const r = await fetch("/api/story/start", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(readPanel()) });
      if (!r.ok) { t.disabled = false; t.textContent = "🛷 Start Christmas Eve"; }
      else { cp().open = false; }
    } else if (t.id === "use-decoy") {
      t.disabled = true; t.textContent = "💳 Swiping…";
      const r = await fetch("/api/grinch/use-decoy", { method: "POST" }).catch(() => null);
      if (!r || !r.ok) { t.disabled = false; t.textContent = "💳 Try the stolen card again"; }
    } else if (t.id === "surprise") {
      fillPanel(await (await fetch(`/api/demo/surprise?seed=${Math.floor(Math.random() * 1e9)}`)).json());
      cp().classList.remove("shuffle"); void cp().offsetWidth; cp().classList.add("shuffle");
    } else if (t.id === "defaults") {
      if (presets) fillPanel(presets.defaults);
    } else if (t.id === "add-gift") {
      if (document.querySelectorAll(".gift-row").length < 6) $("wishlist").appendChild(giftRow()); refreshPanel();
    } else if (t.classList.contains("rm")) {
      t.closest(".gift-row").remove(); refreshPanel();
    } else if (t.id === "replay") {
      $("receipts").innerHTML = "";
      await fetch("/api/replay", { method: "POST" });
    } else if (t.dataset.req) {
      await fetch(`/api/approvals/${t.dataset.req}/${t.dataset.d}`, { method: "POST" });
    } else if (t.dataset.pass) {
      await fetch(`/api/revoke/${t.dataset.pass}`, { method: "POST" });
    }
  });

  document.addEventListener("keydown", (e) => {  // keyboard + agent friendly: Enter/Space on SVG buttons
    if ((e.key === "Enter" || e.key === " ") && e.target.matches && e.target.matches(".revoke-btn")) { e.preventDefault(); e.target.dispatchEvent(new MouseEvent("click", { bubbles: true })); }
  });
  fetch("/api/state").then((r) => r.json()).then((s) => { $("mode").textContent = `mode: ${s.mode}`; });
  loadPresets();
  poll();
})();
