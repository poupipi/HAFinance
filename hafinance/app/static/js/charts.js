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
    bars += `
      <rect x="${cx - barW - 2}" y="${padT + chartH - hInc}" width="${barW}" height="${hInc}" rx="4" fill="#10b981">
        <title>${d.month} Revenus: ${fmtEur(d.income)}</title>
      </rect>
      <rect x="${cx + 2}" y="${padT + chartH - hExp}" width="${barW}" height="${hExp}" rx="4" fill="#ef4444">
        <title>${d.month} Dépenses: ${fmtEur(d.expenses)}</title>
      </rect>
      <text x="${cx}" y="${h - 8}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${d.month}</text>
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
