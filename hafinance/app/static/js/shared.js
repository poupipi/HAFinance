import { fmtDate } from "./charts.js";

let _nav = { switchTab: () => {}, renderCurrentTab: async () => {} };
export function registerNavigation(handlers) {
  _nav = { ..._nav, ...handlers };
}
export function switchTab(tab) {
  return _nav.switchTab(tab);
}
export function renderCurrentTab() {
  return _nav.renderCurrentTab();
}

export const state = {
  tab: "dashboard",
  syncSubTab: "connections", // "connections" | "accounts" | "categories" | "maintenance"
  syncRuleFilter: { name: "", pattern: "", cond: "", category: "", sortCol: "", sortDir: "asc" },
  syncCatFilter: { name: "", kind: "", usage: "", sortCol: "", sortDir: "asc" },
  categories: [],
  accounts: [],
  recurringMonths: 12,
  cashflowForecast: {
    days: 60,
    account_id: "",
    include_detected_incomes: true,
  },
  analyticsFilters: {
    period: "12m",
    date_from: "",
    date_to: "",
    range_mode: "preset", // "preset" | "stepped" | "custom"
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
    tx_types: [],
    period: "",
    date_from: "",
    date_to: "",
    search: "",
    direction: "",
    fixed_filter: "all",
    amazon_filter: "all",
    min_amount: "",
    max_amount: "",
    sort: "date_desc",
    limit: 100,
    offset: 0,
  },
};

export const TAB_META = {
  dashboard: ["Vue globale", "Patrimoine net unifié : DKB • ING ETF & Crédit • Société Générale CTO"],
  transactions: ["Transactions & Budget", "Comptes courants DKB, filtres, catégories et doublons"],
  analytics: ["Analyse Dépenses & Revenus", "Graphiques en barres empilées par catégorie et taux d'épargne"],
  recurring: ["Abonnements & Dépenses récurrentes", "Détection hebdomadaire, mensuelle, trimestrielle et annuelle avec confirmation"],
  investments: ["Investissements", "ING Direkt-Depot (ETF) & Société Générale Compte-Titres"],
  loans: ["Immobilier & Crédit", "Biens immobiliers, équité nette & suivi ING Baufinanzierung"],
  sync: ["Synchro & Réglages", "Connexions bancaires (DKB, ING FinTS, Amazon), comptes, catégories, IA et sauvegardes"],
};

export function freqLabel(f) {
  return { weekly: "Hebdomadaire", monthly: "Mensuel", quarterly: "Trimestriel", yearly: "Annuel" }[f] || f;
}

export function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function toast(msg, type = "info") {
  const box = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 4800);
}

export function setBanner(html) {
  const b = document.getElementById("alert-banner");
  if (!html) {
    b.classList.add("hidden");
    b.innerHTML = "";
  } else {
    b.classList.remove("hidden");
    b.innerHTML = html;
  }
}

export function accountTypeLabel(t) {
  return { checking: "Courant", savings: "Épargne", investment: "Bourse", loan: "Crédit" }[t] || t;
}

export const TX_TYPE_LIST = [
  { key: "achat", label: "Achat / Dépense", short: "Achat", icon: "🛒", color: "#ef4444" },
  { key: "entree", label: "Entrée / Revenu", short: "Entrée", icon: "💰", color: "#10b981" },
  { key: "virement_interne", label: "Virement interne", short: "Virement", icon: "🔁", color: "#94a3b8" },
  { key: "achat_actions", label: "Achat actions / ETF", short: "Achat titres", icon: "📈", color: "#22c55e" },
  { key: "vente_actions", label: "Vente actions / ETF", short: "Vente titres", icon: "💹", color: "#14b8a6" },
  { key: "remboursement_credit", label: "Remboursement crédit", short: "Crédit", icon: "🏠", color: "#f97316" },
];

export const TX_TYPE_META = Object.fromEntries(TX_TYPE_LIST.map((t) => [t.key, t]));

export function txTypeBadgeHtml(txType, compact = false) {
  const m = TX_TYPE_META[txType];
  if (!m) return "";
  const txt = compact ? `${m.icon} ${m.short}` : `${m.icon} ${m.label}`;
  const pad = compact ? "1px 6px" : "2px 8px";
  const fz = compact ? "0.69rem" : "0.75rem";
  return `<span class="badge" title="Type automatique : ${esc(m.label)} (non modifiable)" style="background:${hexToRgba(m.color, 0.14)};border:1px solid ${hexToRgba(m.color, 0.42)};color:var(--text);padding:${pad};font-size:${fz};white-space:nowrap;">${esc(txt)}</span>`;
}

export function parseHexColor(hex) {
  const m = /^#?([a-f\d]{3}|[a-f\d]{6})$/i.exec(String(hex || "").trim());
  if (!m) return [100, 116, 139];
  let h = m[1];
  if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}

export function hexToRgba(hex, alpha) {
  const [r, g, b] = parseHexColor(hex);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

export function mountDateRangeCalendar({ wrapId, btnId, panelId, initialFrom = "", initialTo = "", onApply, onOpen }) {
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

export function blendWithThemeSurface(hex, ratio = 0.24) {
  const isLight = document.body.classList.contains("light");
  const [sr, sg, sb] = isLight ? [255, 255, 255] : [22, 32, 51];
  const [cr, cg, cb] = parseHexColor(hex);
  const r = Math.round(sr * (1 - ratio) + cr * ratio);
  const g = Math.round(sg * (1 - ratio) + cg * ratio);
  const b = Math.round(sb * (1 - ratio) + cb * ratio);
  return `#${[r, g, b].map((x) => x.toString(16).padStart(2, "0")).join("")}`;
}

export function categoryRowStyle(color) {
  const isLight = document.body.classList.contains("light");
  const safeColor = color || "#64748b";
  return `--row-cat-bg:${hexToRgba(safeColor, isLight ? 0.09 : 0.11)};--row-cat-hover:${hexToRgba(safeColor, isLight ? 0.16 : 0.19)};--row-cat-accent:${safeColor};`;
}

export function categorySelectStyle(cat) {
  if (!cat || !cat.color) return "";
  const isLight = document.body.classList.contains("light");
  const bg = blendWithThemeSurface(cat.color, isLight ? 0.16 : 0.24);
  return `background-color:${bg};border-left:4px solid ${esc(cat.color)};`;
}

export function renderGroupedCategoryOptions(categories, selectedId) {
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

export function applyCategoryTintToRowAndSelect(txId, categoryId) {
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

