/**
 * Zero-dependency responsive SVG charts (Bar, Donut, Amortization Area).
 */

export function fmtEur(value) {
  const num = Number(value || 0);
  return new Intl.NumberFormat("fr-FR", {
    style: "currency",
    currency: "EUR",
    maximumFractionDigits: 2,
  }).format(num);
}

export function fmtDate(val) {
  if (!val) return "—";
  const s = String(val).trim();
  const mFull = /^(\d{4})-(\d{2})-(\d{2})/.exec(s);
  if (mFull) return `${mFull[3]}-${mFull[2]}-${mFull[1]}`;
  const mMonth = /^(\d{4})-(\d{2})$/.exec(s);
  if (mMonth) return `${mMonth[2]}-${mMonth[1]}`;
  return s;
}

export function fmtDateTime(val) {
  if (!val) return "—";
  const s = String(val).trim();
  const m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)/.exec(s);
  if (m) return `${m[3]}-${m[2]}-${m[1]} ${m[4]}`;
  return fmtDate(s);
}

export function fmtMonth(val, shortYear = false) {
  if (!val) return "—";
  const m = /^(\d{4})-(\d{2})/.exec(String(val).trim());
  if (!m) return String(val);
  return shortYear ? `${m[2]}-${m[1].slice(2)}` : `${m[2]}-${m[1]}`;
}

export function renderCashflowChart(items) {
  if (!items || !items.length) {
    return `<div class="muted" style="padding:36px;text-align:center;">Aucune donnée de trésorerie pour le moment.</div>`;
  }
  const w = 520;
  const h = 215;
  const padL = 56;
  const padB = 28;
  const padT = 16;
  const chartW = w - padL - 12;
  const chartH = h - padT - padB;

  const maxVal = Math.max(100, ...items.flatMap((d) => [d.income || 0, d.expenses || 0]));
  const step = chartW / items.length;
  const barW = Math.min(26, step * 0.32);

  let grid = "";
  for (let i = 0; i <= 3; i++) {
    const y = padT + (chartH / 3) * i;
    const val = Math.round(maxVal * (1 - i / 3));
    grid += `<line x1="${padL}" y1="${y}" x2="${w - 8}" y2="${y}" stroke="var(--border)" stroke-dasharray="3 3" />`;
    grid += `<text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10" fill="var(--text-muted)">${val}€</text>`;
  }

  let bars = "";
  items.forEach((d, idx) => {
    const cx = padL + idx * step + step / 2;
    const hInc = ((d.income || 0) / maxVal) * chartH;
    const hExp = ((d.expenses || 0) / maxVal) * chartH;
    const mLbl = fmtMonth(d.month);
    bars += `
      <rect x="${cx - barW - 2}" y="${padT + chartH - hInc}" width="${barW}" height="${hInc}" rx="4" fill="#10b981">
        <title>${mLbl} Revenus: ${fmtEur(d.income)}</title>
      </rect>
      <rect x="${cx + 2}" y="${padT + chartH - hExp}" width="${barW}" height="${hExp}" rx="4" fill="#ef4444">
        <title>${mLbl} Dépenses: ${fmtEur(d.expenses)}</title>
      </rect>
      <text x="${cx}" y="${h - 8}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${mLbl}</text>
    `;
  });

  return `
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      ${grid}
      ${bars}
    </svg>
    <div style="display:flex;gap:16px;justify-content:center;font-size:0.78rem;color:var(--text-muted);margin-top:4px;">
      <span><span class="dot" style="background:#10b981"></span> Revenus</span>
      <span><span class="dot" style="background:#ef4444"></span> Dépenses</span>
    </div>
  `;
}

export function renderDonutChart(items, centerLabel = "Total") {
  if (!items || !items.length) {
    return `<div class="muted" style="padding:36px;text-align:center;">Aucune donnée à afficher.</div>`;
  }
  const total = items.reduce((acc, it) => acc + Math.max(0, Number(it.total || 0)), 0);
  if (total <= 0) {
    return `<div class="muted" style="padding:36px;text-align:center;">Montant total nul.</div>`;
  }

  const size = 170;
  const r = 64;
  const circ = 2 * Math.PI * r;
  let offset = 0;

  const circles = items
    .map((it) => {
      const frac = Math.max(0, Number(it.total || 0)) / total;
      const dash = frac * circ;
      const seg = `
        <circle cx="${size / 2}" cy="${size / 2}" r="${r}"
          fill="transparent" stroke="${it.color || "#3b82f6"}" stroke-width="22"
          stroke-dasharray="${dash} ${circ - dash}"
          stroke-dashoffset="${-offset}"
          transform="rotate(-90 ${size / 2} ${size / 2})">
          <title>${it.name}: ${fmtEur(it.total)} (${(frac * 100).toFixed(1)}%)</title>
        </circle>`;
      offset += dash;
      return seg;
    })
    .join("");

  const legend = items
    .slice(0, 7)
    .map((it) => {
      const pct = ((Number(it.total || 0) / total) * 100).toFixed(1);
      return `
        <div class="legend-item">
          <span class="legend-label"><span class="dot" style="background:${it.color || "#3b82f6"}"></span>${it.name}</span>
          <span class="num">${fmtEur(it.total)} <span class="muted">(${pct}%)</span></span>
        </div>`;
    })
    .join("");

  return `
    <div class="donut-layout">
      <svg viewBox="0 0 ${size} ${size}" style="width:165px;height:165px;flex-shrink:0;">
        ${circles}
        <text x="${size / 2}" y="${size / 2 - 4}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${centerLabel}</text>
        <text x="${size / 2}" y="${size / 2 + 13}" text-anchor="middle" font-size="12" font-weight="700" fill="var(--text)">${fmtEur(total)}</text>
      </svg>
      <div class="donut-legend">${legend}</div>
    </div>
  `;
}

