(function () {
  const body = document.body, panel = document.getElementById("cm-activity");
  const wide = () => window.matchMedia("(min-width: 1280px)").matches;
  let pref = null; try { pref = localStorage.getItem("cm-act"); } catch (e) {}
  const setOpen = on => { body.classList.toggle("act-open", on); try { localStorage.setItem("cm-act", on ? "open" : "closed"); } catch (e) {} if (on) poll(); };
  body.classList.toggle("act-open", wide() && pref === "open");
  document.getElementById("act-toggle").addEventListener("click", () => setOpen(true));
  document.getElementById("act-close").addEventListener("click", () => setOpen(false));
  document.addEventListener("click", e => { if (e.target.closest("[data-activity]")) setOpen(true); });
  document.addEventListener("cm-fetching", () => { if (wide()) setOpen(true); else poll(); });      // a small screen has no room beside the page
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const ago = ts => { const s = Math.max(0, Math.round(Date.now() / 1000 - ts)); return s < 60 ? "just now" : s < 3600 ? Math.round(s / 60) + " min ago" : Math.round(s / 3600) + " h ago"; };
  let timer = null;
  function paint(d) {
    const g = document.getElementById("act-groq"); g.replaceChildren(el("h4", null, "The AI (Groq)"));
    const gs = d.groq.state === "on" ? "On" + (d.groq.strict ? ", strict" : "") : d.groq.state === "paused" ? "Paused" : "No key saved";
    g.append(el("div", null, gs + (d.groq.state === "on" ? " · " + d.groq.model : "")));
    if (d.groq.paused_until) { const t = new Date(d.groq.paused_until * 1000); g.append(el("small", "muted", "Free limit used up. Resting until " + t.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}) + "; the other games wait until then.")); }
    const sp = document.getElementById("act-pass");
    if (sp) { sp.replaceChildren(el("h4", null, "Stats pass"));
      sp.append(el("div", null, d.stats_pass ? "Active until " + new Date(d.stats_pass * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"}) + ". League fetches bring their stats now." : "None yet."));
      if (!d.stats_pass) sp.append(el("small", "warn", "The next fetch gets one by itself: click the new CodeMatch button on the match page that opens."));
    }
    if (d.cover) g.append(el("small", "muted", "Stats for " + d.cover[0] + " of " + d.cover[1] + " games on Value Singles."));
    const jb = document.getElementById("act-job");
    if (d.job) {
      jb.hidden = false; jb.replaceChildren(el("h4", null, "Fetch: " + d.job.label));
      const run = d.job.status === "waiting" || d.job.status === "fetching";
      const base = d.job.stats_job ? Math.max(d.job.stats_total, d.job.total) : d.job.total;
      const pct = base ? Math.min(100, Math.round(100 * d.job.received / base)) : 0;
      const live = d.job.stats_job
        ? d.job.received + " of " + base + " stats answers in so far. Each game's first answer asks for more about its teams, so the total grows for a while and then stops."
        : d.job.received + " of " + d.job.total + " in";
      jb.append(el("div", null, run ? (d.job.status === "waiting" ? "Waiting for the CodeMatch button" : live) : (d.job.summary || "Finished")));
      if (run) { const bar = el("div", "act-bar"); const i = el("i"); i.style.width = pct + "%"; bar.append(i); jb.append(bar); }
      if (d.job.stats_total && !d.job.stats_job) jb.append(el("small", "muted", "Stats: " + d.job.stats_received + " of " + d.job.stats_total));
      if (d.job.stats_empty) jb.append(el("small", "muted", d.job.stats_empty + " stats answers were empty: Sportradar has nothing yet for those teams, seasons or matches. Nothing is wrong with them."));
      if (d.job.stats_note) jb.append(el("small", "warn", d.job.stats_note));
      if (d.job.failed) jb.append(el("small", "muted", d.job.failed + " could not be read"));
      (d.job.problems || []).forEach(p => jb.append(el("small", "muted", p)));
    } else { jb.hidden = true; }
    const list = document.getElementById("act-list"); list.replaceChildren();
    d.items.forEach(it => { const li = el("li", it.state); li.append(el("span", null, it.title)); if (it.detail) li.append(el("small", null, it.detail));
      if (it.games.length) { const ul = el("ul", "act-games"); it.games.forEach(g => { const row = el("li", g.state); row.append(el("b", null, g.match), el("small", null, g.said || (it.state === "running" ? "the AI is looking at it now" : "not decided"))); ul.append(row); }); li.append(ul); }
      li.append(el("small", null, ago(it.ended || it.ts))); list.append(li); });
    document.getElementById("act-empty").hidden = d.items.length > 0 || !!d.job;
    const live = d.items.some(i => i.state === "running") || (d.job && (d.job.status === "fetching" || d.job.status === "waiting"));
    ["act-dot", "act-dot2"].forEach(id => document.getElementById(id).classList.toggle("live", !!live));
    return live;
  }
  function poll() {
    clearTimeout(timer);
    if (document.hidden) { timer = setTimeout(poll, 8000); return; }
    fetch(document.getElementById("cm-activity").dataset.feed, { headers: { Accept: "application/json" } }).then(r => r.json())
      .then(d => { window.cmListening = !!d.listening; const tab = document.getElementById("act-tab"); if (tab) tab.textContent = d.listening ? "SportyBet tab connected" : ""; timer = setTimeout(poll, paint(d) ? 2500 : 9000); }).catch(() => { timer = setTimeout(poll, 15000); });
  }
  const w = document.querySelector("[data-ai-work]");           // the AI is checking what this page will show
  if (w) { const out = w.querySelector(".ai-left"), look = async () => {
    let s; try { s = await (await fetch(w.dataset.aiWork)).json(); } catch (e) { setTimeout(look, 5000); return; }
    if (!s.on) { location.reload(); return; }
    if (out && s.left) out.textContent = s.left + " left.";
    setTimeout(look, 2000); }; setTimeout(look, 1000); }
  poll();
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
})();
