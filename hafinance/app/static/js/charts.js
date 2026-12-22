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

function isoToFracYear(dateStr) {
  if (!dateStr) return null;
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(dateStr).trim());
  if (!m) {
    const yr = Number(String(dateStr).slice(0, 4));
    return Number.isNaN(yr) ? null : yr;
  }
  const y = Number(m[1]);
  const mo = Number(m[2]) - 1;
  const d = Number(m[3]);
  const dt = new Date(Date.UTC(y, mo, d));
  const jan1 = new Date(Date.UTC(y, 0, 1));
  const nextJan1 = new Date(Date.UTC(y + 1, 0, 1));
  return y + (dt - jan1) / (nextJan1 - jan1);
}

function buildTodayDateMarker(minYr, maxYr, xOfYr, padT, ch, w, padR) {
  const now = new Date();
  const todayIso = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  const todayLbl = fmtDate(todayIso);
  const todayYr = isoToFracYear(todayIso);
  if (todayYr === null || todayYr < minYr - 0.1 || todayYr > maxYr + 0.1) return { svg: "", label: "" };

  const clamped = Math.max(minYr, Math.min(maxYr, todayYr));
  const tx = xOfYr(clamped);
  const nearRight = tx > w - padR - 145;
  const anchor = nearRight ? "end" : "start";
  const labelX = nearRight ? tx - 5 : tx + 5;

  return {
    label: todayLbl,
    svg: `
      <g>
        <line x1="${tx.toFixed(1)}" y1="${padT}" x2="${tx.toFixed(1)}" y2="${(padT + ch).toFixed(1)}"
          stroke="#ec4899" stroke-width="1.8" stroke-dasharray="4 3">
          <title>Aujourd'hui : ${todayLbl}</title>
        </line>
        <circle cx="${tx.toFixed(1)}" cy="${padT}" r="3.2" fill="#ec4899">
          <title>Aujourd'hui : ${todayLbl}</title>
        </circle>
        <text x="${labelX.toFixed(1)}" y="${(padT + 12).toFixed(1)}" text-anchor="${anchor}" font-size="10" font-weight="700" fill="#ec4899">Aujourd'hui (${todayLbl})</text>
      </g>`,
  };
}

function buildAllYearGridAndLabels(minYr, maxYr, xOfYr, padT, ch, h) {
  const startInt = Math.floor(minYr);
  const endInt = Math.ceil(maxYr);
  const yearCount = Math.max(1, endInt - startInt + 1);
  // Display every year on the X axis; tilt slightly only if > 24 years so every single year stays 100% legible
  const rotate = yearCount > 24;
  const fontSize = yearCount > 18 ? 8.5 : 9.5;
  let vGrid = "";
  let xLabels = "";

  for (let yr = startInt; yr <= endInt; yr++) {
    if (yr < minYr - 0.01 || yr > maxYr + 0.01) continue;
    const vx = xOfYr(yr);
    vGrid += `<line x1="${vx.toFixed(1)}" y1="${padT}" x2="${vx.toFixed(1)}" y2="${(padT + ch).toFixed(1)}" stroke="var(--border)" stroke-dasharray="2 3" opacity="0.6" />`;
    if (rotate) {
      xLabels += `<text x="${vx.toFixed(1)}" y="${h - 4}" text-anchor="end" font-size="${fontSize}" fill="var(--text-muted)" transform="rotate(-40 ${vx.toFixed(1)} ${h - 4})">${yr}</text>`;
    } else {
      xLabels += `<text x="${vx.toFixed(1)}" y="${h - 7}" text-anchor="middle" font-size="${fontSize}" fill="var(--text-muted)">${yr}</text>`;
    }
  }
  return { vGrid, xLabels };
}