export function renderAmortizationChart(yearly) {
  if (!yearly || yearly.length < 2) {
    return `<div class="muted" style="padding:24px;text-align:center;">Échéancier trop court pour tracer la courbe.</div>`;
  }
  const w = 640;
  const h = 210;
  const padL = 64;
  const padB = 26;
  const padT = 14;
  const cw = w - padL - 16;
  const ch = h - padT - padB;

  const maxBal = Math.max(1000, ...yearly.map((y) => y.remaining_balance));
  const pts = yearly.map((y, idx) => {
    const x = padL + (idx / (yearly.length - 1)) * cw;
    const py = padT + ch - (y.remaining_balance / maxBal) * ch;
    return { x, y: py, year: y.year, bal: y.remaining_balance };
  });

  const linePath = pts.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  const areaPath = `${linePath} L${pts[pts.length - 1].x.toFixed(1)},${(padT + ch).toFixed(1)} L${padL},${(padT + ch).toFixed(1)} Z`;

  let grid = "";
  for (let i = 0; i <= 3; i++) {
    const gy = padT + (ch / 3) * i;
    const val = Math.round((maxBal * (1 - i / 3)) / 1000);
    grid += `<line x1="${padL}" y1="${gy}" x2="${w - 10}" y2="${gy}" stroke="var(--border)" stroke-dasharray="3 3"/>`;
    grid += `<text x="${padL - 8}" y="${gy + 4}" text-anchor="end" font-size="10" fill="var(--text-muted)">${val} k€</text>`;
  }

  const labelStep = Math.max(1, Math.ceil(yearly.length / 7));
  const xLabels = pts
    .filter((_, i) => i % labelStep === 0 || i === pts.length - 1)
    .map((p) => `<text x="${p.x}" y="${h - 6}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${p.year}</text>`)
    .join("");

  return `
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      <defs>
        <linearGradient id="loanGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#3b82f6" stop-opacity="0.38" />
          <stop offset="100%" stop-color="#3b82f6" stop-opacity="0.02" />
        </linearGradient>
      </defs>
      ${grid}
      <path d="${areaPath}" fill="url(#loanGrad)" />
      <path d="${linePath}" fill="none" stroke="#3b82f6" stroke-width="2.5" />
      ${xLabels}
    </svg>
  `;
}

