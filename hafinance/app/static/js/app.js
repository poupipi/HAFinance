import { api } from "./api.js";
import { computeLinearRegression, fmtDate, fmtDateTime, fmtEur, fmtMonth, renderAmortizationChart, renderCashflowChart, renderCategoryTrendLineChart, renderDonutChart, renderGroupedStackedBarChart, renderLoanComparisonChart, renderMarketRatesChart, renderSecurityPriceChart } from "./charts.js";

const state = {
  tab: "dashboard",
  categories: [],
  accounts: [],
  recurringMonths: 12,
  analyticsFilters: {
    period: "12m",
    date_from: "",
    date_to: "",
    account_id: "",
    exclude_transfers: true,
    exclude_investments: false,
    mode: "category", // "category" | "fixed_vs_variable" | "fixed_only" | "variable_only"
  },
  analyticsSelectedSeg: null, // { month, dir, catId, catName, catColor, fixedFilter, amount }
  analyticsTrend: {
    selectedCats: null, // null -> auto Top 5 most expensive categories
    showTrend: true,
    focusKey: null,
  },
  invFilters: {
    account_id: "",
    security_id: "",
    period: "1y",
    chart_mode: "weighted", // "weighted" | "compare" | "unit"
  },
  txViewMode: "list", // "list" | "categories" | "duplicates"
  txFilters: {
    account_id: "",
    category_ids: [],
    period: "",
    date_from: "",
    date_to: "",
    search: "",
    direction: "",
    fixed_filter: "all",
    min_amount: "",
    max_amount: "",
    sort: "date_desc",
    limit: 100,
    offset: 0,
  },
};

const TAB_META = {
  dashboard: ["Vue globale", "Patrimoine net unifié : DKB • ING ETF & Crédit • Société Générale CTO"],
  transactions: ["Transactions & Budget", "Comptes courants DKB, filtres, catégories et doublons"],
  analytics: ["Analyse Dépenses & Revenus", "Graphiques en barres empilées par catégorie et taux d'épargne"],
  recurring: ["Abonnements & Dépenses récurrentes", "Détection hebdomadaire, mensuelle, trimestrielle et annuelle avec confirmation"],
  investments: ["Investissements", "ING Direkt-Depot (ETF) & Société Générale Compte-Titres"],
  loans: ["Immobilier & Crédit", "Biens immobiliers, équité nette & suivi ING Baufinanzierung"],
  sync: ["Synchro, Imports & Règles", "Enable Banking (DKB), PDF ING, CSV SG / Finanzguru et règles"],
};

function freqLabel(f) {
  return { weekly: "Hebdomadaire", monthly: "Mensuel", quarterly: "Trimestriel", yearly: "Annuel" }[f] || f;
}

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toast(msg, type = "info") {
  const box = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 4800);
}

function setBanner(html) {
  const b = document.getElementById("alert-banner");
  if (!html) {
    b.classList.add("hidden");
    b.innerHTML = "";
  } else {
    b.classList.remove("hidden");
    b.innerHTML = html;
  }
}

function accountTypeLabel(t) {
  return { checking: "Courant", savings: "Épargne", investment: "Bourse", loan: "Crédit" }[t] || t;
}

function parseHexColor(hex) {
  const m = /^#?([a-f\d]{3}|[a-f\d]{6})$/i.exec(String(hex || "").trim());
  if (!m) return [100, 116, 139];
  let h = m[1];
  if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}

function hexToRgba(hex, alpha) {
  const [r, g, b] = parseHexColor(hex);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function mountDateRangeCalendar({ wrapId, btnId, panelId, initialFrom = "", initialTo = "", onApply, onOpen }) {
  const wrap = document.getElementById(wrapId);
  const panel = document.getElementById(panelId);
  const btn = document.getElementById(btnId);
  if (!wrap || !panel || !btn) return null;

  const FR_MONTHS = ["Janvier", "Février", "Mars", "Avril", "Mai", "Juin", "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre"];
  let draftFrom = initialFrom || "";
  let draftTo = initialTo || "";
  const initRef = draftTo || draftFrom || new Date().toISOString().slice(0, 10);
  let calYear = Number(initRef.slice(0, 4)) || new Date().getFullYear();
  let calMonth = (Number(initRef.slice(5, 7)) || new Date().getMonth() + 1) - 1;
  const pad2 = (n) => String(n).padStart(2, "0");
  const isoDate = (y, m0, d) => `${y}-${pad2(m0 + 1)}-${pad2(d)}`;
  const todayIso = new Date().toISOString().slice(0, 10);

  const renderPanel = () => {
    const firstDow = (new Date(calYear, calMonth, 1).getDay() + 6) % 7;
    const daysInMonth = new Date(calYear, calMonth + 1, 0).getDate();
    let cells = ["Lu", "Ma", "Me", "Je", "Ve", "Sa", "Di"].map((d) => `<div class="cal-dow">${d}</div>`).join("");
    for (let i = 0; i < firstDow; i++) cells += `<div></div>`;
    for (let day = 1; day <= daysInMonth; day++) {
      const ds = isoDate(calYear, calMonth, day);
      const isEdge = ds === draftFrom || ds === draftTo;
      const inRange = draftFrom && draftTo && ds > draftFrom && ds < draftTo;
      const isToday = ds === todayIso;
      const cls = `cal-day${isEdge ? " is-edge" : inRange ? " in-range" : ""}${isToday ? " is-today" : ""}`;
      cells += `<button type="button" class="${cls}" data-date="${ds}">${day}</button>`;
    }

    panel.innerHTML = `
      <div class="cal-presets">
        <button type="button" class="btn btn-secondary btn-sm cal-preset" data-preset="30d" style="padding:2px 7px;font-size:0.73rem;">30 j</button>
        <button type="button" class="btn btn-secondary btn-sm cal-preset" data-preset="90d" style="padding:2px 7px;font-size:0.73rem;">90 j</button>
        <button type="button" class="btn btn-secondary btn-sm cal-preset" data-preset="month" style="padding:2px 7px;font-size:0.73rem;">Ce mois</button>
        <button type="button" class="btn btn-secondary btn-sm cal-preset" data-preset="ytd" style="padding:2px 7px;font-size:0.73rem;">Cette année</button>
        <button type="button" class="btn btn-ghost btn-sm cal-preset" data-preset="clear" style="padding:2px 7px;font-size:0.73rem;">Effacer</button>
      </div>
      <div class="cal-header">
        <div style="display:flex;gap:4px;">
          <button type="button" class="btn btn-ghost btn-sm cal-nav" data-nav="prev-yr" style="padding:2px 6px;" title="Année précédente">«</button>
          <button type="button" class="btn btn-ghost btn-sm cal-nav" data-nav="prev-mo" style="padding:2px 7px;" title="Mois précédent">‹</button>
        </div>
        <span>${FR_MONTHS[calMonth]} ${calYear}</span>
        <div style="display:flex;gap:4px;">
          <button type="button" class="btn btn-ghost btn-sm cal-nav" data-nav="next-mo" style="padding:2px 7px;" title="Mois suivant">›</button>
          <button type="button" class="btn btn-ghost btn-sm cal-nav" data-nav="next-yr" style="padding:2px 6px;" title="Année suivante">»</button>
        </div>
      </div>
      <div class="cal-grid">${cells}</div>
      <div class="cal-footer">
        <span class="muted">${draftFrom ? esc(fmtDate(draftFrom)) : "Début ?"} → ${draftTo ? esc(fmtDate(draftTo)) : "Fin ?"}</span>
        <button type="button" class="btn btn-sm cal-apply-btn" style="padding:3px 10px;font-size:0.76rem;">✓ Appliquer</button>
      </div>
    `;

    panel.querySelectorAll(".cal-nav").forEach((b) =>
      b.addEventListener("click", () => {
        const nav = b.dataset.nav;
        if (nav === "prev-mo") { calMonth -= 1; if (calMonth < 0) { calMonth = 11; calYear -= 1; } }
        else if (nav === "next-mo") { calMonth += 1; if (calMonth > 11) { calMonth = 0; calYear += 1; } }
        else if (nav === "prev-yr") { calYear -= 1; }
        else if (nav === "next-yr") { calYear += 1; }
        renderPanel();
      })
    );
    panel.querySelectorAll(".cal-day").forEach((b) =>
      b.addEventListener("click", () => {
        const picked = b.dataset.date;
        if (!draftFrom || (draftFrom && draftTo)) {
          draftFrom = picked;
          draftTo = "";
        } else if (picked < draftFrom) {
          draftTo = draftFrom;
          draftFrom = picked;
        } else {
          draftTo = picked;
        }
        renderPanel();
      })
    );
    panel.querySelectorAll(".cal-preset").forEach((b) =>
      b.addEventListener("click", () => {
        const now = new Date();
        const toIso = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
        const p = b.dataset.preset;
        if (p === "clear") { draftFrom = ""; draftTo = ""; }
        else if (p === "30d") { draftFrom = toIso(new Date(now.getTime() - 30 * 86400000)); draftTo = toIso(now); }
        else if (p === "90d") { draftFrom = toIso(new Date(now.getTime() - 90 * 86400000)); draftTo = toIso(now); }
        else if (p === "month") { draftFrom = `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-01`; draftTo = toIso(now); }
        else if (p === "ytd") { draftFrom = `${now.getFullYear()}-01-01`; draftTo = toIso(now); }
        panel.classList.add("hidden");
        onApply(draftFrom, draftTo);
      })
    );
    panel.querySelector(".cal-apply-btn")?.addEventListener("click", () => {
      panel.classList.add("hidden");
      onApply(draftFrom, draftTo || draftFrom);
    });
  };

  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    const opening = panel.classList.contains("hidden");
    if (opening && onOpen) onOpen();
    panel.classList.toggle("hidden");
    if (opening) renderPanel();
  });
  panel.addEventListener("click", (e) => e.stopPropagation());

  const outsideKey = `_hfCalOutside_${wrapId}`;
  if (window[outsideKey]) document.removeEventListener("click", window[outsideKey]);
  window[outsideKey] = (e) => {
    if (!wrap.contains(e.target) && !panel.classList.contains("hidden")) {
      panel.classList.add("hidden");
    }
  };
  document.addEventListener("click", window[outsideKey]);
  return { panel };
}

function blendWithThemeSurface(hex, ratio = 0.24) {
  const isLight = document.body.classList.contains("light");
  const [sr, sg, sb] = isLight ? [255, 255, 255] : [22, 32, 51];
  const [cr, cg, cb] = parseHexColor(hex);
  const r = Math.round(sr * (1 - ratio) + cr * ratio);
  const g = Math.round(sg * (1 - ratio) + cg * ratio);
  const b = Math.round(sb * (1 - ratio) + cb * ratio);
  return `#${[r, g, b].map((x) => x.toString(16).padStart(2, "0")).join("")}`;
}

function categoryRowStyle(color) {
  const isLight = document.body.classList.contains("light");
  const safeColor = color || "#64748b";
  return `--row-cat-bg:${hexToRgba(safeColor, isLight ? 0.09 : 0.11)};--row-cat-hover:${hexToRgba(safeColor, isLight ? 0.16 : 0.19)};--row-cat-accent:${safeColor};`;
}

function categorySelectStyle(cat) {
  if (!cat || !cat.color) return "";
  const isLight = document.body.classList.contains("light");
  const bg = blendWithThemeSurface(cat.color, isLight ? 0.16 : 0.24);
  return `background-color:${bg};border-left:4px solid ${esc(cat.color)};`;
}

function renderGroupedCategoryOptions(categories, selectedId) {
  const isLight = document.body.classList.contains("light");
  const textCol = isLight ? "#0f172a" : "#f1f5f9";
  const groups = [
    { kind: "expense", label: "💸 Dépenses" },
    { kind: "income", label: "💰 Revenus" },
    { kind: "investment", label: "📈 Épargne & Investissement" },
    { kind: "transfer", label: "⇄ Virements internes" },
  ];
  const byKind = { expense: [], income: [], investment: [], transfer: [] };
  for (const c of categories || []) {
    const k = byKind[c.kind] ? c.kind : "expense";
    byKind[k].push(c);
  }
  const sortCats = (arr) =>
    arr.slice().sort((a, b) => {
      if (a.name === "Non catégorisé") return 1;
      if (b.name === "Non catégorisé") return -1;
      return a.name.localeCompare(b.name, "fr");
    });

  return groups
    .filter((g) => byKind[g.kind].length > 0)
    .map((g) => {
      const opts = sortCats(byKind[g.kind])
        .map((c) => {
          const optBg = blendWithThemeSurface(c.color || "#64748b", isLight ? 0.22 : 0.30);
          const isSel = String(c.id) === String(selectedId) ? "selected" : "";
          return `<option value="${c.id}" style="background-color:${optBg};color:${textCol};" ${isSel}>${esc(c.name)}</option>`;
        })
        .join("");
      return `<optgroup label="${g.label}">${opts}</optgroup>`;
    })
    .join("");
}

function applyCategoryTintToRowAndSelect(txId, categoryId) {
  const cat = (state.categories || []).find((c) => String(c.id) === String(categoryId));
  const color = cat?.color || "#64748b";
  const isLight = document.body.classList.contains("light");
  const sel = document.querySelector(`.tx-cat-select[data-tx-id="${txId}"]`);
  if (sel && cat) {
    sel.value = String(categoryId);
    sel.style.backgroundColor = blendWithThemeSurface(color, isLight ? 0.16 : 0.24);
    sel.style.borderLeft = `4px solid ${color}`;
  }
}