export function renderAmortizationChart(yearly, opts = {}) {
  if (!yearly || yearly.length < 2) {
    return `<div class="muted" style="padding:24px;text-align:center;">Échéancier trop court pour tracer la courbe.</div>`;
  }
  const { startDate = null, initialPrincipal = null, payoffDate = null, fixedRateEndDate = null } = opts || {};

  const firstYr = Number(yearly[0].year);
  const lastYr = Number(yearly[yearly.length - 1].year);
  const startFrac = startDate ? isoToFracYear(startDate) : firstYr;
  const endFrac = payoffDate ? Math.max(isoToFracYear(payoffDate), lastYr + 0.05) : lastYr + 1;
  const minYr = Math.min(startFrac ?? firstYr, firstYr);
  const maxYr = Math.max(endFrac, minYr + 1);

  const rawPts = [];
  if (initialPrincipal && startFrac !== null) {
    rawPts.push({ frac: startFrac, bal: Number(initialPrincipal), label: `Début (${fmtDate(startDate)})` });
  }
  yearly.forEach((y, idx) => {
    const isLast = idx === yearly.length - 1;
    const frac = isLast && payoffDate ? isoToFracYear(payoffDate) : Number(y.year) + 1;
    rawPts.push({ frac: Math.min(maxYr, frac), bal: Number(y.remaining_balance || 0), label: isLast && payoffDate ? fmtDate(payoffDate) : `Fin ${y.year}` });
  });

  const yearCount = Math.ceil(maxYr) - Math.floor(minYr) + 1;
  const w = 780;
  const h = yearCount > 24 ? 238 : 224;
  const padL = 66;
  const padR = 18;
  const padB = yearCount > 24 ? 38 : 28;
  const padT = 20;
  const cw = w - padL - padR;
  const ch = h - padT - padB;

  const maxBal = Math.max(1000, ...rawPts.map((p) => p.bal));
  const xOfYr = (yrFrac) => padL + ((yrFrac - minYr) / Math.max(1e-6, maxYr - minYr)) * cw;
  const yOf = (bal) => padT + ch - (Math.max(0, bal) / maxBal) * ch;

  const pts = rawPts.map((p) => ({ ...p, x: xOfYr(p.frac), y: yOf(p.bal) }));
  const linePath = pts.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  const areaPath = `${linePath} L${pts[pts.length - 1].x.toFixed(1)},${(padT + ch).toFixed(1)} L${pts[0].x.toFixed(1)},${(padT + ch).toFixed(1)} Z`;

  let grid = "";
  for (let i = 0; i <= 3; i++) {
    const gy = padT + (ch / 3) * i;
    const val = Math.round((maxBal * (1 - i / 3)) / 1000);
    grid += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${w - padR}" y2="${gy.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3 3"/>`;
    grid += `<text x="${padL - 8}" y="${(gy + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">${val} k€</text>`;
  }

  const { vGrid, xLabels } = buildAllYearGridAndLabels(minYr, maxYr, xOfYr, padT, ch, h);
  const todayMark = buildTodayDateMarker(minYr, maxYr, xOfYr, padT, ch, w, padR);

  let fixedMarker = "";
  const feFrac = fixedRateEndDate ? isoToFracYear(fixedRateEndDate) : null;
  if (feFrac !== null && feFrac >= minYr && feFrac <= maxYr) {
    const fx = xOfYr(feFrac);
    fixedMarker = `
      <line x1="${fx.toFixed(1)}" y1="${padT}" x2="${fx.toFixed(1)}" y2="${(padT + ch).toFixed(1)}" stroke="#f59e0b" stroke-width="1.5" stroke-dasharray="5 4" opacity="0.85" />
      <text x="${Math.min(w - padR - 4, fx + 5).toFixed(1)}" y="${(padT + 25).toFixed(1)}" font-size="9.5" font-weight="600" fill="#f59e0b">Fin taux fixe (${fmtDate(fixedRateEndDate)})</text>`;
  }

  const dots = pts
    .map(
      (p) =>
        `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="2.7" fill="#3b82f6" stroke="var(--card)" stroke-width="1"><title>${escSvg(`${p.label} : ${fmtEur(p.bal)}`)}</title></circle>`
    )
    .join("");

  return `
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      <defs>
        <linearGradient id="loanGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#3b82f6" stop-opacity="0.38" />
          <stop offset="100%" stop-color="#3b82f6" stop-opacity="0.02" />
        </linearGradient>
      </defs>
      ${vGrid}
      ${grid}
      ${fixedMarker}
      <path d="${areaPath}" fill="url(#loanGrad)" />
      <path d="${linePath}" fill="none" stroke="#3b82f6" stroke-width="2.5" />
      ${todayMark.svg}
      ${dots}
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

const LOAN_TIER_COLORS = ["#3b82f6", "#8b5cf6", "#06b6d4", "#ec4899", "#f59e0b", "#f97316"];

export function enrichLoanExecutedTransactions(matchedTxs = [], fallbackPastPayments = []) {
  let raw = [];
  if (Array.isArray(matchedTxs) && matchedTxs.length) {
    raw = matchedTxs.map((t, idx) => ({
      tx_key: t.tx_id ? `tx-${t.tx_id}` : `det-${idx}-${t.booking_date}`,
      tx_id: t.tx_id ?? null,
      date: String(t.booking_date || "").slice(0, 10),
      kind: t.kind || "installment",
      account_name: t.account_name || "Banque",
      amount: Number(t.amount || 0),
      interest: t.interest !== null && t.interest !== undefined ? Number(t.interest) : null,
      principal: t.principal !== null && t.principal !== undefined ? Number(t.principal) : null,
      remaining_balance: t.remaining_balance !== null && t.remaining_balance !== undefined ? Number(t.remaining_balance) : null,
      description: t.description || "",
      source: "bank",
    }));
  } else if (Array.isArray(fallbackPastPayments) && fallbackPastPayments.length) {
    fallbackPastPayments.forEach((p, idx) => {
      const st = Number(p.sondertilgung || 0);
      if (st > 0) {
        raw.push({
          tx_key: `sched-st-${idx}-${p.date}`,
          tx_id: null,
          date: String(p.date || "").slice(0, 10),
          kind: "sondertilgung",
          account_name: "Échéancier",
          amount: st,
          interest: 0,
          principal: st,
          remaining_balance: Number(p.remaining_balance || 0) + Number(p.principal || 0),
          description: "Sondertilgung (échéancier)",
          source: "schedule",
        });
      }
      raw.push({
        tx_key: `sched-${idx}-${p.date}`,
        tx_id: null,
        date: String(p.date || "").slice(0, 10),
        kind: "installment",
        account_name: "Échéancier",
        amount: Number(p.payment || 0),
        interest: Number(p.interest || 0),
        principal: Number(p.principal || 0),
        remaining_balance: Number(p.remaining_balance || 0),
        description: `Échéance #${p.month}`,
        source: "schedule",
      });
    });
  }

  raw.sort((a, b) => a.date.localeCompare(b.date));

  // Assign distinct colors per monthly installment amount tier (change >= 0.50 € -> next color)
  const tiers = [];
  let prevTierIdx = -1;
  const items = raw.map((it) => {
    if (it.kind === "sondertilgung") {
      return {
        ...it,
        color: "#10b981",
        radius: 3.6,
        payment_changed: false,
        tier_index: null,
      };
    }
    if (it.kind === "interest_only") {
      return {
        ...it,
        color: "#94a3b8",
        radius: 1.8,
        payment_changed: false,
        tier_index: null,
      };
    }
    let tierIdx = tiers.findIndex((tr) => Math.abs(tr.amount - it.amount) < 0.5);
    if (tierIdx === -1) {
      tierIdx = tiers.length;
      tiers.push({
        amount: it.amount,
        color: LOAN_TIER_COLORS[tierIdx % LOAN_TIER_COLORS.length],
        count: 0,
      });
    }
    tiers[tierIdx].count += 1;
    const paymentChanged = prevTierIdx !== -1 && tierIdx !== prevTierIdx;
    prevTierIdx = tierIdx;
    return {
      ...it,
      color: tiers[tierIdx].color,
      radius: 2.2,
      payment_changed: paymentChanged,
      tier_index: tierIdx,
    };
  });

  return { items, tiers };
}