export function renderStackedBarChart(series, emptyLabel = "Aucune donnée sur cette période.") {
  const bars = series?.bars || [];
  const cats = series?.categories || [];
  if (!bars.length || !cats.length || (series?.total || 0) <= 0) {
    return `<div class="muted" style="padding:36px;text-align:center;">${emptyLabel}</div>`;
  }

  const w = 780;
  const h = 280;
  const padL = 62;
  const padR = 14;
  const padT = 24;
  const padB = 34;
  const chartW = w - padL - padR;
  const chartH = h - padT - padB;

  const maxTotal = Math.max(100, ...bars.map((b) => b.total || 0));
  const step = chartW / bars.length;
  const barW = Math.max(10, Math.min(44, step * 0.66));

  let grid = "";
  for (let i = 0; i <= 4; i++) {
    const y = padT + (chartH / 4) * i;
    const val = Math.round(maxTotal * (1 - i / 4));
    const lbl = val >= 1000 ? `${(val / 1000).toFixed(val % 1000 === 0 ? 0 : 1)} k€` : `${val} €`;
    grid += `<line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="var(--border)" stroke-dasharray="3 3" />`;
    grid += `<text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10" fill="var(--text-muted)">${lbl}</text>`;
  }

  const showTopLabels = bars.length <= 15;
  const xStep = Math.max(1, Math.ceil(bars.length / 12));

  let rects = "";
  bars.forEach((b, idx) => {
    const cx = padL + idx * step + step / 2;
    const x = cx - barW / 2;
    let currentY = padT + chartH;

    (b.segments || []).forEach((seg) => {
      const segH = (seg.amount / maxTotal) * chartH;
      if (segH <= 0.3) return;
      currentY -= segH;
      const pct = b.total > 0 ? ((seg.amount / b.total) * 100).toFixed(1) : "0";
      rects += `
        <rect x="${x.toFixed(1)}" y="${currentY.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1, segH).toFixed(1)}"
          fill="${seg.color || "#3b82f6"}" stroke="var(--card)" stroke-width="0.7" rx="1.5">
          <title>${fmtMonth(b.month)} • ${seg.name} : ${fmtEur(seg.amount)} (${pct}%)</title>
        </rect>`;
    });

    if (showTopLabels && b.total > 0) {
      const shortVal = b.total >= 1000 ? `${(b.total / 1000).toFixed(1)}k` : `${Math.round(b.total)}`;
      rects += `<text x="${cx.toFixed(1)}" y="${Math.max(12, currentY - 5).toFixed(1)}" text-anchor="middle" font-size="9.5" font-weight="600" fill="var(--text-muted)">${shortVal}</text>`;
    }

    if (idx % xStep === 0 || idx === bars.length - 1) {
      const shortMonth = fmtMonth(b.month, bars.length > 12);
      rects += `<text x="${cx.toFixed(1)}" y="${h - 10}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${shortMonth}</text>`;
    }
  });

  const legend = cats
    .slice(0, 14)
    .map(
      (c) => `
      <span style="display:inline-flex;align-items:center;gap:6px;padding:3px 8px;border-radius:999px;background:var(--bg);border:1px solid var(--border);font-size:0.78rem;">
        <span class="dot" style="background:${c.color || "#3b82f6"}"></span>
        <span>${c.name}</span>
        <strong class="num">${fmtEur(c.total)}</strong>
        <span class="muted">(${c.pct}%)</span>
      </span>`
    )
    .join("");

  return `
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      ${grid}
      ${rects}
    </svg>
    <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:12px;">
      ${legend}
    </div>
  `;
}