// ------------------------------------------------------------------
// TAB 1: DASHBOARD
// ------------------------------------------------------------------
async function renderDashboard() {
  const root = document.getElementById("view-root");
  const actions = document.getElementById("topbar-actions");
  const data = await api.dashboard();
  state.accounts = data.accounts;

  actions.innerHTML = data.has_demo_data
    ? `<button class="btn btn-danger btn-sm" id="btn-clear-demo">🗑 Effacer données démo</button>`
    : (!data.accounts.length
      ? `<button class="btn btn-secondary btn-sm" id="btn-seed-demo">✨ Charger données démo</button>`
      : `<button class="btn btn-secondary btn-sm" id="btn-refresh-dash">↻ Actualiser</button>`);

  if (data.expiring_connections.length) {
    const items = data.expiring_connections
      .map((c) => `<strong>${esc(c.aspsp_name)}</strong> (${c.days_left} j restants)`)
      .join(", ");
    setBanner(`<span>⚠️ Consentement DSP2 bientôt expiré : ${items}</span>
      <button class="btn btn-sm" id="btn-go-sync-banner">Renouveler</button>`);
    document.getElementById("btn-go-sync-banner")?.addEventListener("click", () => switchTab("sync"));
  } else if (data.has_demo_data) {
    setBanner(`<span>🧪 <strong>Mode démonstration actif</strong> (DKB ×2, ING ETF, ING Baufinanzierung, SG CTO fictifs). Efface-le en 1 clic quand tu connectes tes vrais comptes.</span>`);
  } else {
    setBanner("");
  }

  const s = data.summary;
  const realEstateList = data.real_estate || [];
  const totalAssets = s.assets_total ?? (s.cash_total + s.investments_total + (s.real_estate_total || 0));
  const realEstateRows = realEstateList
    .map(
      (re) => `
      <div class="account-row">
        <div>
          <div class="account-name">${esc(re.name)}</div>
          <div class="account-meta">
            <span class="badge badge-savings">🏠 Immobilier</span>
            ${re.valuation_date ? `Estimé le ${esc(fmtDate(re.valuation_date))}` : "Estimation manuelle"}
          </div>
        </div>
        <div class="num positive" style="font-weight:700;font-size:1rem;">
          ${fmtEur(re.estimated_value)}
        </div>
      </div>`
    )
    .join("");

  const accountsHtml = data.accounts.length || realEstateList.length
    ? data.accounts
        .map(
          (a) => `
      <div class="account-row">
        <div>
          <div class="account-name">${esc(a.name)}</div>
          <div class="account-meta">
            <span class="badge badge-${esc(a.account_type)}">${accountTypeLabel(a.account_type)}</span>
            ${esc(a.institution)} ${a.iban ? `• ${esc(a.iban.slice(-6))}` : ""}
          </div>
        </div>
        <div class="num ${a.balance < 0 ? "negative" : ""}" style="font-weight:700;font-size:1rem;">
          ${fmtEur(a.balance)}
        </div>
      </div>`
        )
        .join("") + realEstateRows
    : `<div class="muted" style="padding:18px 0;">
        Aucun compte configuré. Clique sur <strong>Charger données démo</strong> pour prévisualiser,
        ou va dans <strong>Synchro & Imports</strong> pour brancher Enable Banking (DKB).
      </div>`;

  const recurringHtml = data.recurring.length
    ? data.recurring
        .slice(0, 7)
        .map(
          (r) => `
      <div class="account-row">
        <div>
          <div class="account-name">${esc(r.name)} <span class="badge">${freqLabel(r.frequency)}</span></div>
          <div class="account-meta">
            <span class="dot" style="background:${esc(r.category_color)}"></span>
            ${esc(r.category_name)}${r.next_expected_date ? ` • Prochain : ${esc(fmtDate(r.next_expected_date))}` : ""}
          </div>
        </div>
        <div class="num negative" style="font-weight:600;">
          -${fmtEur(r.expected_amount)}
          <div class="muted" style="font-size:0.74rem;">${fmtEur(r.monthly_equivalent)}/mois</div>
        </div>
      </div>`
        )
        .join("")
    : `<div class="muted" style="padding:16px 0;">
        ${
          data.recurring_proposals_count > 0
            ? `🔔 <strong>${data.recurring_proposals_count} dépense(s) récurrente(s) détectée(s)</strong> en attente de ta confirmation dans l'onglet <strong>Abonnements</strong>.`
            : "Aucune dépense récurrente confirmée pour le moment."
        }
      </div>`;

  root.innerHTML = `
    <div class="kpi-grid">
      <div class="card kpi-card">
        <div class="kpi-label">Patrimoine Net</div>
        <div class="kpi-value ${s.net_worth >= 0 ? "positive" : "negative"}">${fmtEur(s.net_worth)}</div>
        <div class="kpi-sub">Actifs (${fmtEur(totalAssets)}) − Dettes</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Liquidités (DKB / Cash)</div>
        <div class="kpi-value">${fmtEur(s.cash_total)}</div>
        <div class="kpi-sub">${data.accounts.filter((a) => a.account_type === "checking" || a.account_type === "savings").length} compte(s)</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Investissements (ING + SG)</div>
        <div class="kpi-value positive">${fmtEur(s.investments_total)}</div>
        <div class="kpi-sub">Valorisation aux derniers cours</div>
      </div>
      <div class="card kpi-card" id="kpi-dash-re" style="cursor:pointer;" title="Gérer mes biens immobiliers">
        <div class="kpi-label">Immobilier (Estimation)</div>
        <div class="kpi-value positive">${fmtEur(s.real_estate_total || 0)}</div>
        <div class="kpi-sub">${realEstateList.length ? `${realEstateList.length} bien(s) enregistré(s)` : "Cliquer pour ajouter →"}</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Crédit Immobilier (ING)</div>
        <div class="kpi-value negative">-${fmtEur(s.loans_total)}</div>
        <div class="kpi-sub">Capital restant dû calculé</div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="section-header"><h2>Trésorerie mensuelle (6 mois)</h2></div>
        <div class="chart-box">${renderCashflowChart(data.monthly_cashflow)}</div>
      </div>
      <div class="card">
        <div class="section-header"><h2>Dépenses par catégorie (${esc(data.active_month)})</h2></div>
        <div class="chart-box">${renderDonutChart(data.category_breakdown, "Dépenses")}</div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="section-header">
          <h2>Mes comptes</h2>
          <button class="btn btn-secondary btn-sm" id="btn-dash-add-acc">+ Compte</button>
        </div>
        ${accountsHtml}
      </div>
      <div class="card">
        <div class="section-header">
          <h2>Abonnements confirmés ${data.recurring_monthly_total ? `(${fmtEur(data.recurring_monthly_total)}/mois)` : ""}</h2>
          <button class="btn ${data.recurring_proposals_count > 0 ? "" : "btn-secondary"} btn-sm" id="btn-dash-go-rec">
            ${data.recurring_proposals_count > 0 ? `🔔 ${data.recurring_proposals_count} à confirmer` : "Gérer →"}
          </button>
        </div>
        ${recurringHtml}
      </div>
    </div>
  `;

  document.getElementById("btn-seed-demo")?.addEventListener("click", async () => {
    await api.seedDemo();
    toast("Données de démonstration chargées !", "success");
    renderCurrentTab();
  });
  document.getElementById("btn-clear-demo")?.addEventListener("click", async () => {
    await api.clearDemo();
    toast("Données de démonstration effacées.", "success");
    renderCurrentTab();
  });
  document.getElementById("btn-refresh-dash")?.addEventListener("click", () => renderCurrentTab());
  document.getElementById("btn-dash-add-acc")?.addEventListener("click", () => switchTab("sync"));
  document.getElementById("kpi-dash-re")?.addEventListener("click", () => switchTab("loans"));
  document.getElementById("btn-dash-go-rec")?.addEventListener("click", () => switchTab("recurring"));
}

// ------------------------------------------------------------------
// TAB 2B: RECURRING EXPENSES (WEEKLY / MONTHLY / QUARTERLY / YEARLY)
// ------------------------------------------------------------------
async function renderRecurring() {
  const root = document.getElementById("view-root");
  const actions = document.getElementById("topbar-actions");
  actions.innerHTML = `
    <select id="rec-months-select" style="width:auto;min-width:190px;padding:6px 10px;">
      <option value="12" ${state.recurringMonths === 12 ? "selected" : ""}>12 derniers mois (actifs)</option>
      <option value="24" ${state.recurringMonths === 24 ? "selected" : ""}>24 derniers mois</option>
      <option value="0" ${state.recurringMonths === 0 ? "selected" : ""}>Tout l'historique</option>
    </select>
    <button class="btn btn-secondary btn-sm" id="btn-rec-refresh">↻ Re-détecter</button>
    <button class="btn btn-danger btn-sm" id="btn-rec-reset" title="Remettre à zéro pour re-détecter proprement">↺ Réinitialiser</button>`;
  document.getElementById("rec-months-select")?.addEventListener("change", (e) => {
    state.recurringMonths = Number(e.target.value);
    renderRecurring();
  });
  document.getElementById("btn-rec-refresh")?.addEventListener("click", () => renderRecurring());
  document.getElementById("btn-rec-reset")?.addEventListener("click", async () => {
    if (!window.confirm("Effacer les abonnements confirmés/ignorés pour tout re-détecter proprement sur la fenêtre choisie ?")) return;
    await api.recurringReset();
    toast("Abonnements réinitialisés — détection relancée.", "success");
    renderRecurring();
  });

  const [data, categories] = await Promise.all([api.recurring(state.recurringMonths), api.categories()]);
  state.categories = categories;
  const s = data.summary;

  const renderTxMiniTable = (txs) => {
    if (!txs || !txs.length) return `<div class="muted" style="font-size:0.8rem;">Aucune opération détaillée disponible.</div>`;
    return `
      <div style="background:var(--bg);border:1px solid var(--border);border-radius:10px;padding:10px 12px;margin:4px 0;">
        <table style="font-size:0.8rem;">
          <thead><tr><th>Date</th><th>Compte</th><th>Tiers</th><th>Libellé</th><th class="num">Montant</th></tr></thead>
          <tbody>
            ${txs
              .map(
                (t) => `
              <tr>
                <td style="white-space:nowrap;">${esc(fmtDate(t.booking_date))}</td>
                <td><span class="badge">${esc(t.account_name || "—")}</span></td>
                <td>${esc(t.counterparty || "—")}</td>
                <td class="muted" style="max-width:340px;overflow:hidden;text-overflow:ellipsis;">${esc(t.description || "—")}</td>
                <td class="num negative" style="font-weight:600;">${fmtEur(t.amount)}</td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>`;
  };

  const proposalsRows = data.proposals.length
    ? data.proposals
        .map((p, idx) => {
          const catOpts = categories
            .map((c) => `<option value="${c.id}" ${c.id === p.suggested_category_id ? "selected" : ""}>${esc(c.name)}</option>`)
            .join("");
          const freqOpts = ["weekly", "monthly", "quarterly", "yearly"]
            .map((f) => `<option value="${f}" ${f === p.frequency ? "selected" : ""}>${freqLabel(f)}</option>`)
            .join("");
          return `
        <tr>
          <td>
            <input type="text" class="rec-prop-name" data-idx="${idx}" value="${esc(p.name)}" style="font-weight:600;padding:4px 8px;margin-bottom:4px;" />
            <div class="muted" style="font-size:0.76rem;display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <span>${p.occurrences} fois • Dernier : ${esc(fmtDate(p.last_date))} • Prochain : ${esc(fmtDate(p.next_expected_date))}</span>
              ${p.price_change_note ? `<span class="badge badge-savings">↗ ${esc(p.price_change_note)}</span>` : ""}
              <button type="button" class="btn btn-ghost btn-sm btn-toggle-rec-tx" data-target="prop-tx-${idx}" style="padding:2px 7px;font-size:0.73rem;">👁 Voir (${(p.transactions || []).length})</button>
            </div>
          </td>
          <td>
            <select class="rec-prop-freq" data-idx="${idx}" style="min-width:120px;padding:4px 6px;">${freqOpts}</select>
          </td>
          <td class="num">
            <div style="font-weight:700;" class="negative">-${fmtEur(p.expected_amount)}</div>
            <div class="muted" style="font-size:0.74rem;">${fmtEur(p.monthly_equivalent)}/mois</div>
          </td>
          <td>
            <select class="rec-prop-cat" data-idx="${idx}" style="min-width:155px;padding:4px 6px;">${catOpts}</select>
            <label style="display:flex;align-items:center;gap:5px;font-size:0.74rem;margin-top:4px;color:var(--text-muted);cursor:pointer;">
              <input type="checkbox" class="rec-prop-rule" data-idx="${idx}" checked style="width:auto;" /> Créer règle auto
            </label>
          </td>
          <td class="num" style="white-space:nowrap;">
            <button class="btn btn-success btn-sm btn-rec-confirm" data-idx="${idx}">✓ Confirmer</button>
            <button class="btn btn-ghost btn-sm btn-rec-ignore" data-idx="${idx}" title="Ce n'est pas un abonnement">✕</button>
          </td>
        </tr>
        <tr id="prop-tx-${idx}" class="hidden">
          <td colspan="5" style="padding:4px 8px 12px;border-bottom:1px solid var(--border);">${renderTxMiniTable(p.transactions)}</td>
        </tr>`;
        })
        .join("")
    : `<tr><td colspan="5" class="muted" style="text-align:center;padding:22px;">Aucune nouvelle dépense récurrente en attente de confirmation.</td></tr>`;

  const confirmedRows = data.confirmed.length
    ? data.confirmed
        .map(
          (r) => `
      <tr class="rec-conf-row" data-freq="${esc(r.frequency)}">
        <td>
          <div style="font-weight:600;">
            ${esc(r.name)}
            ${r.is_overdue ? `<span class="badge badge-loan" style="margin-left:6px;">⚠️ Plus de débit récent</span>` : ""}
          </div>
          <div class="muted" style="font-size:0.76rem;display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <span>Motif : <code>${esc(r.match_pattern)}</code> • ${r.occurrences || 0} op.</span>
            <button type="button" class="btn btn-ghost btn-sm btn-toggle-rec-tx" data-target="conf-tx-${r.id}" style="padding:2px 7px;font-size:0.73rem;">👁 Voir (${(r.transactions || []).length})</button>
          </div>
        </td>
        <td><span class="badge badge-${r.frequency === "yearly" ? "savings" : r.frequency === "weekly" ? "loan" : "checking"}">${freqLabel(r.frequency)}</span></td>
        <td><span class="dot" style="background:${esc(r.category_color)}"></span> ${esc(r.category_name)}</td>
        <td style="white-space:nowrap;">${esc(fmtDate(r.next_expected_date))}</td>
        <td class="num negative" style="font-weight:700;">-${fmtEur(r.expected_amount)}</td>
        <td class="num muted">${fmtEur(r.monthly_equivalent)}/mois</td>
        <td class="num" style="white-space:nowrap;">
          <button class="btn btn-secondary btn-sm btn-rec-edit" data-id="${r.id}" data-name="${esc(r.name)}" data-pattern="${esc(r.match_pattern)}" title="Modifier le motif de détection (ex: numéro de contrat)">✏️</button>
          <button class="btn btn-secondary btn-sm btn-rec-archive" data-id="${r.id}" data-active="false" title="Marquer comme terminé / résilié">📦 Terminer</button>
          <button class="btn btn-danger btn-sm btn-rec-del" data-id="${r.id}">×</button>
        </td>
      </tr>
      <tr id="conf-tx-${r.id}" class="hidden rec-conf-detail" data-freq="${esc(r.frequency)}">
        <td colspan="7" style="padding:4px 8px 12px;border-bottom:1px solid var(--border);">${renderTxMiniTable(r.transactions)}</td>
      </tr>`
        )
        .join("")
    : `<tr><td colspan="7" class="muted" style="text-align:center;padding:22px;">Confirme tes premières dépenses récurrentes ci-dessus pour calculer ton budget fixe mensuel.</td></tr>`;

  const expiredList = data.expired_proposals || [];
  const archivedList = data.archived || [];
  const expiredHtml =
    expiredList.length || archivedList.length
      ? `<div class="card" style="margin-bottom:20px;">
        <details>
          <summary style="cursor:pointer;font-weight:650;font-size:0.98rem;">
            🕘 Contrats terminés / expirés (${expiredList.length + archivedList.length}) — exclus de ton budget actif
          </summary>
          <div class="muted" style="font-size:0.8rem;margin:8px 0 12px;">
            Anciens loyers, contrats résiliés ou prélèvements sans nouveau débit depuis longtemps. Ils ne comptent plus dans tes charges mensuelles actives.
          </div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Contrat</th><th>Statut</th><th>Dernier débit</th><th class="num">Ancien montant</th><th class="num">Action</th></tr></thead>
              <tbody>
                ${archivedList
                  .map(
                    (a) => `
                  <tr>
                    <td><strong>${esc(a.name)}</strong> <span class="badge">${freqLabel(a.frequency)}</span></td>
                    <td><span class="badge">Archivé</span></td>
                    <td>${esc(fmtDate(a.last_date))}</td>
                    <td class="num muted">-${fmtEur(a.expected_amount)}</td>
                    <td class="num">
                      <button class="btn btn-secondary btn-sm btn-rec-archive" data-id="${a.id}" data-active="true">↺ Réactiver</button>
                      <button class="btn btn-danger btn-sm btn-rec-del" data-id="${a.id}">×</button>
                    </td>
                  </tr>`
                  )
                  .join("")}
                ${expiredList
                  .map(
                    (ep, idx) => `
                  <tr>
                    <td>
                      <strong>${esc(ep.name)}</strong> <span class="badge">${freqLabel(ep.frequency)}</span>
                      <button type="button" class="btn btn-ghost btn-sm btn-toggle-rec-tx" data-target="exp-tx-${idx}" style="padding:2px 7px;font-size:0.73rem;margin-left:6px;">👁 Voir (${(ep.transactions || []).length})</button>
                    </td>
                    <td><span class="badge badge-loan">Expiré (${ep.days_since_last} j)</span></td>
                    <td>${esc(fmtDate(ep.last_date))}</td>
                    <td class="num muted">-${fmtEur(ep.expected_amount)}</td>
                    <td class="num">
                      <button class="btn btn-ghost btn-sm btn-rec-ignore-exp" data-idx="${idx}">Masquer</button>
                    </td>
                  </tr>
                  <tr id="exp-tx-${idx}" class="hidden">
                    <td colspan="5" style="padding:4px 8px 12px;">${renderTxMiniTable(ep.transactions)}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </details>
      </div>`
      : "";

  const ignoredHtml = data.ignored.length
    ? `<div class="card">
        <div class="section-header"><h3>Propositions ignorées (${data.ignored.length})</h3></div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          ${data.ignored
            .map(
              (ig) => `<span class="badge">${esc(ig.name)}
                <button class="btn btn-ghost btn-sm btn-rec-del" data-id="${ig.id}" style="padding:1px 6px;margin-left:4px;border:0;">↺</button>
              </span>`
            )
            .join("")}
        </div>
      </div>`
    : "";

  root.innerHTML = `
    <div class="kpi-grid">
      <div class="card kpi-card">
        <div class="kpi-label">Charges fixes mensuelles (confirmées)</div>
        <div class="kpi-value negative">-${fmtEur(s.monthly_total)}</div>
        <div class="kpi-sub">Équivalent mensuel lissé (hebdo + mensuel + trim. + annuel)</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Total annuel estimé</div>
        <div class="kpi-value">-${fmtEur(s.yearly_total)}</div>
        <div class="kpi-sub">Sur 12 mois</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Abonnements confirmés</div>
        <div class="kpi-value positive">${s.confirmed_count}</div>
        <div class="kpi-sub">Suivis automatiquement</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Propositions à valider</div>
        <div class="kpi-value ${s.proposals_count > 0 ? "warning-text" : ""}">${s.proposals_count}</div>
        <div class="kpi-sub">Hebdomadaires, mensuels, trimestriels, annuels</div>
      </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header">
        <h2>🔔 Propositions détectées à confirmer (${data.proposals.length})</h2>
        <span class="muted" style="font-size:0.82rem;">Ajuste la fréquence ou la catégorie si besoin avant de confirmer</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Marchand & historique</th><th>Fréquence</th><th class="num">Montant</th><th>Classification proposée</th><th class="num">Action</th></tr></thead>
          <tbody>${proposalsRows}</tbody>
        </table>
      </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header">
        <h2>✓ Mes dépenses récurrentes confirmées (${data.confirmed.length})</h2>
        <select id="rec-freq-filter" style="width:auto;min-width:170px;">
          <option value="">Toutes fréquences</option>
          <option value="weekly">Hebdomadaire</option>
          <option value="monthly">Mensuel</option>
          <option value="quarterly">Trimestriel</option>
          <option value="yearly">Annuel</option>
        </select>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Abonnement / Contrat</th><th>Fréquence</th><th>Catégorie</th><th>Prochaine échéance</th><th class="num">Montant</th><th class="num">Lissé/mois</th><th></th></tr></thead>
          <tbody>${confirmedRows}</tbody>
        </table>
      </div>
    </div>

    ${expiredHtml}
    ${ignoredHtml}
  `;

  document.querySelectorAll(".btn-rec-confirm").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const idx = Number(btn.dataset.idx);
      const p = data.proposals[idx];
      const customName = document.querySelector(`.rec-prop-name[data-idx="${idx}"]`)?.value?.trim() || p.name;
      const freq = document.querySelector(`.rec-prop-freq[data-idx="${idx}"]`).value;
      const catId = Number(document.querySelector(`.rec-prop-cat[data-idx="${idx}"]`).value);
      const createRule = Boolean(document.querySelector(`.rec-prop-rule[data-idx="${idx}"]`)?.checked);
      try {
        const res = await api.recurringConfirm({
          name: customName,
          match_pattern: p.match_pattern,
          frequency: freq,
          expected_amount: p.expected_amount,
          category_id: catId,
          last_date: p.last_date,
          occurrences: p.occurrences,
          tx_ids: p.tx_ids,
          apply_category: true,
          create_rule: createRule,
        });
        toast(
          `"${customName}" confirmé (${freqLabel(freq)}) — ${res.categorized_transactions} op. classée(s)${res.rule_created ? " + règle créée" : ""} !`,
          "success"
        );
        renderRecurring();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });

  document.querySelectorAll(".btn-rec-ignore").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const p = data.proposals[Number(btn.dataset.idx)];
      await api.recurringIgnore({ name: p.name, match_pattern: p.match_pattern, frequency: p.frequency });
      toast(`"${p.name}" ignoré.`, "info");
      renderRecurring();
    });
  });

  document.querySelectorAll(".btn-rec-del").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api.recurringDelete(btn.dataset.id);
      toast("Entrée supprimée / restaurée.", "success");
      renderRecurring();
    });
  });

  document.querySelectorAll(".btn-rec-edit").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const nextPattern = window.prompt(
        `Motif de détection pour "${btn.dataset.name}" (ex: numéro de contrat ou nom de marchand sans ::montant pour inclure les hausses de tarif) :`,
        btn.dataset.pattern
      );
      if (!nextPattern || !nextPattern.trim() || nextPattern.trim() === btn.dataset.pattern) return;
      try {
        await api.recurringPatch(btn.dataset.id, { match_pattern: nextPattern.trim() });
        toast(`Motif mis à jour : "${nextPattern.trim()}"`, "success");
        renderRecurring();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });

  document.querySelectorAll(".btn-rec-archive").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const reactivate = btn.dataset.active === "true";
      await api.recurringArchive(btn.dataset.id, reactivate);
      toast(reactivate ? "Abonnement réactivé." : "Abonnement marqué comme terminé (sorti du budget actif).", "success");
      renderRecurring();
    });
  });

  document.querySelectorAll(".btn-rec-ignore-exp").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ep = expiredList[Number(btn.dataset.idx)];
      await api.recurringIgnore({ name: ep.name, match_pattern: ep.match_pattern, frequency: ep.frequency });
      toast(`"${ep.name}" masqué.`, "info");
      renderRecurring();
    });
  });

  document.querySelectorAll(".btn-toggle-rec-tx").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetRow = document.getElementById(btn.dataset.target);
      if (targetRow) targetRow.classList.toggle("hidden");
    });
  });

  document.getElementById("rec-freq-filter")?.addEventListener("change", (e) => {
    const chosen = e.target.value;
    document.querySelectorAll(".rec-conf-row").forEach((row) => {
      row.classList.toggle("hidden", Boolean(chosen && row.dataset.freq !== chosen));
    });
    document.querySelectorAll(".rec-conf-detail").forEach((row) => row.classList.add("hidden"));
  });
}

// ------------------------------------------------------------------
// TAB 2: TRANSACTIONS
// ------------------------------------------------------------------
async function renderTransactions() {
  const root = document.getElementById("view-root");
  const actions = document.getElementById("topbar-actions");
  actions.innerHTML = `
    <a class="btn btn-secondary btn-sm" id="btn-tx-export-anon" href="${esc(api.txExportAnonCsvUrl({}))}" download title="Sans dates, sans montants exacts, sans IBAN ni références">🛡️ Export anonymisé (IA)</a>
    <a class="btn btn-secondary btn-sm" id="btn-tx-export-all" href="${esc(api.txExportCsvUrl({}))}" download>📥 Export CSV complet</a>
    <a class="btn btn-ghost btn-sm" id="btn-tx-export-filtered" href="${esc(api.txExportCsvUrl(state.txFilters))}" download>📥 Export filtré</a>
    <label class="btn btn-ghost btn-sm" style="cursor:pointer;">
      📤 Réimporter catégories CSV
      <input type="file" id="input-reimport-cats-csv" accept=".csv" style="display:none;" />
    </label>
    <button class="btn btn-sm" id="btn-tx-go-ai">🤖 IA</button>`;
  document.getElementById("btn-tx-go-ai")?.addEventListener("click", () => switchTab("sync"));
  document.getElementById("input-reimport-cats-csv")?.addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    try {
      const res = await api.importCategoriesCsv(file);
      toast(
        `${res.updated} catégorie(s) mise(s) à jour depuis CSV${res.created_categories ? ` (${res.created_categories} nouvelle(s) créée(s))` : ""} !`,
        "success"
      );
      renderTransactions();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  const [accounts, categories, txResp, aiStatus, dupResp] = await Promise.all([
    api.accounts(),
    api.categories(),
    api.transactions(state.txFilters),
    api.aiStatus(),
    api.txDuplicates(),
  ]);
  state.accounts = accounts;
  state.categories = categories;
  const dupGroups = dupResp.groups || [];
  const dupSum = dupResp.summary || { total_groups: 0, eb_vs_fg_groups: 0, suggested_deletions: 0 };

  const accOpts = accounts
    .filter((a) => a.account_type === "checking" || a.account_type === "savings")
    .map((a) => `<option value="${a.id}" ${String(a.id) === String(state.txFilters.account_id) ? "selected" : ""}>${esc(a.name)}</option>`)
    .join("");

  const catById = new Map(categories.map((c) => [String(c.id), c]));
  const selectedCatIds = (state.txFilters.category_ids || []).map((id) => String(id));
  const selectedCatSet = new Set(selectedCatIds);
  const selectedCats = selectedCatIds.map((id) => catById.get(id)).filter(Boolean);

  const catGroupsSpec = [
    ["expense", "Dépenses"],
    ["income", "Revenus"],
    ["investment", "Épargne & Investissement"],
    ["transfer", "Virements internes"],
  ];
  const multiCatGroupsHtml = catGroupsSpec
    .map(([kind, lbl]) => {
      const grp = categories.filter((c) => (c.kind || "expense") === kind);
      if (!grp.length) return "";
      return `
        <div class="multi-cat-group-title">${lbl}</div>
        ${grp
          .map((c) => {
            const checked = selectedCatSet.has(String(c.id));
            return `
            <label class="multi-cat-opt" style="${checked ? `background:${hexToRgba(c.color, 0.16)};` : ""}">
              <input type="checkbox" class="tx-cat-multi-chk" value="${c.id}" ${checked ? "checked" : ""} />
              <span class="dot" style="background:${esc(c.color)}"></span>
              <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(c.name)}</span>
            </label>`;
          })
          .join("")}`;
    })
    .join("");

  let multiCatTriggerHtml = `<span>Toutes les catégories</span>`;
  let multiCatTriggerStyle = "";
  if (selectedCats.length === 1) {
    multiCatTriggerHtml = `<span style="display:inline-flex;align-items:center;gap:6px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"><span class="dot" style="background:${esc(selectedCats[0].color)}"></span><strong>${esc(selectedCats[0].name)}</strong></span>`;
    multiCatTriggerStyle = categorySelectStyle(selectedCats[0]);
  } else if (selectedCats.length > 1) {
    const dots = selectedCats
      .slice(0, 4)
      .map((c) => `<span class="dot" style="background:${esc(c.color)}"></span>`)
      .join("");
    multiCatTriggerHtml = `<span style="display:inline-flex;align-items:center;gap:5px;">${dots}<strong>${selectedCats.length} catégories</strong></span>`;
  }

  const activeChips = [];
  if (state.txFilters.date_from || state.txFilters.date_to) {
    const dfLbl = state.txFilters.date_from ? fmtDate(state.txFilters.date_from) : "…";
    const dtLbl = state.txFilters.date_to ? fmtDate(state.txFilters.date_to) : "…";
    activeChips.push(`
      <span class="filter-chip">
        📅 ${esc(dfLbl)} → ${esc(dtLbl)}
        <button type="button" id="btn-clear-date-range" title="Retirer la plage de dates">×</button>
      </span>`);
  }
  for (const c of selectedCats) {
    activeChips.push(`
      <span class="filter-chip" style="background:${hexToRgba(c.color, 0.14)};border-color:${hexToRgba(c.color, 0.45)};">
        <span class="dot" style="background:${esc(c.color)}"></span>
        ${esc(c.name)}
        <button type="button" class="btn-rm-cat-chip" data-cat-id="${c.id}" title="Retirer cette catégorie">×</button>
      </span>`);
  }
  const activeChipsHtml = activeChips.length
    ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin:-4px 0 12px;align-items:center;">${activeChips.join("")}</div>`
    : "";

  const txYearOpts = (aiStatus.available_years || [])
    .map((y) => `<option value="${esc(y.period)}" ${state.txFilters.period === y.period ? "selected" : ""}>Année ${esc(y.period)} (${y.count})</option>`)
    .join("");
  const txMonthOpts = (aiStatus.available_months || [])
    .map((m) => `<option value="${esc(m.period)}" ${state.txFilters.period === m.period ? "selected" : ""}>${esc(fmtMonth(m.period))} (${m.count})</option>`)
    .join("");

  const startIdx = txResp.total > 0 ? txResp.offset + 1 : 0;
  const endIdx = Math.min(txResp.total, txResp.offset + txResp.items.length);
  const hasPrev = txResp.offset > 0;
  const hasNext = txResp.offset + txResp.items.length < txResp.total;
  const txSum = txResp.summary || { total_income: 0, total_expenses: 0, net_total: 0 };
  const byCat = txResp.by_category || [];

  const rowsHtml = txResp.items.length
    ? txResp.items
        .map((t) => {
          const selectOpts = renderGroupedCategoryOptions(categories, t.category_id);
          const rowCat = catById.get(String(t.category_id)) || { color: t.category_color || "#64748b" };
          return `
        <tr class="tx-clickable-row" data-tx-id="${t.id}" title="Cliquer pour voir tous les détails">
          <td style="white-space:nowrap;">${esc(fmtDate(t.booking_date))}</td>
          <td><span class="badge">${esc(t.account_name)}</span></td>
          <td>
            <div style="font-weight:600;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <span>${esc(t.counterparty || "—")}</span>
              ${t.is_fixed ? `<span class="badge badge-savings" title="${esc(t.recurring_name || "Coût fixe / Abonnement")}">🔁 Fixe</span>` : ""}
            </div>
            <div class="muted" style="font-size:0.78rem;max-width:340px;overflow:hidden;text-overflow:ellipsis;">${esc(t.description)}</div>
          </td>
          <td>
            <select class="tx-cat-select" data-tx-id="${t.id}" style="min-width:165px;padding:5px 8px;${categorySelectStyle(rowCat)}">
              ${selectOpts}
            </select>
          </td>
          <td class="num ${t.amount >= 0 ? "positive" : "negative"}" style="font-weight:700;">
            ${t.amount >= 0 ? "+" : ""}${fmtEur(t.amount)}
          </td>
        </tr>`;
        })
        .join("")
    : `<tr><td colspan="5" class="muted" style="text-align:center;padding:28px;">Aucune transaction trouvée.</td></tr>`;

  const donutData = byCat.map((c) => ({ name: c.name, total: c.total_abs, color: c.color }));
  const catViewHtml = byCat.length
    ? `
      <div class="grid-2" style="margin-bottom:16px;">
        <div class="step-box" style="margin-bottom:0;">
          <div class="step-title">Répartition par catégorie (sur les ${txResp.total} opérations filtrées)</div>
          ${renderDonutChart(donutData, state.txFilters.direction === "income" ? "Revenus" : "Total")}
        </div>
        <div class="step-box" style="margin-bottom:0;max-height:360px;overflow-y:auto;">
          <div class="step-title">Détail par catégorie — clique pour filtrer</div>
          ${byCat
            .map(
              (c) => `
            <div class="account-row" style="padding:8px 0;">
              <div style="flex:1;min-width:0;">
                <div style="display:flex;align-items:center;gap:7px;">
                  <span class="dot" style="background:${esc(c.color)}"></span>
                  <strong>${esc(c.name)}</strong>
                  <span class="badge">${c.count} op.</span>
                </div>
                <div class="progress-track" style="height:6px;margin:6px 0 2px;">
                  <div class="progress-fill" style="width:${Math.min(100, c.pct)}%;background:${esc(c.color)};"></div>
                </div>
              </div>
              <div style="text-align:right;margin-left:12px;">
                <div class="num ${c.total_amount >= 0 ? "positive" : "negative"}" style="font-weight:700;">
                  ${c.total_amount >= 0 ? "+" : ""}${fmtEur(c.total_amount)}
                </div>
                <button class="btn btn-ghost btn-sm btn-drill-cat" data-cat-id="${c.category_id ?? ""}" style="padding:2px 7px;font-size:0.73rem;margin-top:2px;">
                  ${c.pct}% • Voir →
                </button>
              </div>
            </div>`
            )
            .join("")}
        </div>
      </div>`
    : `<div class="muted" style="text-align:center;padding:28px;">Aucune opération à regrouper pour ces filtres.</div>`;

  const sourceBadge = (src) => {
    if (src === "enable_banking") return `<span class="badge badge-investment">Enable Banking</span>`;
    if (src === "finanzguru") return `<span class="badge badge-loan">Finanzguru</span>`;
    return `<span class="badge">CSV / Autre</span>`;
  };

  const kindLabel = (kind) => {
    if (kind === "eb_vs_finanzguru") return `<span class="badge badge-loan">Doublon Enable Banking + Finanzguru</span>`;
    if (kind === "same_source_exact") return `<span class="badge badge-savings">Doublon identique</span>`;
    return `<span class="badge">Même montant le même jour (à vérifier)</span>`;
  };

  const reviewGroupKeys = dupGroups.filter((g) => g.kind === "same_amount_review").map((g) => g.group_key);
  const dupViewHtml = dupGroups.length
    ? `
      <div class="section-header" style="margin-bottom:12px;">
        <div class="muted" style="font-size:0.84rem;">
          <strong>${dupSum.total_groups}</strong> groupe(s) détecté(s) (dont <strong>${dupSum.eb_vs_fg_groups}</strong> chevauchement(s) Enable Banking / Finanzguru) —
          <strong>${dupSum.suggested_deletions}</strong> doublon(s) pré-sélectionné(s).
          ${dupSum.ignored_groups ? `<button class="btn btn-ghost btn-sm" id="btn-dup-restore" style="margin-left:6px;padding:2px 8px;">↺ Réafficher ${dupSum.ignored_groups} ignoré(s)</button>` : ""}
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          ${reviewGroupKeys.length ? `<button class="btn btn-secondary btn-sm" id="btn-dup-dismiss-review">✓ Valider les ${reviewGroupKeys.length} "À vérifier" comme non-doublons</button>` : ""}
          <button class="btn btn-secondary btn-sm" id="btn-dup-select-fg">☑ Cocher tous les Finanzguru</button>
          <button class="btn btn-ghost btn-sm" id="btn-dup-uncheck-all">☐ Tout décocher</button>
          <button class="btn btn-danger btn-sm" id="btn-dup-delete-selected">🗑 Supprimer les doublons cochés</button>
        </div>
      </div>
      ${dupGroups
        .map(
          (g) => `
        <div class="step-box" style="margin-bottom:12px;">
          <div class="section-header" style="margin-bottom:8px;">
            <div>
              <strong>${esc(fmtDate(g.booking_date))}</strong> • <span class="badge">${esc(g.account_name)}</span> •
              <strong class="${g.amount >= 0 ? "positive" : "negative"}">${g.amount >= 0 ? "+" : ""}${fmtEur(g.amount)}</strong>
            </div>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
              ${kindLabel(g.kind)}
              <button class="btn btn-secondary btn-sm btn-dup-not-dup" data-group-key="${esc(g.group_key)}">✓ Pas un doublon</button>
            </div>
          </div>
          <div class="table-wrap">
            <table style="font-size:0.83rem;">
              <thead><tr><th>Suppr.</th><th>Action suggérée</th><th>Source</th><th>Tiers & Libellé</th><th>Catégorie</th><th class="num">Montant</th></tr></thead>
              <tbody>
                ${g.transactions
                  .map(
                    (t) => `
                  <tr>
                    <td>
                      <input type="checkbox" class="dup-del-chk"
                        data-tx-id="${t.id}"
                        data-keep-id="${g.keep_id}"
                        data-source="${esc(t.source)}"
                        ${t.suggested_action === "delete" ? "checked" : ""}
                        style="width:auto;" />
                    </td>
                    <td>
                      ${
                        t.suggested_action === "delete"
                          ? `<span class="badge badge-loan">Supprimer</span>`
                          : t.suggested_action === "keep"
                          ? `<span class="badge badge-investment">Garder</span>`
                          : `<span class="badge">Vérifier</span>`
                      }
                    </td>
                    <td>${sourceBadge(t.source)}</td>
                    <td>
                      <div style="font-weight:600;">${esc(t.counterparty || "—")}</div>
                      <div class="muted" style="font-size:0.75rem;max-width:340px;overflow:hidden;text-overflow:ellipsis;">${esc(t.description || "—")}</div>
                    </td>
                    <td><span class="badge">${esc(t.category_name)}</span></td>
                    <td class="num ${t.amount >= 0 ? "positive" : "negative"}" style="font-weight:600;">${t.amount >= 0 ? "+" : ""}${fmtEur(t.amount)}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </div>`
        )
        .join("")}`
    : `<div class="muted" style="text-align:center;padding:32px;">
        ✅ Aucun doublon en attente !
        ${dupSum.ignored_groups ? `<div style="margin-top:10px;"><button class="btn btn-ghost btn-sm" id="btn-dup-restore">↺ Réafficher les ${dupSum.ignored_groups} groupe(s) marqués « Pas un doublon »</button></div>` : ""}
      </div>`;

  const listViewHtml = `
    <div class="section-header" style="margin-bottom:10px;">
      <div class="muted" style="font-size:0.82rem;">
        Affichage <strong>${startIdx}–${endIdx}</strong> sur <strong>${txResp.total}</strong> opération(s)
        ${txResp.min_date && txResp.max_date ? ` (${esc(fmtDate(txResp.min_date))} → ${esc(fmtDate(txResp.max_date))})` : ""}
      </div>
      <div style="display:flex;gap:8px;">
        <button class="btn btn-secondary btn-sm" id="btn-tx-prev" ${hasPrev ? "" : "disabled"}>← Précédent</button>
        <button class="btn btn-secondary btn-sm" id="btn-tx-next" ${hasNext ? "" : "disabled"}>Suivant →</button>
      </div>
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr><th>Date</th><th>Compte</th><th>Tiers & Libellé</th><th>Catégorie</th><th class="num">Montant</th></tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>`;

  root.innerHTML = `
    <div class="kpi-grid">
      <div class="card kpi-card">
        <div class="kpi-label">Opérations filtrées</div>
        <div class="kpi-value">${txResp.total}</div>
        <div class="kpi-sub">${txResp.min_date && txResp.max_date ? `${esc(fmtDate(txResp.min_date))} → ${esc(fmtDate(txResp.max_date))}` : "—"}</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Revenus (sélection)</div>
        <div class="kpi-value positive">+${fmtEur(txSum.total_income)}</div>
        <div class="kpi-sub">Total crédits</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Dépenses (sélection)</div>
        <div class="kpi-value negative">-${fmtEur(txSum.total_expenses)}</div>
        <div class="kpi-sub">Total débits</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Solde net (sélection)</div>
        <div class="kpi-value ${txSum.net_total >= 0 ? "positive" : "negative"}">${txSum.net_total >= 0 ? "+" : ""}${fmtEur(txSum.net_total)}</div>
        <div class="kpi-sub">${byCat.length} catégorie(s)</div>
      </div>
    </div>

    <div class="card">
      <div class="filters-bar">
        <input type="text" id="tx-search" placeholder="Rechercher un tiers ou un libellé..." value="${esc(state.txFilters.search)}" />
        <select id="tx-period-filter">
          <option value="">Période rapide (toutes)</option>
          ${txYearOpts ? `<optgroup label="Par année">${txYearOpts}</optgroup>` : ""}
          ${txMonthOpts ? `<optgroup label="Par mois">${txMonthOpts}</optgroup>` : ""}
        </select>
        <div class="date-range-wrap" id="tx-date-range-wrap">
          <button type="button" class="multi-cat-trigger" id="tx-date-range-btn" title="Ouvrir le calendrier pour choisir une plage de dates">
            <span style="display:inline-flex;align-items:center;gap:6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
              📅 ${
                state.txFilters.date_from || state.txFilters.date_to
                  ? `<strong>${esc(state.txFilters.date_from ? fmtDate(state.txFilters.date_from) : "…")} → ${esc(state.txFilters.date_to ? fmtDate(state.txFilters.date_to) : "…")}</strong>`
                  : `<span>Plage de dates</span>`
              }
            </span>
            <span style="opacity:0.7;font-size:0.75rem;">▾</span>
          </button>
          <div class="date-range-panel hidden" id="tx-date-range-panel"></div>
        </div>
        <select id="tx-acc-filter"><option value="">Tous les comptes</option>${accOpts}</select>
        <div class="multi-cat-wrap" id="tx-cat-multi-wrap">
          <button type="button" class="multi-cat-trigger" id="tx-cat-multi-btn" style="${multiCatTriggerStyle}" title="${selectedCats.length ? esc(selectedCats.map((c) => c.name).join(", ")) : "Choisir une ou plusieurs catégories"}">
            ${multiCatTriggerHtml}
            <span style="opacity:0.7;font-size:0.75rem;">▾</span>
          </button>
          <div class="multi-cat-panel hidden" id="tx-cat-multi-panel">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;padding:2px 4px 8px;border-bottom:1px solid var(--border);margin-bottom:4px;">
              <button type="button" class="btn btn-ghost btn-sm" id="btn-cat-multi-clear" style="padding:3px 8px;font-size:0.75rem;">Tout décocher</button>
              <button type="button" class="btn btn-sm" id="btn-cat-multi-apply" style="padding:3px 10px;font-size:0.75rem;">✓ Appliquer</button>
            </div>
            ${multiCatGroupsHtml}
          </div>
        </div>
      </div>
      ${activeChipsHtml}
      <div class="filters-bar" style="margin-bottom:14px;">
        <select id="tx-dir-filter">
          <option value="" ${state.txFilters.direction === "" ? "selected" : ""}>Revenus & Dépenses</option>
          <option value="expense" ${state.txFilters.direction === "expense" ? "selected" : ""}>Dépenses uniquement (−)</option>
          <option value="income" ${state.txFilters.direction === "income" ? "selected" : ""}>Revenus uniquement (+)</option>
        </select>
        <select id="tx-fixed-filter">
          <option value="all" ${(state.txFilters.fixed_filter || "all") === "all" ? "selected" : ""}>Fixes & Variables (tous)</option>
          <option value="fixed" ${state.txFilters.fixed_filter === "fixed" ? "selected" : ""}>🔁 Fixes uniquement (abos & revenus réguliers)</option>
          <option value="variable" ${state.txFilters.fixed_filter === "variable" ? "selected" : ""}>⚡ Variables uniquement</option>
        </select>
        <input type="number" step="0.01" min="0" id="tx-min-amt" placeholder="Montant min (€)" value="${esc(state.txFilters.min_amount)}" />
        <input type="number" step="0.01" min="0" id="tx-max-amt" placeholder="Montant max (€)" value="${esc(state.txFilters.max_amount)}" />
        <select id="tx-sort-filter">
          <option value="date_desc" ${state.txFilters.sort === "date_desc" ? "selected" : ""}>Tri : Plus récentes</option>
          <option value="date_asc" ${state.txFilters.sort === "date_asc" ? "selected" : ""}>Tri : Plus anciennes</option>
          <option value="amount_desc" ${state.txFilters.sort === "amount_desc" ? "selected" : ""}>Tri : Plus gros montants</option>
          <option value="amount_asc" ${state.txFilters.sort === "amount_asc" ? "selected" : ""}>Tri : Plus petits montants</option>
        </select>
        <div style="display:flex;gap:6px;flex:0 0 auto;">
          <button class="btn btn-sm" id="btn-tx-filter">Filtrer</button>
          <button class="btn btn-secondary btn-sm" id="btn-tx-reset">↺ Réinitialiser filtres</button>
        </div>
      </div>

      <div style="display:flex;gap:8px;margin-bottom:14px;border-bottom:1px solid var(--border);padding-bottom:10px;flex-wrap:wrap;">
        <button class="btn btn-sm ${state.txViewMode === "list" ? "" : "btn-secondary"}" id="btn-view-list">📋 Liste (${txResp.total})</button>
        <button class="btn btn-sm ${state.txViewMode === "categories" ? "" : "btn-secondary"}" id="btn-view-cats">📊 Vue par catégorie (${byCat.length})</button>
        <button class="btn btn-sm ${state.txViewMode === "duplicates" ? "" : dupSum.suggested_deletions > 0 ? "btn-danger" : "btn-secondary"}" id="btn-view-dups">
          🧹 Doublons ${dupSum.total_groups > 0 ? `(${dupSum.total_groups})` : "(0)"}
        </button>
      </div>

      ${state.txViewMode === "categories" ? catViewHtml : state.txViewMode === "duplicates" ? dupViewHtml : listViewHtml}
    </div>
  `;

  const readCheckedCategories = () =>
    Array.from(document.querySelectorAll(".tx-cat-multi-chk:checked")).map((chk) => chk.value);

  const applyFilter = (source = "") => {
    state.txFilters.search = document.getElementById("tx-search").value;
    if (source === "period") {
      state.txFilters.period = document.getElementById("tx-period-filter").value;
      if (state.txFilters.period) {
        state.txFilters.date_from = "";
        state.txFilters.date_to = "";
      }
    } else if (source === "date_range") {
      if (state.txFilters.date_from || state.txFilters.date_to) {
        state.txFilters.period = "";
      }
    } else {
      state.txFilters.period = document.getElementById("tx-period-filter").value;
      if (state.txFilters.date_from || state.txFilters.date_to) state.txFilters.period = "";
    }
    state.txFilters.account_id = document.getElementById("tx-acc-filter").value;
    state.txFilters.category_ids = readCheckedCategories();
    state.txFilters.direction = document.getElementById("tx-dir-filter").value;
    state.txFilters.fixed_filter = document.getElementById("tx-fixed-filter").value;
    state.txFilters.min_amount = document.getElementById("tx-min-amt").value;
    state.txFilters.max_amount = document.getElementById("tx-max-amt").value;
    state.txFilters.sort = document.getElementById("tx-sort-filter").value;
    state.txFilters.offset = 0;
    renderTransactions();
  };
  document.getElementById("btn-tx-filter")?.addEventListener("click", () => applyFilter());
  document.getElementById("btn-tx-reset")?.addEventListener("click", () => {
    state.txFilters = {
      account_id: "", category_ids: [], period: "", date_from: "", date_to: "", search: "",
      direction: "", fixed_filter: "all", min_amount: "", max_amount: "", sort: "date_desc", limit: 100, offset: 0,
    };
    renderTransactions();
  });
  document.getElementById("tx-period-filter")?.addEventListener("change", () => applyFilter("period"));
  ["tx-acc-filter", "tx-dir-filter", "tx-fixed-filter", "tx-sort-filter"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", () => applyFilter());
  });
  ["tx-search", "tx-min-amt", "tx-max-amt"].forEach((id) => {
    document.getElementById(id)?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") applyFilter();
    });
  });

  // Custom interactive calendar date-range popover (works in all browsers & HA Ingress iframes)
  const drWrap = document.getElementById("tx-date-range-wrap");
  const drPanel = document.getElementById("tx-date-range-panel");
  const drBtn = document.getElementById("tx-date-range-btn");
  const FR_MONTHS = ["Janvier", "Février", "Mars", "Avril", "Mai", "Juin", "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre"];
  let draftFrom = state.txFilters.date_from || "";
  let draftTo = state.txFilters.date_to || "";
  const initRef = draftTo || draftFrom || new Date().toISOString().slice(0, 10);
  let calYear = Number(initRef.slice(0, 4)) || new Date().getFullYear();
  let calMonth = (Number(initRef.slice(5, 7)) || new Date().getMonth() + 1) - 1;

  const isoDate = (y, m0, d) => `${y}-${String(m0 + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
  const todayIso = new Date().toISOString().slice(0, 10);

  const renderCalendarPanel = () => {
    if (!drPanel) return;
    const firstDow = (new Date(calYear, calMonth, 1).getDay() + 6) % 7; // Monday = 0
    const daysInMonth = new Date(calYear, calMonth + 1, 0).getDate();
    let cells = ["Lu", "Ma", "Me", "Je", "Ve", "Sa", "Di"].map((d) => `<div class="cal-dow">${d}</div>`).join("");
    for (let i = 0; i < firstDow; i++) cells += `<div></div>`;
    for (let day = 1; day <= daysInMonth; day++) {
      const ds = isoDate(calYear, calMonth, day);
      const isEdge = ds === draftFrom || ds === draftTo;
      const inRange = draftFrom && draftTo && ds > draftFrom && ds < draftTo;
      const isToday = ds === todayIso;
      const cls = `cal-day${isEdge ? " is-edge" : inRange ? " in-range" : ""}${isToday ? " is-today" : ""}`;
      cells += `<button type="button" class="${cls}" data-date="${ds}">${day}</button>`;
    }

    drPanel.innerHTML = `
      <div class="cal-presets">
        <button type="button" class="btn btn-secondary btn-sm cal-preset" data-preset="30d" style="padding:2px 7px;font-size:0.73rem;">30 j</button>
        <button type="button" class="btn btn-secondary btn-sm cal-preset" data-preset="90d" style="padding:2px 7px;font-size:0.73rem;">90 j</button>
        <button type="button" class="btn btn-secondary btn-sm cal-preset" data-preset="month" style="padding:2px 7px;font-size:0.73rem;">Ce mois</button>
        <button type="button" class="btn btn-secondary btn-sm cal-preset" data-preset="ytd" style="padding:2px 7px;font-size:0.73rem;">Cette année</button>
        <button type="button" class="btn btn-ghost btn-sm cal-preset" data-preset="clear" style="padding:2px 7px;font-size:0.73rem;">Effacer</button>
      </div>
      <div class="cal-header">
        <div style="display:flex;gap:4px;">
          <button type="button" class="btn btn-ghost btn-sm" id="cal-prev-yr" style="padding:2px 6px;" title="Année précédente">«</button>
          <button type="button" class="btn btn-ghost btn-sm" id="cal-prev-mo" style="padding:2px 7px;" title="Mois précédent">‹</button>
        </div>
        <span>${FR_MONTHS[calMonth]} ${calYear}</span>
        <div style="display:flex;gap:4px;">
          <button type="button" class="btn btn-ghost btn-sm" id="cal-next-mo" style="padding:2px 7px;" title="Mois suivant">›</button>
          <button type="button" class="btn btn-ghost btn-sm" id="cal-next-yr" style="padding:2px 6px;" title="Année suivante">»</button>
        </div>
      </div>
      <div class="cal-grid">${cells}</div>
      <div class="cal-footer">
        <span class="muted">${draftFrom ? esc(fmtDate(draftFrom)) : "Début ?"} → ${draftTo ? esc(fmtDate(draftTo)) : "Fin ?"}</span>
        <button type="button" class="btn btn-sm" id="cal-apply" style="padding:3px 10px;font-size:0.76rem;">✓ Appliquer</button>
      </div>
    `;

    drPanel.querySelector("#cal-prev-mo")?.addEventListener("click", () => {
      calMonth -= 1;
      if (calMonth < 0) { calMonth = 11; calYear -= 1; }
      renderCalendarPanel();
    });
    drPanel.querySelector("#cal-next-mo")?.addEventListener("click", () => {
      calMonth += 1;
      if (calMonth > 11) { calMonth = 0; calYear += 1; }
      renderCalendarPanel();
    });
    drPanel.querySelector("#cal-prev-yr")?.addEventListener("click", () => {
      calYear -= 1;
      renderCalendarPanel();
    });
    drPanel.querySelector("#cal-next-yr")?.addEventListener("click", () => {
      calYear += 1;
      renderCalendarPanel();
    });
    drPanel.querySelectorAll(".cal-day").forEach((b) =>
      b.addEventListener("click", () => {
        const picked = b.dataset.date;
        if (!draftFrom || (draftFrom && draftTo)) {
          draftFrom = picked;
          draftTo = "";
        } else if (picked < draftFrom) {
          draftTo = draftFrom;
          draftFrom = picked;
        } else {
          draftTo = picked;
        }
        renderCalendarPanel();
      })
    );
    drPanel.querySelectorAll(".cal-preset").forEach((b) =>
      b.addEventListener("click", () => {
        const now = new Date();
        const pad2 = (n) => String(n).padStart(2, "0");
        const toIso = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
        const p = b.dataset.preset;
        if (p === "clear") {
          draftFrom = "";
          draftTo = "";
        } else if (p === "30d") {
          const d0 = new Date(now.getTime() - 30 * 86400000);
          draftFrom = toIso(d0);
          draftTo = toIso(now);
        } else if (p === "90d") {
          const d0 = new Date(now.getTime() - 90 * 86400000);
          draftFrom = toIso(d0);
          draftTo = toIso(now);
        } else if (p === "month") {
          draftFrom = `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-01`;
          draftTo = toIso(now);
        } else if (p === "ytd") {
          draftFrom = `${now.getFullYear()}-01-01`;
          draftTo = toIso(now);
        }
        state.txFilters.date_from = draftFrom;
        state.txFilters.date_to = draftTo;
        drPanel.classList.add("hidden");
        applyFilter("date_range");
      })
    );
    drPanel.querySelector("#cal-apply")?.addEventListener("click", () => {
      state.txFilters.date_from = draftFrom;
      state.txFilters.date_to = draftTo || draftFrom;
      drPanel.classList.add("hidden");
      applyFilter("date_range");
    });
  };

  drBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    mcPanel?.classList.add("hidden");
    const opening = drPanel.classList.contains("hidden");
    drPanel.classList.toggle("hidden");
    if (opening) renderCalendarPanel();
  });
  drPanel?.addEventListener("click", (e) => e.stopPropagation());

  // Multi-category dropdown toggle & click-outside auto-apply
  const mcWrap = document.getElementById("tx-cat-multi-wrap");
  const mcPanel = document.getElementById("tx-cat-multi-panel");
  const mcBtn = document.getElementById("tx-cat-multi-btn");
  let mcDirty = false;
  if (window._hfMultiCatOutsideHandler) {
    document.removeEventListener("click", window._hfMultiCatOutsideHandler);
  }
  mcBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    drPanel?.classList.add("hidden");
    const willClose = !mcPanel.classList.contains("hidden");
    mcPanel.classList.toggle("hidden");
    if (willClose && mcDirty) applyFilter();
  });
  mcPanel?.addEventListener("click", (e) => e.stopPropagation());
  mcPanel?.querySelectorAll(".tx-cat-multi-chk").forEach((chk) => {
    chk.addEventListener("change", () => {
      mcDirty = true;
    });
  });
  document.getElementById("btn-cat-multi-clear")?.addEventListener("click", () => {
    mcPanel?.querySelectorAll(".tx-cat-multi-chk").forEach((chk) => {
      chk.checked = false;
    });
    mcDirty = true;
    applyFilter();
  });
  document.getElementById("btn-cat-multi-apply")?.addEventListener("click", () => {
    mcPanel?.classList.add("hidden");
    applyFilter();
  });
  window._hfMultiCatOutsideHandler = (e) => {
    if (drWrap && !drWrap.contains(e.target) && drPanel && !drPanel.classList.contains("hidden")) {
      drPanel.classList.add("hidden");
    }
    if (mcWrap && !mcWrap.contains(e.target) && mcPanel && !mcPanel.classList.contains("hidden")) {
      mcPanel.classList.add("hidden");
      if (mcDirty) applyFilter();
    }
  };
  document.addEventListener("click", window._hfMultiCatOutsideHandler);

  document.getElementById("btn-clear-date-range")?.addEventListener("click", () => {
    state.txFilters.date_from = "";
    state.txFilters.date_to = "";
    state.txFilters.offset = 0;
    renderTransactions();
  });
  document.querySelectorAll(".btn-rm-cat-chip").forEach((btn) =>
    btn.addEventListener("click", () => {
      const rmId = String(btn.dataset.catId);
      state.txFilters.category_ids = (state.txFilters.category_ids || []).filter((id) => String(id) !== rmId);
      state.txFilters.offset = 0;
      renderTransactions();
    })
  );

  document.getElementById("btn-view-list")?.addEventListener("click", () => {
    state.txViewMode = "list";
    renderTransactions();
  });
  document.getElementById("btn-view-cats")?.addEventListener("click", () => {
    state.txViewMode = "categories";
    renderTransactions();
  });
  document.getElementById("btn-view-dups")?.addEventListener("click", () => {
    state.txViewMode = "duplicates";
    renderTransactions();
  });

  document.getElementById("btn-dup-select-fg")?.addEventListener("click", () => {
    document.querySelectorAll(".dup-del-chk").forEach((chk) => {
      chk.checked = chk.dataset.source === "finanzguru";
    });
  });
  document.getElementById("btn-dup-uncheck-all")?.addEventListener("click", () => {
    document.querySelectorAll(".dup-del-chk").forEach((chk) => {
      chk.checked = false;
    });
  });
  document.querySelectorAll(".btn-dup-not-dup").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api.txDismissDuplicates([btn.dataset.groupKey]);
      toast("Marqué comme « Pas un doublon » (ne sera plus proposé).", "success");
      renderTransactions();
    });
  });
  document.getElementById("btn-dup-dismiss-review")?.addEventListener("click", async () => {
    if (!reviewGroupKeys.length) return;
    await api.txDismissDuplicates(reviewGroupKeys);
    toast(`${reviewGroupKeys.length} groupe(s) marqués comme non-doublons.`, "success");
    renderTransactions();
  });
  document.getElementById("btn-dup-restore")?.addEventListener("click", async () => {
    await api.txRestoreDuplicates();
    toast("Groupes ignorés réaffichés.", "info");
    renderTransactions();
  });
  document.getElementById("btn-dup-delete-selected")?.addEventListener("click", async () => {
    const deleteIds = [];
    const preservePairs = [];
    document.querySelectorAll(".dup-del-chk:checked").forEach((chk) => {
      const txId = Number(chk.dataset.txId);
      const keepId = Number(chk.dataset.keepId);
      deleteIds.push(txId);
      if (keepId && keepId !== txId) {
        preservePairs.push({ from_id: txId, to_id: keepId });
      }
    });
    if (!deleteIds.length) {
      toast("Aucun doublon coché à supprimer.", "info");
      return;
    }
    if (!window.confirm(`Supprimer définitivement ${deleteIds.length} doublon(s) coché(s) ?`)) return;
    try {
      const res = await api.txDeleteDuplicates(deleteIds, preservePairs);
      toast(
        `${res.deleted_count} doublon(s) supprimé(s)${res.categories_preserved ? ` (${res.categories_preserved} catégorie(s) transférée(s))` : ""} !`,
        "success"
      );
      renderTransactions();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.querySelectorAll(".btn-drill-cat").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cid = btn.dataset.catId;
      state.txFilters.category_ids = cid ? [String(cid)] : [];
      state.txFilters.offset = 0;
      state.txViewMode = "list";
      renderTransactions();
    });
  });

  document.getElementById("btn-tx-prev")?.addEventListener("click", () => {
    state.txFilters.offset = Math.max(0, state.txFilters.offset - state.txFilters.limit);
    renderTransactions();
  });
  document.getElementById("btn-tx-next")?.addEventListener("click", () => {
    state.txFilters.offset += state.txFilters.limit;
    renderTransactions();
  });

  document.querySelectorAll(".tx-cat-select").forEach((sel) => {
    sel.addEventListener("click", (e) => e.stopPropagation());
    sel.addEventListener("change", async (e) => {
      const txId = e.target.dataset.txId;
      const newCatId = e.target.value;
      await api.updateTxCategory(txId, newCatId);
      applyCategoryTintToRowAndSelect(txId, newCatId);
      toast("Catégorie mise à jour.", "success");
    });
  });

  document.querySelectorAll(".tx-clickable-row").forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.closest("select, button, input, a")) return;
      openTransactionModal(Number(row.dataset.txId));
    });
  });
}