export function renderLoanComparisonChart(simData, executedItems = [], opts = {}) {
  const { loanId = "", tiers = [] } = opts || {};
  const baseYearly = simData?.baseline?.yearly_summary || [];
  if (!baseYearly.length) return "";

  // Normalize scenarios: supports multi-scenario `simData.scenarios` OR legacy single `simData.simulated`
  const visibleScenarios = Array.isArray(simData?.scenarios)
    ? simData.scenarios.filter((s) => s.is_visible !== false && (s.simulated?.yearly_summary || []).length)
    : simData?.simulated?.yearly_summary?.length
    ? [{ id: "sim", name: "Scénario simulé", color: "#10b981", simulated: simData.simulated }]
    : [];

  const allYearsSet = new Set(baseYearly.map((r) => r.year));
  visibleScenarios.forEach((s) => {
    (s.simulated?.yearly_summary || []).forEach((r) => allYearsSet.add(r.year));
  });
  const allYears = Array.from(allYearsSet).sort();
  const baseMap = new Map(baseYearly.map((r) => [r.year, Number(r.remaining_balance || 0)]));

  const initBal = Number(simData.baseline?.initial_principal || baseYearly[0]?.remaining_balance || 1);
  const maxVal = Math.max(initBal, ...baseYearly.map((r) => Number(r.remaining_balance || 0)), 1);

  const firstYr = Number(allYears[0]);
  const lastYr = Number(allYears[allYears.length - 1]);
  const startFrac = simData.start_date ? isoToFracYear(simData.start_date) : firstYr;
  const txFracs = (executedItems || []).map((it) => isoToFracYear(it.date)).filter((f) => f !== null);
  const basePayoffFrac = simData.baseline?.payoff_date ? isoToFracYear(simData.baseline.payoff_date) : lastYr + 1;
  const scenPayoffFracs = visibleScenarios
    .map((s) => (s.simulated?.payoff_date ? isoToFracYear(s.simulated.payoff_date) : null))
    .filter((f) => f !== null);

  const minYr = Math.min(startFrac ?? firstYr, firstYr, ...(txFracs.length ? [Math.min(...txFracs)] : []));
  const maxYr = Math.max(basePayoffFrac ?? lastYr + 1, ...scenPayoffFracs, minYr + 1);

  const yearCount = Math.ceil(maxYr) - Math.floor(minYr) + 1;
  const w = 780;
  const h = yearCount > 24 ? 268 : 254;
  const padL = 70;
  const padR = 18;
  const padT = 24;
  const padB = yearCount > 24 ? 38 : 30;
  const cw = w - padL - padR;
  const ch = h - padT - padB;

  const xOfYr = (yrFrac) => padL + ((yrFrac - minYr) / Math.max(1e-6, maxYr - minYr)) * cw;
  const yOf = (v) => padT + ch - (Math.max(0, v) / maxVal) * ch;

  let grid = "";
  for (let i = 0; i <= 4; i++) {
    const gy = padT + (ch / 4) * i;
    const val = maxVal * (1 - i / 4);
    grid += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${w - padR}" y2="${gy.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3 3" />`;
    grid += `<text x="${padL - 8}" y="${(gy + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">${fmtAxisEur(val)}</text>`;
  }

  const buildCurvePts = (yearlyRows, payoffDateStr) => {
    const yMap = new Map(yearlyRows.map((r) => [r.year, Number(r.remaining_balance || 0)]));
    const pFrac = payoffDateStr ? isoToFracYear(payoffDateStr) : null;
    const lastRowYr = yearlyRows[yearlyRows.length - 1]?.year;
    const pts = [];
    if (startFrac !== null) {
      pts.push({
        label: simData.start_date ? fmtDate(simData.start_date) : String(firstYr),
        yr: String(firstYr),
        frac: startFrac,
        v: initBal,
        x: xOfYr(startFrac),
        y: yOf(initBal),
      });
    }
    for (const yr of allYears) {
      if (!yMap.has(yr)) continue;
      const yrNum = Number(yr);
      const val = yMap.get(yr);
      const isLast = yr === lastRowYr;
      const frac = Math.min(maxYr, isLast && pFrac ? pFrac : yrNum + 1);
      pts.push({ label: isLast && payoffDateStr ? fmtDate(payoffDateStr) : `Fin ${yr}`, yr, frac, v: val, x: xOfYr(frac), y: yOf(val) });
    }
    return pts;
  };

  const basePts = buildCurvePts(baseYearly, simData.baseline?.payoff_date);
  const baseLine = basePts.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");

  let fixedMarker = "";
  const feFrac = simData.fixed_rate_end_date ? isoToFracYear(simData.fixed_rate_end_date) : null;
  if (feFrac !== null && feFrac >= minYr && feFrac <= maxYr) {
    const fx = xOfYr(feFrac);
    fixedMarker = `
      <line x1="${fx.toFixed(1)}" y1="${padT}" x2="${fx.toFixed(1)}" y2="${(padT + ch).toFixed(1)}" stroke="#f59e0b" stroke-width="1.6" stroke-dasharray="5 4" />
      <text x="${Math.min(w - padR - 4, fx + 5).toFixed(1)}" y="${(padT + 25).toFixed(1)}" font-size="10" font-weight="600" fill="#f59e0b">Fin taux fixe (${fmtDate(simData.fixed_rate_end_date)})</text>`;
  }

  const { vGrid, xLabels } = buildAllYearGridAndLabels(minYr, maxYr, xOfYr, padT, ch, h);
  const todayMark = buildTodayDateMarker(minYr, maxYr, xOfYr, padT, ch, w, padR);

  // Baseline hover dots
  let baseDots = "";
  basePts.forEach((bp, i) => {
    if (i === 0) return;
    baseDots += `
      <circle cx="${bp.x.toFixed(1)}" cy="${bp.y.toFixed(1)}" r="1.5" fill="#94a3b8" stroke="var(--card)" stroke-width="0.6" opacity="0.55">
        <title>${escSvg(`${bp.label} • Sans Sondertilgung : ${fmtEur(bp.v)}`)}</title>
      </circle>`;
  });

  // Scenario curves & hover dots
  let scenDefs = "";
  let scenPaths = "";
  let scenDots = "";
  visibleScenarios.forEach((sc, idx) => {
    const col = sc.color || "#10b981";
    const sPts = buildCurvePts(sc.simulated?.yearly_summary || [], sc.simulated?.payoff_date);
    if (sPts.length < 2) return;
    const sLine = sPts.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
    if (visibleScenarios.length === 1) {
      const gid = `loanSimGrad-${escSvg(loanId || "0")}-${idx}`;
      scenDefs += `
        <linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${escSvg(col)}" stop-opacity="0.24" />
          <stop offset="100%" stop-color="${escSvg(col)}" stop-opacity="0.02" />
        </linearGradient>`;
      const sArea = `${sLine} L${sPts[sPts.length - 1].x.toFixed(1)},${(padT + ch).toFixed(1)} L${sPts[0].x.toFixed(1)},${(padT + ch).toFixed(1)} Z`;
      scenPaths += `<path d="${sArea}" fill="url(#${gid})" />`;
    }
    scenPaths += `<path d="${sLine}" fill="none" stroke="${escSvg(col)}" stroke-width="2.3" stroke-linejoin="round" />`;
    sPts.forEach((sp, i) => {
      if (i === 0) return;
      const bv = baseMap.has(sp.yr) ? baseMap.get(sp.yr) : 0;
      const diff = bv - sp.v;
      const diffTxt = Math.abs(diff) >= 1 ? ` (${diff > 0 ? "-" : "+"}${fmtEur(Math.abs(diff))} vs actuel)` : "";
      const tip = `${sp.label} • ${sc.name} : ${fmtEur(sp.v)}${diffTxt}`;
      scenDots += `
        <circle cx="${sp.x.toFixed(1)}" cy="${sp.y.toFixed(1)}" r="2" fill="${escSvg(col)}" stroke="var(--card)" stroke-width="0.7" opacity="0.82">
          <title>${escSvg(tip)}</title>
        </circle>`;
    });
  });

  // Helper to estimate Y balance on baseline curve if remaining_balance is missing
  const interpBalance = (frac) => {
    for (let i = 1; i < basePts.length; i++) {
      if (frac <= basePts[i].frac) {
        const span = Math.max(1e-6, basePts[i].frac - basePts[i - 1].frac);
        const t = Math.max(0, Math.min(1, (frac - basePts[i - 1].frac) / span));
        return basePts[i - 1].v + (basePts[i].v - basePts[i - 1].v) * t;
      }
    }
    return basePts[basePts.length - 1]?.v ?? initBal;
  };

  // Draw executed transaction points (normal monthly dots first, larger green Sondertilgung dots on top)
  const orderedTx = [
    ...(executedItems || []).filter((it) => it.kind !== "sondertilgung"),
    ...(executedItems || []).filter((it) => it.kind === "sondertilgung"),
  ];
  let txDots = "";
  orderedTx.forEach((it) => {
    const frac = isoToFracYear(it.date);
    if (frac === null) return;
    const bal = it.remaining_balance !== null && it.remaining_balance !== undefined ? it.remaining_balance : interpBalance(frac);
    const px = xOfYr(frac);
    const py = yOf(bal);
    const isSt = it.kind === "sondertilgung";
    const kindTxt = isSt
      ? "Sondertilgung"
      : it.kind === "interest_only"
      ? "Intérêts intercalaires"
      : it.payment_changed
      ? "Mensualité (nouveau palier)"
      : "Mensualité";
    const detailParts = [`${fmtDate(it.date)} • ${kindTxt} : ${fmtEur(it.amount)}`];
    if (it.interest !== null || it.principal !== null) {
      detailParts.push(`Zinsen ${it.interest !== null ? fmtEur(it.interest) : "—"} / Tilgung ${it.principal !== null ? fmtEur(it.principal) : "—"}`);
    }
    detailParts.push(`Capital restant : ${fmtEur(bal)}`);
    const shortCallout = `${fmtDate(it.date)} • ${fmtEur(it.amount)}`;
    txDots += `
      <g class="loan-tx-point"
        data-loan-id="${escSvg(loanId)}"
        data-tx-key="${escSvg(it.tx_key)}"
        data-x="${px.toFixed(1)}"
        data-y="${py.toFixed(1)}"
        data-color="${escSvg(it.color)}"
        data-r="${it.radius}"
        data-callout="${escSvg(shortCallout)}">
        <circle cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="7" fill="transparent" />
        <circle class="loan-tx-dot" cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="${it.radius}"
          fill="${escSvg(it.color)}" stroke="${isSt ? "#ffffff" : "var(--card)"}" stroke-width="${isSt ? "1.1" : "0.7"}" />
        <title>${escSvg(detailParts.join("\n") + "\nCliquer pour mettre en valeur dans la table")}</title>
      </g>`;
  });

  const hasSt = (executedItems || []).some((it) => it.kind === "sondertilgung");
  const hasIntOnly = (executedItems || []).some((it) => it.kind === "interest_only");
  const tierLegendHtml = (tiers || [])
    .map(
      (tr) =>
        `<span><span class="dot" style="background:${escSvg(tr.color)};width:6px;height:6px;"></span> Mensualité ${fmtEur(tr.amount)}</span>`
    )
    .join("");
  const scenLegendHtml = visibleScenarios
    .map(
      (sc) =>
        `<span><span class="dot" style="background:${escSvg(sc.color || "#10b981")}"></span> <strong>${escSvg(sc.name)}</strong></span>`
    )
    .join("");

  return `
    <svg class="loan-sim-svg" data-loan-id="${escSvg(loanId)}" viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      <defs>${scenDefs}</defs>
      ${vGrid}
      ${grid}
      ${fixedMarker}
      <path d="${baseLine}" fill="none" stroke="#64748b" stroke-width="2.2" stroke-dasharray="6 4" />
      ${scenPaths}
      ${todayMark.svg}
      ${baseDots}
      ${scenDots}
      ${txDots}
      <g class="loan-tx-active-layer" pointer-events="none"></g>
      ${xLabels}
    </svg>
    <div style="display:flex;gap:14px;justify-content:center;font-size:0.78rem;color:var(--text-muted);margin-top:6px;flex-wrap:wrap;align-items:center;">
      <span><span class="dot" style="background:#64748b"></span> Sans Sondertilgung (mensualité constante)</span>
      ${scenLegendHtml}
      ${tierLegendHtml}
      ${hasSt ? `<span><span class="dot" style="background:#10b981;width:9px;height:9px;border:1px solid #fff;"></span> <strong>Sondertilgung réalisée</strong></span>` : ""}
      ${hasIntOnly ? `<span><span class="dot" style="background:#94a3b8;width:6px;height:6px;"></span> Intérêts intercalaires</span>` : ""}
      ${todayMark.label ? `<span><span class="dot" style="background:#ec4899"></span> Aujourd'hui (${todayMark.label})</span>` : ""}
      ${feFrac !== null ? `<span><span class="dot" style="background:#f59e0b"></span> Fin taux fixe (${fmtDate(simData.fixed_rate_end_date)})</span>` : ""}
    </div>
  `;
}

export function renderMarketRatesChart(ratesData, userLoanRate = null, fixedEndDate = null) {
  const series = (ratesData?.series || []).filter((s) => (s.points || []).length >= 2);
  if (!series.length) {
    return `
      <div class="muted" style="padding:24px;text-align:center;">
        <div>Aucune donnée de taux BCE encore téléchargée. Clique sur <strong>↻ Actualiser les taux BCE</strong> pour charger 5 ans d'historique officiel (crédit immo Allemagne 5–10 ans, Bund 10 ans, taux BCE).</div>
      </div>`;
  }

  const allMonths = Array.from(new Set(series.flatMap((s) => s.points.map((p) => p.month)))).sort();
  const monthIdx = new Map(allMonths.map((m, i) => [m, i]));

  const allVals = series.flatMap((s) => s.points.map((p) => Number(p.value)));
  if (userLoanRate !== null && userLoanRate > 0) allVals.push(Number(userLoanRate));
  const rawMin = Math.min(...allVals, 0);
  const rawMax = Math.max(...allVals, 4);
  const pad = Math.max(0.25, (rawMax - rawMin) * 0.1);
  const yMin = Math.min(0, rawMin - pad);
  const yMax = rawMax + pad;

  const w = 820;
  const h = 250;
  const padL = 52;
  const padR = 18;
  const padT = 20;
  const padB = 30;
  const cw = w - padL - padR;
  const ch = h - padT - padB;

  const xOf = (m) => padL + (allMonths.length > 1 ? (monthIdx.get(m) / (allMonths.length - 1)) * cw : cw / 2);
  const yOf = (v) => padT + ch - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * ch;

  let grid = "";
  for (let i = 0; i <= 4; i++) {
    const gy = padT + (ch / 4) * i;
    const val = yMax - ((yMax - yMin) / 4) * i;
    grid += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${w - padR}" y2="${gy.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3 3" />`;
    grid += `<text x="${padL - 8}" y="${(gy + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">${val.toFixed(1)} %</text>`;
  }

  let refLine = "";
  if (userLoanRate !== null && userLoanRate > 0) {
    const ry = yOf(userLoanRate);
    const feTxt = fixedEndDate ? ` (garanti jusqu'au ${fmtDate(fixedEndDate)})` : "";
    refLine = `
      <line x1="${padL}" y1="${ry.toFixed(1)}" x2="${w - padR}" y2="${ry.toFixed(1)}" stroke="#10b981" stroke-width="1.8" stroke-dasharray="6 4" />
      <text x="${w - padR - 4}" y="${Math.max(padT + 11, ry - 5).toFixed(1)}" text-anchor="end" font-size="10.5" font-weight="700" fill="#10b981">Ton taux : ${Number(userLoanRate).toFixed(2)} %${escSvg(feTxt)}</text>`;
  }

  let paths = "";
  series.forEach((s) => {
    const col = s.color || "#3b82f6";
    const dPath = s.points
      .map((p, i) => `${i === 0 ? "M" : "L"}${xOf(p.month).toFixed(1)},${yOf(p.value).toFixed(1)}`)
      .join(" ");
    paths += `<path d="${dPath}" fill="none" stroke="${col}" stroke-width="2.2" stroke-linejoin="round" />`;

    const dotStep = Math.max(1, Math.floor(s.points.length / 28));
    s.points.forEach((p, i) => {
      if (i % dotStep === 0 || i === s.points.length - 1) {
        paths += `
          <circle cx="${xOf(p.month).toFixed(1)}" cy="${yOf(p.value).toFixed(1)}" r="${i === s.points.length - 1 ? "3.8" : "2.5"}"
            fill="${col}" stroke="var(--card)" stroke-width="1">
            <title>${escSvg(`${s.label} • ${fmtMonth(p.month)} : ${Number(p.value).toFixed(2)} %`)}</title>
          </circle>`;
      }
    });
  });

  const tickCount = Math.min(7, allMonths.length);
  let xLabels = "";
  for (let i = 0; i < tickCount; i++) {
    const idx = tickCount === 1 ? 0 : Math.round((i / (tickCount - 1)) * (allMonths.length - 1));
    const m = allMonths[idx];
    xLabels += `<text x="${xOf(m).toFixed(1)}" y="${h - 8}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${fmtMonth(m)}</text>`;
  }

  const legend = series
    .map((s) => {
      const arrow = s.direction === "rising" ? "↗" : s.direction === "falling" ? "↘" : "→";
      const dSign = s.delta_6m >= 0 ? "+" : "";
      const dCls = s.direction === "falling" ? "positive" : s.direction === "rising" ? "negative" : "muted";
      return `
        <span style="display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;background:var(--bg);border:1px solid var(--border);font-size:0.78rem;">
          <span class="dot" style="background:${s.color}"></span>
          <strong>${escSvg(s.label)}</strong>
          <span>${s.latest !== null ? `${Number(s.latest).toFixed(2)} %` : "—"}</span>
          <span class="${dCls}" title="Variation sur 6 mois">(${arrow} ${dSign}${s.delta_6m} pt / 6m)</span>
        </span>`;
    })
    .join("");

  return `
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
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

export function computeLinearRegression(pts, excludeCurrentMonth = true) {
  if (!pts || pts.length < 2) return null;
  const now = new Date();
  const curMonth = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
  let used = pts;
  let excludedCurrent = false;
  if (excludeCurrentMonth && pts.length >= 3 && pts[pts.length - 1].month === curMonth) {
    used = pts.slice(0, -1);
    excludedCurrent = true;
  }
  const n = used.length;
  if (n < 2) return null;

  let sumX = 0;
  let sumY = 0;
  for (let i = 0; i < n; i++) {
    sumX += i;
    sumY += Number(used[i].amount || 0);
  }
  const meanX = sumX / n;
  const meanY = sumY / n;
  let num = 0;
  let den = 0;
  for (let i = 0; i < n; i++) {
    const dx = i - meanX;
    num += dx * (Number(used[i].amount || 0) - meanY);
    den += dx * dx;
  }
  if (den <= 0) return null;
  const slope = num / den;
  const intercept = meanY - slope * meanX;
  const lastIdx = pts.length - 1;
  return {
    slope: Math.round(slope * 100) / 100,
    intercept,
    meanY: Math.round(meanY * 100) / 100,
    yStart: Math.max(0, intercept),
    yEnd: Math.max(0, intercept + slope * lastIdx),
    usedCount: n,
    excludedCurrent,
  };
}

export function renderCategoryTrendLineChart(months, expensesSeries, selectedKeys = [], incomeSeries = null, opts = {}) {
  const { showTrend = true, focusKey = null } = opts || {};
  const allMonths = months || [];
  const expCats = (expensesSeries?.categories || []).map((c) => ({ ...c, dir: "expense", key: `expense::${c.name}` }));
  const incCats = (incomeSeries?.categories || []).map((c) => ({ ...c, dir: "income", key: `income::${c.name}` }));
  const allCats = [...expCats, ...incCats];

  const selSet = new Set(selectedKeys || []);
  const activeCats = allCats.filter((c) => selSet.has(c.key) || selSet.has(c.name));

  if (!allMonths.length || !allCats.length) {
    return `<div class="muted" style="padding:28px;text-align:center;">Aucune donnée enregistrée sur cette période.</div>`;
  }
  if (!activeCats.length) {
    return `<div class="muted" style="padding:28px;text-align:center;">Sélectionne au moins une catégorie (dépense ou revenu) ci-dessous pour afficher son évolution mensuelle.</div>`;
  }

  // Sum per (direction, month, categoryName) across fixed + variable segments
  const amountMap = new Map();
  const ingestBars = (dir, bars) => {
    for (const bar of bars || []) {
      for (const seg of bar.segments || []) {
        const k = `${dir}||${bar.month}||${seg.name}`;
        amountMap.set(k, (amountMap.get(k) || 0) + Number(seg.amount || 0));
      }
    }
  };
  ingestBars("expense", expensesSeries?.bars);
  ingestBars("income", incomeSeries?.bars);

  const seriesData = activeCats.map((cat) => {
    const pts = allMonths.map((m) => ({
      month: m,
      amount: Math.round((amountMap.get(`${cat.dir}||${m}||${cat.name}`) || 0) * 100) / 100,
    }));
    const reg = computeLinearRegression(pts, true);
    return { ...cat, pts, reg };
  });

  const activeFocus = focusKey && seriesData.some((s) => s.key === focusKey) ? focusKey : null;
  const regTargets = showTrend
    ? activeFocus
      ? seriesData.filter((s) => s.key === activeFocus && s.reg)
      : seriesData.length <= 2
      ? seriesData.filter((s) => s.reg)
      : []
    : [];

  const maxVal = Math.max(
    1,
    ...seriesData.flatMap((s) => s.pts.map((p) => p.amount)),
    ...regTargets.flatMap((s) => [s.reg.yStart, s.reg.yEnd])
  );
  const yMax = maxVal * 1.08;

  const w = 840;
  const h = 290;
  const padL = 68;
  const padR = 20;
  const padT = 20;
  const padB = 34;
  const cw = w - padL - padR;
  const ch = h - padT - padB;

  const xOf = (idx) => padL + (allMonths.length > 1 ? (idx / (allMonths.length - 1)) * cw : cw / 2);
  const yOf = (v) => padT + ch - (Math.max(0, v) / Math.max(1e-6, yMax)) * ch;

  let grid = "";
  for (let i = 0; i <= 4; i++) {
    const gy = padT + (ch / 4) * i;
    const val = yMax * (1 - i / 4);
    grid += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${w - padR}" y2="${gy.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3 3" />`;
    grid += `<text x="${padL - 8}" y="${(gy + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">${fmtAxisEur(val)}</text>`;
  }

  let paths = "";
  let regLines = "";
  let dots = "";
  const hasIncomeCurve = seriesData.some((s) => s.dir === "income");

  seriesData.forEach((s) => {
    const col = s.color || "#3b82f6";
    const isInc = s.dir === "income";
    const isDimmed = activeFocus && s.key !== activeFocus;
    const isFocused = activeFocus && s.key === activeFocus;
    const lineOp = isDimmed ? "0.2" : "1";
    const sw = isFocused ? "3.0" : isInc ? "2.4" : "2.2";
    const dPath = s.pts
      .map((p, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yOf(p.amount).toFixed(1)}`)
      .join(" ");
    paths += `<path d="${dPath}" fill="none" stroke="${col}" stroke-width="${sw}" ${isInc ? 'stroke-dasharray="7 4"' : ""} stroke-linejoin="round" stroke-linecap="round" opacity="${lineOp}" />`;

    s.pts.forEach((p, i) => {
      const sign = isInc ? "+" : "-";
      const dirTxt = isInc ? "Revenu" : "Dépense";
      const tip = `${s.name} (${dirTxt}) • ${fmtMonth(p.month)} : ${sign}${fmtEur(p.amount)}`;
      dots += `
        <circle class="an-trend-dot" cx="${xOf(i).toFixed(1)}" cy="${yOf(p.amount).toFixed(1)}" r="${p.amount > 0 ? (isFocused ? "4.3" : "3.7") : "2.3"}"
          fill="${col}" stroke="var(--card)" stroke-width="1.2" opacity="${lineOp}" style="cursor:pointer;"
          data-month="${escSvg(p.month)}" data-cat-id="${s.category_id ?? ""}" data-dir="${s.dir}">
          <title>${escSvg(tip)}</title>
        </circle>`;
    });
  });

  // Draw clean linear regression overlay (only for 1-2 curves, or hovered category)
  regTargets.forEach((s) => {
    const col = s.color || "#3b82f6";
    const r = s.reg;
    const x1 = xOf(0);
    const y1 = yOf(r.yStart);
    const x2 = xOf(allMonths.length - 1);
    const y2 = yOf(r.yEnd);
    const arrow = r.slope > 1 ? "↗" : r.slope < -1 ? "↘" : "→";
    const slopeTxt = `${arrow} ${r.slope >= 0 ? "+" : ""}${r.slope.toFixed(1)} €/m`;
    regLines += `
      <line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}"
        stroke="${col}" stroke-width="2" stroke-dasharray="4 3" opacity="0.88">
        <title>${escSvg(`Régression linéaire ${s.name} : ${slopeTxt} (moy. ${fmtEur(r.meanY)}/mois)`)}</title>
      </line>
      <text x="${(x2 - 4).toFixed(1)}" y="${Math.max(padT + 11, y2 - 6).toFixed(1)}"
        text-anchor="end" font-size="10.5" font-weight="700" fill="${col}">${escSvg(slopeTxt)}</text>`;
  });

  let xLabels = "";
  const labelStep = allMonths.length > 12 ? Math.ceil(allMonths.length / 12) : 1;
  allMonths.forEach((m, i) => {
    if (i % labelStep === 0 || i === allMonths.length - 1) {
      xLabels += `<text x="${xOf(i).toFixed(1)}" y="${h - 8}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${fmtMonth(m)}</text>`;
    }
  });

  // Trend insight summary banner (smart per-focus / 1-2 curves / cumulative sum for 3+)
  const fmtSlopeBadge = (slope, dir) => {
    const arrow = slope > 1 ? "↗" : slope < -1 ? "↘" : "→";
    const sign = slope >= 0 ? "+" : "";
    const cls =
      Math.abs(slope) <= 1
        ? "muted"
        : dir === "expense"
        ? slope > 0
          ? "negative"
          : "positive"
        : slope > 0
        ? "positive"
        : "negative";
    return `<strong class="${cls}">${arrow} ${sign}${fmtEur(slope)}/mois</strong>`;
  };

  let trendBanner = "";
  if (showTrend && allMonths.length >= 2) {
    const anyExcluded = seriesData.some((s) => s.reg?.excludedCurrent);
    const exclNote = anyExcluded ? " • hors mois en cours incomplet" : "";

    if (regTargets.length) {
      const itemsHtml = regTargets
        .map(
          (s) => `
          <span style="display:inline-flex;align-items:center;gap:6px;">
            <span class="dot" style="background:${escSvg(s.color)}"></span>
            <strong>${escSvg(s.name)}</strong> : ${fmtSlopeBadge(s.reg.slope, s.dir)}
            <span class="muted">(moy. ${fmtEur(s.reg.meanY)}/m)</span>
          </span>`
        )
        .join(`<span class="muted">•</span>`);
      trendBanner = `
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;padding:7px 10px;border-radius:9px;background:var(--bg);border:1px solid var(--border);font-size:0.81rem;">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <span>📐 ${activeFocus ? "Focus" : "Tendance"} :</span>
            ${itemsHtml}
          </div>
          <span class="muted" style="font-size:0.74rem;">Régression linéaire${exclNote}</span>
        </div>`;
    } else if (seriesData.length >= 3) {
      // Cumulative sum trend of selected expenses (and/or incomes)
      const expSelected = seriesData.filter((s) => s.dir === "expense");
      const incSelected = seriesData.filter((s) => s.dir === "income");
      const parts = [];
      if (expSelected.length) {
        const sumPts = allMonths.map((m, idx) => ({
          month: m,
          amount: expSelected.reduce((acc, s) => acc + s.pts[idx].amount, 0),
        }));
        const sumReg = computeLinearRegression(sumPts, true);
        if (sumReg) {
          parts.push(
            `<span>Cumul ${expSelected.length} dépenses : ${fmtSlopeBadge(sumReg.slope, "expense")} <span class="muted">(moy. ${fmtEur(sumReg.meanY)}/m)</span></span>`
          );
        }
      }
      if (incSelected.length) {
        const sumPts = allMonths.map((m, idx) => ({
          month: m,
          amount: incSelected.reduce((acc, s) => acc + s.pts[idx].amount, 0),
        }));
        const sumReg = computeLinearRegression(sumPts, true);
        if (sumReg) {
          parts.push(
            `<span>Cumul ${incSelected.length} revenus : ${fmtSlopeBadge(sumReg.slope, "income")} <span class="muted">(moy. ${fmtEur(sumReg.meanY)}/m)</span></span>`
          );
        }
      }
      if (parts.length) {
        trendBanner = `
          <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;padding:7px 10px;border-radius:9px;background:var(--bg);border:1px solid var(--border);font-size:0.81rem;">
            <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
              <span>📐 ${parts.join(` <span class="muted">•</span> `)}</span>
            </div>
            <span class="muted" style="font-size:0.74rem;">Survole une pastille active pour isoler sa droite${exclNote}</span>
          </div>`;
      }
    }
  }

  return `
    ${trendBanner}
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      ${grid}
      ${paths}
      ${regLines}
      ${dots}
      ${xLabels}
    </svg>
    <div class="muted" style="font-size:0.75rem;text-align:center;margin-top:4px;">
      ${hasIncomeCurve ? "Ligne pleine = Dépenses • Ligne pointillée = Revenus • " : ""}💡 Survole un point pour le montant • Clique pour ouvrir les transactions
    </div>
  `;
}