export function renderGroupedStackedBarChart(months, incomeSeries, expensesSeries, opts = {}) {
  const { selectedSeg = null } = opts || {};
  if (!months || !months.length) {
    return `<div class="muted" style="padding:36px;text-align:center;">Aucune donnée sur cette période.</div>`;
  }
  const incByMonth = Object.fromEntries((incomeSeries?.bars || []).map((b) => [b.month, b]));
  const expByMonth = Object.fromEntries((expensesSeries?.bars || []).map((b) => [b.month, b]));

  const maxTotal = Math.max(
    100,
    ...months.map((m) => Math.max(incByMonth[m]?.total || 0, expByMonth[m]?.total || 0))
  );

  const w = 860;
  const h = 310;
  const padL = 62;
  const padR = 16;
  const padT = 26;
  const padB = 38;
  const chartW = w - padL - padR;
  const chartH = h - padT - padB;

  const step = chartW / months.length;
  const gap = Math.max(2, Math.min(5, step * 0.06));
  const barW = Math.max(6, Math.min(28, (step * 0.74 - gap) / 2));

  let grid = "";
  for (let i = 0; i <= 4; i++) {
    const y = padT + (chartH / 4) * i;
    const val = Math.round(maxTotal * (1 - i / 4));
    const lbl = val >= 1000 ? `${(val / 1000).toFixed(val % 1000 === 0 ? 0 : 1)} k€` : `${val} €`;
    grid += `<line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="var(--border)" stroke-dasharray="3 3" />`;
    grid += `<text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10" fill="var(--text-muted)">${lbl}</text>`;
  }

  const showTopLabels = months.length <= 14;
  const xStep = Math.max(1, Math.ceil(months.length / 12));
  const hasSelection = Boolean(selectedSeg);

  const escAttr = (v) => String(v ?? "").replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");

  const drawStack = (barData, x, dirKey, dirLabel, topColor) => {
    if (!barData || !barData.total) return "";
    let out = "";
    let currentY = padT + chartH;
    (barData.segments || []).forEach((seg) => {
      const segH = (seg.amount / maxTotal) * chartH;
      if (segH <= 0.3) return;
      currentY -= segH;
      const pct = barData.total > 0 ? ((seg.amount / barData.total) * 100).toFixed(1) : "0";
      const fixedF = seg.fixed_filter || (seg.is_fixed ? "fixed" : "variable");
      const isSelected =
        hasSelection &&
        selectedSeg.month === barData.month &&
        selectedSeg.dir === dirKey &&
        selectedSeg.catName === seg.name &&
        (selectedSeg.fixedFilter || "all") === fixedF;
      const opacity = hasSelection ? (isSelected ? "1" : "0.52") : "1";
      const stroke = isSelected ? "#ffffff" : "var(--card)";
      const strokeW = isSelected ? "2" : "0.7";
      const catIdVal = seg.category_id === null || seg.category_id === undefined ? "" : String(seg.category_id);
      const rectH = Math.max(2, segH);
      const fixTag = seg.is_fixed ? " [🔁 Fixe]" : " [⚡ Variable]";

      out += `
        <rect class="an-seg-rect"
          data-month="${escAttr(barData.month)}"
          data-dir="${dirKey}"
          data-cat-id="${catIdVal}"
          data-cat-name="${escAttr(seg.name)}"
          data-cat-color="${escAttr(seg.color || "#3b82f6")}"
          data-fixed-filter="${escAttr(fixedF)}"
          data-amount="${seg.amount}"
          x="${x.toFixed(1)}" y="${currentY.toFixed(1)}" width="${barW.toFixed(1)}" height="${rectH.toFixed(1)}"
          fill="${seg.color || "#3b82f6"}" stroke="${stroke}" stroke-width="${strokeW}" opacity="${opacity}" rx="1.5">
          <title>${fmtMonth(barData.month)} • ${dirLabel} • ${seg.name}${fixTag} : ${fmtEur(seg.amount)} (${pct}%) — Cliquer pour voir les transactions</title>
        </rect>`;
      if (seg.is_fixed) {
        out += `
          <rect x="${x.toFixed(1)}" y="${currentY.toFixed(1)}" width="${barW.toFixed(1)}" height="${rectH.toFixed(1)}"
            fill="url(#hfFixedHatch)" rx="1.5" pointer-events="none" opacity="${opacity}" />`;
      }
    });

    // Per-bar crisp divider marking the exact fixed floor for THIS month & THIS bar
    const fixedAmt = Number(barData.fixed_total || 0);
    if (fixedAmt > 0 && fixedAmt <= barData.total + 0.01) {
      const fy = padT + chartH - (fixedAmt / maxTotal) * chartH;
      const fPct = barData.total > 0 ? ((fixedAmt / barData.total) * 100).toFixed(0) : "0";
      const capX1 = x - 1.5;
      const capX2 = x + barW + 1.5;
      out += `
        <g>
          <title>${fmtMonth(barData.month)} • ${dirLabel} fixes : ${fmtEur(fixedAmt)} (${fPct}% du mois)</title>
          <line x1="${capX1.toFixed(1)}" y1="${fy.toFixed(1)}" x2="${capX2.toFixed(1)}" y2="${fy.toFixed(1)}"
            stroke="var(--card)" stroke-width="3.2" stroke-linecap="round" />
          <line x1="${capX1.toFixed(1)}" y1="${fy.toFixed(1)}" x2="${capX2.toFixed(1)}" y2="${fy.toFixed(1)}"
            stroke="#ffffff" stroke-width="1.6" stroke-linecap="round" />
        </g>`;
    }

    if (showTopLabels && barData.total > 0) {
      const shortVal = barData.total >= 1000 ? `${(barData.total / 1000).toFixed(1)}k` : `${Math.round(barData.total)}`;
      out += `<text x="${(x + barW / 2).toFixed(1)}" y="${Math.max(12, currentY - 4).toFixed(1)}" text-anchor="middle" font-size="9" font-weight="600" fill="${topColor}">${shortVal}</text>`;
    }
    return out;
  };

  let barsSvg = "";
  months.forEach((m, idx) => {
    const cx = padL + idx * step + step / 2;
    const xInc = cx - gap / 2 - barW;
    const xExp = cx + gap / 2;

    barsSvg += drawStack(incByMonth[m], xInc, "income", "Revenus", "#10b981");
    barsSvg += drawStack(expByMonth[m], xExp, "expense", "Dépenses", "#f87171");

    barsSvg += `<rect x="${xInc.toFixed(1)}" y="${(padT + chartH + 2).toFixed(1)}" width="${barW.toFixed(1)}" height="2.5" rx="1" fill="#10b981" opacity="0.85" />`;
    barsSvg += `<rect x="${xExp.toFixed(1)}" y="${(padT + chartH + 2).toFixed(1)}" width="${barW.toFixed(1)}" height="2.5" rx="1" fill="#ef4444" opacity="0.85" />`;

    if (idx % xStep === 0 || idx === months.length - 1) {
      const shortMonth = fmtMonth(m, months.length > 12);
      barsSvg += `<text x="${cx.toFixed(1)}" y="${h - 10}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${shortMonth}</text>`;
    }
  });

  const renderBadges = (cats) =>
    (cats || [])
      .slice(0, 14)
      .map(
        (c) => `
      <span style="display:inline-flex;align-items:center;gap:5px;padding:3px 8px;border-radius:999px;background:var(--bg);border:1px solid var(--border);font-size:0.76rem;">
        <span class="dot" style="background:${c.color || "#3b82f6"}"></span>
        <span>${c.name}</span>
        <strong class="num">${fmtEur(c.total)}</strong>
        <span class="muted">(${c.pct}%)</span>
      </span>`
      )
      .join("");

  return `
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      <defs>
        <pattern id="hfFixedHatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <line x1="0" y1="0" x2="0" y2="6" stroke="rgba(255,255,255,0.28)" stroke-width="2" />
        </pattern>
      </defs>
      ${grid}
      ${barsSvg}
    </svg>
    <div style="display:flex;gap:16px;justify-content:center;font-size:0.78rem;color:var(--text-muted);margin:6px 0 12px;flex-wrap:wrap;align-items:center;">
      <span><span class="dot" style="background:#10b981"></span> Barre gauche : <strong>Revenus</strong></span>
      <span><span class="dot" style="background:#ef4444"></span> Barre droite : <strong>Dépenses</strong></span>
      <span style="display:inline-flex;align-items:center;gap:6px;">
        <span style="display:inline-block;width:14px;height:11px;border-radius:3px;border-top:2px solid #fff;background:repeating-linear-gradient(45deg,rgba(148,163,184,0.65),rgba(148,163,184,0.65) 2px,rgba(255,255,255,0.25) 2px,rgba(255,255,255,0.25) 4px);"></span>
        <span><strong>Zone hachurée (bas de chaque barre)</strong> : Fixes du mois (revenus & coûts)</span>
      </span>
      <span>💡 <em>Clique sur un segment pour afficher ses transactions ci-dessous</em></span>
    </div>
    <div style="display:flex;flex-direction:column;gap:8px;">
      <div>
        <div class="muted" style="font-size:0.74rem;margin-bottom:4px;font-weight:600;">REVENUS PAR CATÉGORIE</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">${renderBadges(incomeSeries?.categories)}</div>
      </div>
      <div>
        <div class="muted" style="font-size:0.74rem;margin-bottom:4px;font-weight:600;">DÉPENSES PAR CATÉGORIE</div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;">${renderBadges(expensesSeries?.categories)}</div>
      </div>
    </div>
  `;
}