function flattenRawFields(obj, prefix = "", out = []) {
  if (!obj || typeof obj !== "object") return out;
  for (const [k, v] of Object.entries(obj)) {
    if (k === "amazon_match") continue;
    const label = prefix ? `${prefix}.${k}` : k;
    if (v === null || v === undefined || v === "") continue;
    if (Array.isArray(v)) {
      const joined = v
        .map((it) => (typeof it === "object" ? JSON.stringify(it) : String(it)))
        .filter(Boolean)
        .join(" | ");
      if (joined) out.push([label, joined]);
    } else if (typeof v === "object") {
      flattenRawFields(v, label, out);
    } else {
      out.push([label, String(v)]);
    }
  }
  return out;
}

async function openTransactionModal(txId) {
  document.getElementById("tx-detail-modal")?.remove();
  const backdrop = document.createElement("div");
  backdrop.id = "tx-detail-modal";
  backdrop.className = "modal-backdrop";
  backdrop.innerHTML = `
    <div class="modal-card" role="dialog" aria-modal="true">
      <div class="modal-header">
        <div class="muted">Chargement des détails...</div>
        <button class="btn btn-ghost btn-sm" id="btn-close-tx-modal" aria-label="Fermer">✕</button>
      </div>
    </div>`;
  document.body.appendChild(backdrop);

  const closeModal = () => {
    backdrop.remove();
    document.removeEventListener("keydown", onKeyDown);
  };
  const onKeyDown = (e) => {
    if (e.key === "Escape") closeModal();
  };
  document.addEventListener("keydown", onKeyDown);
  backdrop.addEventListener("click", (e) => {
    if (e.target === backdrop) closeModal();
  });
  backdrop.querySelector("#btn-close-tx-modal")?.addEventListener("click", closeModal);

  try {
    const [tx, categories] = await Promise.all([
      api.txDetail(txId),
      state.categories?.length ? Promise.resolve(state.categories) : api.categories(),
    ]);

    const srcBadge =
      tx.source === "enable_banking"
        ? `<span class="badge badge-investment">Enable Banking</span>`
        : tx.source === "finanzguru"
        ? `<span class="badge badge-loan">Finanzguru</span>`
        : `<span class="badge">CSV / Manuel</span>`;

    const modalCat = categories.find((c) => c.id === tx.category_id);
    const catOpts = renderGroupedCategoryOptions(categories, tx.category_id);

    const amz = tx.amazon_match;
    const amzHtml = amz
      ? `
      <div class="step-box" style="margin:0;border-color:rgba(245,158,11,0.45);">
        <div class="step-title">📦 Commande Amazon associée</div>
        <div style="font-size:0.83rem;display:flex;gap:14px;flex-wrap:wrap;margin-bottom:8px;">
          ${amz.order_id ? `<span><strong>N° :</strong> <code>${esc(amz.order_id)}</code></span>` : ""}
          ${amz.order_date ? `<span><strong>Date :</strong> ${esc(fmtDate(amz.order_date))}</span>` : ""}
          ${amz.total !== undefined && amz.total !== null ? `<span><strong>Total :</strong> ${fmtEur(amz.total)}</span>` : ""}
        </div>
        ${
          Array.isArray(amz.items) && amz.items.length
            ? `<ul style="margin:0;padding-left:18px;font-size:0.84rem;display:flex;flex-direction:column;gap:4px;">
                ${amz.items.map((it) => `<li>${esc(it)}</li>`).join("")}
              </ul>`
            : `<div class="muted" style="font-size:0.82rem;">Aucun détail d'article enregistré.</div>`
        }
      </div>`
      : "";

    const extraFields =
      tx.raw_data && typeof tx.raw_data === "object" ? flattenRawFields(tx.raw_data) : [];
    const extraHtml = extraFields.length
      ? `
      <div>
        <div class="detail-label" style="margin-bottom:6px;">Données bancaires / import supplémentaires (${extraFields.length})</div>
        <div class="table-wrap" style="max-height:220px;overflow-y:auto;">
          <table style="font-size:0.79rem;">
            <thead><tr><th>Champ</th><th>Valeur</th></tr></thead>
            <tbody>
              ${extraFields
                .map(
                  ([k, v]) =>
                    `<tr><td><code>${esc(k)}</code></td><td style="word-break:break-word;">${esc(v)}</td></tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>`
      : "";

    const rawJsonHtml =
      tx.raw_data !== null && tx.raw_data !== undefined
        ? `
      <details>
        <summary style="cursor:pointer;font-size:0.82rem;color:var(--text-muted);font-weight:600;">
          🔍 Voir le JSON brut complet
        </summary>
        <pre class="raw-json-pre">${esc(typeof tx.raw_data === "string" ? tx.raw_data : JSON.stringify(tx.raw_data, null, 2))}</pre>
      </details>`
        : "";

    const isExpense = Number(tx.amount || 0) < 0;
    const cpAcc = tx.counterparty_account || {};
    const ownAccountHtml = `
      <div><strong>${esc(tx.account_name)}</strong> <span class="muted">• ${esc(tx.institution)}</span></div>
      ${tx.account_iban ? `<div><code style="font-size:0.76rem;">${esc(tx.account_iban)}</code></div>` : ""}
    `;
    const cpDisplayName = cpAcc.matched_account_name
      ? `<strong>${esc(cpAcc.matched_account_name)}</strong> <span class="badge badge-savings" style="font-size:0.7rem;">Mon compte</span>${cpAcc.matched_institution ? ` <span class="muted">• ${esc(cpAcc.matched_institution)}</span>` : ""}`
      : `<strong>${esc(cpAcc.name || tx.counterparty || "Non renseigné")}</strong>`;
    const cpMetaHtml = cpAcc.iban
      ? `<div><code style="font-size:0.76rem;">${esc(cpAcc.iban)}</code>${cpAcc.bic ? ` <span class="muted">• BIC <code>${esc(cpAcc.bic)}</code></span>` : ""}</div>`
      : `<div class="muted" style="font-size:0.75rem;">IBAN non transmis par la banque (ex. paiement carte ou export sans IBAN)</div>`;
    const otherAccountHtml = `<div>${cpDisplayName}</div>${cpMetaHtml}`;

    const senderHtml = isExpense ? ownAccountHtml : otherAccountHtml;
    const recipientHtml = isExpense ? otherAccountHtml : ownAccountHtml;

    backdrop.querySelector(".modal-card").innerHTML = `
      <div class="modal-header">
        <div style="min-width:0;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <h3 style="margin:0;font-size:1.08rem;word-break:break-word;">${esc(tx.counterparty || "Transaction sans tiers")}</h3>
            ${srcBadge}
            <span class="badge">${esc(tx.status || "BOOK")}</span>
            ${tx.is_fixed ? `<span class="badge badge-savings">🔁 Fixe</span>` : `<span class="badge">⚡ Variable</span>`}
          </div>
          <div class="muted" style="font-size:0.8rem;margin-top:4px;">
            Opération #${tx.id} • ${esc(tx.account_name)} (${esc(tx.institution)})
          </div>
        </div>
        <div style="display:flex;align-items:center;gap:12px;flex-shrink:0;">
          <div class="${tx.amount >= 0 ? "positive" : "negative"}" style="font-size:1.25rem;font-weight:750;white-space:nowrap;">
            ${tx.amount >= 0 ? "+" : ""}${fmtEur(tx.amount)}
          </div>
          <button class="btn btn-ghost btn-sm" id="btn-close-tx-modal" aria-label="Fermer" style="font-size:1.05rem;">✕</button>
        </div>
      </div>
      <div class="modal-body">
        <div class="detail-grid" style="margin-bottom:2px;">
          <div class="detail-item" style="border-left:3px solid ${isExpense ? "var(--danger, #ef4444)" : "var(--text-muted)"};">
            <div class="detail-label">📤 Compte émetteur ${isExpense ? "(débité)" : "(origine)"}</div>
            <div class="detail-value">${senderHtml}</div>
          </div>
          <div class="detail-item" style="border-left:3px solid ${!isExpense ? "var(--success, #10b981)" : "var(--primary, #3b82f6)"};">
            <div class="detail-label">📥 Compte destinataire ${!isExpense ? "(crédité)" : "(bénéficiaire)"}</div>
            <div class="detail-value">${recipientHtml}</div>
          </div>
        </div>

        <div class="detail-item">
          <div class="detail-label">Libellé complet</div>
          <div class="detail-value" style="white-space:pre-wrap;">${esc(tx.description || "—")}</div>
        </div>

        <div class="detail-grid">
          <div class="detail-item">
            <div class="detail-label">Date comptable / Date valeur</div>
            <div class="detail-value">${esc(fmtDate(tx.booking_date))} ${tx.value_date && tx.value_date !== tx.booking_date ? `<span class="muted">(valeur : ${esc(fmtDate(tx.value_date))})</span>` : ""}</div>
          </div>
          <div class="detail-item">
            <div class="detail-label">Catégorie</div>
            <div class="detail-value">
              <select id="modal-tx-cat-select" style="width:100%;padding:5px 8px;font-size:0.84rem;${categorySelectStyle(modalCat)}">${catOpts}</select>
            </div>
          </div>
          <div class="detail-item">
            <div class="detail-label">Récurrence / Coût fixe</div>
            <div class="detail-value">${tx.is_fixed ? `🔁 <strong>${esc(tx.recurring_name || "Coût / revenu fixe")}</strong>` : `<span class="muted">Non rattaché à un abonnement</span>`}</div>
          </div>
          <div class="detail-item">
            <div class="detail-label">ID externe banque</div>
            <div class="detail-value"><code style="font-size:0.78rem;">${esc(tx.external_id || "—")}</code></div>
          </div>
          <div class="detail-item">
            <div class="detail-label">Importé le / Hash dédup</div>
            <div class="detail-value" style="font-size:0.8rem;">${esc(fmtDateTime(tx.created_at))} <span class="muted">• <code>${esc((tx.dedup_hash || "").slice(0, 12))}</code></span></div>
          </div>
        </div>

        ${amzHtml}
        ${extraHtml}
        ${rawJsonHtml}
      </div>
    `;

    backdrop.querySelector("#btn-close-tx-modal")?.addEventListener("click", closeModal);
    backdrop.querySelector("#modal-tx-cat-select")?.addEventListener("change", async (e) => {
      const newCatId = e.target.value;
      await api.updateTxCategory(tx.id, newCatId);
      applyCategoryTintToRowAndSelect(tx.id, newCatId);
      const chosen = categories.find((c) => String(c.id) === String(newCatId));
      if (chosen) {
        const isLight = document.body.classList.contains("light");
        e.target.style.backgroundColor = blendWithThemeSurface(chosen.color, isLight ? 0.16 : 0.24);
        e.target.style.borderLeft = `4px solid ${chosen.color}`;
      }
      toast("Catégorie mise à jour.", "success");
    });
  } catch (err) {
    toast(err.message || "Impossible de charger les détails.", "error");
    closeModal();
  }
}

// ------------------------------------------------------------------
// TAB 2C: ANALYTICS (STACKED BAR CHARTS BY CATEGORY)
// ------------------------------------------------------------------
async function renderAnalytics() {
  const root = document.getElementById("view-root");
  const actions = document.getElementById("topbar-actions");
  actions.innerHTML = `<button class="btn btn-secondary btn-sm" id="btn-an-reset">↺ Réinitialiser filtres</button>`;
  document.getElementById("btn-an-reset")?.addEventListener("click", () => {
    state.analyticsFilters = {
      period: "12m",
      date_from: "",
      date_to: "",
      account_id: "",
      exclude_transfers: true,
      exclude_investments: false,
      mode: "category",
    };
    state.analyticsSelectedSeg = null;
    state.analyticsTrend = { selectedCats: null, showTrend: true, focusKey: null };
    renderAnalytics();
  });

  const [data, accounts, categories] = await Promise.all([
    api.analytics(state.analyticsFilters),
    api.accounts(),
    api.categories(),
  ]);
  state.categories = categories;
  const f = state.analyticsFilters;
  const s = data.summary;

  const trendExpSeries = data.expenses_by_category || data.expenses;
  const trendIncSeries = data.income_by_category || data.income;
  const trendExpCats = (trendExpSeries?.categories || []).map((c) => ({ ...c, dir: "expense", key: `expense::${c.name}` }));
  const trendIncCats = (trendIncSeries?.categories || []).map((c) => ({ ...c, dir: "income", key: `income::${c.name}` }));
  const validTrendKeys = new Set([...trendExpCats, ...trendIncCats].map((c) => c.key));
  if (state.analyticsTrend.selectedCats === null) {
    state.analyticsTrend.selectedCats = trendExpCats.slice(0, 5).map((c) => c.key);
  } else {
    state.analyticsTrend.selectedCats = state.analyticsTrend.selectedCats.filter((k) => validTrendKeys.has(k));
  }

  let trendMonths = data.months || [];
  if (!f.date_from && !f.date_to && /^\d{4}$/.test(f.period)) {
    const nowYr = String(new Date().getFullYear());
    const maxMo =
      f.period === nowYr
        ? Math.max(
            new Date().getMonth() + 1,
            ...trendMonths.map((m) => Number(m.slice(5, 7)) || 1)
          )
        : 12;
    trendMonths = Array.from({ length: maxMo }, (_, i) => `${f.period}-${String(i + 1).padStart(2, "0")}`);
  }

  const hasCustomAnRange = Boolean(f.date_from || f.date_to);
  const yearOpts = (data.available_years || [])
    .map((y) => `<option value="${esc(y)}" ${!hasCustomAnRange && f.period === y ? "selected" : ""}>Année ${esc(y)}</option>`)
    .join("");
  const accOpts = accounts
    .filter((a) => a.account_type === "checking" || a.account_type === "savings")
    .map((a) => `<option value="${a.id}" ${String(a.id) === String(f.account_id) ? "selected" : ""}>${esc(a.name)}</option>`)
    .join("");
  const anRangeChipHtml = hasCustomAnRange
    ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:10px;">
        <span class="filter-chip">
          📅 Plage personnalisée : ${esc(f.date_from ? fmtDate(f.date_from) : "…")} → ${esc(f.date_to ? fmtDate(f.date_to) : "…")}
          <button type="button" id="btn-an-clear-range" title="Revenir à la période rapide">×</button>
        </span>
      </div>`
    : "";

  const renderCategoryTable = (cats, direction) => {
    if (!cats.length) return `<div class="muted" style="padding:14px;">Aucune catégorie sur cette période.</div>`;
    return `
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>Catégorie</th><th class="num">Part</th><th class="num">Moyenne / mois</th><th class="num">Total période</th><th></th></tr>
          </thead>
          <tbody>
            ${cats
              .map(
                (c) => `
              <tr>
                <td><span class="dot" style="background:${esc(c.color)}"></span> <strong>${esc(c.name)}</strong></td>
                <td class="num muted">${c.pct}%</td>
                <td class="num">${fmtEur(c.monthly_avg)}</td>
                <td class="num ${direction === "income" ? "positive" : "negative"}" style="font-weight:700;">
                  ${direction === "income" ? "+" : "-"}${fmtEur(c.total)}
                </td>
                <td class="num">
                  <button class="btn btn-ghost btn-sm btn-an-drill" data-cat-id="${c.category_id ?? ""}" data-dir="${direction}" style="padding:2px 8px;font-size:0.75rem;">
                    Voir →
                  </button>
                </td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>`;
  };

  root.innerHTML = `
    <div class="card" style="margin-bottom:20px;">
      <div class="filters-bar" style="margin-bottom:0;align-items:center;">
        <select id="an-period">
          <option value="6m" ${!hasCustomAnRange && f.period === "6m" ? "selected" : ""}>6 derniers mois</option>
          <option value="12m" ${!hasCustomAnRange && f.period === "12m" ? "selected" : ""}>12 derniers mois</option>
          <option value="24m" ${!hasCustomAnRange && f.period === "24m" ? "selected" : ""}>24 derniers mois</option>
          <option value="all" ${!hasCustomAnRange && f.period === "all" ? "selected" : ""}>Tout l'historique</option>
          ${yearOpts ? `<optgroup label="Par année">${yearOpts}</optgroup>` : ""}
        </select>
        <div class="date-range-wrap" id="an-date-range-wrap">
          <button type="button" class="multi-cat-trigger" id="an-date-range-btn" title="Ouvrir le calendrier pour choisir une plage de dates personnalisée">
            <span style="display:inline-flex;align-items:center;gap:6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
              📅 ${
                hasCustomAnRange
                  ? `<strong>${esc(f.date_from ? fmtDate(f.date_from) : "…")} → ${esc(f.date_to ? fmtDate(f.date_to) : "…")}</strong>`
                  : `<span>Plage de dates</span>`
              }
            </span>
            <span style="opacity:0.7;font-size:0.75rem;">▾</span>
          </button>
          <div class="date-range-panel hidden" id="an-date-range-panel"></div>
        </div>
        <select id="an-account">
          <option value="">Tous les comptes courants</option>
          ${accOpts}
        </select>
        <label style="display:flex;align-items:center;gap:7px;font-size:0.84rem;cursor:pointer;">
          <input type="checkbox" id="an-ex-transfers" ${f.exclude_transfers ? "checked" : ""} style="width:auto;" />
          Exclure virements internes
        </label>
        <label style="display:flex;align-items:center;gap:7px;font-size:0.84rem;cursor:pointer;">
          <input type="checkbox" id="an-ex-investments" ${f.exclude_investments ? "checked" : ""} style="width:auto;" />
          Exclure épargne / investissements
        </label>
      </div>
      ${anRangeChipHtml}
    </div>

    <div class="kpi-grid">
      <div class="card kpi-card">
        <div class="kpi-label">Revenus (${s.months_count} mois)</div>
        <div class="kpi-value positive">+${fmtEur(s.total_income)}</div>
        <div class="kpi-sub">Moy. ${fmtEur(s.avg_monthly_income)} / mois</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Dépenses (${s.months_count} mois)</div>
        <div class="kpi-value negative">-${fmtEur(s.total_expenses)}</div>
        <div class="kpi-sub">Moy. ${fmtEur(s.avg_monthly_expenses)} / mois</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Épargne nette (Revenus − Dépenses)</div>
        <div class="kpi-value ${s.net_savings >= 0 ? "positive" : "negative"}">${s.net_savings >= 0 ? "+" : ""}${fmtEur(s.net_savings)}</div>
        <div class="kpi-sub">Moy. ${fmtEur(s.net_savings / Math.max(1, s.months_count))} / mois</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Taux d'épargne</div>
        <div class="kpi-value ${s.savings_rate_pct >= 0 ? "positive" : "negative"}">${s.savings_rate_pct} %</div>
        <div class="kpi-sub">Sur la période sélectionnée</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Part coûts fixes (Abonnements)</div>
        <div class="kpi-value" style="color:#a78bfa;">${s.fixed_expenses_pct} %</div>
        <div class="kpi-sub">Moy. ${fmtEur(s.avg_monthly_fixed_expenses)}/mois • Seuil actif : ${fmtEur(s.fixed_monthly_threshold)}/mois</div>
      </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header">
        <h2>📊 Revenus vs Dépenses (barres empilées côte à côte)</h2>
        <div style="display:flex;gap:12px;font-size:0.9rem;">
          <strong class="positive">+${fmtEur(data.income.total)}</strong>
          <span class="muted">vs</span>
          <strong class="negative">-${fmtEur(data.expenses.total)}</strong>
        </div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px;">
        <button class="btn btn-sm ${f.mode === "category" ? "" : "btn-secondary"} btn-an-mode" data-mode="category">📊 Par catégorie (tout)</button>
        <button class="btn btn-sm ${f.mode === "fixed_vs_variable" ? "" : "btn-secondary"} btn-an-mode" data-mode="fixed_vs_variable">⚖️ Fixe vs Variable</button>
        <button class="btn btn-sm ${f.mode === "fixed_only" ? "" : "btn-secondary"} btn-an-mode" data-mode="fixed_only">🔁 Coûts fixes seuls</button>
        <button class="btn btn-sm ${f.mode === "variable_only" ? "" : "btn-secondary"} btn-an-mode" data-mode="variable_only">🛒 Variables seuls</button>
      </div>
      <div id="an-chart-wrap">${renderGroupedStackedBarChart(data.months, data.income, data.expenses, {
        selectedSeg: state.analyticsSelectedSeg,
      })}</div>
      <div id="an-drilldown-panel" class="${state.analyticsSelectedSeg ? "an-drill-panel" : "hidden"}"></div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header" style="flex-wrap:wrap;gap:10px;">
        <div>
          <h2>📈 Évolution mensuelle par catégorie (Dépenses & Revenus)</h2>
          <div class="muted" style="font-size:0.8rem;">Suit la plage sélectionnée ci-dessus • Par défaut les 5 dépenses les plus coûteuses (clique sur une catégorie de dépense ou de revenu pour l'afficher/masquer)</div>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <button type="button" class="btn btn-sm ${state.analyticsTrend.showTrend ? "" : "btn-secondary"}" id="btn-trend-reg-toggle" title="Afficher/masquer la régression linéaire (auto pour 1-2 courbes, au survol pour 3+)">📐 Tendance</button>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-trend-top5">Top 5 dépenses</button>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-trend-add-inc">+ Revenus</button>
          <button type="button" class="btn btn-secondary btn-sm" id="btn-trend-all">Toutes</button>
          <button type="button" class="btn btn-ghost btn-sm" id="btn-trend-none">Aucune</button>
        </div>
      </div>
      <div id="an-trend-chart-wrap"></div>
      <div id="an-trend-cat-pills" style="display:flex;flex-direction:column;gap:10px;margin-top:12px;"></div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="section-header"><h3>Détail des dépenses par catégorie</h3></div>
        ${renderCategoryTable(data.expenses.categories, "expense")}
      </div>
      <div class="card">
        <div class="section-header"><h3>Détail des revenus par catégorie</h3></div>
        ${renderCategoryTable(data.income.categories, "income")}
      </div>
    </div>
  `;

  const loadSegmentPanel = async (seg) => {
    const panel = document.getElementById("an-drilldown-panel");
    const chartWrap = document.getElementById("an-chart-wrap");
    if (!panel) return;

    state.analyticsSelectedSeg = seg;
    if (chartWrap) {
      chartWrap.innerHTML = renderGroupedStackedBarChart(data.months, data.income, data.expenses, {
        selectedSeg: seg,
      });
      bindChartSegmentClicks();
    }

    if (!seg) {
      panel.className = "hidden";
      panel.innerHTML = "";
      return;
    }

    panel.className = "an-drill-panel";
    panel.innerHTML = `<div class="muted" style="padding:14px;">Chargement des opérations de <strong>${esc(seg.catName)}</strong> (${esc(fmtMonth(seg.month))})...</div>`;

    try {
      const txParams = {
        period: seg.month,
        direction: seg.dir,
        fixed_filter: seg.fixedFilter || "all",
        account_id: state.analyticsFilters.account_id,
        sort: "amount_desc",
        limit: 200,
      };
      if (seg.catId !== "" && seg.catId !== null && seg.catId !== undefined) {
        txParams.category_id = seg.catId;
      }
      const txResp = await api.transactions(txParams);

      const items = txResp.items || [];
      const totalAmt = seg.dir === "income" ? txResp.summary.total_income : txResp.summary.total_expenses;
      const catByIdMap = new Map(categories.map((c) => [String(c.id), c]));
      const rows = items.length
        ? items
            .map((t) => {
              const catSelectOpts = renderGroupedCategoryOptions(categories, t.category_id);
              const rowCat = catByIdMap.get(String(t.category_id)) || { color: t.category_color || "#64748b" };
              return `
            <tr class="tx-clickable-row" data-tx-id="${t.id}" title="Cliquer pour voir tous les détails">
              <td style="white-space:nowrap;">${esc(fmtDate(t.booking_date))}</td>
              <td><span class="badge">${esc(t.account_name)}</span></td>
              <td>
                <div style="font-weight:600;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                  <span>${esc(t.counterparty || "—")}</span>
                  ${t.is_fixed ? `<span class="badge badge-savings" title="${esc(t.recurring_name || "Abonnement")}">🔁 Fixe</span>` : ""}
                </div>
                <div class="muted" style="font-size:0.77rem;max-width:360px;overflow:hidden;text-overflow:ellipsis;">${esc(t.description || "—")}</div>
              </td>
              <td>
                <select class="an-panel-cat-sel" data-tx-id="${t.id}" style="min-width:165px;padding:4px 6px;${categorySelectStyle(rowCat)}">${catSelectOpts}</select>
              </td>
              <td class="num ${t.amount >= 0 ? "positive" : "negative"}" style="font-weight:700;">
                ${t.amount >= 0 ? "+" : ""}${fmtEur(t.amount)}
              </td>
            </tr>`;
            })
            .join("")
        : `<tr><td colspan="5" class="muted" style="text-align:center;padding:18px;">Aucune opération trouvée dans ce segment.</td></tr>`;

      const segFixBadge =
        seg.fixedFilter === "fixed"
          ? `<span class="badge badge-savings">🔁 Fixe</span>`
          : seg.fixedFilter === "variable"
          ? `<span class="badge">⚡ Variable</span>`
          : "";

      panel.innerHTML = `
        <div class="section-header" style="margin-bottom:10px;">
          <div style="display:flex;align-items:center;gap:9px;flex-wrap:wrap;">
            <span class="dot" style="background:${esc(seg.catColor)};width:12px;height:12px;"></span>
            <h3 style="margin:0;">${esc(seg.catName)} — ${esc(fmtMonth(seg.month))}</h3>
            <span class="badge">${seg.dir === "income" ? "Revenus" : "Dépenses"}</span>
            ${segFixBadge}
            <span class="badge">${txResp.total} op.</span>
            <strong class="${seg.dir === "income" ? "positive" : "negative"}">
              ${seg.dir === "income" ? "+" : "-"}${fmtEur(totalAmt)}
            </strong>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <button class="btn btn-secondary btn-sm" id="btn-an-open-tx">Ouvrir dans Transactions →</button>
            <button class="btn btn-ghost btn-sm" id="btn-an-close-panel">✕ Fermer</button>
          </div>
        </div>
        <div class="table-wrap" style="max-height:360px;overflow-y:auto;">
          <table>
            <thead><tr><th>Date</th><th>Compte</th><th>Tiers & Libellé</th><th>Catégorie (modifiable)</th><th class="num">Montant</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>`;

      document.getElementById("btn-an-close-panel")?.addEventListener("click", () => loadSegmentPanel(null));
      document.getElementById("btn-an-open-tx")?.addEventListener("click", () => {
        const cid = seg.catId === "0" ? "" : (seg.catId || "");
        state.txFilters = {
          account_id: state.analyticsFilters.account_id,
          category_ids: cid ? [String(cid)] : [],
          period: seg.month,
          date_from: "",
          date_to: "",
          search: "",
          direction: seg.dir,
          fixed_filter: seg.fixedFilter || "all",
          min_amount: "",
          max_amount: "",
          sort: "amount_desc",
          limit: 100,
          offset: 0,
        };
        state.txViewMode = "list";
        switchTab("transactions");
      });

      panel.querySelectorAll(".an-panel-cat-sel").forEach((sel) => {
        sel.addEventListener("click", (e) => e.stopPropagation());
        sel.addEventListener("change", async (e) => {
          await api.updateTxCategory(e.target.dataset.txId, e.target.value);
          toast("Catégorie mise à jour — graphique recalculé !", "success");
          renderAnalytics();
        });
      });
      panel.querySelectorAll(".tx-clickable-row").forEach((row) => {
        row.addEventListener("click", (e) => {
          if (e.target.closest("select, button, input, a")) return;
          openTransactionModal(Number(row.dataset.txId));
        });
      });
    } catch (err) {
      panel.innerHTML = `<div class="negative">${esc(err.message)}</div>`;
    }
  };

  const bindChartSegmentClicks = () => {
    document.querySelectorAll(".an-seg-rect").forEach((rect) => {
      rect.addEventListener("click", () => {
        const seg = {
          month: rect.dataset.month,
          dir: rect.dataset.dir,
          catId: rect.dataset.catId,
          catName: rect.dataset.catName,
          catColor: rect.dataset.catColor,
          fixedFilter: rect.dataset.fixedFilter || "all",
          amount: Number(rect.dataset.amount || 0),
        };
        // Clicking the already selected segment toggles it closed
        if (
          state.analyticsSelectedSeg &&
          state.analyticsSelectedSeg.month === seg.month &&
          state.analyticsSelectedSeg.dir === seg.dir &&
          state.analyticsSelectedSeg.catName === seg.catName &&
          (state.analyticsSelectedSeg.fixedFilter || "all") === seg.fixedFilter
        ) {
          loadSegmentPanel(null);
        } else {
          loadSegmentPanel(seg);
        }
      });
    });
  };

  bindChartSegmentClicks();
  if (state.analyticsSelectedSeg) {
    loadSegmentPanel(state.analyticsSelectedSeg);
  }

  // Precompute per-category linear regression slopes for pill micro-badges
  const trendRegMap = new Map();
  const buildSlopeMap = (dir, seriesObj) => {
    const amtMap = new Map();
    for (const bar of seriesObj?.bars || []) {
      for (const seg of bar.segments || []) {
        const k = `${bar.month}||${seg.name}`;
        amtMap.set(k, (amtMap.get(k) || 0) + Number(seg.amount || 0));
      }
    }
    for (const c of seriesObj?.categories || []) {
      const pts = trendMonths.map((m) => ({ month: m, amount: amtMap.get(`${m}||${c.name}`) || 0 }));
      trendRegMap.set(`${dir}::${c.name}`, computeLinearRegression(pts, true));
    }
  };
  buildSlopeMap("expense", trendExpSeries);
  buildSlopeMap("income", trendIncSeries);

  // Render & bind interactive category spending & income trend chart
  const renderTrendChartOnly = () => {
    const chartBox = document.getElementById("an-trend-chart-wrap");
    if (!chartBox) return;
    const sel = state.analyticsTrend.selectedCats || [];
    chartBox.innerHTML = renderCategoryTrendLineChart(trendMonths, trendExpSeries, sel, trendIncSeries, {
      showTrend: state.analyticsTrend.showTrend,
      focusKey: state.analyticsTrend.focusKey,
    });
    chartBox.querySelectorAll(".an-trend-dot").forEach((dot) => {
      dot.addEventListener("click", () => {
        const cid = dot.dataset.catId;
        state.txFilters = {
          account_id: state.analyticsFilters.account_id,
          category_ids: cid ? [String(cid)] : [],
          period: dot.dataset.month,
          date_from: "",
          date_to: "",
          search: "",
          direction: dot.dataset.dir || "expense",
          fixed_filter: "all",
          min_amount: "",
          max_amount: "",
          sort: "amount_desc",
          limit: 100,
          offset: 0,
        };
        state.txViewMode = "list";
        switchTab("transactions");
      });
    });
  };

  const renderTrendWidget = () => {
    const pillsBox = document.getElementById("an-trend-cat-pills");
    const regBtn = document.getElementById("btn-trend-reg-toggle");
    if (regBtn) {
      regBtn.className = `btn btn-sm ${state.analyticsTrend.showTrend ? "" : "btn-secondary"}`;
    }
    renderTrendChartOnly();
    if (!pillsBox) return;

    const sel = state.analyticsTrend.selectedCats || [];
    const selSet = new Set(sel);

    const renderPillRow = (list, sign) =>
      list
        .map((c) => {
          const active = selSet.has(c.key);
          const bg = active ? hexToRgba(c.color, 0.2) : "var(--bg)";
          const border = active ? hexToRgba(c.color, 0.72) : "var(--border)";
          const borderStyle = c.dir === "income" ? "dashed" : "solid";
          let microSlope = "";
          if (active && state.analyticsTrend.showTrend) {
            const reg = trendRegMap.get(c.key);
            if (reg) {
              const arrow = reg.slope > 1 ? "↗" : reg.slope < -1 ? "↘" : "→";
              const sCls =
                Math.abs(reg.slope) <= 1
                  ? "muted"
                  : c.dir === "expense"
                  ? reg.slope > 0
                    ? "negative"
                    : "positive"
                  : reg.slope > 0
                  ? "positive"
                  : "negative";
              const rounded = Math.round(reg.slope);
              microSlope = `<span class="${sCls}" style="font-size:0.72rem;font-weight:700;">${arrow}${Math.abs(rounded) > 0 ? ` ${rounded > 0 ? "+" : ""}${rounded}€/m` : ""}</span>`;
            }
          }
          return `
            <button type="button" class="btn-trend-toggle" data-cat-key="${esc(c.key)}" data-active="${active ? "1" : "0"}"
              title="${active && state.analyticsTrend.showTrend ? "Survoler pour afficher la droite de régression • Cliquer pour masquer" : "Cliquer pour afficher/masquer"}"
              style="cursor:pointer;display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;background:${bg};border:1.5px ${borderStyle} ${border};color:var(--text);font-size:0.78rem;opacity:${active ? "1" : "0.58"};">
              <span class="dot" style="background:${esc(c.color)}"></span>
              <strong>${esc(c.name)}</strong>
              <span class="muted">${sign}${fmtEur(c.total)}</span>
              ${microSlope}
            </button>`;
        })
        .join("");

    pillsBox.innerHTML = `
      ${
        trendExpCats.length
          ? `<div>
              <div class="muted" style="font-size:0.73rem;font-weight:700;margin-bottom:5px;">DÉPENSES (courbe pleine)</div>
              <div style="display:flex;gap:7px;flex-wrap:wrap;">${renderPillRow(trendExpCats, "-")}</div>
            </div>`
          : ""
      }
      ${
        trendIncCats.length
          ? `<div>
              <div class="muted" style="font-size:0.73rem;font-weight:700;margin-bottom:5px;">REVENUS (courbe pointillée)</div>
              <div style="display:flex;gap:7px;flex-wrap:wrap;">${renderPillRow(trendIncCats, "+")}</div>
            </div>`
          : ""
      }
    `;

    pillsBox.querySelectorAll(".btn-trend-toggle").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ckey = btn.dataset.catKey;
        const cur = new Set(state.analyticsTrend.selectedCats || []);
        if (cur.has(ckey)) cur.delete(ckey);
        else cur.add(ckey);
        state.analyticsTrend.selectedCats = Array.from(cur);
        state.analyticsTrend.focusKey = null;
        renderTrendWidget();
      });
      btn.addEventListener("mouseenter", () => {
        if (btn.dataset.active === "1" && state.analyticsTrend.showTrend) {
          state.analyticsTrend.focusKey = btn.dataset.catKey;
          renderTrendChartOnly();
        }
      });
      btn.addEventListener("mouseleave", () => {
        if (state.analyticsTrend.focusKey) {
          state.analyticsTrend.focusKey = null;
          renderTrendChartOnly();
        }
      });
    });
  };
  renderTrendWidget();

  document.getElementById("btn-trend-reg-toggle")?.addEventListener("click", () => {
    state.analyticsTrend.showTrend = !state.analyticsTrend.showTrend;
    state.analyticsTrend.focusKey = null;
    renderTrendWidget();
  });

  document.getElementById("btn-trend-top5")?.addEventListener("click", () => {
    state.analyticsTrend.selectedCats = trendExpCats.slice(0, 5).map((c) => c.key);
    renderTrendWidget();
  });
  document.getElementById("btn-trend-add-inc")?.addEventListener("click", () => {
    const cur = new Set(state.analyticsTrend.selectedCats || []);
    trendIncCats.forEach((c) => cur.add(c.key));
    state.analyticsTrend.selectedCats = Array.from(cur);
    renderTrendWidget();
  });
  document.getElementById("btn-trend-all")?.addEventListener("click", () => {
    state.analyticsTrend.selectedCats = [...trendExpCats, ...trendIncCats].map((c) => c.key);
    renderTrendWidget();
  });
  document.getElementById("btn-trend-none")?.addEventListener("click", () => {
    state.analyticsTrend.selectedCats = [];
    renderTrendWidget();
  });

  mountDateRangeCalendar({
    wrapId: "an-date-range-wrap",
    btnId: "an-date-range-btn",
    panelId: "an-date-range-panel",
    initialFrom: state.analyticsFilters.date_from,
    initialTo: state.analyticsFilters.date_to,
    onApply: (df, dt) => {
      state.analyticsFilters.date_from = df;
      state.analyticsFilters.date_to = dt;
      state.analyticsSelectedSeg = null;
      state.analyticsTrend.selectedCats = null;
      renderAnalytics();
    },
  });
  document.getElementById("btn-an-clear-range")?.addEventListener("click", () => {
    state.analyticsFilters.date_from = "";
    state.analyticsFilters.date_to = "";
    state.analyticsSelectedSeg = null;
    state.analyticsTrend.selectedCats = null;
    renderAnalytics();
  });

  const refresh = (source = "") => {
    state.analyticsFilters.period = document.getElementById("an-period").value;
    if (source === "period") {
      state.analyticsFilters.date_from = "";
      state.analyticsFilters.date_to = "";
      state.analyticsTrend.selectedCats = null;
    }
    state.analyticsFilters.account_id = document.getElementById("an-account").value;
    state.analyticsFilters.exclude_transfers = document.getElementById("an-ex-transfers").checked;
    state.analyticsFilters.exclude_investments = document.getElementById("an-ex-investments").checked;
    state.analyticsSelectedSeg = null;
    renderAnalytics();
  };
  document.querySelectorAll(".btn-an-mode").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.analyticsFilters.mode = btn.dataset.mode;
      state.analyticsSelectedSeg = null;
      renderAnalytics();
    });
  });

  document.getElementById("an-period")?.addEventListener("change", () => refresh("period"));
  ["an-account", "an-ex-transfers", "an-ex-investments"].forEach((id) => {
    document.getElementById(id)?.addEventListener("change", () => refresh());
  });

  document.querySelectorAll(".btn-an-drill").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cid = btn.dataset.catId;
      state.txFilters = {
        account_id: state.analyticsFilters.account_id,
        category_ids: cid ? [String(cid)] : [],
        period: !hasCustomAnRange && /^\d{4}$/.test(state.analyticsFilters.period) ? state.analyticsFilters.period : "",
        date_from: state.analyticsFilters.date_from || "",
        date_to: state.analyticsFilters.date_to || "",
        search: "",
        direction: btn.dataset.dir,
        fixed_filter: "all",
        min_amount: "",
        max_amount: "",
        sort: "date_desc",
        limit: 100,
        offset: 0,
      };
      state.txViewMode = "list";
      switchTab("transactions");
    });
  });
}