export function renderNetWorthChart(snapshots, summary = {}) {
  const pts = (snapshots || []).filter((s) => s && s.snapshot_date);
  const cash = Math.max(0, Number(summary.cash_total || 0));
  const inv = Math.max(0, Number(summary.investments_total || 0));
  const re = Math.max(0, Number(summary.real_estate_total || 0));
  const assets = Math.max(1, cash + inv + re);
  const pCash = (cash / assets) * 100;
  const pInv = (inv / assets) * 100;
  const pRe = (re / assets) * 100;

  const compositionBar = `
    <div style="margin-top:10px;">
      <div style="display:flex;justify-content:space-between;font-size:0.76rem;color:var(--text-muted);margin-bottom:4px;flex-wrap:wrap;gap:6px;">
        <span>Répartition des actifs bruts (${fmtEur(cash + inv + re)})</span>
        <span>
          <span class="dot" style="background:#3b82f6"></span> Cash ${pCash.toFixed(0)}%
          &nbsp;<span class="dot" style="background:#10b981"></span> Bourse ${pInv.toFixed(0)}%
          ${re > 0 ? `&nbsp;<span class="dot" style="background:#8b5cf6"></span> Immo ${pRe.toFixed(0)}%` : ""}
        </span>
      </div>
      <div style="display:flex;height:10px;border-radius:999px;overflow:hidden;background:var(--bg);border:1px solid var(--border);">
        ${pCash > 0 ? `<div style="width:${pCash.toFixed(2)}%;background:#3b82f6;" title="Liquidités : ${fmtEur(cash)}"></div>` : ""}
        ${pInv > 0 ? `<div style="width:${pInv.toFixed(2)}%;background:#10b981;" title="Investissements : ${fmtEur(inv)}"></div>` : ""}
        ${pRe > 0 ? `<div style="width:${pRe.toFixed(2)}%;background:#8b5cf6;" title="Immobilier : ${fmtEur(re)}"></div>` : ""}
      </div>
    </div>`;

  if (pts.length < 2) {
    const firstDt = pts.length === 1 ? fmtDate(pts[0].snapshot_date) : "aujourd'hui";
    return `
      <div style="padding:12px 4px;">
        <div class="muted" style="font-size:0.84rem;margin-bottom:10px;">
          📊 1er relevé enregistré le <strong>${escSvg(firstDt)}</strong> (${fmtEur(summary.net_worth || 0)}).
          La courbe d'évolution du patrimoine net s'affichera automatiquement dès le 2e jour de suivi.
        </div>
        ${compositionBar}
      </div>`;
  }

  const vals = pts.map((p) => Number(p.net_worth || 0));
  const rawMin = Math.min(...vals);
  const rawMax = Math.max(...vals);
  const pad = Math.max(500, (rawMax - rawMin) * 0.14);
  const yMin = rawMin - pad;
  const yMax = rawMax + pad;

  const w = 540;
  const h = 195;
  const padL = 68;
  const padR = 16;
  const padT = 16;
  const padB = 28;
  const cw = w - padL - padR;
  const ch = h - padT - padB;

  const xOf = (i) => padL + (i / (pts.length - 1)) * cw;
  const yOf = (v) => padT + ch - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * ch;

  let grid = "";
  for (let i = 0; i <= 3; i++) {
    const gy = padT + (ch / 3) * i;
    const val = yMax - ((yMax - yMin) / 3) * i;
    grid += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${w - padR}" y2="${gy.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3 3" />`;
    grid += `<text x="${padL - 8}" y="${(gy + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">${fmtAxisEur(val)}</text>`;
  }

  const delta = vals[vals.length - 1] - vals[0];
  const strokeCol = delta >= 0 ? "#10b981" : "#ef4444";
  const lineD = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yOf(p.net_worth).toFixed(1)}`).join(" ");
  const areaD = `${lineD} L${xOf(pts.length - 1).toFixed(1)},${(padT + ch).toFixed(1)} L${xOf(0).toFixed(1)},${(padT + ch).toFixed(1)} Z`;

  const dotStep = Math.max(1, Math.floor(pts.length / 24));
  let dots = "";
  pts.forEach((p, i) => {
    if (i % dotStep === 0 || i === pts.length - 1) {
      const tip = `${fmtDate(p.snapshot_date)} • Patrimoine net : ${fmtEur(p.net_worth)} (Cash ${fmtEur(p.cash_total)} • Bourse ${fmtEur(p.investments_total)}${p.real_estate_total ? ` • Immo ${fmtEur(p.real_estate_total)}` : ""} • Crédits -${fmtEur(p.loans_total)})`;
      dots += `<circle cx="${xOf(i).toFixed(1)}" cy="${yOf(p.net_worth).toFixed(1)}" r="${i === pts.length - 1 ? "3.8" : "2.6"}" fill="${strokeCol}" stroke="var(--card)" stroke-width="1"><title>${escSvg(tip)}</title></circle>`;
    }
  });

  const tickCount = Math.min(5, pts.length);
  let xLabels = "";
  for (let i = 0; i < tickCount; i++) {
    const idx = tickCount === 1 ? 0 : Math.round((i / (tickCount - 1)) * (pts.length - 1));
    xLabels += `<text x="${xOf(idx).toFixed(1)}" y="${h - 7}" text-anchor="middle" font-size="9.5" fill="var(--text-muted)">${fmtDate(pts[idx].snapshot_date)}</text>`;
  }

  const deltaSign = delta >= 0 ? "+" : "";
  return `
    <div style="display:flex;justify-content:space-between;align-items:center;font-size:0.8rem;margin-bottom:4px;flex-wrap:wrap;gap:6px;">
      <span class="muted">Variation depuis le ${fmtDate(pts[0].snapshot_date)} :</span>
      <strong class="${delta >= 0 ? "positive" : "negative"}">${deltaSign}${fmtEur(delta)}</strong>
    </div>
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      <defs>
        <linearGradient id="nwGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${strokeCol}" stop-opacity="0.32" />
          <stop offset="100%" stop-color="${strokeCol}" stop-opacity="0.02" />
        </linearGradient>
      </defs>
      ${grid}
      <path d="${areaD}" fill="url(#nwGrad)" />
      <path d="${lineD}" fill="none" stroke="${strokeCol}" stroke-width="2.4" stroke-linejoin="round" />
      ${dots}
      ${xLabels}
    </svg>
    ${compositionBar}
  `;
}

export function renderCashflowForecastChart(fc) {
  const pts = fc?.points || [];
  const events = fc?.events || [];
  const s = fc?.summary || {};
  if (pts.length < 2) {
    return `<div class="muted" style="padding:20px;text-align:center;">Aucune donnée de prévision disponible.</div>`;
  }

  const threshold = fc.threshold !== null && fc.threshold !== undefined ? Number(fc.threshold) : null;
  const alertLevel = threshold !== null ? threshold : 0;
  const vals = pts.map((p) => Number(p.balance || 0));
  if (threshold !== null) vals.push(threshold);
  vals.push(0);

  const rawMin = Math.min(...vals);
  const rawMax = Math.max(...vals);
  const span = Math.max(100, rawMax - rawMin);
  const yMin = rawMin - span * 0.12;
  const yMax = rawMax + span * 0.14;

  const w = 840;
  const h = 235;
  const padL = 72;
  const padR = 20;
  const padT = 22;
  const padB = 30;
  const cw = w - padL - padR;
  const ch = h - padT - padB;

  const xOf = (idx) => padL + (idx / Math.max(1, pts.length - 1)) * cw;
  const yOf = (v) => padT + ch - ((v - yMin) / Math.max(1e-6, yMax - yMin)) * ch;

  // Horizontal grid + Y labels
  let grid = "";
  for (let i = 0; i <= 4; i++) {
    const gy = padT + (ch / 4) * i;
    const val = yMax - ((yMax - yMin) / 4) * i;
    grid += `<line x1="${padL}" y1="${gy.toFixed(1)}" x2="${w - padR}" y2="${gy.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3 3" />`;
    grid += `<text x="${padL - 8}" y="${(gy + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="var(--text-muted)">${fmtAxisEur(val)}</text>`;
  }

  // Subtle vertical month boundaries (1st of each month)
  let monthMarkers = "";
  pts.forEach((p, idx) => {
    if (idx > 0 && p.date.endsWith("-01")) {
      const mx = xOf(idx);
      monthMarkers += `
        <line x1="${mx.toFixed(1)}" y1="${padT}" x2="${mx.toFixed(1)}" y2="${(padT + ch).toFixed(1)}" stroke="var(--border)" stroke-width="1" stroke-dasharray="2 3" opacity="0.7" />
        <text x="${(mx + 4).toFixed(1)}" y="${(padT + 11).toFixed(1)}" font-size="9" fill="var(--text-muted)">${escSvg(fmtMonth(p.date.slice(0, 7)))}</text>`;
    }
  });

  // Zero line & optional alert threshold line
  let refLines = "";
  if (yMin < 0 && yMax > 0) {
    const zy = yOf(0);
    refLines += `<line x1="${padL}" y1="${zy.toFixed(1)}" x2="${w - padR}" y2="${zy.toFixed(1)}" stroke="#ef4444" stroke-width="1.2" opacity="0.55" />`;
  }
  if (threshold !== null) {
    const ty = yOf(threshold);
    refLines += `
      <line x1="${padL}" y1="${ty.toFixed(1)}" x2="${w - padR}" y2="${ty.toFixed(1)}" stroke="#f59e0b" stroke-width="1.7" stroke-dasharray="6 4" />
      <text x="${(w - padR - 4).toFixed(1)}" y="${Math.max(padT + 11, ty - 5).toFixed(1)}" text-anchor="end" font-size="10" font-weight="700" fill="#f59e0b">Seuil d'alerte : ${fmtEur(threshold)}</text>`;
  }

  // Step-like daily curve (accurate day-by-day trajectory)
  const lineD = pts.map((p, i) => `${i === 0 ? "M" : "L"}${xOf(i).toFixed(1)},${yOf(p.balance).toFixed(1)}`).join(" ");
  const baselineY = Math.min(padT + ch, Math.max(padT, yOf(Math.max(0, yMin))));
  const areaD = `${lineD} L${xOf(pts.length - 1).toFixed(1)},${baselineY.toFixed(1)} L${xOf(0).toFixed(1)},${baselineY.toFixed(1)} Z`;
  const strokeCol = s.below_threshold ? "#f59e0b" : "#3b82f6";

  // Group events by date for crisp tooltips on event days
  const evByDate = new Map();
  events.forEach((ev) => {
    if (!evByDate.has(ev.date)) evByDate.set(ev.date, []);
    evByDate.get(ev.date).push(ev);
  });

  let eventDots = "";
  let minIdx = 0;
  pts.forEach((p, idx) => {
    if (p.date === s.min_balance_date) minIdx = idx;
    const dayEvs = evByDate.get(p.date);
    if (!dayEvs || !dayEvs.length) return;
    const px = xOf(idx);
    const py = yOf(p.balance);
    const isBelow = p.balance < alertLevel;
    const hasMajor = dayEvs.some((e) => e.frequency === "quarterly" || e.frequency === "yearly");
    const col = isBelow ? "#ef4444" : p.delta >= 0 ? "#10b981" : "#f97316";
    const r = hasMajor ? 4.3 : 3.2;
    const lines = [
      `${fmtDate(p.date)} • Solde estimé : ${fmtEur(p.balance)}`,
      ...dayEvs.map((e) => `${e.amount >= 0 ? "+" : ""}${fmtEur(e.amount)} — ${e.name}`),
    ];
    eventDots += `
      <circle cx="${px.toFixed(1)}" cy="${py.toFixed(1)}" r="${r}" fill="${col}" stroke="var(--card)" stroke-width="1.1">
        <title>${escSvg(lines.join("\n"))}</title>
      </circle>`;
  });

  // Highlighted lowest balance marker ("Point bas")
  const minPt = pts[minIdx] || pts[0];
  const minX = xOf(minIdx);
  const minY = yOf(minPt.balance);
  const minColor = minPt.balance < alertLevel ? "#ef4444" : "#38bdf8";
  const minNearRight = minX > w - padR - 150;
  const minAnchor = minNearRight ? "end" : "start";
  const minLabelX = minNearRight ? minX - 8 : minX + 8;
  const minLabelY = Math.min(padT + ch - 6, Math.max(padT + 14, minY + 14));
  const minMarker = `
    <g>
      <circle cx="${minX.toFixed(1)}" cy="${minY.toFixed(1)}" r="6" fill="none" stroke="${minColor}" stroke-width="2" />
      <circle cx="${minX.toFixed(1)}" cy="${minY.toFixed(1)}" r="3.2" fill="${minColor}" />
      <text x="${minLabelX.toFixed(1)}" y="${minLabelY.toFixed(1)}" text-anchor="${minAnchor}" font-size="10" font-weight="700" fill="${minColor}">
        Point bas : ${fmtEur(minPt.balance)} (${fmtDate(minPt.date)})
      </text>
    </g>`;

  // X-axis date ticks (5–6 evenly spaced labels)
  const tickCount = Math.min(6, pts.length);
  let xLabels = "";
  for (let i = 0; i < tickCount; i++) {
    const idx = tickCount === 1 ? 0 : Math.round((i / (tickCount - 1)) * (pts.length - 1));
    xLabels += `<text x="${xOf(idx).toFixed(1)}" y="${h - 7}" text-anchor="middle" font-size="9.5" fill="var(--text-muted)">${fmtDate(pts[idx].date)}</text>`;
  }

  return `
    <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      <defs>
        <linearGradient id="cfForecastGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${strokeCol}" stop-opacity="0.28" />
          <stop offset="100%" stop-color="${strokeCol}" stop-opacity="0.02" />
        </linearGradient>
      </defs>
      ${grid}
      ${monthMarkers}
      ${refLines}
      <path d="${areaD}" fill="url(#cfForecastGrad)" />
      <path d="${lineD}" fill="none" stroke="${strokeCol}" stroke-width="2.3" stroke-linejoin="round" />
      ${eventDots}
      ${minMarker}
      ${xLabels}
    </svg>
    <div style="display:flex;gap:14px;justify-content:center;font-size:0.76rem;color:var(--text-muted);margin-top:6px;flex-wrap:wrap;align-items:center;">
      <span><span class="dot" style="background:#10b981"></span> Entrée (revenu / virement)</span>
      <span><span class="dot" style="background:#f97316"></span> Sortie fixe (abonnement / crédit)</span>
      <span><span class="dot" style="background:#ef4444"></span> Sous le seuil d'alerte</span>
      ${threshold !== null ? `<span><span class="dot" style="background:#f59e0b"></span> Seuil (${fmtEur(threshold)})</span>` : ""}
    </div>
  `;
}