function escSvg(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtAxisEur(val) {
  const n = Number(val || 0);
  if (Math.abs(n) >= 1000) {
    return `${new Intl.NumberFormat("fr-FR", { maximumFractionDigits: 0 }).format(Math.round(n))} €`;
  }
  return `${n.toFixed(Math.abs(n) >= 100 ? 0 : 1)} €`;
}

export function renderSecurityPriceChart(histData, opts = {}) {
  const { mode = "weighted" } = opts || {};
  const seriesList = Array.isArray(histData) ? histData : (histData?.series || []);
  const weighted = Array.isArray(histData) ? null : (histData?.portfolio_weighted || null);
  const valid = (seriesList || []).filter((s) => (s.points || []).length >= 2);
  const weightedPts = weighted?.points || [];

  if (!valid.length && weightedPts.length < 2) {
    return `
      <div class="muted" style="padding:32px;text-align:center;">
        <div>Aucun historique de cours enregistré pour le moment (clique sur <strong>↻ Actualiser les cours</strong> pour télécharger 5 ans d'historique via Yahoo Finance).</div>
        <button class="btn btn-sm" id="btn-fetch-full-history" style="margin-top:12px;">📥 Télécharger 5 ans d'historique</button>
      </div>`;
  }

  const chartMode = mode === "weighted" && weightedPts.length >= 2 ? "weighted" : (mode === "unit" || (mode === "single" && valid.length === 1) ? "unit" : "compare");

  const w = 840;
  const h = 300;
  const padL = 72;
  const padR = 18;
  const padT = 22;
  const padB = 34;
  const cw = w - padL - padR;
  const ch = h - padT - padB;

  let grid = "";
  let refLine = "";
  let defs = "";
  let paths = "";
  let xLabels = "";
  let summaryBar = "";
  let legendSeries = valid;
  let totalEndVal = 0;

  if (chartMode === "weighted") {
    const activeSeries = seriesList.filter((s) => (s.points || []).length >= 1);
    legendSeries = activeSeries;
    const isSingle = activeSeries.length === 1;
    const allDates = weightedPts.map((p) => p.date);
    const xOf = (idx) => padL + (allDates.length > 1 ? (idx / (allDates.length - 1)) * cw : cw / 2);

    const totals = weightedPts.map((p) => Number(p.total_value || 0));
    const costBasis = Number(weighted.total_cost_basis || 0);
    totalEndVal = Number(weighted.end_value || totals[totals.length - 1] || 0);

    let yMin;
    let yMax;
    if (isSingle) {
      const allVals = costBasis > 0 ? [...totals, costBasis] : totals;
      const rawMin = Math.min(...allVals);
      const rawMax = Math.max(...allVals);
      const pad = Math.max(10, (rawMax - rawMin) * 0.09);
      yMin = Math.max(0, rawMin - pad);
      yMax = rawMax + pad;
    } else {
      // Stacked area starts at 0 so each band's height matches its true portfolio weight
      const rawMax = Math.max(...totals, costBasis, 1);
      yMin = 0;
      yMax = rawMax * 1.07;
    }
    const yOf = (v) => padT + ch - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * ch;

    for (let i = 0; i <= 4; i++) {
      const gy = padT + (ch / 4) * i;
      const val = yMax - ((yMax - yMin) / 4) * i;
      grid += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${w - padR}" y2="${gy.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3 3" />`;
      grid += `<text x="${padL - 8}" y="${(gy + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">${fmtAxisEur(val)}</text>`;
    }

    if (isSingle) {
      const s = activeSeries[0];
      const col = s.color || "#3b82f6";
      const coords = weightedPts.map((p, i) => ({
        x: xOf(i),
        y: yOf(p.total_value),
        date: p.date,
        val: p.total_value,
      }));
      const dPath = coords.map((c, i) => `${i === 0 ? "M" : "L"}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
      defs += `
        <linearGradient id="secWeightedSingleGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${col}" stop-opacity="0.34" />
          <stop offset="100%" stop-color="${col}" stop-opacity="0.03" />
        </linearGradient>`;
      const areaD = `${dPath} L${coords[coords.length - 1].x.toFixed(1)},${(padT + ch).toFixed(1)} L${coords[0].x.toFixed(1)},${(padT + ch).toFixed(1)} Z`;
      paths += `<path d="${areaD}" fill="url(#secWeightedSingleGrad)" />`;
      paths += `<path d="${dPath}" fill="none" stroke="${col}" stroke-width="2.4" stroke-linejoin="round" />`;

      const qtyTxt = Number(s.quantity || 0).toFixed(4).replace(/\.?0+$/, "");
      const dotStep = Math.max(1, Math.floor(coords.length / 38));
      coords.forEach((c, i) => {
        if (i % dotStep === 0 || i === coords.length - 1) {
          const unitP = s.quantity > 0 ? c.val / s.quantity : 0;
          const tip = `${fmtDate(c.date)} : ${fmtEur(c.val)} (${qtyTxt} parts × ${fmtEur(unitP)})`;
          paths += `
            <circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="${i === coords.length - 1 ? "4" : "2.7"}"
              fill="${col}" stroke="var(--card)" stroke-width="1" opacity="${i === coords.length - 1 ? "1" : "0.78"}">
              <title>${escSvg(tip)}</title>
            </circle>`;
        }
      });
    } else {
      // Stacked area bands (largest holding at the bottom, smallest at the top)
      const n = weightedPts.length;
      const lower = new Array(n).fill(0);
      activeSeries.forEach((s) => {
        const sidKey = String(s.security_id);
        const upper = lower.map((lo, i) => lo + Number(weightedPts[i].values?.[sidKey] || 0));
        const topPath = upper.map((v, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}`).join(" ");
        const bottomRev = lower
          .map((v, i) => ({ x: xOf(i), y: yOf(v) }))
          .reverse()
          .map((pt) => `L${pt.x.toFixed(1)},${pt.y.toFixed(1)}`)
          .join(" ");
        const polyD = `${topPath} ${bottomRev} Z`;
        const col = s.color || "#3b82f6";
        paths += `<path d="${polyD}" fill="${col}" fill-opacity="0.34" stroke="none"><title>${escSvg(s.name)} (${fmtEur(s.end_value)})</title></path>`;
        paths += `<path d="${topPath}" fill="none" stroke="${col}" stroke-width="1.5" stroke-linejoin="round" opacity="0.92" />`;
        for (let i = 0; i < n; i++) lower[i] = upper[i];
      });

      // Bold total portfolio outline along top edge
      const totalLine = weightedPts
        .map((p, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yOf(p.total_value).toFixed(1)}`)
        .join(" ");
      paths += `<path d="${totalLine}" fill="none" stroke="var(--text)" stroke-width="2.1" stroke-linejoin="round" opacity="0.9" />`;

      // Interactive hover dots along the total portfolio top curve with breakdown tooltip
      const dotStep = Math.max(1, Math.floor(n / 38));
      weightedPts.forEach((p, i) => {
        if (i % dotStep === 0 || i === n - 1) {
          const breakdown = activeSeries
            .map((s) => {
              const v = Number(p.values?.[String(s.security_id)] || 0);
              return `• ${s.name.slice(0, 32)} : ${fmtEur(v)}`;
            })
            .join("\n");
          const tip = `${fmtDate(p.date)} • Total : ${fmtEur(p.total_value)}\n${breakdown}`;
          paths += `
            <circle cx="${xOf(i).toFixed(1)}" cy="${yOf(p.total_value).toFixed(1)}" r="${i === n - 1 ? "4.2" : "2.8"}"
              fill="var(--text)" stroke="var(--card)" stroke-width="1.2" opacity="${i === n - 1 ? "1" : "0.72"}">
              <title>${escSvg(tip)}</title>
            </circle>`;
        }
      });
    }

    // Dashed orange reference line for total invested cost basis (PRU)
    if (costBasis > 0) {
      const cy = yOf(costBasis);
      const labelTxt = isSingle ? `Investi (PRU) : ${fmtEur(costBasis)}` : `Total investi (PRU) : ${fmtEur(costBasis)}`;
      refLine += `
        <line x1="${padL}" y1="${cy.toFixed(1)}" x2="${w - padR}" y2="${cy.toFixed(1)}" stroke="#f59e0b" stroke-width="1.6" stroke-dasharray="5 4" opacity="0.95" />
        <text x="${w - padR - 4}" y="${Math.max(padT + 11, cy - 5).toFixed(1)}" text-anchor="end" font-size="10.5" font-weight="600" fill="#f59e0b">${escSvg(labelTxt)}</text>`;
    }

    // X-axis date ticks (dd-mm-yyyy)
    const tickCount = Math.min(6, allDates.length);
    for (let i = 0; i < tickCount; i++) {
      const idx = tickCount === 1 ? 0 : Math.round((i / (tickCount - 1)) * (allDates.length - 1));
      xLabels += `<text x="${xOf(idx).toFixed(1)}" y="${h - 8}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${fmtDate(allDates[idx])}</text>`;
    }

    const diff = Number(weighted.period_diff_eur || 0);
    const pct = Number(weighted.period_return_pct || 0);
    const sign = diff >= 0 ? "+" : "";
    const cls = diff >= 0 ? "positive" : "negative";
    summaryBar = `
      <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;font-size:0.84rem;">
        <div>
          <span class="muted">Variation sur la période (pondérée par tes parts actuelles) :</span>
          <strong class="${cls}" style="margin-left:6px;">${sign}${fmtEur(diff)} (${pct >= 0 ? "+" : ""}${pct} %)</strong>
        </div>
        <span class="muted" style="font-size:0.76rem;">Chaque couche = nombre de parts actuel × cours historique</span>
      </div>`;
  } else {
    // Compare (%) or Unit price (€) mode
    const isUnit = chartMode === "unit";
    const isSingleUnit = isUnit && valid.length === 1;
    const allDates = Array.from(new Set(valid.flatMap((s) => s.points.map((p) => p.date)))).sort();
    const dateIndex = new Map(allDates.map((d, i) => [d, i]));
    const xOf = (d) => padL + (allDates.length > 1 ? (dateIndex.get(d) / (allDates.length - 1)) * cw : cw / 2);

    let yMin;
    let yMax;
    let seriesPts;
    let pruY = null;

    if (isUnit) {
      const allPrices = valid.flatMap((s) => s.points.map((p) => p.price));
      const pru = isSingleUnit ? Number(valid[0].avg_cost || 0) : 0;
      const allVals = pru > 0 ? [...allPrices, pru] : allPrices;
      const rawMin = Math.min(...allVals);
      const rawMax = Math.max(...allVals);
      const pad = Math.max(0.5, (rawMax - rawMin) * 0.08);
      yMin = Math.max(0, rawMin - pad);
      yMax = rawMax + pad;
      const yOf = (v) => padT + ch - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * ch;
      seriesPts = valid.map((s) => ({
        ...s,
        coords: s.points.map((p) => ({
          x: xOf(p.date),
          y: yOf(p.price),
          date: p.date,
          val: p.price,
          label: `${s.name} • ${fmtDate(p.date)} : ${fmtEur(p.price)}`,
        })),
      }));
      if (pru > 0) pruY = yOf(pru);
    } else {
      const allPcts = [0];
      const normalized = valid.map((s) => {
        const base = s.points[0].price || 1;
        const pts = s.points.map((p) => {
          const pct = ((p.price - base) / base) * 100;
          allPcts.push(pct);
          return { date: p.date, price: p.price, pct };
        });
        return { ...s, normPts: pts };
      });
      const rawMin = Math.min(...allPcts);
      const rawMax = Math.max(...allPcts);
      const pad = Math.max(1, (rawMax - rawMin) * 0.1);
      yMin = rawMin - pad;
      yMax = rawMax + pad;
      const yOf = (v) => padT + ch - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * ch;
      seriesPts = normalized.map((s) => ({
        ...s,
        coords: s.normPts.map((p) => ({
          x: xOf(p.date),
          y: yOf(p.pct),
          date: p.date,
          val: p.pct,
          label: `${s.name} • ${fmtDate(p.date)} : ${p.pct >= 0 ? "+" : ""}${p.pct.toFixed(2)} % (${fmtEur(p.price)})`,
        })),
      }));
    }

    for (let i = 0; i <= 4; i++) {
      const gy = padT + (ch / 4) * i;
      const val = yMax - ((yMax - yMin) / 4) * i;
      const lbl = isUnit ? fmtAxisEur(val) : `${val >= 0 ? "+" : ""}${val.toFixed(1)} %`;
      grid += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${w - padR}" y2="${gy.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3 3" />`;
      grid += `<text x="${padL - 8}" y="${(gy + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">${lbl}</text>`;
    }

    if (!isUnit && yMin < 0 && yMax > 0) {
      const y0 = padT + ch - ((0 - yMin) / (yMax - yMin)) * ch;
      refLine += `<line x1="${padL}" y1="${y0.toFixed(1)}" x2="${w - padR}" y2="${y0.toFixed(1)}" stroke="var(--text-muted)" stroke-width="1.1" opacity="0.65" />`;
    }
    if (isSingleUnit && pruY !== null) {
      const pruVal = valid[0].avg_cost;
      refLine += `
        <line x1="${padL}" y1="${pruY.toFixed(1)}" x2="${w - padR}" y2="${pruY.toFixed(1)}" stroke="#f59e0b" stroke-width="1.5" stroke-dasharray="5 4" opacity="0.9" />
        <text x="${w - padR - 4}" y="${Math.max(padT + 11, pruY - 5).toFixed(1)}" text-anchor="end" font-size="10" font-weight="600" fill="#f59e0b">PRU unitaire : ${fmtEur(pruVal)}</text>`;
    }

    seriesPts.forEach((s, idx) => {
      const col = s.color || "#3b82f6";
      const dPath = s.coords.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
      if (isSingleUnit) {
        defs += `
          <linearGradient id="secAreaGrad${idx}" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${col}" stop-opacity="0.32" />
            <stop offset="100%" stop-color="${col}" stop-opacity="0.02" />
          </linearGradient>`;
        const areaD = `${dPath} L${s.coords[s.coords.length - 1].x.toFixed(1)},${(padT + ch).toFixed(1)} L${s.coords[0].x.toFixed(1)},${(padT + ch).toFixed(1)} Z`;
        paths += `<path d="${areaD}" fill="url(#secAreaGrad${idx})" />`;
      }
      paths += `<path d="${dPath}" fill="none" stroke="${col}" stroke-width="${isSingleUnit ? "2.4" : "2.1"}" stroke-linejoin="round" />`;

      const dotStep = Math.max(1, Math.floor(s.coords.length / 36));
      s.coords.forEach((p, i) => {
        if (i % dotStep === 0 || i === s.coords.length - 1) {
          paths += `
            <circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${i === s.coords.length - 1 ? "3.8" : "2.6"}"
              fill="${col}" stroke="var(--card)" stroke-width="1" opacity="${i === s.coords.length - 1 ? "1" : "0.75"}">
              <title>${escSvg(p.label)}</title>
            </circle>`;
        }
      });
    });

    const tickCount = Math.min(6, allDates.length);
    for (let i = 0; i < tickCount; i++) {
      const idx = tickCount === 1 ? 0 : Math.round((i / (tickCount - 1)) * (allDates.length - 1));
      const dt = allDates[idx];
      xLabels += `<text x="${xOf(dt).toFixed(1)}" y="${h - 8}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${fmtDate(dt)}</text>`;
    }
  }

  const legend = legendSeries
    .map((s) => {
      const sign = s.period_return_pct >= 0 ? "+" : "";
      const cls = s.period_return_pct >= 0 ? "positive" : "negative";
      const qtyTxt = Number(s.quantity || 0).toFixed(4).replace(/\.?0+$/, "");
      const weightPct = chartMode === "weighted" && totalEndVal > 0 ? ` (${((s.end_value / totalEndVal) * 100).toFixed(1)}%)` : "";
      const mainVal = chartMode === "weighted" ? `${fmtEur(s.end_value)}${weightPct}` : fmtEur(s.end_price);
      return `
        <span class="inv-legend-pill" data-sec-id="${s.security_id}" title="Cliquer pour filtrer sur ce titre (${qtyTxt} parts)" style="cursor:pointer;display:inline-flex;align-items:center;gap:6px;padding:4px 9px;border-radius:999px;background:var(--bg);border:1px solid var(--border);font-size:0.78rem;">
          <span class="dot" style="background:${s.color}"></span>
          <strong>${escSvg(s.name.slice(0, 32))}</strong>
          <span class="muted">${mainVal}</span>
          <strong class="${cls}">${sign}${s.period_return_pct}%</strong>
        </span>`;
    })
    .join("");

  return `
    ${summaryBar}
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      ${defs ? `<defs>${defs}</defs>` : ""}
      ${grid}
      ${refLine}
      ${paths}
      ${xLabels}
    </svg>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px;align-items:center;">
      ${legend}
    </div>
  `;
}
