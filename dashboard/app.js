// Hall Pass dashboard: polls /api/events and renders the story. Owned by feat/dashboard-story.
// TODO(feat/dashboard-story): draw the pass tree as an SVG with animated edges; add a mid-story screenshot to DEMO.md.
(() => {
  const $ = (id) => document.getElementById(id);
  let seq = 0;
  let run = 0;
  let passes = [];

  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const dollars = (c) => "$" + (c / 100).toFixed(2);

  function reset() {
    seq = 0; passes = [];
    $("feed").innerHTML = ""; $("receipts").innerHTML = ""; $("cards").innerHTML = "";
    $("tree").innerHTML = '<p class="empty">No passes yet. Elves hold nothing until a job starts.</p>';
    $("approvals").innerHTML = '<p class="empty">Nothing waiting on your phone.</p>';
    $("grinch").innerHTML = '<p class="empty">The Grinch hasn\'t struck yet.</p>';
    $("grinch-panel").classList.remove("struck");
  }

  function feed(html, cls = "") {
    const li = document.createElement("li");
    li.className = cls; li.innerHTML = html;
    $("feed").appendChild(li);
    $("feed").scrollTop = $("feed").scrollHeight;
  }

  function renderTree() {
    if (!passes.length) return;
    const kids = {};
    passes.forEach((p) => { (kids[p.parent_id || "root"] ||= []).push(p); });
    const node = (p) => {
      const limit = p.limits.CARD ? `<span class="chip">CARD ≤ ${dollars(p.limits.CARD)}</span>` : "";
      const keys = p.keys.filter((k) => !(k === "CARD" && p.limits.CARD)).map((k) => `<span class="chip">${esc(k)}</span>`).join("");
      const btn = p.status === "active" ? `<button class="revoke" data-pass="${esc(p.pass_id)}">Revoke</button>` : "";
      const children = (kids[p.pass_id] || []).map(node).join("");
      return `<li><div class="node ${p.status}"><span class="status">${p.status}</span>
        <span class="who">${esc(p.holder)}</span><span class="pid">${esc(p.pass_id)}</span>
        <div class="chips">${limit}${keys} ${btn}</div></div>${children ? `<ul>${children}</ul>` : ""}</li>`;
    };
    $("tree").innerHTML = `<ul>${(kids.root || []).map(node).join("")}</ul>`;
  }

  function showCard(ev) {
    const el = document.createElement("div");
    el.className = "card";
    el.innerHTML = `<div class="why">Why we did this</div><div class="title">${esc(ev.title)}</div><p class="body">${esc(ev.body)}</p>`;
    $("cards").appendChild(el);
    while ($("cards").children.length > 3) $("cards").firstChild.remove();
    setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 450); }, 9000);
  }

  const ALARM = new Set(["grinch_alarm", "pass_revoked", "pass_denied", "store_refused", "old_key_replayed", "key_rotated", "error"]);
  const GOOD = new Set(["purchase", "approval_granted", "approval_signed", "store_login"]);

  function handle(ev) {
    switch (ev.type) {
      case "act": {
        const a = $("act");
        a.className = `act a${ev.act} flash`;
        a.innerHTML = `<div class="act-title">${esc(ev.title)}</div><div class="act-sub">${esc(ev.subtitle)}</div>`;
        feed(esc(ev.title), "actline");
        break;
      }
      case "log": {
        const cls = ALARM.has(ev.kind) ? "alarm" : GOOD.has(ev.kind) ? "good" : "";
        feed(`<span class="actor">${esc(ev.actor || "-")}</span>${esc(ev.msg)}`, cls);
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
        break;
      case "approval_resolved":
        $("approvals").innerHTML = `<p class="empty">${esc(ev.req_id)}: <strong>${esc(ev.decision)}</strong> via ${esc(ev.via)}</p>`;
        break;
      case "grinch":
        feed(`🚨 <strong>Grinch alarm</strong>: revoked ${esc(ev.revoked.join(", "))}; rotated ${esc(ev.rotated.join(", ") || "nothing")}`, "alarm");
        break;
      case "grinch_view":
        $("grinch-panel").classList.add("struck");
        $("grinch").innerHTML = `<dl>
          <dt>Hijacked</dt><dd>${esc(ev.holder)}</dd>
          <dt>Got</dt><dd>${esc(ev.got.join("; "))}</dd>
          <dt>Keys usable</dt><dd>${ev.keys_usable.length ? esc(ev.keys_usable.join(", ")) : "none"}</dd>
          <dt>Secret values</dt><dd class="zero">${ev.secret_values}</dd></dl>`;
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
        $("run").disabled = false; $("run").textContent = "Run it again";
        break;
    }
  }

  async function poll() {
    try {
      const r = await fetch(`/api/events?since=${seq}`);
      const data = await r.json();
      if (data.run !== run) { run = data.run; reset(); return; }
      for (const ev of data.events) { seq = ev.seq; handle(ev); }
    } catch (e) { /* broker restarting; keep polling */ }
    finally { setTimeout(poll, 400); }
  }

  document.addEventListener("click", async (e) => {
    const t = e.target;
    if (t.id === "run") {
      t.disabled = true; t.textContent = "Story running…";
      const r = await fetch("/api/story/start", { method: "POST" });
      if (!r.ok) { t.disabled = false; t.textContent = "Run the story"; }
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