// ------------------------------------------------------------------
// TAB 3: INVESTMENTS (ING ETF + SG CTO)
// ------------------------------------------------------------------
async function renderInvestments() {
  const root = document.getElementById("view-root");
  const actions = document.getElementById("topbar-actions");
  actions.innerHTML = `
    <button class="btn btn-secondary btn-sm" id="btn-refresh-full-history" title="Télécharger jusqu'à 5 ans d'historique quotidien Yahoo Finance">📥 Historique 5 ans</button>
    <button class="btn btn-sm" id="btn-refresh-prices">📈 Actualiser les cours (ISIN)</button>`;

  const invF = state.invFilters;
  const [portfolio, trades, accounts, histResp] = await Promise.all([
    api.portfolio(invF.account_id),
    api.trades(invF.account_id),
    api.accounts(),
    api.investmentsHistory({
      period: invF.period,
      securityId: invF.security_id,
      accountId: invF.account_id,
    }),
  ]);
  const invAccounts = accounts.filter((a) => a.account_type === "investment");

  // Unique held securities for dropdown
  const uniqueSecsMap = new Map();
  for (const h of portfolio.holdings) {
    if (!uniqueSecsMap.has(h.security_id)) uniqueSecsMap.set(h.security_id, h);
  }
  const uniqueSecs = Array.from(uniqueSecsMap.values());
  if (invF.security_id && !uniqueSecsMap.has(Number(invF.security_id))) {
    invF.security_id = "";
  }

  const colors = ["#3b82f6", "#10b981", "#8b5cf6", "#f59e0b", "#ec4899", "#06b6d4", "#14b8a6"];
  const donutItems = portfolio.holdings.map((h, i) => ({
    name: h.name.slice(0, 28),
    total: h.market_value,
    color: colors[i % colors.length],
  }));

  const holdingsRows = portfolio.holdings.length
    ? portfolio.holdings
        .map(
          (h) => `
      <tr class="tx-clickable-row inv-holding-row" data-sec-id="${h.security_id}" title="Cliquer pour afficher la courbe d'évolution de ce titre">
        <td>
          <div style="font-weight:600;">${esc(h.name)}</div>
          <div class="muted" style="font-size:0.76rem;">${esc(h.isin)} ${h.ticker ? `• ${esc(h.ticker)}` : ""} • ${esc(h.account_name)}</div>
        </td>
        <td class="num">${Number(h.quantity).toFixed(4).replace(/\.?0+$/, "")}</td>
        <td class="num">${fmtEur(h.avg_cost)}</td>
        <td class="num">${fmtEur(h.current_price)}</td>
        <td class="num" style="font-weight:700;">${fmtEur(h.market_value)}</td>
        <td class="num ${h.unrealized_pnl >= 0 ? "positive" : "negative"}" style="font-weight:600;">
          ${h.unrealized_pnl >= 0 ? "+" : ""}${fmtEur(h.unrealized_pnl)} (${h.unrealized_pnl_pct >= 0 ? "+" : ""}${h.unrealized_pnl_pct}%)
        </td>
      </tr>`
        )
        .join("")
    : `<tr><td colspan="6" class="muted" style="text-align:center;padding:24px;">Aucune position. Importe tes CSV/PDF ING ou CSV SG dans Synchro & Imports, ou saisis un ordre ci-dessous.</td></tr>`;

  const invAccOpts = invAccounts.map((a) => `<option value="${a.id}">${esc(a.name)}</option>`).join("");
  const invFilterAccOpts = invAccounts
    .map((a) => `<option value="${a.id}" ${String(a.id) === String(invF.account_id) ? "selected" : ""}>${esc(a.name)}</option>`)
    .join("");
  const secFilterOpts = uniqueSecs
    .map((s) => `<option value="${s.security_id}" ${String(s.security_id) === String(invF.security_id) ? "selected" : ""}>${esc(s.name)} (${esc(s.isin)})</option>`)
    .join("");
  const periodBtns = [
    ["1m", "1M"], ["3m", "3M"], ["6m", "6M"], ["1y", "1A"], ["3y", "3A"], ["5y", "5A"], ["max", "Max"],
  ]
    .map(
      ([val, lbl]) =>
        `<button class="btn btn-sm ${invF.period === val ? "" : "btn-secondary"} btn-inv-period" data-period="${val}" style="padding:4px 9px;">${lbl}</button>`
    )
    .join("");

  const modeBtns = [
    ["weighted", "💼 Valeur pondérée (€)"],
    ["compare", "📊 Comparaison (%)"],
    ["unit", "💶 Cours unitaire (€)"],
  ]
    .map(
      ([val, lbl]) =>
        `<button class="btn btn-sm ${invF.chart_mode === val ? "" : "btn-secondary"} btn-inv-mode" data-mode="${val}" style="padding:4px 10px;">${lbl}</button>`
    )
    .join("");
  const chartTitle =
    invF.chart_mode === "weighted"
      ? invF.security_id
        ? "💼 Valeur pondérée de la position (€ + investi)"
        : "💼 Valeur pondérée du portefeuille (€ empilé par titre)"
      : invF.chart_mode === "unit"
      ? "💶 Cours unitaire des titres (€)"
      : "📊 Comparaison de performance (%)";

  root.innerHTML = `
    <div class="card" style="margin-bottom:18px;">
      <div class="filters-bar" style="margin-bottom:0;align-items:center;">
        <select id="inv-acc-filter">
          <option value="">Tous les comptes Bourse (${invAccounts.length})</option>
          ${invFilterAccOpts}
        </select>
        <select id="inv-sec-filter">
          <option value="">📊 Tous les titres (portefeuille complet)</option>
          ${secFilterOpts}
        </select>
        <div style="display:flex;gap:5px;flex-wrap:wrap;flex:0 0 auto;">
          ${periodBtns}
        </div>
      </div>
    </div>

    <div class="kpi-grid">
      <div class="card kpi-card">
        <div class="kpi-label">Valeur du portefeuille</div>
        <div class="kpi-value">${fmtEur(portfolio.total_value)}</div>
        <div class="kpi-sub">${portfolio.holdings.length} ligne(s) active(s)</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Montant investi (PRU)</div>
        <div class="kpi-value">${fmtEur(portfolio.total_cost)}</div>
        <div class="kpi-sub">ING ETF + Société Générale CTO</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Plus-value latente</div>
        <div class="kpi-value ${portfolio.total_pnl >= 0 ? "positive" : "negative"}">
          ${portfolio.total_pnl >= 0 ? "+" : ""}${fmtEur(portfolio.total_pnl)}
        </div>
        <div class="kpi-sub">${portfolio.total_pnl_pct >= 0 ? "+" : ""}${portfolio.total_pnl_pct} %</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Dividendes nets reçus</div>
        <div class="kpi-value positive">${fmtEur(portfolio.total_dividends)}</div>
        <div class="kpi-sub">Cumul enregistré</div>
      </div>
    </div>

    <div class="card" style="margin-bottom:18px;">
      <div class="section-header" style="flex-wrap:wrap;gap:8px;">
        <h2>${chartTitle}</h2>
        <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
          ${modeBtns}
          ${invF.security_id ? `<button class="btn btn-ghost btn-sm" id="btn-inv-show-all">← Tous les titres</button>` : ""}
        </div>
      </div>
      ${renderSecurityPriceChart(histResp, { mode: invF.chart_mode })}
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="section-header"><h2>Répartition du portefeuille</h2></div>
        ${renderDonutChart(donutItems, "Bourse")}
      </div>
      <div class="card">
        <div class="section-header"><h2>Ajouter une opération manuelle (ING / SG)</h2></div>
        ${
          invAccounts.length
            ? `<form id="form-manual-trade">
          <div class="form-grid">
            <div class="field"><label>Compte</label><select name="account_id" required>${invAccOpts}</select></div>
            <div class="field"><label>Date</label><input type="date" name="trade_date" value="${new Date().toISOString().slice(0, 10)}" required /></div>
            <div class="field"><label>Type</label>
              <select name="trade_type">
                <option value="buy">Achat / Sparplan</option>
                <option value="sell">Vente</option>
                <option value="dividend">Dividende</option>
                <option value="transfer_in">Position initiale</option>
              </select>
            </div>
            <div class="field"><label>ISIN</label><input name="isin" placeholder="IE00BK5BQT80" required /></div>
            <div class="field"><label>Nom du titre</label><input name="security_name" placeholder="Vanguard FTSE All-World" required /></div>
            <div class="field"><label>Quantité</label><input type="number" step="0.0001" name="quantity" placeholder="10" required /></div>
            <div class="field"><label>Prix unitaire (€)</label><input type="number" step="0.0001" name="unit_price" placeholder="125.50" required /></div>
            <div class="field"><label>Frais (€)</label><input type="number" step="0.01" name="fees" value="0" /></div>
          </div>
          <button class="btn btn-sm" type="submit">+ Enregistrer l'opération</button>
        </form>`
            : `<div class="muted">Crée d'abord un compte de type <strong>Bourse</strong> (ING Direkt-Depot ou SG CTO) dans l'onglet <strong>Synchro & Imports</strong>.</div>`
        }
      </div>
    </div>

    <div class="card" style="margin-bottom:18px;">
      <div class="section-header"><h2>Positions actuelles</h2></div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>Titre / Compte</th><th class="num">Qté</th><th class="num">PRU</th><th class="num">Cours</th><th class="num">Valeur</th><th class="num">+/- Value</th></tr>
          </thead>
          <tbody>${holdingsRows}</tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="section-header"><h2>Dernières opérations (${trades.length})</h2></div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Date</th><th>Compte</th><th>Type</th><th>Titre</th><th class="num">Qté</th><th class="num">Total</th><th></th></tr></thead>
          <tbody>
            ${trades
              .slice(0, 25)
              .map(
                (tr) => `
              <tr>
                <td>${esc(fmtDate(tr.trade_date))}</td>
                <td>${esc(tr.account_name)}</td>
                <td><span class="badge">${esc(tr.trade_type)}</span></td>
                <td>${esc(tr.security_name)} <span class="muted">(${esc(tr.isin)})</span></td>
                <td class="num">${tr.quantity}</td>
                <td class="num">${fmtEur(tr.total_amount)}</td>
                <td class="num"><button class="btn btn-danger btn-sm btn-del-trade" data-id="${tr.id}">×</button></td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
    </div>
  `;

  const runPriceRefresh = async (btn, fullHistory = false) => {
    if (btn) btn.disabled = true;
    try {
      const res = await api.refreshPrices(fullHistory);
      toast(res.message, res.status === "error" ? "error" : "success");
      renderInvestments();
    } catch (err) {
      toast(err.message, "error");
    } finally {
      if (btn) btn.disabled = false;
    }
  };
  document.getElementById("btn-refresh-prices")?.addEventListener("click", (e) => runPriceRefresh(e.target, false));
  document.getElementById("btn-refresh-full-history")?.addEventListener("click", (e) => runPriceRefresh(e.target, true));
  document.getElementById("btn-fetch-full-history")?.addEventListener("click", (e) => runPriceRefresh(e.target, true));

  document.getElementById("inv-acc-filter")?.addEventListener("change", (e) => {
    state.invFilters.account_id = e.target.value;
    renderInvestments();
  });
  document.getElementById("inv-sec-filter")?.addEventListener("change", (e) => {
    state.invFilters.security_id = e.target.value;
    renderInvestments();
  });
  document.getElementById("btn-inv-show-all")?.addEventListener("click", () => {
    state.invFilters.security_id = "";
    renderInvestments();
  });
  document.querySelectorAll(".btn-inv-period").forEach((b) =>
    b.addEventListener("click", () => {
      state.invFilters.period = b.dataset.period;
      renderInvestments();
    })
  );
  document.querySelectorAll(".btn-inv-mode").forEach((b) =>
    b.addEventListener("click", () => {
      state.invFilters.chart_mode = b.dataset.mode;
      renderInvestments();
    })
  );
  document.querySelectorAll(".inv-holding-row, .inv-legend-pill").forEach((el) =>
    el.addEventListener("click", () => {
      const sid = el.dataset.secId;
      state.invFilters.security_id = String(state.invFilters.security_id) === String(sid) ? "" : sid;
      renderInvestments();
    })
  );

  document.getElementById("form-manual-trade")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const payload = {
      account_id: Number(fd.get("account_id")),
      trade_date: fd.get("trade_date"),
      trade_type: fd.get("trade_type"),
      isin: String(fd.get("isin")).trim().toUpperCase(),
      security_name: String(fd.get("security_name")).trim(),
      quantity: Number(fd.get("quantity")),
      unit_price: Number(fd.get("unit_price")),
      fees: Number(fd.get("fees") || 0),
    };
    await api.createTrade(payload);
    toast("Opération boursière ajoutée !", "success");
    renderInvestments();
  });

  document.querySelectorAll(".btn-del-trade").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api.deleteTrade(btn.dataset.id);
      toast("Opération supprimée.", "success");
      renderInvestments();
    });
  });
}

// ------------------------------------------------------------------
// TAB 4: LOANS (ING BAUFINANZIERUNG)
// ------------------------------------------------------------------
async function renderLoans() {
  const root = document.getElementById("view-root");
  const actions = document.getElementById("topbar-actions");
  actions.innerHTML = `<button class="btn btn-secondary btn-sm" id="btn-refresh-rates-top">📈 Actualiser les taux BCE</button>`;

  const [loans, realEstate, marketRates, accounts] = await Promise.all([
    api.loans(),
    api.realEstate(),
    api.marketRates(),
    api.accounts(),
  ]);
  const checkingAccounts = accounts.filter((a) => a.account_type === "checking" || a.account_type === "savings");

  const totalReValue = realEstate.reduce((acc, r) => acc + Number(r.estimated_value || 0), 0);
  const totalLoanBalance = loans.reduce((acc, l) => acc + Number(l.computed?.current_balance || 0), 0);
  const netReEquity = totalReValue - totalLoanBalance;
  const equityPct = totalReValue > 0 ? Math.round((netReEquity / totalReValue) * 1000) / 10 : 0;

  const equityBannerHtml =
    realEstate.length || loans.length
      ? `
    <div class="kpi-grid" style="margin-bottom:20px;">
      <div class="card kpi-card">
        <div class="kpi-label">Valeur immobilière estimée</div>
        <div class="kpi-value positive">${fmtEur(totalReValue)}</div>
        <div class="kpi-sub">${realEstate.length} bien(s) enregistré(s)</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Crédits immobiliers restants</div>
        <div class="kpi-value negative">-${fmtEur(totalLoanBalance)}</div>
        <div class="kpi-sub">${loans.length} prêt(s) actif(s)</div>
      </div>
      <div class="card kpi-card">
        <div class="kpi-label">Équité immobilière nette</div>
        <div class="kpi-value ${netReEquity >= 0 ? "positive" : "negative"}">${fmtEur(netReEquity)}</div>
        <div class="kpi-sub">${totalReValue > 0 ? `${equityPct}% du bien détenu net de dette` : "Ajoute ton bien immobilier ci-dessous"}</div>
      </div>
    </div>`
      : "";

  const reListHtml = realEstate.length
    ? realEstate
        .map((re) => {
          const diff = Number(re.estimated_value || 0) - Number(re.purchase_price || 0);
          const diffPct = re.purchase_price > 0 ? ((diff / re.purchase_price) * 100).toFixed(1) : "0.0";
          return `
        <div class="account-row" style="flex-wrap:wrap;gap:10px;">
          <div>
            <div style="font-weight:700;font-size:1rem;">🏡 ${esc(re.name)}</div>
            <div class="muted" style="font-size:0.8rem;">
              Achat : <strong>${fmtEur(re.purchase_price)}</strong>${re.purchase_date ? ` (${esc(fmtDate(re.purchase_date))})` : ""}
              ${re.valuation_date ? ` • Estimé le ${esc(fmtDate(re.valuation_date))}` : ""}
              ${re.notes ? ` • ${esc(re.notes)}` : ""}
            </div>
          </div>
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <div class="num">
              <div style="font-weight:700;font-size:1.08rem;" class="positive">${fmtEur(re.estimated_value)}</div>
              ${
                Math.abs(diff) >= 0.01
                  ? `<div class="${diff >= 0 ? "positive" : "negative"}" style="font-size:0.76rem;">${diff >= 0 ? "+" : ""}${fmtEur(diff)} (${diff >= 0 ? "+" : ""}${diffPct}%)</div>`
                  : `<div class="muted" style="font-size:0.74rem;">Au prix d'achat</div>`
              }
            </div>
            <button class="btn btn-secondary btn-sm btn-edit-re" data-id="${re.id}" data-val="${re.estimated_value}" data-notes="${esc(re.notes || "")}" title="Mettre à jour l'estimation annuelle">✏️ Réévaluer</button>
            <button class="btn btn-danger btn-sm btn-del-re" data-id="${re.id}">×</button>
          </div>
        </div>`;
        })
        .join("")
    : `<div class="muted" style="font-size:0.86rem;margin-bottom:14px;">Aucun bien immobilier enregistré. Ajoute ta maison (ex. au prix d'achat net <em>Kaufpreis</em>) pour calculer ton vrai patrimoine net dans la Vue globale.</div>`;

  const loansCards = loans
    .map((loan) => {
      const c = loan.computed;
      const eventsHtml = loan.events.length
        ? loan.events
            .map(
              (ev) => `
          <div class="account-row">
            <div>
              <strong>${esc(fmtDate(ev.event_date))}</strong> — <span class="badge">${esc(ev.event_type)}</span>
              <span class="muted">${esc(ev.notes)}</span>
            </div>
            <div style="display:flex;align-items:center;gap:10px;">
              <strong>${ev.event_type === "sondertilgung" ? fmtEur(ev.amount) : ev.new_value}</strong>
              <button class="btn btn-danger btn-sm btn-del-loan-ev" data-id="${ev.id}">×</button>
            </div>
          </div>`
            )
            .join("")
        : `<div class="muted" style="font-size:0.84rem;">Aucune Sondertilgung / modification enregistrée.</div>`;

      return `
      <div class="card" style="margin-bottom:20px;">
        <div class="section-header">
          <div>
            <h2>${esc(loan.name)} <span class="muted">(${esc(loan.institution)})</span></h2>
            <div class="muted" style="font-size:0.82rem;">
              Taux ${c.current_rate}% • Mensualité ${fmtEur(c.monthly_payment)} • Début ${esc(fmtDate(loan.start_date))}
              ${loan.fixed_rate_end_date ? ` • Fin taux fixe : ${esc(fmtDate(loan.fixed_rate_end_date))}` : ""}
            </div>
          </div>
          <button class="btn btn-danger btn-sm btn-del-loan" data-id="${loan.id}">Supprimer</button>
        </div>

        <div class="kpi-grid" style="margin-top:12px;">
          <div class="step-box"><div class="kpi-label">Capital restant dû</div><div style="font-size:1.35rem;font-weight:700;" class="negative">${fmtEur(c.current_balance)}</div></div>
          <div class="step-box"><div class="kpi-label">Capital remboursé (${c.progress_pct}%)</div><div style="font-size:1.35rem;font-weight:700;" class="positive">${fmtEur(c.principal_paid_to_date)}</div></div>
          <div class="step-box"><div class="kpi-label">Intérêts payés / restants</div><div style="font-size:1.05rem;font-weight:700;">${fmtEur(c.interest_paid_to_date)} <span class="muted">/ ${fmtEur(c.remaining_interest)}</span></div></div>
          <div class="step-box"><div class="kpi-label">Fin estimée</div><div style="font-size:1.25rem;font-weight:700;">${esc(fmtDate(c.payoff_date))}</div><div class="muted" style="font-size:0.76rem;">${Math.floor(c.remaining_months / 12)} ans ${c.remaining_months % 12} mois</div></div>
        </div>

        <div class="progress-track"><div class="progress-fill" style="width:${Math.min(100, c.progress_pct)}%"></div></div>

        <div style="margin:18px 0;">
          <h3 style="margin:0 0 8px;font-size:0.95rem;">Courbe d'amortissement du capital restant dû</h3>
          ${renderAmortizationChart(c.yearly_summary, {
            startDate: loan.start_date,
            initialPrincipal: loan.initial_principal,
            payoffDate: c.payoff_date,
            fixedRateEndDate: loan.fixed_rate_end_date,
          })}
        </div>

        <div class="step-box" style="margin:18px 0;border:1px solid var(--border);">
          <div class="section-header" style="margin-bottom:10px;flex-wrap:wrap;gap:8px;">
            <div>
              <h3 style="margin:0;font-size:0.98rem;">🧮 Simulateur Sondertilgung, Mensualité & Fin de taux fixe</h3>
              <div class="muted" style="font-size:0.78rem;">Teste l'impact d'une Sondertilgung annuelle, d'un versement ponctuel, d'une hausse de mensualité ou des taux futurs à l'échéance.</div>
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              <button type="button" class="btn btn-secondary btn-sm btn-sim-preset" data-loan-id="${loan.id}" data-annual="5000">+5 000 €/an</button>
              <button type="button" class="btn btn-secondary btn-sm btn-sim-preset" data-loan-id="${loan.id}" data-annual="10000">+10 000 €/an</button>
              <button type="button" class="btn btn-secondary btn-sm btn-sim-preset" data-loan-id="${loan.id}" data-annual="max">⚡ Max contrat</button>
            </div>
          </div>
          <form class="form-loan-sim" data-loan-id="${loan.id}" style="margin-bottom:12px;">
            <div class="form-grid">
              <div class="field">
                <label>Sondertilgung annuelle (€/an)</label>
                <input type="number" step="any" min="0" name="annual_sondertilgung" value="5000" />
              </div>
              <div class="field">
                <label>Plafond annuel contrat (€/an)</label>
                <input type="number" step="any" min="0" name="max_annual_sondertilgung" value="${Math.round(loan.initial_principal * 0.05)}" title="ING autorise en général 5 % du capital initial par an (modifiable selon ton contrat)" />
              </div>
              <div class="field">
                <label>Sondertilgung ponctuelle immédiate (€)</label>
                <input type="number" step="any" min="0" name="one_time_sondertilgung" value="0" />
              </div>
              <div class="field">
                <label>Nouvelle mensualité (€/mois)</label>
                <input type="number" step="any" min="0" name="new_monthly_payment" value="${c.monthly_payment}" />
              </div>
              <div class="field">
                <label>Taux après fin taux fixe (%)</label>
                <input type="number" step="any" min="0" max="15" name="post_fixed_rate" value="${c.current_rate}" title="Simule le taux de refinancement (Anschlussfinanzierung) après ${loan.fixed_rate_end_date ? fmtDate(loan.fixed_rate_end_date) : "la période fixe"}" />
              </div>
              <div class="field" style="display:flex;align-items:flex-end;">
                <button class="btn btn-sm full-width" type="submit">🧮 Simuler l'impact</button>
              </div>
            </div>
          </form>
          <div class="loan-sim-result" id="loan-sim-result-${loan.id}">
            <div class="muted" style="font-size:0.82rem;">Calcul de la simulation en cours…</div>
          </div>
        </div>

        <div class="step-box" style="margin:18px 0;border:1px solid var(--border);">
          <div class="section-header" style="margin-bottom:10px;flex-wrap:wrap;gap:8px;">
            <div>
              <h3 style="margin:0;font-size:0.98rem;">🔗 Liaison bancaire & Détection automatique des paiements</h3>
              <div class="muted" style="font-size:0.78rem;">Retrouve automatiquement mensualités (Zinsen/Tilgung), hausses de mensualité et Sondertilgungen depuis tes comptes bancaires.</div>
            </div>
          </div>
          <form class="form-loan-link" data-loan-id="${loan.id}" style="margin-bottom:10px;">
            <div class="form-grid">
              <div class="field">
                <label>Compte bancaire source</label>
                <select name="linked_checking_account_id">
                  <option value="">Tous les comptes courants (${checkingAccounts.length})</option>
                  ${checkingAccounts
                    .map(
                      (a) =>
                        `<option value="${a.id}" ${Number(loan.linked_checking_account_id) === Number(a.id) ? "selected" : ""}>${esc(a.name)} (${esc(a.institution)})</option>`
                    )
                    .join("")}
                </select>
              </div>
              <div class="field">
                <label>IBAN du compte crédit (destinataire)</label>
                <input name="loan_iban" value="${esc(loan.loan_iban || "")}" placeholder="DE..." />
              </div>
              <div class="field">
                <label>N° de contrat / Mot-clé (ex. n° Darlehen)</label>
                <input name="match_keyword" value="${esc(loan.match_keyword || "ING")}" placeholder="ING ou n° contrat 10 chiffres" />
              </div>
              <div class="field" style="display:flex;align-items:flex-end;gap:6px;">
                <button class="btn btn-sm full-width" type="submit">🔄 Enregistrer & Détecter</button>
              </div>
            </div>
          </form>
          <div class="loan-detect-result" id="loan-detect-result-${loan.id}">
            <div class="muted" style="font-size:0.82rem;">Clique sur <strong>🔄 Enregistrer & Détecter</strong> pour rapprocher tes transactions bancaires réelles.</div>
          </div>
        </div>

        <div>
          <h3 style="margin:0 0 8px;font-size:0.95rem;">Événements enregistrés dans l'échéancier</h3>
          ${eventsHtml}
          <details style="margin-top:10px;">
            <summary style="cursor:pointer;font-size:0.78rem;color:var(--text-muted);">⚙️ Ajout manuel (cas exceptionnel : changement de taux, compte non connecté…)</summary>
            <form class="form-loan-event step-box" data-loan-id="${loan.id}" style="margin-top:8px;margin-bottom:0;">
              <div class="form-grid">
                <div class="field"><label>Date</label><input type="date" name="event_date" value="${new Date().toISOString().slice(0, 10)}" required /></div>
                <div class="field"><label>Type</label>
                  <select name="event_type">
                    <option value="sondertilgung">Sondertilgung (€)</option>
                    <option value="payment_change">Nouvelle mensualité (€)</option>
                    <option value="rate_change">Nouveau taux (%)</option>
                  </select>
                </div>
                <div class="field"><label>Montant / Valeur</label><input type="number" step="any" name="value" placeholder="5000" required /></div>
                <div class="field"><label>Note</label><input name="notes" placeholder="Sondertilgung / nouveau taux" /></div>
              </div>
              <button class="btn btn-sm" type="submit">Enregistrer</button>
            </form>
          </details>
        </div>
      </div>`;
    })
    .join("");

  root.innerHTML = `
    ${equityBannerHtml}

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header"><h2>🏡 Biens immobiliers (Actifs)</h2></div>
      ${reListHtml}
      <form id="form-new-re" class="step-box" style="margin-top:14px;margin-bottom:0;">
        <div class="step-title">+ Ajouter un bien immobilier</div>
        <div class="form-grid">
          <div class="field"><label>Nom du bien</label><input name="name" value="Maison principale" required /></div>
          <div class="field"><label>Prix d'achat net (Kaufpreis €)</label><input type="number" step="any" name="purchase_price" placeholder="550000" required /></div>
          <div class="field"><label>Estimation actuelle (€)</label><input type="number" step="any" name="estimated_value" placeholder="550000" required /></div>
          <div class="field"><label>Date d'achat</label><input type="date" name="purchase_date" /></div>
          <div class="field"><label>Note / Source</label><input name="notes" placeholder="Prix d'achat net (hors frais de notaire)" /></div>
        </div>
        <button class="btn btn-sm" type="submit">+ Enregistrer le bien immobilier</button>
      </form>
    </div>

    ${loansCards}

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header" style="flex-wrap:wrap;gap:8px;">
        <div>
          <h2>📈 Observatoire des taux immobiliers Allemagne (BCE) & Aide à la décision</h2>
          <div class="muted" style="font-size:0.8rem;">
            Source officielle : Banque Centrale Européenne (crédit immo 5–10 ans DE, Bund 10 ans, taux directeur BCE)
            ${marketRates.updated_at ? ` • Mis à jour le ${esc(fmtDateTime(marketRates.updated_at))}` : ""}
          </div>
        </div>
        <button class="btn btn-secondary btn-sm" id="btn-refresh-rates">↻ Actualiser les taux BCE</button>
      </div>
      <div id="market-rates-advice" style="margin-bottom:14px;"></div>
      <div id="market-rates-chart-wrap">
        ${renderMarketRatesChart(
          marketRates,
          loans.length ? loans[0].computed.current_rate : null,
          loans.length ? loans[0].fixed_rate_end_date : null
        )}
      </div>
    </div>

    <div class="card">
      <div class="section-header"><h2>Ajouter un crédit immobilier (ex. ING Baufinanzierung)</h2></div>
      <form id="form-new-loan">
        <div class="form-grid">
          <div class="field"><label>Nom du prêt</label><input name="name" value="ING Baufinanzierung" required /></div>
          <div class="field"><label>Banque</label><input name="institution" value="ING" required /></div>
          <div class="field"><label>Capital initial (€)</label><input type="number" step="0.01" name="initial_principal" placeholder="300000" required /></div>
          <div class="field"><label>Taux annuel Sollzins (%)</label><input type="number" step="0.001" name="annual_interest_rate" placeholder="3.45" required /></div>
          <div class="field"><label>Mensualité Rate (€)</label><input type="number" step="0.01" name="monthly_payment" placeholder="1350" required /></div>
          <div class="field"><label>Date de début</label><input type="date" name="start_date" required /></div>
          <div class="field"><label>Fin taux fixe (Sollzinsbindung)</label><input type="date" name="fixed_rate_end_date" /></div>
          <div class="field"><label>IBAN du crédit (optionnel)</label><input name="loan_iban" placeholder="DE..." /></div>
          <div class="field"><label>N° contrat / Mot-clé</label><input name="match_keyword" value="ING" placeholder="ING ou n° contrat" /></div>
        </div>
        <button class="btn" type="submit">+ Créer le suivi de crédit</button>
      </form>
    </div>
  `;

  document.getElementById("form-new-re")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api.createRealEstate({
      name: fd.get("name"),
      purchase_price: Number(fd.get("purchase_price")),
      estimated_value: Number(fd.get("estimated_value")),
      purchase_date: fd.get("purchase_date") || null,
      notes: fd.get("notes") || "",
    });
    toast("Bien immobilier ajouté au patrimoine !", "success");
    renderLoans();
  });

  document.querySelectorAll(".btn-edit-re").forEach((b) =>
    b.addEventListener("click", async () => {
      const nextVal = window.prompt("Nouvelle estimation actuelle (€) :", b.dataset.val || "");
      if (nextVal === null) return;
      const num = Number(String(nextVal).replace(/\s+/g, "").replace(",", "."));
      if (Number.isNaN(num) || num < 0) {
        toast("Montant invalide.", "error");
        return;
      }
      const nextNotes = window.prompt("Note / source d'estimation (optionnel) :", b.dataset.notes || "");
      await api.updateRealEstate(b.dataset.id, {
        estimated_value: num,
        notes: nextNotes !== null ? nextNotes : b.dataset.notes,
      });
      toast("Estimation immobilière mise à jour !", "success");
      renderLoans();
    })
  );

  document.querySelectorAll(".btn-del-re").forEach((b) =>
    b.addEventListener("click", async () => {
      if (!window.confirm("Supprimer ce bien immobilier ?")) return;
      await api.deleteRealEstate(b.dataset.id);
      toast("Bien immobilier supprimé.", "success");
      renderLoans();
    })
  );

  document.getElementById("form-new-loan")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api.createLoan({
      name: fd.get("name"),
      institution: fd.get("institution"),
      initial_principal: Number(fd.get("initial_principal")),
      annual_interest_rate: Number(fd.get("annual_interest_rate")),
      monthly_payment: Number(fd.get("monthly_payment")),
      start_date: fd.get("start_date"),
      fixed_rate_end_date: fd.get("fixed_rate_end_date") || null,
      loan_iban: fd.get("loan_iban") || "",
      match_keyword: fd.get("match_keyword") || "ING",
    });
    toast("Crédit immobilier créé et calculé !", "success");
    renderLoans();
  });

  document.querySelectorAll(".form-loan-event").forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const etype = fd.get("event_type");
      const val = Number(fd.get("value"));
      await api.addLoanEvent(form.dataset.loanId, {
        event_date: fd.get("event_date"),
        event_type: etype,
        amount: etype === "sondertilgung" ? val : 0,
        new_value: etype !== "sondertilgung" ? val : null,
        notes: fd.get("notes") || "",
      });
      toast("Événement ajouté à l'échéancier !", "success");
      renderLoans();
    });
  });

  document.querySelectorAll(".btn-del-loan").forEach((b) =>
    b.addEventListener("click", async () => {
      await api.deleteLoan(b.dataset.id);
      toast("Crédit supprimé.", "success");
      renderLoans();
    })
  );
  document.querySelectorAll(".btn-del-loan-ev").forEach((b) =>
    b.addEventListener("click", async () => {
      await api.deleteLoanEvent(b.dataset.id);
      toast("Événement supprimé.", "success");
      renderLoans();
    })
  );

  // Render ECB market rates decision insight banner
  const renderRatesAdvice = (ratesObj) => {
    const box = document.getElementById("market-rates-advice");
    if (!box) return;
    const primaryLoan = loans.length ? loans[0] : null;
    const deMort = (ratesObj?.series || []).find((s) => s.key === "de_mortgage_5_10y");
    const bund10 = (ratesObj?.series || []).find((s) => s.key === "de_bund_10y");
    if (!primaryLoan) {
      box.innerHTML = `<div class="muted" style="font-size:0.84rem;">Ajoute ton crédit immobilier pour comparer automatiquement ton taux garanti avec le marché allemand.</div>`;
      return;
    }
    const myRate = Number(primaryLoan.computed.current_rate || primaryLoan.annual_interest_rate);
    const equivGross = (myRate / (1 - 0.26375)).toFixed(2);
    const mktRate = deMort?.latest != null ? Number(deMort.latest) : null;
    const feDate = primaryLoan.fixed_rate_end_date ? fmtDate(primaryLoan.fixed_rate_end_date) : null;

    let marketVerdict = "";
    if (mktRate !== null) {
      const spread = mktRate - myRate;
      if (spread >= 0.15) {
        marketVerdict = `
          <div style="margin-bottom:6px;">
            <span class="badge badge-savings">✅ Ton taux (${myRate.toFixed(2)} %) est ${spread.toFixed(2)} pt sous le marché (${mktRate.toFixed(2)} %)</span>
            ${bund10?.latest != null ? `<span class="badge" style="margin-left:6px;">Bund 10 ans : ${Number(bund10.latest).toFixed(2)} % (${bund10.delta_6m >= 0 ? "+" : ""}${bund10.delta_6m} pt / 6m)</span>` : ""}
          </div>
          <div style="font-size:0.84rem;line-height:1.45;">
            <strong>Arbitrage actuel :</strong> Ton crédit à <strong>${myRate.toFixed(2)} %</strong>${feDate ? ` (garanti jusqu'au <strong>${feDate}</strong>)` : ""} est plus avantageux que les prêts neufs actuels (${mktRate.toFixed(2)} %).
            <ul style="margin:6px 0 0 18px;padding:0;">
              <li><strong>vs Livret / Tagesgeld / Festgeld :</strong> chaque € en Sondertilgung rapporte <strong>${myRate.toFixed(2)} % net garanti</strong>, soit l'équivalent d'un placement à <strong>${equivGross} % brut</strong> avant <em>Abgeltungssteuer</em> (26,375 %). Donc la Sondertilgung bat tout livret sous ${equivGross} % !</li>
              <li><strong>vs ETF World long terme :</strong> un ETF actions (historiquement ~6–7 % brut, ~5–5,7 % net après impôt) peut rapporter plus sur 9–10 ans mais avec volatilité ; la Sondertilgung sécurise ton <em>Restschuld</em> face au risque de taux élevé en ${primaryLoan.fixed_rate_end_date ? primaryLoan.fixed_rate_end_date.slice(0, 4) : "fin de taux fixe"}.</li>
              <li><strong>Stratégie équilibrée :</strong> utilise le simulateur ci-dessus avec un <em>Taux après fin taux fixe</em> à <strong>${mktRate.toFixed(2)} %</strong> (ou <strong>${(mktRate + 0.5).toFixed(2)} %</strong>) pour mesurer l'économie réelle d'une Sondertilgung annuelle.</li>
            </ul>
          </div>`;
      } else if (spread <= -0.15) {
        marketVerdict = `
          <div style="margin-bottom:6px;">
            <span class="badge badge-loan">⚠️ Marché (${mktRate.toFixed(2)} %) inférieur à ton taux (${myRate.toFixed(2)} %)</span>
          </div>
          <div style="font-size:0.84rem;line-height:1.45;">
            Les taux actuels sont passés <strong>${Math.abs(spread).toFixed(2)} pt sous ton taux</strong> : maximiser la Sondertilgung (rendement garanti <strong>${myRate.toFixed(2)} % net = ${equivGross} % brut</strong>) est très attractif, et pense au droit légal allemand <strong>§ 489 BGB</strong> (résiliation sans pénalité 10 ans après déblocage complet).
          </div>`;
      } else {
        marketVerdict = `
          <div style="font-size:0.84rem;line-height:1.45;">
            <span class="badge">⚖️ Ton taux (${myRate.toFixed(2)} %) est aligné avec le marché (${mktRate.toFixed(2)} %)</span> — Chaque € en Sondertilgung rapporte <strong>${myRate.toFixed(2)} % net garanti</strong> (équivalent <strong>${equivGross} % brut</strong> avant <em>Abgeltungssteuer</em>).
          </div>`;
      }
    } else {
      marketVerdict = `<div class="muted" style="font-size:0.84rem;">Rendement garanti d'une Sondertilgung sur ton prêt : <strong>${myRate.toFixed(2)} % net</strong> (équivalent <strong>${equivGross} % brut</strong> avant <em>Abgeltungssteuer</em>). Clique sur <strong>Actualiser les taux BCE</strong> pour comparer au marché allemand.</div>`;
    }
    box.innerHTML = `<div class="step-box" style="margin-bottom:0;">${marketVerdict}</div>`;
  };
  renderRatesAdvice(marketRates);

  const doRefreshRates = async (btn) => {
    if (btn) {
      btn.disabled = true;
      btn.textContent = "⏳ Chargement BCE…";
    }
    try {
      const fresh = await api.refreshMarketRates();
      const wrap = document.getElementById("market-rates-chart-wrap");
      if (wrap) {
        wrap.innerHTML = renderMarketRatesChart(
          fresh,
          loans.length ? loans[0].computed.current_rate : null,
          loans.length ? loans[0].fixed_rate_end_date : null
        );
      }
      renderRatesAdvice(fresh);
      toast(`Taux BCE mis à jour (${fresh.updated_series_count || 0}/3 séries).`, "success");
    } catch (err) {
      toast(`Erreur BCE : ${err.message}`, "error");
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "↻ Actualiser les taux BCE";
      }
    }
  };
  document.getElementById("btn-refresh-rates")?.addEventListener("click", (e) => doRefreshRates(e.target));
  document.getElementById("btn-refresh-rates-top")?.addEventListener("click", (e) => doRefreshRates(e.target));

  // Auto-fetch ECB rates once if cache is completely empty (non-blocking)
  if (!marketRates?.series?.length) {
    doRefreshRates(document.getElementById("btn-refresh-rates"));
  }

  // Interactive per-loan Sondertilgung simulator runner
  const runLoanSim = async (form) => {
    const loanId = form.dataset.loanId;
    const out = document.getElementById(`loan-sim-result-${loanId}`);
    if (!out) return;
    const fd = new FormData(form);
    const maxCap = Number(fd.get("max_annual_sondertilgung") || 0);
    const payload = {
      annual_sondertilgung: Number(fd.get("annual_sondertilgung") || 0),
      annual_sondertilgung_month: 6,
      max_annual_sondertilgung: maxCap > 0 ? maxCap : null,
      one_time_sondertilgung: Number(fd.get("one_time_sondertilgung") || 0),
      new_monthly_payment: Number(fd.get("new_monthly_payment") || 0) || null,
      post_fixed_rate: fd.get("post_fixed_rate") !== "" ? Number(fd.get("post_fixed_rate")) : null,
    };
    try {
      const sim = await api.simulateLoan(loanId, payload);
      const cmp = sim.comparison;
      const base = sim.baseline;
      const res = sim.simulated;
      const yrsSaved = Math.floor(cmp.months_saved / 12);
      const mosSaved = cmp.months_saved % 12;
      const savedTimeTxt = cmp.months_saved > 0 ? `-${yrsSaved > 0 ? `${yrsSaved} an${yrsSaved > 1 ? "s" : ""} ` : ""}${mosSaved} mois` : "Identique";

      const fixedBox =
        base.balance_at_fixed_end !== null && res.balance_at_fixed_end !== null
          ? `<div class="step-box">
              <div class="kpi-label">Restschuld fin taux fixe (${esc(fmtDate(sim.fixed_rate_end_date))})</div>
              <div style="font-size:1.15rem;font-weight:700;" class="positive">${fmtEur(res.balance_at_fixed_end)}</div>
              <div class="muted" style="font-size:0.75rem;">vs ${fmtEur(base.balance_at_fixed_end)} (${cmp.fixed_end_balance_diff > 0 ? `-${fmtEur(cmp.fixed_end_balance_diff)}` : "0 €"})</div>
            </div>`
          : "";

      const refiNote =
        Math.abs(cmp.refinance_rate_impact_eur || 0) >= 1
          ? `<div class="muted" style="font-size:0.8rem;margin-bottom:8px;">
              📌 <strong>Impact taux après fin taux fixe (${sim.params.post_fixed_rate}%) :</strong> sans Sondertilgung, un taux à ${sim.params.post_fixed_rate}% changerait ton coût total de
              <strong class="${cmp.refinance_rate_impact_eur > 0 ? "negative" : "positive"}">${cmp.refinance_rate_impact_eur > 0 ? "+" : ""}${fmtEur(cmp.refinance_rate_impact_eur)}</strong>.
            </div>`
          : "";

      const capWarn = sim.params.was_capped
        ? `<div class="badge badge-loan" style="margin-bottom:8px;">Plafonné au max contrat (${fmtEur(sim.params.max_annual_sondertilgung)}/an)</div>`
        : "";

      out.innerHTML = `
        ${capWarn}
        ${refiNote}
        <div class="kpi-grid" style="margin-bottom:12px;">
          <div class="step-box">
            <div class="kpi-label">Intérêts économisés</div>
            <div style="font-size:1.25rem;font-weight:700;" class="positive">${cmp.interest_saved > 0 ? "+" : ""}${fmtEur(cmp.interest_saved)}</div>
            <div class="muted" style="font-size:0.75rem;">Coût total : ${fmtEur(res.total_interest)} vs ${fmtEur(base.total_interest)}</div>
          </div>
          <div class="step-box">
            <div class="kpi-label">Durée gagnée</div>
            <div style="font-size:1.25rem;font-weight:700;" class="positive">${savedTimeTxt}</div>
            <div class="muted" style="font-size:0.75rem;">Fin simulée : <strong>${esc(fmtDate(res.payoff_date))}</strong> (vs ${esc(fmtDate(base.payoff_date))})</div>
          </div>
          ${fixedBox}
          <div class="step-box">
            <div class="kpi-label">Sondertilgungen simulées</div>
            <div style="font-size:1.15rem;font-weight:700;">${fmtEur(cmp.extra_sondertilgung_total)}</div>
            <div class="muted" style="font-size:0.75rem;">1 € versé économise <strong>${cmp.interest_saved_per_euro.toFixed(2)} €</strong> d'intérêts • ≈ ${cmp.equivalent_gross_savings_pct}% brut garanti</div>
          </div>
        </div>
        ${renderLoanComparisonChart(sim)}
      `;
    } catch (err) {
      out.innerHTML = `<div class="negative">${esc(err.message)}</div>`;
    }
  };

  document.querySelectorAll(".form-loan-sim").forEach((form) => {
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      runLoanSim(form);
    });
    // Run initial preview automatically (+5 000 €/an) so user sees instant value
    runLoanSim(form);
  });

  document.querySelectorAll(".btn-sim-preset").forEach((btn) =>
    btn.addEventListener("click", () => {
      const form = document.querySelector(`.form-loan-sim[data-loan-id="${btn.dataset.loanId}"]`);
      if (!form) return;
      const annualInput = form.querySelector('input[name="annual_sondertilgung"]');
      const maxInput = form.querySelector('input[name="max_annual_sondertilgung"]');
      if (btn.dataset.annual === "max") {
        annualInput.value = maxInput?.value || "21000";
      } else {
        annualInput.value = btn.dataset.annual;
      }
      runLoanSim(form);
    })
  );

  // Loan bank transaction detection & reconciliation runner
  const runLoanDetect = async (loanId) => {
    const out = document.getElementById(`loan-detect-result-${loanId}`);
    if (!out) return;
    out.innerHTML = `<div class="muted" style="font-size:0.82rem;">Analyse des transactions bancaires en cours…</div>`;
    try {
      const data = await api.detectLoanTransactions(loanId);
      const rec = data.reconciliation;
      const txs = data.matched_transactions || [];
      const props = data.proposed_events || [];

      if (!txs.length) {
        out.innerHTML = `<div class="muted" style="font-size:0.83rem;">Aucune transaction bancaire trouvée avec ces critères. Renseigne l'IBAN du crédit ou le numéro de contrat (ex. les 10 chiffres figurant dans tes libellés ING) puis clique sur <strong>🔄 Enregistrer & Détecter</strong>.</div>`;
        return;
      }

      const diff = rec.diff_eur;
      const diffBadge =
        diff === null
          ? `<span class="badge">Ventilation Zinsen/Tilgung partielle</span>`
          : Math.abs(diff) < 0.05
          ? `<span class="badge badge-savings">✅ Exact au centime près (écart 0,00 €)</span>`
          : `<span class="badge badge-loan">Écart banque vs échéancier : ${diff > 0 ? "+" : ""}${fmtEur(diff)}</span>`;

      const discoveredTxt = data.discovered_contracts?.length
        ? `<span class="badge" style="margin-left:6px;">Contrat(s) détecté(s) : ${esc(data.discovered_contracts.join(", "))}</span>`
        : "";

      const kindLabel = (k) =>
        ({
          installment: `<span class="badge">Mensualité</span>`,
          sondertilgung: `<span class="badge badge-savings">⚡ Sondertilgung</span>`,
          interest_only: `<span class="badge badge-loan">Intérêts intercalaires</span>`,
        }[k] || k);

      const propsHtml = props.length
        ? `
        <div class="step-box" style="margin:10px 0;border-color:rgba(16,185,129,0.45);">
          <div class="section-header" style="margin-bottom:8px;flex-wrap:wrap;gap:8px;">
            <strong style="font-size:0.86rem;">✨ ${props.length} événement(s) détecté(s) non encore dans l'échéancier</strong>
            <button type="button" class="btn btn-sm btn-apply-loan-detected" data-loan-id="${loanId}">✅ Tout ajouter à l'échéancier</button>
          </div>
          ${props
            .map(
              (p) => `
            <div class="account-row" style="padding:5px 0;">
              <div>
                <strong>${esc(fmtDate(p.event_date))}</strong> —
                <span class="badge ${p.event_type === "sondertilgung" ? "badge-savings" : ""}">${p.event_type === "sondertilgung" ? "Sondertilgung" : "Nouvelle mensualité"}</span>
                <span class="muted" style="font-size:0.8rem;">${esc(p.notes)}</span>
              </div>
              <strong>${fmtEur(p.event_type === "sondertilgung" ? p.amount : p.new_value)}</strong>
            </div>`
            )
            .join("")}
        </div>`
        : `<div class="muted" style="font-size:0.8rem;margin:8px 0;">✓ Tous les changements de mensualité et Sondertilgungen détectés sont déjà enregistrés dans l'échéancier.</div>`;

      out.innerHTML = `
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:10px;">
          ${diffBadge}
          ${discoveredTxt}
        </div>
        <div class="kpi-grid" style="margin-bottom:10px;">
          <div class="step-box">
            <div class="kpi-label">Restschuld réel (relevés banque)</div>
            <div style="font-size:1.18rem;font-weight:700;" class="negative">${rec.real_remaining_balance !== null ? fmtEur(rec.real_remaining_balance) : "—"}</div>
            <div class="muted" style="font-size:0.74rem;">vs échéancier : ${fmtEur(rec.computed_remaining_balance)}</div>
          </div>
          <div class="step-box">
            <div class="kpi-label">Capital réellement remboursé</div>
            <div style="font-size:1.15rem;font-weight:700;" class="positive">${rec.real_principal_paid !== null ? fmtEur(rec.real_principal_paid) : "—"}</div>
            <div class="muted" style="font-size:0.74rem;">Tilgung ${rec.real_tilgung_paid !== null ? fmtEur(rec.real_tilgung_paid) : "—"} + ST ${fmtEur(rec.real_sondertilgung_paid)}</div>
          </div>
          <div class="step-box">
            <div class="kpi-label">Intérêts réels payés (Zinsen)</div>
            <div style="font-size:1.15rem;font-weight:700;">${fmtEur(rec.real_interest_paid)}</div>
            <div class="muted" style="font-size:0.74rem;">${rec.installments_count} mensualité(s), ${rec.sondertilgungen_count} ST, ${rec.interest_only_count} intercalaire(s)</div>
          </div>
        </div>
        ${propsHtml}
        <details>
          <summary style="cursor:pointer;font-size:0.82rem;font-weight:600;color:var(--text-muted);">
            📋 Voir les ${txs.length} transactions bancaires rapprochées
          </summary>
          <div class="table-wrap" style="max-height:260px;overflow-y:auto;margin-top:8px;">
            <table style="font-size:0.8rem;">
              <thead>
                <tr><th>Date</th><th>Type</th><th>Compte</th><th class="num">Montant</th><th class="num">Zinsen</th><th class="num">Tilgung</th></tr>
              </thead>
              <tbody>
                ${txs
                  .slice()
                  .reverse()
                  .map(
                    (t) => `
                  <tr class="tx-clickable-row loan-det-tx-row" data-tx-id="${t.tx_id}" title="Cliquer pour voir le détail de la transaction">
                    <td style="white-space:nowrap;">${esc(fmtDate(t.booking_date))}</td>
                    <td>${kindLabel(t.kind)}</td>
                    <td>${esc(t.account_name)}</td>
                    <td class="num" style="font-weight:600;">${fmtEur(t.amount)}</td>
                    <td class="num muted">${t.interest !== null ? fmtEur(t.interest) : "—"}</td>
                    <td class="num positive">${t.principal !== null ? fmtEur(t.principal) : "—"}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        </details>
      `;

      out.querySelector(".btn-apply-loan-detected")?.addEventListener("click", async () => {
        const toSend = props.map((p) => ({
          event_date: p.event_date,
          event_type: p.event_type,
          amount: p.amount || 0,
          new_value: p.new_value ?? null,
          notes: p.notes || "",
        }));
        const res = await api.applyLoanDetectedEvents(loanId, toSend);
        toast(`${res.added} événement(s) ajouté(s) à l'échéancier !`, "success");
        renderLoans();
      });

      out.querySelectorAll(".loan-det-tx-row").forEach((tr) =>
        tr.addEventListener("click", () => openTransactionModal(Number(tr.dataset.txId)))
      );
    } catch (err) {
      out.innerHTML = `<div class="negative">${esc(err.message)}</div>`;
    }
  };

  document.querySelectorAll(".form-loan-link").forEach((form) => {
    const loanId = form.dataset.loanId;
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const accVal = fd.get("linked_checking_account_id");
      await api.patchLoan(loanId, {
        linked_checking_account_id: accVal ? Number(accVal) : null,
        loan_iban: fd.get("loan_iban") || "",
        match_keyword: fd.get("match_keyword") || "",
      });
      toast("Liaison bancaire enregistrée — analyse en cours…", "success");
      runLoanDetect(loanId);
    });
    // Auto-run detection immediately on load so user sees real vs computed right away!
    runLoanDetect(loanId);
  });
}

