// Stats tab: how many ads went up on Facebook each day, by week (Sunday to Saturday) or by month.
// Days are the phone's own calendar days. The scale runs 0-8 with a dashed line at the daily limit (6),
// and only grows past 8 if a day ever goes higher.
(() => {
  const $ = (id) => document.getElementById(id);
  const state = { period: "week", offset: 0, picked: null, posted: [], limit: 6 };
  const dayKey = (d) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
  const startOfDay = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const fmt = (d, o) => d.toLocaleDateString(undefined, o);
  const CHART_H = 220;   // px, the same as .stats-chart in style.css

  function daysFor(offset) {
    const today = startOfDay(new Date());
    if (state.period === "week") {
      const start = new Date(today);
      start.setDate(today.getDate() - today.getDay() + offset * 7);
      return Array.from({ length: 7 }, (_, i) => new Date(start.getFullYear(), start.getMonth(), start.getDate() + i));
    }
    const first = new Date(today.getFullYear(), today.getMonth() + offset, 1);
    const n = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate();
    return Array.from({ length: n }, (_, i) => new Date(first.getFullYear(), first.getMonth(), i + 1));
  }

  function counted(days) {
    const byDay = {};
    for (const p of state.posted) (byDay[dayKey(p.when)] ||= []).push(p);
    return days.map((d) => ({ d, cars: byDay[dayKey(d)] || [] }));
  }

  function render() {
    const data = counted(daysFor(state.offset));
    const total = data.reduce((sum, x) => sum + x.cars.length, 0);
    const before = counted(daysFor(state.offset - 1)).reduce((sum, x) => sum + x.cars.length, 0);
    const today = startOfDay(new Date());
    const elapsed = data.filter((x) => x.d <= today).length || data.length;
    const best = data.reduce((b, x) => (x.cars.length > b.cars.length ? x : b), data[0]);
    const first = data[0].d, last = data[data.length - 1].d;

    $("stats-range").textContent = state.period === "week"
      ? `${fmt(first, { month: "short", day: "numeric" })} – ${fmt(last, { month: "short", day: "numeric" })}`
      : fmt(first, { month: "long", year: "numeric" });
    $("stats-next").disabled = state.offset >= 0;
    $("stats-total").textContent = total;
    const diff = total - before;
    $("stats-vs").textContent = `${diff >= 0 ? "+" : ""}${diff} vs last ${state.period}`;
    $("stats-avg").textContent = (total / elapsed).toFixed(1);
    $("stats-best").textContent = best.cars.length;
    $("stats-bestday").textContent = best.cars.length ? fmt(best.d, { weekday: "short", month: "short", day: "numeric" }) : "—";

    const limit = state.limit;
    const top = Math.max(8, Math.ceil(Math.max(...data.map((x) => x.cars.length)) / 2) * 2);
    const cols = `repeat(${data.length}, minmax(0, 1fr))`;
    const chart = $("stats-chart");
    chart.style.gridTemplateColumns = cols;
    $("stats-x").style.gridTemplateColumns = cols;
    $("stats-grid").replaceChildren(...Array.from({ length: top / 2 + 1 }, (_, i) => i * 2).map((v) => {
      const line = document.createElement("div");
      line.style.bottom = `${(v / top) * 100}%`;
      if (v === limit) line.className = "limit";
      line.innerHTML = `<span>${v}</span>${v === limit ? `<em>Max ${limit} a day</em>` : ""}`;
      return line;
    }));
    chart.querySelectorAll(".stats-col").forEach((c) => c.remove());
    chart.classList.toggle("picking", state.picked !== null);
    data.forEach((x, i) => {
      const n = x.cars.length;
      const col = document.createElement("button");
      col.type = "button";
      col.className = "stats-col" + (n ? "" : " zero") + (+x.d === +today ? " today" : "")
        + (n > limit ? " over" : "") + (state.picked === i ? " picked" : "");
      // Pixel heights: Safari gives a percentage height inside a grid button nothing to resolve against.
      const h = n ? Math.max(3, Math.round((n / top) * CHART_H)) : 2;
      // Set sizes through el.style: the page's CSP (style-src 'self') blocks inline style="" attributes.
      const bar = Object.assign(document.createElement("span"), { className: "stats-bar" });
      bar.style.height = `${h}px`;
      col.append(bar);
      if (n && state.period === "week") {
        const val = Object.assign(document.createElement("span"), { className: "stats-val", textContent: n });
        val.style.bottom = `${h + 4}px`;
        col.append(val);
      }
      col.setAttribute("aria-label", `${fmt(x.d, { weekday: "long", month: "short", day: "numeric" })}: ${n} posted`);
      col.addEventListener("click", () => { state.picked = state.picked === i ? null : i; render(); });
      chart.append(col);
    });
    $("stats-x").replaceChildren(...data.map((x) => {
      const label = document.createElement("span");
      if (+x.d === +today) label.className = "today";
      label.textContent = state.period === "week" ? fmt(x.d, { weekday: "short" })
        : [1, 8, 15, 22, 29].includes(x.d.getDate()) ? x.d.getDate() : "";
      return label;
    }));

    const tip = $("stats-tip");
    const p = state.picked !== null && data[state.picked];
    if (!p) { tip.textContent = "Tap a bar to see the cars posted that day."; return; }
    const head = document.createElement("b");
    head.textContent = `${fmt(p.d, { weekday: "long", month: "short", day: "numeric" })} · ${p.cars.length} posted`;
    const list = document.createElement("ul");
    for (const car of p.cars) {
      const li = document.createElement("li");
      const a = Object.assign(document.createElement("a"), { href: `#/draft/${car.draft_id}`, textContent: car.title });
      li.append(a, ` · ${car.when.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}`);
      list.append(li);
    }
    tip.replaceChildren(head, ...(p.cars.length ? [list] : [document.createTextNode(" Nothing posted.")]));
  }

  async function load() {
    try {
      const res = await fetch("/api/stats", { headers: { "X-Car-Agent": "1" } });
      const data = await res.json();
      state.posted = data.posted.map((p) => ({ ...p, when: new Date(p.at) }));
      state.limit = data.daily_limit || 6;
      $("stats-error").hidden = true;
    } catch {
      $("stats-error").hidden = false;
    }
    render();
  }

  window.statsRoute = () => { load(); render(); };

  document.addEventListener("DOMContentLoaded", () => {
    $("stats-period").addEventListener("click", (e) => {
      const b = e.target.closest("button[data-period]");
      if (!b) return;
      state.period = b.dataset.period; state.offset = 0; state.picked = null;
      for (const x of $("stats-period").querySelectorAll("button")) x.classList.toggle("on", x === b);
      render();
    });
    $("stats-prev").addEventListener("click", () => { state.offset--; state.picked = null; render(); });
    $("stats-next").addEventListener("click", () => {
      if (state.offset < 0) { state.offset++; state.picked = null; render(); }
    });
  });
})();
