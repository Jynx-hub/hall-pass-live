// Hall Pass dashboard: polls /api/events and renders the story. Owned by feat/dashboard-story.
(() => {
  const $ = (id) => document.getElementById(id);
  let seq = 0;
  let run = 0;
  let passes = [];

  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const dollars = (c) => "$" + (c / 100).toFixed(2);

  function reset() {
    seq = 0; passes = []; seen.clear(); naughty.clear(); $("buzz").className = "buzz";
    $("feed").innerHTML = ""; $("receipts").innerHTML = ""; $("cards").innerHTML = "";
    $("tree").innerHTML = '<p class="empty">No presents wrapped yet. Elves hold nothing until a job starts.</p>';
    $("approvals").innerHTML = '<p class="empty">Nothing waiting for Santa\'s seal. Gifts over $50 buzz his phone.</p>';
    $("grinch").innerHTML = '<p class="empty">The Grinch is lurking. He hasn\'t struck yet.</p>';
    document.body.classList.remove("saved", "grinch-time");
    $("grinch-panel").classList.remove("struck");
  }

  function feed(html, cls = "") {
    const li = document.createElement("li");
    li.className = cls; li.innerHTML = html;
    $("feed").appendChild(li);
    $("feed").scrollTop = $("feed").scrollHeight;
  }

  // ---------- pass tree (SVG) ----------
  const SVGNS = "http://www.w3.org/2000/svg";
  const NODE_W = 262, NODE_H = 104, GAP_X = 26, GAP_Y = 64, PAD = 14;
  const seen = new Map(); // pass_id -> last status, to animate new nodes and status changes
  const naughty = new Set(); // passes the Grinch alarm revoked (the rest were just grounded by Santa)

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
      const cls = ["pnode", p.status, p.status === "revoked" && !naughty.has(p.pass_id) ? "grounded" : "", prev === undefined ? "is-new" : "", prev && prev !== p.status ? "changed" : ""].join(" ");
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
      if (p.status === "revoked") {
        const stamp = svg("g", { class: `stamp ${bad ? "" : "grounded"}`, transform: `translate(${NODE_W - 70},${NODE_H / 2}) rotate(-12)` });
        stamp.append(svg("rect", { x: -52, y: -16, width: 104, height: 30, rx: 4 }), svg("text", { x: 0, y: 6 }, bad ? "NAUGHTY" : "GROUNDED"));
        g.append(stamp);
      } else if (p.status === "expired") {
        g.append(svg("text", { class: "status-txt", x: NODE_W - 12, y: 24 }, "DELIVERED"));
      } else {
        const b = svg("g", { class: "revoke-btn", "data-pass": p.pass_id, transform: `translate(${NODE_W - 72},10)` });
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
    el.innerHTML = `<div class="phone"><div class="notch"></div><div class="ntf"><b>🎅 Santa's seal needed</b>
      ${esc(ev.holder)} wants <b>${esc(ev.item)}</b> for <b>${dollars(ev.amount_cents)}</b></div></div>
      <div class="buzz-label">📳 Buzzing your phone…</div>`;
    el.className = "buzz show";
  }
  function unbuzz(decision) {
    const el = $("buzz");
    if (!el.classList.contains("show")) return;
    el.querySelector(".buzz-label").textContent =
      decision === "approve" ? "✅ Sealed: approved" : decision === "timeout" ? "⌛ No answer: not bought" : "🪨 Denied";
    el.classList.add(decision === "approve" ? "ok" : "no");
    buzzTimer = setTimeout(() => { el.className = "buzz"; }, 1600);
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
        $("approvals").innerHTML = `<div class="approval" id="apr-${esc(ev.req_id)}">
          <div><strong>📱 ${esc(ev.holder)}</strong> wants <strong>${esc(ev.item)}</strong> for <strong>${dollars(ev.amount_cents)}</strong><br>
          <small>order ${esc(ev.order_id)} · request ${esc(ev.req_id)} · sent to your phone via ntfy</small></div>
          <div class="actions"><button class="approve" data-req="${esc(ev.req_id)}" data-d="approve">Approve</button>
          <button class="deny" data-req="${esc(ev.req_id)}" data-d="deny">Deny</button></div></div>`;
        buzz(ev);
        break;
      case "approval_resolved":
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
      case "grinch_view":
        $("grinch-panel").classList.add("struck");
        $("grinch").innerHTML = `<dl>
          <dt>Hijacked</dt><dd>${esc(ev.holder)}</dd>
          <dt>Got</dt><dd>${esc((ev.got || []).join("; "))}</dd>
          <dt>Keys usable</dt><dd>${(ev.keys_usable || []).length ? esc(ev.keys_usable.join(", ")) : "none"}</dd>
          <dt>Secret values</dt><dd class="zero">${esc(ev.secret_values)}</dd></dl>
          ${ev.secret_values === 0 && !(ev.keys_usable || []).length ? '<div class="coal">🪨 All the Grinch got was a lump of coal.</div>' : ""}`;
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
    const t = e.target.closest("[data-pass], [data-req], #run, #replay");
    if (!t) return;
    if (t.id === "run") {
      t.disabled = true; t.textContent = "🛷 Sleigh in the air…";
      const r = await fetch("/api/story/start", { method: "POST" });
      if (!r.ok) { t.disabled = false; t.textContent = "🛷 Start Christmas Eve"; }
    } else if (t.id === "replay") {
      $("receipts").innerHTML = "";
      await fetch("/api/replay", { method: "POST" });
    } else if (t.dataset.req) {
      await fetch(`/api/approvals/${t.dataset.req}/${t.dataset.d}`, { method: "POST" });
    } else if (t.dataset.pass) {
      await fetch(`/api/revoke/${t.dataset.pass}`, { method: "POST" });
    }
  });

  fetch("/api/state").then((r) => r.json()).then((s) => { $("mode").textContent = `mode: ${s.mode}`; });
  poll();
})();