// ------------------------------------------------------------------
// TAB 5: SYNC, IMPORTS & RULES
// ------------------------------------------------------------------
async function renderSync() {
  const root = document.getElementById("view-root");
  const actions = document.getElementById("topbar-actions");
  actions.innerHTML = "";

  const [ebStatus, ebConns, accounts, categories, rules, syncRuns, aiStatus] = await Promise.all([
    api.ebStatus(),
    api.ebConnections(),
    api.accounts(),
    api.categories(),
    api.rules(),
    api.syncRuns(),
    api.aiStatus(),
  ]);

  const checkAccounts = accounts.filter((a) => a.account_type === "checking" || a.account_type === "savings");
  const invAccounts = accounts.filter((a) => a.account_type === "investment");
  const checkAccOpts = checkAccounts
    .map((a) => `<option value="${a.id}">${esc(a.name)}</option>`)
    .join("");
  const invAccOpts = invAccounts
    .map((a) => `<option value="${a.id}">${esc(a.name)}</option>`)
    .join("");
  const catOpts = categories.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  const aiYearOpts = (aiStatus.available_years || [])
    .map((y) => `<option value="${esc(y.period)}">Année ${esc(y.period)} (${y.count} op.)</option>`)
    .join("");
  const aiMonthOpts = (aiStatus.available_months || [])
    .map((m) => `<option value="${esc(m.period)}">Mois ${esc(fmtMonth(m.period))} (${m.count} op.)</option>`)
    .join("");

  const connsHtml = ebConns.length
    ? ebConns
        .map(
          (c) => `
      <div class="account-row">
        <div>
          <strong>${esc(c.aspsp_name)}</strong> (${esc(c.aspsp_country)})
          <span class="badge">${esc(c.status)}</span>
          <div class="muted" style="font-size:0.78rem;">Valide jusqu'au : ${esc(fmtDate(c.valid_until))}</div>
        </div>
      </div>`
        )
        .join("")
    : `<div class="muted" style="font-size:0.85rem;">Aucune banque Enable Banking connectée pour l'instant.</div>`;

  root.innerHTML = `
    <div class="card" style="margin-bottom:20px;">
      <div class="section-header">
        <h2>1. Synchronisation automatique DKB — Enable Banking (API DSP2 gratuite)</h2>
        <span class="badge ${ebStatus.configured ? "badge-investment" : "badge-loan"}">
          ${ebStatus.configured ? "✓ Clé & App ID configurés" : "Non configuré"}
        </span>
      </div>

      <div class="grid-2" style="margin-bottom:0;">
        <div class="step-box">
          <div class="step-title">Étape A — Identifiants de ton app Enable Banking</div>
          <form id="form-eb-config">
            <div class="field" style="margin-bottom:8px;">
              <label>Application ID (UUID dans le Control Panel Enable Banking)</label>
              <input name="app_id" value="${esc(ebStatus.app_id)}" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" />
            </div>
            <div class="field" style="margin-bottom:10px;">
              <label>Redirect URL (doit correspondre à celle déclarée dans Enable Banking, en https://)</label>
              <input name="redirect_url" value="${esc(ebStatus.redirect_url)}" />
            </div>
            <button class="btn btn-sm" type="submit">Enregistrer App ID & URL</button>
          </form>

          <hr style="border:0;border-top:1px solid var(--border);margin:14px 0;" />

          <form id="form-eb-key">
            <div class="field" style="margin-bottom:8px;">
              <label>Clé privée RSA (.pem) — stockée uniquement localement (${ebStatus.has_private_key ? "✓ présente" : "absente"})</label>
              <input type="file" name="file" accept=".pem,.key" required />
            </div>
            <button class="btn btn-secondary btn-sm" type="submit">Importer la clé .pem</button>
          </form>
        </div>

        <div class="step-box">
          <div class="step-title">Étape B — Connecter tes 2 comptes DKB (zéro port ouvert requis)</div>
          <div class="form-grid" style="margin-bottom:8px;">
            <div class="field"><label>Pays</label><input id="eb-country" value="DE" /></div>
            <div class="field"><label>Rechercher banque</label><input id="eb-search" value="DKB" /></div>
          </div>
          <div style="display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap;">
            <button class="btn btn-secondary btn-sm" id="btn-eb-find">🔎 Chercher banque</button>
            <button class="btn btn-sm" id="btn-eb-sync-now">↻ Synchroniser maintenant</button>
          </div>
          <div id="eb-aspsp-results" style="margin-bottom:10px;"></div>
          <div id="eb-auth-link-box" class="hidden" style="margin-bottom:10px;"></div>

          <form id="form-eb-complete">
            <div class="field" style="margin-bottom:8px;">
              <label>Après validation dans la DKB-App, colle ici l'URL de retour (contenant <code>?code=...</code>) ou juste le code</label>
              <input name="code_or_url" placeholder="https://localhost:8099/api/enablebanking/callback?code=..." required />
            </div>
            <button class="btn btn-success btn-sm" type="submit">✓ Finaliser la connexion & synchroniser</button>
          </form>
        </div>
      </div>

      <div style="margin-top:12px;">
        <h3 style="font-size:0.9rem;margin:0 0 6px;">Connexions actives</h3>
        ${connsHtml}
      </div>
    </div>

    <div class="grid-3">
      <div class="card">
        <div class="section-header"><h3>2. Import ING Direkt-Depot (CSV / PDF)</h3></div>
        <p class="muted" style="font-size:0.82rem;margin-top:0;">
          Importe ton export <strong>CSV <code>Depotübersicht</code></strong> (recommandé : 1 clic, met à jour toutes tes positions ETF + PRU + cours) ou tes relevés PDF (<em>Wertpapierabrechnung / Ertragsabrechnung</em>).
        </p>
        ${
          invAccounts.length
            ? `<form id="form-ing-pdf">
          <div class="field" style="margin-bottom:8px;">
            <label>Compte ING Depot (CSV : routage auto via Depotnummer)</label>
            <select name="account_id">
              <option value="">✨ Auto par Depotnummer (recommandé pour CSV ING)</option>
              ${invAccOpts}
            </select>
          </div>
          <div class="dropzone"><input type="file" name="files" accept=".csv,.pdf" multiple required /></div>
          <button class="btn btn-sm full-width" type="submit">📥 Importer CSV / PDF ING</button>
        </form>`
            : `<div class="muted" style="font-size:0.83rem;">Crée d'abord ton compte <strong>ING Direkt-Depot</strong> (type Bourse) ci-dessous.</div>`
        }
      </div>

      <div class="card">
        <div class="section-header"><h3>3. Import CSV Société Générale CTO</h3></div>
        <p class="muted" style="font-size:0.82rem;margin-top:0;">
          Importe ton export CSV d'opérations ou de positions SG CTO (détection auto ISIN, quantité, PRU, cours).
        </p>
        ${
          invAccounts.length
            ? `<form id="form-sg-csv">
          <div class="field" style="margin-bottom:8px;"><label>Compte SG CTO</label><select name="account_id">${invAccOpts}</select></div>
          <div class="dropzone"><input type="file" name="file" accept=".csv,.txt" required /></div>
          <button class="btn btn-sm full-width" type="submit">📊 Importer CSV SG CTO</button>
        </form>`
            : `<div class="muted" style="font-size:0.83rem;">Crée d'abord ton compte <strong>Société Générale CTO</strong> (type Bourse) ci-dessous.</div>`
        }
      </div>

      <div class="card">
        <div class="section-header"><h3>4. Historique Finanzguru (.xlsx) / DKB (.csv)</h3></div>
        <p class="muted" style="font-size:0.82rem;margin-top:0;">
          Importe directement ton export Excel <strong>Finanzguru (.xlsx)</strong> (routage auto par IBAN + catégories + anti-doublon Enable Banking) ou un CSV DKB.
        </p>
        <form id="form-bank-history">
          <div class="field" style="margin-bottom:8px;">
            <label>Compte cible (pour .xlsx Finanzguru : auto par IBAN par défaut)</label>
            <select name="account_id">
              <option value="">✨ Auto par IBAN (recommandé pour Finanzguru .xlsx)</option>
              ${checkAccOpts}
            </select>
          </div>
          <label style="display:flex;align-items:center;gap:7px;font-size:0.78rem;color:var(--text-muted);margin-bottom:8px;cursor:pointer;">
            <input type="checkbox" name="auto_create_accounts" ${checkAccounts.length ? "" : "checked"} style="width:auto;" />
            Créer aussi les comptes inconnus (décocher pour importer uniquement dans tes comptes DKB existants)
          </label>
          <div class="dropzone"><input type="file" name="file" accept=".xlsx,.csv" required /></div>
          <button class="btn btn-sm full-width" type="submit">📥 Importer Finanzguru (.xlsx) / CSV</button>
        </form>
      </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header">
        <h3>5. Enrichissement & Catégorisation Amazon (.csv)</h3>
        <button class="btn btn-secondary btn-sm" id="btn-amazon-reconcile">↻ Re-rapprocher avec DKB / PayPal</button>
      </div>
      <p class="muted" style="font-size:0.83rem;margin-top:0;">
        Importe ton export CSV Amazon (<strong>RGPD officiel</strong> <code>Retail.OrderHistory.1.csv</code> ou extension <strong>Amazon Order History Reporter</strong>).
        HAFinance associe automatiquement les achats Amazon aux débits DKB / PayPal (par n° de commande ou montant ± date), remplace le libellé générique par le <strong>nom des articles</strong> et catégorise automatiquement.
      </p>
      <form id="form-amazon-csv" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
        <input type="file" name="file" accept=".csv,.txt" required style="flex:1 1 260px;" />
        <button class="btn btn-sm" type="submit">📦 Importer & Rapprocher Amazon CSV</button>
      </form>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header">
        <h3>6. Catégorisation IA — Gemini anonymisé</h3>
        <span class="badge ${aiStatus.configured ? "badge-investment" : "badge-loan"}">
          ${aiStatus.configured ? `✓ Clé configurée (${esc(aiStatus.key_masked)})` : "Clé API non configurée"}
        </span>
      </div>
      <p class="muted" style="font-size:0.83rem;margin-top:0;">
        <strong>Confidentialité stricte :</strong> avant tout appel Gemini, HAFinance supprime localement les IBAN, références, e-mails, dates et montants exacts (seule une tranche approximative ex. <code>15-50€</code> et des exemples de tes catégories sont transmis).
        <strong>${aiStatus.uncategorized_count}</strong> non classée(s) sur <strong>${aiStatus.total_transactions}</strong> op. •
        Amazon : <strong>${aiStatus.amazon_enriched_count || 0}/${aiStatus.amazon_count || 0}</strong> enrichie(s) avec le nom des produits.
      </p>

      <form id="form-ai-config" class="form-grid" style="align-items:end;">
        <div class="field">
          <label>Clé API Google AI Studio (Gemini) — stockée uniquement sur ton Pi</label>
          <input type="password" name="api_key" placeholder="${aiStatus.configured ? "Laisser vide pour garder la clé actuelle" : "AIzaSy..."}" />
        </div>
        <div class="field">
          <label>Modèle Gemini (libre ou depuis la liste)</label>
          <input name="model" id="ai-model-input" list="gemini-models-list" value="${esc(aiStatus.model)}" placeholder="gemini-3.5-flash-lite" />
          <datalist id="gemini-models-list">
            <option value="gemini-3.5-flash-lite"></option>
            <option value="gemini-3.5-flash"></option>
            <option value="gemini-3-flash-preview"></option>
            <option value="gemini-2.5-flash-lite"></option>
          </datalist>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button class="btn btn-secondary btn-sm" type="submit">Enregistrer clé & modèle</button>
          <button class="btn btn-ghost btn-sm" type="button" id="btn-ai-models" ${aiStatus.configured ? "" : "disabled"}>↻ Modèles dispo</button>
        </div>
      </form>

      <div class="step-box" style="margin-top:12px;">
        <div class="step-title">Période à analyser (s'applique aux Étapes 1 et 2)</div>
        <select id="ai-period-select" style="max-width:360px;">
          <option value="">Toute la période (${aiStatus.total_transactions} op.)</option>
          ${aiYearOpts ? `<optgroup label="Par année">${aiYearOpts}</optgroup>` : ""}
          ${aiMonthOpts ? `<optgroup label="Par mois">${aiMonthOpts}</optgroup>` : ""}
        </select>
      </div>

      <div class="step-box">
        <div class="step-title">Étape 1 (recommandée) — Laisser l'IA proposer de nouvelles catégories adaptées à tes dépenses</div>
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
          <button class="btn btn-secondary btn-sm" type="button" id="btn-ai-taxonomy" ${aiStatus.configured ? "" : "disabled"}>
            🧠 Analyser & proposer des catégories
          </button>
          <span class="muted" style="font-size:0.8rem;">Ex : Enfants, Santé & Pharmacie, Bricolage, Cadeaux... (rien n'est créé sans ta validation)</span>
        </div>
        <div id="ai-taxonomy-box" class="hidden" style="margin-top:12px;"></div>
      </div>

      <div class="step-box" style="margin-bottom:0;">
        <div class="step-title">Étape 2 — Classer les transactions de la période choisie (par lots automatiques)</div>
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
          <select id="ai-scope-select" style="width:auto;min-width:250px;">
            <option value="all">TOUTES les transactions de la période</option>
            <option value="uncategorized" ${aiStatus.uncategorized_count > 0 ? "selected" : ""}>Non catégorisées uniquement</option>
            <option value="amazon">📦 Commandes Amazon uniquement (${aiStatus.amazon_count || 0} op.)</option>
          </select>
          <select id="ai-cap-select" style="width:auto;min-width:195px;">
            <option value="135">Top 135 marchands (~80% des op.)</option>
            <option value="315">Top 315 marchands (~95% des op.)</option>
            <option value="1800">Tous les marchands (complet)</option>
          </select>
          <button class="btn btn-sm" type="button" id="btn-ai-preview" ${aiStatus.configured ? "" : "disabled"}>
            🤖 Lancer l'analyse par lots
          </button>
        </div>
        <div id="ai-preview-box" class="hidden" style="margin-top:14px;"></div>
      </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header">
        <h3>Gérer mes comptes (${accounts.length}) — Supprimer les doublons ou fusionner</h3>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Compte</th>
              <th>Type</th>
              <th>IBAN</th>
              <th class="num">Opérations</th>
              <th class="num">Solde</th>
              <th class="num">Actions</th>
            </tr>
          </thead>
          <tbody>
            ${
              accounts.length
                ? accounts
                    .map((a) => {
                      const count = (a.tx_count || 0) + (a.trade_count || 0);
                      const mergeTargets = accounts
                        .filter((other) => other.id !== a.id && other.account_type === a.account_type)
                        .map((other) => `<option value="${other.id}">${esc(other.name)}</option>`)
                        .join("");
                      return `
                  <tr>
                    <td><strong>${esc(a.name)}</strong><div class="muted" style="font-size:0.75rem;">${esc(a.institution)}</div></td>
                    <td><span class="badge badge-${esc(a.account_type)}">${accountTypeLabel(a.account_type)}</span></td>
                    <td><code style="font-size:0.76rem;">${esc(a.iban || "—")}</code></td>
                    <td class="num"><span class="badge">${count} op.</span></td>
                    <td class="num ${a.balance < 0 ? "negative" : ""}">${fmtEur(a.balance)}</td>
                    <td class="num" style="white-space:nowrap;">
                      ${
                        mergeTargets
                          ? `<select class="merge-target-select" data-source-id="${a.id}" style="width:auto;max-width:165px;padding:4px 6px;font-size:0.78rem;margin-right:4px;">
                              <option value="">⇄ Fusionner vers...</option>${mergeTargets}
                            </select>`
                          : ""
                      }
                      <button class="btn btn-danger btn-sm btn-del-account" data-id="${a.id}" data-name="${esc(a.name)}" data-count="${count}">🗑 Supprimer</button>
                    </td>
                  </tr>`;
                    })
                    .join("")
                : `<tr><td colspan="6" class="muted" style="text-align:center;">Aucun compte.</td></tr>`
            }
          </tbody>
        </table>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="section-header"><h3>Créer un compte manuel (ING Depot, SG CTO, DKB...)</h3></div>
        <form id="form-new-account">
          <div class="form-grid">
            <div class="field"><label>Nom</label><input name="name" placeholder="ING Direkt-Depot" required /></div>
            <div class="field"><label>Banque</label><input name="institution" placeholder="ING / Société Générale / DKB" required /></div>
            <div class="field"><label>Type</label>
              <select name="account_type">
                <option value="investment">Bourse (ETF / CTO)</option>
                <option value="checking">Compte courant</option>
                <option value="savings">Épargne / Livret</option>
              </select>
            </div>
            <div class="field"><label>IBAN / Réf (optionnel)</label><input name="iban" placeholder="DE..." /></div>
          </div>
          <button class="btn btn-sm" type="submit">+ Créer le compte</button>
        </form>
      </div>

      <div class="card">
        <div class="section-header" style="flex-wrap:wrap;gap:8px;">
          <h3>Gérer mes catégories (${categories.length}) — Créer, Renommer, Fusionner</h3>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button class="btn btn-secondary btn-sm" id="btn-harmonize-colors" title="Attribuer des couleurs distinctes et les bons types (Revenu/Dépense) à toutes les catégories">🎨 Harmoniser couleurs</button>
            <button class="btn btn-secondary btn-sm" id="btn-cleanup-empty-cats" title="Supprimer toutes les catégories sans aucune transaction">🧹 Nettoyer vides (${categories.filter((c) => c.name !== "Non catégorisé" && (c.tx_count ?? 0) === 0).length})</button>
          </div>
        </div>
        <form id="form-new-category" style="margin-bottom:12px;">
          <div class="form-grid">
            <div class="field"><label>Nom de la catégorie</label><input name="name" placeholder="Ex: Enfants, Maison, Cadeaux..." required /></div>
            <div class="field"><label>Type</label>
              <select name="kind">
                <option value="expense">Dépense</option>
                <option value="income">Revenu</option>
                <option value="investment">Investissement / Épargne</option>
                <option value="transfer">Virement interne (exclu des stats)</option>
              </select>
            </div>
            <div class="field"><label>Couleur</label><input type="color" name="color" value="#3b82f6" style="height:36px;padding:2px 4px;" /></div>
          </div>
          <button class="btn btn-sm" type="submit">+ Créer la catégorie</button>
        </form>
        <div class="table-wrap" style="max-height:290px;overflow-y:auto;">
          <table style="font-size:0.82rem;">
            <thead><tr><th>Catégorie</th><th>Type</th><th class="num">Op.</th><th class="num">Actions (Fusionner / Renommer / Suppr.)</th></tr></thead>
            <tbody>
              ${categories
                .map((c) => {
                  const mergeOpts = categories
                    .filter((other) => other.id !== c.id)
                    .map((other) => `<option value="${other.id}">${esc(other.name)}</option>`)
                    .join("");
                  const isDefault = c.name === "Non catégorisé";
                  return `
                <tr>
                  <td><span class="dot" style="background:${esc(c.color)}"></span> <strong>${esc(c.name)}</strong></td>
                  <td><span class="badge">${esc(c.kind)}</span></td>
                  <td class="num muted">${c.tx_count ?? 0}</td>
                  <td class="num" style="white-space:nowrap;">
                    ${
                      !isDefault
                        ? `
                      <select class="cat-merge-select" data-source-id="${c.id}" data-source-name="${esc(c.name)}" style="width:auto;max-width:150px;padding:3px 6px;font-size:0.75rem;margin-right:4px;">
                        <option value="">⇄ Fusionner vers...</option>${mergeOpts}
                      </select>
                      <button class="btn btn-secondary btn-sm btn-rename-category" data-id="${c.id}" data-name="${esc(c.name)}" title="Renommer" style="padding:3px 7px;">✏️</button>
                      <button class="btn btn-danger btn-sm btn-del-category" data-id="${c.id}" data-name="${esc(c.name)}" style="padding:3px 7px;">×</button>`
                        : `<span class="muted" style="font-size:0.75rem;">Par défaut</span>`
                    }
                  </td>
                </tr>`;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="section-header" style="flex-wrap:wrap;gap:8px;">
          <h3>Règles de catégorisation auto (${rules.length})</h3>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button class="btn btn-sm" id="btn-learn-rules" title="Créer automatiquement des règles locales à partir des marchands déjà classés dans ton historique">✨ Apprendre de l'historique</button>
            <button class="btn btn-secondary btn-sm" id="btn-apply-rules">▶ Appliquer à tout</button>
          </div>
        </div>
        <form id="form-new-rule" style="margin-bottom:12px;">
          <div class="form-grid">
            <div class="field"><label>Nom</label><input name="name" placeholder="Ex: Boulangerie" required /></div>
            <div class="field"><label>Mot-clé ou Regex</label><input name="pattern" placeholder="BÄCKEREI|PAUL" required /></div>
            <div class="field"><label>Catégorie</label><select name="category_id">${catOpts}</select></div>
          </div>
          <button class="btn btn-sm" type="submit">+ Ajouter la règle</button>
        </form>
        <div style="max-height:180px;overflow-y:auto;">
          ${rules
            .map(
              (r) => `
            <div class="account-row" style="padding:6px 0;">
              <div><strong>${esc(r.name)}</strong> <code style="font-size:0.75rem;color:var(--text-muted);">${esc(r.pattern)}</code> → <span class="badge">${esc(r.category_name)}</span></div>
              <button class="btn btn-danger btn-sm btn-del-rule" data-id="${r.id}">×</button>
            </div>`
            )
            .join("")}
        </div>
      </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header"><h3>Journal des synchronisations & imports</h3></div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Date (UTC)</th><th>Source</th><th>Statut</th><th class="num">Importés</th><th class="num">Doublons</th><th>Détail</th></tr></thead>
          <tbody>
            ${
              syncRuns.length
                ? syncRuns
                    .map(
                      (sr) => `
                  <tr>
                    <td>${esc(fmtDateTime(sr.finished_at || sr.started_at))}</td>
                    <td><code>${esc(sr.source)}</code></td>
                    <td><span class="badge">${esc(sr.status)}</span></td>
                    <td class="num">${sr.items_imported}</td>
                    <td class="num">${sr.items_skipped}</td>
                    <td class="muted">${esc(sr.message)}</td>
                  </tr>`
                    )
                    .join("")
                : `<tr><td colspan="6" class="muted" style="text-align:center;">Aucune exécution enregistrée.</td></tr>`
            }
          </tbody>
        </table>
      </div>
    </div>

    <div class="card" style="border-color:rgba(239,68,68,0.4);">
      <div class="section-header">
        <h3>🧹 Repartir sur une base saine (réinitialisation propre)</h3>
      </div>
      <p class="muted" style="font-size:0.83rem;margin-top:0;">
        Supprime toutes les <strong>transactions</strong>, <strong>investissements</strong>, <strong>prêts</strong>, <strong>abonnements</strong>,
        <strong>commandes Amazon</strong> et <strong>comptes manuels / Finanzguru</strong>.<br />
        <strong>Conservés intacts :</strong> ta clé privée <code>.pem</code> Enable Banking, ton App ID, ta clé API Gemini, toutes tes <strong>catégories</strong> et <strong>règles de catégorisation</strong>.
      </p>
      <label style="display:flex;align-items:center;gap:8px;font-size:0.83rem;margin-bottom:12px;cursor:pointer;">
        <input type="checkbox" id="chk-reset-keep-eb" checked style="width:auto;" />
        Garder ma session Enable Banking active et mes comptes DKB liés (tu n'auras qu'à cliquer sur « Synchroniser maintenant » sans revalider la DKB-App)
      </label>
      <button class="btn btn-danger btn-sm" id="btn-reset-data">🧹 Réinitialiser toutes les données financières</button>
    </div>

    <div class="card" style="margin-top:20px;border-color:rgba(16,185,129,0.35);">
      <div class="section-header" style="flex-wrap:wrap;gap:10px;">
        <div>
          <h2>💾 Sauvegarde complète de la base HAFinance</h2>
          <div class="muted" style="font-size:0.82rem;">
            Télécharge une copie à chaud cohérente (<code>SQLite .db</code>) contenant l'intégralité de tes transactions, catégories, règles, abonnements, investissements, biens immobiliers et crédit.
          </div>
        </div>
        <a class="btn btn-success btn-sm" href="${api.backupDbUrl()}" download>💾 Télécharger sauvegarde (.db)</a>
      </div>
    </div>
  `;

  // Event bindings
  document.getElementById("form-eb-config")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api.ebSaveConfig({ app_id: fd.get("app_id"), redirect_url: fd.get("redirect_url") });
    toast("Configuration Enable Banking enregistrée.", "success");
    renderSync();
  });

  document.getElementById("form-eb-key")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = e.target.querySelector("input[type=file]").files[0];
    try {
      await api.ebUploadKey(file);
      toast("Clé privée .pem validée et enregistrée localement !", "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-eb-find")?.addEventListener("click", async () => {
    const country = document.getElementById("eb-country").value;
    const search = document.getElementById("eb-search").value;
    const box = document.getElementById("eb-aspsp-results");
    try {
      const list = await api.ebAspsps(country, search);
      if (!list.length) {
        box.innerHTML = `<div class="muted">Aucune banque trouvée pour "${esc(search)}" (${esc(country)}).</div>`;
        return;
      }
      box.innerHTML = list
        .slice(0, 6)
        .map(
          (b) => `
        <div class="account-row" style="padding:6px 0;">
          <span><strong>${esc(b.name)}</strong> (${esc(b.country)})</span>
          <button class="btn btn-sm btn-start-aspsp" data-name="${esc(b.name)}" data-country="${esc(b.country)}">Connecter →</button>
        </div>`
        )
        .join("");

      box.querySelectorAll(".btn-start-aspsp").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            const res = await api.ebStartAuth({
              aspsp_name: btn.dataset.name,
              aspsp_country: btn.dataset.country,
            });
            const linkBox = document.getElementById("eb-auth-link-box");
            linkBox.classList.remove("hidden");
            linkBox.innerHTML = `<a class="btn btn-success btn-sm" href="${esc(res.auth_url)}" target="_blank" rel="noopener">
              🔐 Ouvrir la page d'autorisation ${esc(btn.dataset.name)}
            </a>`;
            toast("Lien d'autorisation généré ! Valide dans la DKB-App puis colle l'URL de retour.", "success");
          } catch (err) {
            toast(err.message, "error");
          }
        });
      });
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("form-eb-complete")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const res = await api.ebCompleteAuth(fd.get("code_or_url"));
      toast(
        `Banque connectée (${res.connection.accounts.length} compte(s)) — ${res.sync.imported} opération(s) importée(s) !`,
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-eb-sync-now")?.addEventListener("click", async () => {
    try {
      const res = await api.ebSync();
      toast(res.message, res.status === "error" ? "error" : "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("form-ing-pdf")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const accId = e.target.querySelector("select").value;
    const files = e.target.querySelector("input[type=file]").files;
    const res = await api.importIngPdfs(accId, files);
    const hasCsv = Array.from(files).some((f) => f.name.toLowerCase().endsWith(".csv"));
    const routedInfo = res.routed?.length ? ` → ${res.routed.join(", ")}` : "";
    toast(
      res.errors.length
        ? `Erreur import ING : ${res.errors.join(" | ")}`
        : hasCsv
        ? `${res.imported} position(s) ETF ING importée(s)${routedInfo} !`
        : `${res.imported} PDF ING importé(s), ${res.skipped} doublon(s).`,
      res.errors.length ? "error" : "success"
    );
    renderSync();
  });

  document.getElementById("form-sg-csv")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const accId = e.target.querySelector("select").value;
    const file = e.target.querySelector("input[type=file]").files[0];
    const res = await api.importSgCsv(accId, file);
    toast(`${res.imported} ligne(s) SG CTO importée(s), ${res.skipped} doublon(s).`, "success");
    renderSync();
  });

  document.getElementById("form-bank-history")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const accId = e.target.querySelector("select").value;
    const autoCreate = Boolean(e.target.querySelector("input[name=auto_create_accounts]")?.checked);
    const file = e.target.querySelector("input[type=file]").files[0];
    if (!file) return;
    try {
      if (file.name.toLowerCase().endsWith(".xlsx")) {
        const res = await api.importFinanzguruXlsx(file, accId, autoCreate);
        toast(res.message, "success");
      } else {
        if (!accId) {
          toast("Sélectionne un compte cible pour un import CSV.", "error");
          return;
        }
        const res = await api.importBankCsv(accId, file);
        toast(`${res.imported} opération(s) CSV importée(s), ${res.skipped} doublon(s).`, "success");
      }
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-reset-data")?.addEventListener("click", async () => {
    const keepEb = Boolean(document.getElementById("chk-reset-keep-eb")?.checked);
    const msg = keepEb
      ? "Effacer toutes les transactions, prêts, investissements, abonnements et comptes manuels ? (Tes clés, catégories, règles et comptes DKB Enable Banking seront conservés)"
      : "Effacer TOUTES les données financières ET les connexions Enable Banking ? (Seules tes clés, catégories et règles seront conservées)";
    if (!window.confirm(msg)) return;
    try {
      const res = await api.resetData(keepEb);
      toast(
        `Base réinitialisée (${res.deleted.transactions} opérations supprimées). Tu peux maintenant cliquer sur « Synchroniser maintenant » puis importer Finanzguru !`,
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("form-amazon-csv")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = e.target.querySelector("input[type=file]").files[0];
    if (!file) return;
    try {
      const res = await api.importAmazonCsv(file);
      toast(res.message, "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-amazon-reconcile")?.addEventListener("click", async () => {
    try {
      const res = await api.reconcileAmazon();
      toast(
        `${res.matched_transactions} transaction(s) enrichie(s), ${res.categorized} catégorisée(s) (${res.unmatched_items} article(s) en attente).`,
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("form-ai-config")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api.aiSaveConfig({ api_key: fd.get("api_key") || null, model: fd.get("model") });
      toast("Configuration Gemini enregistrée localement.", "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-ai-models")?.addEventListener("click", async () => {
    try {
      const models = await api.aiModels();
      const dl = document.getElementById("gemini-models-list");
      dl.innerHTML = models.map((m) => `<option value="${esc(m)}"></option>`).join("");
      toast(`${models.length} modèle(s) Gemini disponible(s) chargés dans la liste !`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-ai-taxonomy")?.addEventListener("click", async (e) => {
    const btn = e.target;
    const box = document.getElementById("ai-taxonomy-box");
    const period = document.getElementById("ai-period-select")?.value || "";
    btn.disabled = true;
    box.classList.remove("hidden");
    box.innerHTML = `<div class="muted" style="padding:10px;">🧠 Analyse anonymisée (${esc(period || "toute la période")}) par Gemini...</div>`;
    try {
      const res = await api.aiProposeTaxonomy(period);
      const suggs = res.suggested_categories || [];
      if (!suggs.length) {
        box.innerHTML = `<div class="muted">${esc(res.summary || "Tes catégories actuelles couvrent déjà bien ton historique !")}</div>`;
        return;
      }
      const rows = suggs
        .map(
          (s, i) => `
        <div class="account-row" style="padding:7px 0;">
          <label style="display:flex;align-items:center;gap:10px;cursor:pointer;">
            <input type="checkbox" class="ai-tax-chk" data-idx="${i}" checked style="width:auto;" />
            <span class="dot" style="background:${esc(s.color)};width:12px;height:12px;"></span>
            <div>
              <strong>${esc(s.name)}</strong> <span class="badge">${esc(s.kind)}</span>
              <div class="muted" style="font-size:0.78rem;">${esc(s.reason)}</div>
            </div>
          </label>
        </div>`
        )
        .join("");

      box.innerHTML = `
        ${res.summary ? `<p style="margin:0 0 10px;font-size:0.86rem;">💡 ${esc(res.summary)}</p>` : ""}
        <div>${rows}</div>
        <div style="margin-top:10px;">
          <button class="btn btn-success btn-sm" id="btn-ai-create-cats">✓ Créer les catégories cochées</button>
        </div>`;

      document.getElementById("btn-ai-create-cats")?.addEventListener("click", async () => {
        const chosen = suggs.filter((_, i) => box.querySelector(`.ai-tax-chk[data-idx="${i}"]`)?.checked);
        if (!chosen.length) return;
        const r = await api.createCategoriesBulk(
          chosen.map((c) => ({ name: c.name, kind: c.kind, color: c.color }))
        );
        toast(`${r.created} nouvelle(s) catégorie(s) créée(s) ! Tu peux maintenant lancer l'Étape 2.`, "success");
        renderSync();
      });
    } catch (err) {
      box.innerHTML = `<div class="negative">${esc(err.message)}</div>`;
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  let currentAiProposals = [];
  document.getElementById("btn-ai-preview")?.addEventListener("click", async (e) => {
    const btn = e.target;
    const box = document.getElementById("ai-preview-box");
    const scope = document.getElementById("ai-scope-select")?.value || "uncategorized";
    const period = document.getElementById("ai-period-select")?.value || "";
    const maxCap = Number(document.getElementById("ai-cap-select")?.value || 135);
    btn.disabled = true;
    box.classList.remove("hidden");
    currentAiProposals = [];
    let stopRequested = false;
    let partialWarning = "";

    try {
      const batchSize = 45;
      let offset = 0;
      let totalGroups = 0;
      let batchNum = 0;

      while (offset < maxCap && batchNum < 40 && !stopRequested) {
        batchNum += 1;
        const targetCap = totalGroups > 0 ? Math.min(totalGroups, maxCap) : maxCap;
        const pct = targetCap > 0 ? Math.min(99, Math.round((offset / targetCap) * 100)) : 10;
        box.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:6px;flex-wrap:wrap;">
            <span class="muted" style="font-size:0.85rem;">
              🤖 Analyse Gemini (${esc(period || "toute la période")}) — lot #${batchNum} (${offset}${totalGroups ? ` / ${targetCap}` : ""} groupes)...
            </span>
            <button class="btn btn-secondary btn-sm" type="button" id="btn-ai-stop">⏹ Arrêter & afficher (${currentAiProposals.length} prêts)</button>
          </div>
          <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>`;
        document.getElementById("btn-ai-stop")?.addEventListener("click", () => {
          stopRequested = true;
          toast("Arrêt demandé après ce lot...", "info");
        });

        try {
          const res = await api.aiPreview({ maxGroups: batchSize, scope, offset, period });
          totalGroups = res.total_groups || 0;
          if (res.proposals && res.proposals.length) {
            currentAiProposals.push(...res.proposals);
          }
          if (!res.has_more || !res.proposals || !res.proposals.length) break;
          offset = res.next_offset;
        } catch (batchErr) {
          if (currentAiProposals.length > 0) {
            partialWarning = `Analyse interrompue au lot #${batchNum} (${batchErr.message}), mais les ${currentAiProposals.length} groupes déjà analysés sont conservés ci-dessous !`;
            toast(partialWarning, "error");
            break;
          }
          throw batchErr;
        }
      }

      if (!currentAiProposals.length) {
        box.innerHTML = `<div class="muted">Aucune transaction à analyser dans ce périmètre !</div>`;
        return;
      }

      const totalTxImpacted = currentAiProposals.reduce((acc, p) => acc + (p.tx_count || 0), 0);
      const changedCount = currentAiProposals.filter((p) => p.changed).length;

      const renderAiTxMini = (txs, totalCount) => {
        if (!txs || !txs.length) return `<div class="muted" style="font-size:0.78rem;">Aucun détail disponible.</div>`;
        return `
          <div style="background:var(--bg);border:1px solid var(--border);border-radius:10px;padding:8px 10px;">
            <table style="font-size:0.79rem;">
              <thead><tr><th>Date</th><th>Compte</th><th>Tiers</th><th>Libellé complet</th><th class="num">Montant</th></tr></thead>
              <tbody>
                ${txs
                  .map(
                    (t) => `
                  <tr>
                    <td style="white-space:nowrap;">${esc(fmtDate(t.booking_date))}</td>
                    <td><span class="badge">${esc(t.account_name || "—")}</span></td>
                    <td>${esc(t.counterparty || "—")}</td>
                    <td class="muted" style="max-width:340px;overflow:hidden;text-overflow:ellipsis;">${esc(t.description || "—")}</td>
                    <td class="num ${t.amount >= 0 ? "positive" : "negative"}" style="font-weight:600;">${t.amount >= 0 ? "+" : ""}${fmtEur(t.amount)}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
            ${totalCount > txs.length ? `<div class="muted" style="font-size:0.74rem;margin-top:6px;">Affichage des ${txs.length} plus récentes sur ${totalCount} opérations regroupées.</div>` : ""}
          </div>`;
      };

      const rows = currentAiProposals
        .map((p, idx) => {
          const opts = categories
            .map((c) => `<option value="${c.id}" ${c.id === p.suggested_category_id ? "selected" : ""}>${esc(c.name)}</option>`)
            .join("");
          const shouldPrecheck = scope === "uncategorized" || p.changed;
          return `
          <tr>
            <td><input type="checkbox" class="ai-chk-apply" data-idx="${idx}" ${shouldPrecheck ? "checked" : ""} style="width:auto;" /></td>
            <td>
              <div style="font-weight:600;">${esc(p.anon_counterparty || "—")}</div>
              <div class="muted" style="font-size:0.76rem;max-width:280px;overflow:hidden;text-overflow:ellipsis;">${esc(p.anon_description)}</div>
            </td>
            <td class="num" style="white-space:nowrap;">
              <button type="button" class="btn btn-ghost btn-sm btn-toggle-ai-tx" data-target="ai-tx-${idx}" style="padding:2px 8px;font-size:0.75rem;">
                👁 ${p.tx_count} op.
              </button>
            </td>
            <td class="muted" style="font-size:0.8rem;">${esc(p.current_category || "—")}</td>
            <td><select class="ai-cat-sel" data-idx="${idx}" style="min-width:155px;padding:4px 6px;">${opts}</select></td>
            <td>
              ${
                p.rule_pattern
                  ? `<label style="display:flex;align-items:center;gap:6px;font-size:0.78rem;cursor:pointer;">
                      <input type="checkbox" class="ai-chk-rule" data-idx="${idx}" ${shouldPrecheck ? "checked" : ""} style="width:auto;" />
                      <code>${esc(p.rule_pattern)}</code>
                    </label>`
                  : `<span class="muted" style="font-size:0.76rem;">—</span>`
              }
            </td>
          </tr>
          <tr id="ai-tx-${idx}" class="hidden">
            <td colspan="6" style="padding:4px 8px 10px;">${renderAiTxMini(p.transactions, p.tx_count)}</td>
          </tr>`;
        })
        .join("");

      box.innerHTML = `
        ${partialWarning ? `<div class="warning-text" style="font-size:0.82rem;margin-bottom:8px;">⚠️ ${esc(partialWarning)}</div>` : ""}
        <div class="section-header" style="margin-bottom:8px;">
          <span class="muted" style="font-size:0.84rem;">
            <strong>${currentAiProposals.length} groupe(s)</strong> (${totalTxImpacted} opérations) analysés —
            <strong>${changedCount}</strong> changement(s) proposé(s) pré-coché(s).
          </span>
          <button class="btn btn-success btn-sm" id="btn-ai-apply">✓ Appliquer la sélection</button>
        </div>
        <div class="table-wrap" style="max-height:460px;overflow-y:auto;">
          <table>
            <thead><tr><th>OK</th><th>Marchand / Libellé anonymisé</th><th class="num">Nb</th><th>Actuelle</th><th>Proposition IA</th><th>Règle auto</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>`;

      box.querySelectorAll(".btn-toggle-ai-tx").forEach((b) => {
        b.addEventListener("click", () => {
          const row = document.getElementById(b.dataset.target);
          if (row) row.classList.toggle("hidden");
        });
      });

      document.getElementById("btn-ai-apply")?.addEventListener("click", async () => {
        const itemsToApply = [];
        currentAiProposals.forEach((p, idx) => {
          const chk = box.querySelector(`.ai-chk-apply[data-idx="${idx}"]`);
          if (!chk || !chk.checked) return;
          const catSel = box.querySelector(`.ai-cat-sel[data-idx="${idx}"]`);
          const ruleChk = box.querySelector(`.ai-chk-rule[data-idx="${idx}"]`);
          itemsToApply.push({
            tx_ids: p.tx_ids,
            category_id: Number(catSel.value),
            create_rule: Boolean(ruleChk && ruleChk.checked),
            rule_pattern: p.rule_pattern || "",
            rule_name: `IA: ${p.rule_pattern || p.anon_counterparty}`,
          });
        });
        const applyRes = await api.aiApply(itemsToApply);
        toast(
          `${applyRes.updated_transactions} opération(s) catégorisée(s) et ${applyRes.created_rules} règle(s) créée(s) !`,
          "success"
        );
        renderSync();
      });
    } catch (err) {
      box.innerHTML = `<div class="negative">${esc(err.message)}</div>`;
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  document.querySelectorAll(".btn-del-account").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const count = Number(btn.dataset.count || 0);
      const msg =
        count > 0
          ? `Supprimer le compte "${btn.dataset.name}" et ses ${count} opération(s) ?`
          : `Supprimer le compte vide "${btn.dataset.name}" ?`;
      if (!window.confirm(msg)) return;
      try {
        await api.deleteAccount(btn.dataset.id);
        toast(`Compte "${btn.dataset.name}" supprimé.`, "success");
        renderSync();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });

  document.querySelectorAll(".merge-target-select").forEach((sel) => {
    sel.addEventListener("change", async () => {
      const targetId = sel.value;
      if (!targetId) return;
      const targetLabel = sel.options[sel.selectedIndex].text;
      if (!window.confirm(`Fusionner ce compte dans "${targetLabel}" (les doublons seront ignorés) puis le supprimer ?`)) {
        sel.value = "";
        return;
      }
      try {
        const res = await api.mergeAccount(sel.dataset.sourceId, targetId);
        toast(
          `Fusion terminée : ${res.moved_transactions} opération(s) déplacée(s), ${res.skipped_duplicates} doublon(s) ignoré(s).`,
          "success"
        );
        renderSync();
      } catch (err) {
        toast(err.message, "error");
        sel.value = "";
      }
    });
  });

  document.getElementById("form-new-account")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api.createAccount({
      name: fd.get("name"),
      institution: fd.get("institution"),
      account_type: fd.get("account_type"),
      iban: fd.get("iban") || "",
    });
    toast("Compte créé !", "success");
    renderSync();
  });

  document.getElementById("form-new-category")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api.createCategory({
        name: fd.get("name"),
        kind: fd.get("kind"),
        color: fd.get("color") || "#3b82f6",
      });
      toast(`Catégorie "${fd.get("name")}" créée !`, "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.querySelectorAll(".btn-rename-category").forEach((b) =>
    b.addEventListener("click", async () => {
      const nextName = window.prompt("Nouveau nom de la catégorie :", b.dataset.name);
      if (!nextName || !nextName.trim() || nextName.trim() === b.dataset.name) return;
      try {
        await api.patchCategory(b.dataset.id, { name: nextName.trim() });
        toast(`Catégorie renommée en "${nextName.trim()}" !`, "success");
        renderSync();
      } catch (err) {
        toast(err.message, "error");
      }
    })
  );

  document.querySelectorAll(".cat-merge-select").forEach((sel) =>
    sel.addEventListener("change", async () => {
      const targetId = sel.value;
      if (!targetId) return;
      const targetLabel = sel.options[sel.selectedIndex].text;
      if (!window.confirm(`Fusionner "${sel.dataset.sourceName}" dans "${targetLabel}" ? (Toutes ses transactions, règles et abonnements seront déplacés)`)) {
        sel.value = "";
        return;
      }
      try {
        const res = await api.mergeCategory(sel.dataset.sourceId, targetId);
        toast(
          `Fusion terminée : ${res.moved_transactions} op., ${res.moved_rules} règle(s) déplacée(s) vers "${targetLabel}" !`,
          "success"
        );
        renderSync();
      } catch (err) {
        toast(err.message, "error");
        sel.value = "";
      }
    })
  );

  document.querySelectorAll(".btn-del-category").forEach((b) =>
    b.addEventListener("click", async () => {
      if (!window.confirm(`Supprimer la catégorie "${b.dataset.name}" ? (Les transactions associées repasseront en "Non catégorisé")`)) return;
      try {
        await api.deleteCategory(b.dataset.id);
        toast(`Catégorie "${b.dataset.name}" supprimée.`, "success");
        renderSync();
      } catch (err) {
        toast(err.message, "error");
      }
    })
  );

  document.getElementById("form-new-rule")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api.createRule({
      name: fd.get("name"),
      pattern: fd.get("pattern"),
      category_id: Number(fd.get("category_id")),
      is_regex: String(fd.get("pattern")).includes("|"),
    });
    toast("Règle ajoutée !", "success");
    renderSync();
  });

  document.getElementById("btn-harmonize-colors")?.addEventListener("click", async () => {
    try {
      const res = await api.harmonizeCategoryColors();
      toast(`${res.updated} catégorie(s) harmonisée(s) (couleurs + types) !`, "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-cleanup-empty-cats")?.addEventListener("click", async () => {
    if (!window.confirm("Supprimer toutes les catégories vides (0 opération) et leurs anciennes règles associées ?")) return;
    try {
      const res = await api.cleanupEmptyCategories();
      toast(
        res.deleted > 0
          ? `${res.deleted} catégorie(s) vide(s) supprimée(s) !`
          : "Aucune catégorie vide à supprimer.",
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-learn-rules")?.addEventListener("click", async () => {
    try {
      const res = await api.learnRulesFromHistory();
      toast(
        `Règles générées : ${res.created} créée(s), ${res.updated} mise(s) à jour (${res.merchants_learned} marchands appris sur ${res.categories_covered} catégories) !`,
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-apply-rules")?.addEventListener("click", async () => {
    const res = await api.applyRules();
    toast(`${res.updated} opération(s) recatégorisée(s).`, "success");
  });

  document.querySelectorAll(".btn-del-rule").forEach((b) =>
    b.addEventListener("click", async () => {
      await api.deleteRule(b.dataset.id);
      toast("Règle supprimée.", "success");
      renderSync();
    })
  );
}

// ------------------------------------------------------------------
// NAVIGATION & BOOTSTRAP
// ------------------------------------------------------------------
async function renderCurrentTab() {
  const [title, subtitle] = TAB_META[state.tab] || ["HAFinance", ""];
  document.getElementById("page-title").textContent = title;
  document.getElementById("page-subtitle").textContent = subtitle;
  document.querySelectorAll("[data-tab]").forEach((el) => {
    el.classList.toggle("active", el.dataset.tab === state.tab);
  });

  try {
    if (state.tab === "dashboard") await renderDashboard();
    else if (state.tab === "transactions") await renderTransactions();
    else if (state.tab === "analytics") await renderAnalytics();
    else if (state.tab === "recurring") await renderRecurring();
    else if (state.tab === "investments") await renderInvestments();
    else if (state.tab === "loans") await renderLoans();
    else if (state.tab === "sync") await renderSync();
  } catch (err) {
    document.getElementById("view-root").innerHTML = `<div class="card negative">Erreur : ${esc(err.message)}</div>`;
    toast(err.message, "error");
  }
}

function switchTab(tab) {
  state.tab = tab;
  renderCurrentTab();
}

function init() {
  if (localStorage.getItem("hf_theme") === "light") document.body.classList.add("light");

  document.querySelectorAll("[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("btn-theme-toggle")?.addEventListener("click", () => {
    document.body.classList.toggle("light");
    localStorage.setItem("hf_theme", document.body.classList.contains("light") ? "light" : "dark");
    renderCurrentTab();
  });

  document.getElementById("btn-quick-sync")?.addEventListener("click", async () => {
    try {
      const res = await api.ebSync();
      toast(res.message, res.status === "error" ? "error" : "success");
      renderCurrentTab();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  renderCurrentTab();
}

init();
