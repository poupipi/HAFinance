import { api } from "../js/api.js";
import { fmtDate, fmtEur, renderSecurityPriceChart } from "../js/charts.js";
import { accountTypeLabel, esc, freqLabel, hexToRgba, renderGroupedCategoryOptions } from "../js/shared.js";

const mState = {
  tab: "accounts",
  accounts: [],
  categories: [],
  txFilters: {
    search: "",
    account_id: "",
    category_ids: [],
    direction: "",
    fixed_filter: "all",
    amazon_filter: "all",
    date_from: "",
    date_to: "",
    min_amount: "",
    max_amount: "",
    sort: "date_desc",
    limit: 50,
    offset: 0,
  },
  txItems: [],
  txTotal: 0,
  txSummary: null,
  invFilters: {
    account_id: "",
    security_id: "",
    period: "1y",
  },
};

const TAB_TITLES = {
  accounts: ["Comptes", "Statut en temps réel & trésorerie"],
  transactions: ["Opérations", "Recherche rapide, filtres & notes"],
  investments: ["Actions & ETF", "Portefeuille boursier & cours"],
  more: ["Plus", "Immobilier, abonnements & outils"],
};

function mToast(msg, type = "info") {
  const box = document.getElementById("m-toast-container");
  if (!box) return;
  const el = document.createElement("div");
  el.className = `m-toast ${type}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function closeSheet() {
  const root = document.getElementById("m-sheet-root");
  if (root) root.innerHTML = "";
}

function hasOpenSheet() {
  const root = document.getElementById("m-sheet-root");
  return Boolean(root && root.children.length > 0);
}

function openSheet(titleHtml, bodyHtml, onMount = null) {
  const root = document.getElementById("m-sheet-root");
  root.innerHTML = `
    <div class="m-sheet-backdrop" id="m-sheet-backdrop">
      <div class="m-sheet" role="dialog" aria-modal="true">
        <div class="m-sheet-handle"></div>
        <div class="m-sheet-header">
          <div style="min-width:0;flex:1;">${titleHtml}</div>
          <button type="button" class="m-icon-btn" id="m-sheet-close" style="width:32px;height:32px;font-size:0.9rem;" aria-label="Fermer">✕</button>
        </div>
        <div class="m-sheet-body">${bodyHtml}</div>
      </div>
    </div>`;
  const backdrop = document.getElementById("m-sheet-backdrop");
  backdrop?.addEventListener("click", (e) => {
    if (e.target === backdrop) closeSheet();
  });
  document.getElementById("m-sheet-close")?.addEventListener("click", closeSheet);
  if (onMount) onMount(backdrop);
}

function switchMobileTab(tab) {
  closeSheet();
  mState.tab = tab;
  document.querySelectorAll("#m-tabbar .m-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  const [title, sub] = TAB_TITLES[tab] || ["HAFinance", ""];
  document.getElementById("m-page-title").textContent = title;
  document.getElementById("m-page-sub").textContent = sub;
  window.scrollTo({ top: 0, behavior: "instant" });
  renderMobileTab();
}

// Expose Android WebView back-button hook (returns true if handled inside the app)
window.hfHandleBack = () => {
  if (hasOpenSheet()) {
    closeSheet();
    return true;
  }
  if (mState.tab !== "accounts") {
    switchMobileTab("accounts");
    return true;
  }
  return false;
};

// Expose pull-to-refresh hook for Android SwipeRefreshLayout
window.hfRefresh = async () => {
  await renderMobileTab();
};

async function renderMobileTab() {
  const root = document.getElementById("m-root");
  try {
    if (mState.tab === "accounts") await renderAccountsView(root);
    else if (mState.tab === "transactions") await renderTransactionsView(root);
    else if (mState.tab === "investments") await renderInvestmentsView(root);
    else await renderMoreView(root);
  } catch (err) {
    root.innerHTML = `
      <div class="m-card" style="text-align:center;padding:24px;">
        <div class="negative" style="font-weight:700;margin-bottom:6px;">Connexion au serveur impossible</div>
        <div class="muted" style="font-size:0.82rem;margin-bottom:14px;">${esc(err.message)}</div>
        <button type="button" class="m-btn m-btn-sm" id="m-retry-btn">↻ Réessayer</button>
      </div>`;
    document.getElementById("m-retry-btn")?.addEventListener("click", renderMobileTab);
  }
}

// ---------------------------------------------------------------------------
// 1. COMPTES (Statut des comptes, patrimoine & prévision fin de mois)
// ---------------------------------------------------------------------------
async function renderAccountsView(root) {
  root.innerHTML = `<div class="m-loading">Chargement des comptes...</div>`;
  const data = await api.dashboard();
  mState.accounts = data.accounts || [];
  const s = data.summary || {};
  const cf = data.cash_forecast || {};
  const realEstate = data.real_estate || [];
  const netImmo = (s.real_estate_total || 0) - (s.loans_total || 0);
  const totalAssets = s.assets_total ?? ((s.cash_total || 0) + (s.investments_total || 0) + (s.real_estate_total || 0));

  const expiringHtml = (data.expiring_connections || []).length
    ? `<div class="m-card" style="border-color:rgba(245,158,11,0.55);background:rgba(245,158,11,0.08);">
        <div style="font-size:0.82rem;">⚠️ Consentement bancaire bientôt expiré : <strong>${esc(data.expiring_connections.map((c) => `${c.aspsp_name} (${c.days_left}j)`).join(", "))}</strong></div>
      </div>`
    : "";

  const accRows = mState.accounts
    .map((a) => {
      const upd = a.balance_updated_at ? `• Màj ${fmtDate(a.balance_updated_at)}` : "";
      return `
      <div class="m-row clickable m-acc-link" data-kind="${esc(a.account_type)}" data-id="${a.id}">
        <div class="m-row-main">
          <div class="m-row-title">${esc(a.name)}</div>
          <div class="m-row-meta">
            <span class="m-badge m-badge-${esc(a.account_type)}">${accountTypeLabel(a.account_type)}</span>
            <span>${esc(a.institution)} ${upd}</span>
          </div>
        </div>
        <div class="m-row-right">
          <div class="m-amount ${a.balance < 0 ? "negative" : ""}">${fmtEur(a.balance)} <span class="muted">›</span></div>
        </div>
      </div>`;
    })
    .join("");

  const reRows = realEstate
    .map(
      (re) => `
      <div class="m-row clickable m-acc-link" data-kind="real_estate">
        <div class="m-row-main">
          <div class="m-row-title">🏡 ${esc(re.name)}</div>
          <div class="m-row-meta">
            <span class="m-badge m-badge-savings">Immobilier</span>
            <span>${re.valuation_date ? `Estimé le ${fmtDate(re.valuation_date)}` : "Estimation"}</span>
          </div>
        </div>
        <div class="m-row-right">
          <div class="m-amount positive">${fmtEur(re.estimated_value)} <span class="muted">›</span></div>
        </div>
      </div>`
    )
    .join("");

  const upcoming = (cf.upcoming_30d || []).slice(0, 5);
  const upcomingHtml = upcoming.length
    ? upcoming
        .map(
          (u) => `
        <div class="m-row">
          <div class="m-row-main">
            <div class="m-row-title">${esc(u.name)}</div>
            <div class="m-row-meta">
              <span class="dot" style="background:${esc(u.category_color)}"></span>
              <span>${fmtDate(u.next_expected_date)} (${u.days_until === 0 ? "aujourd'hui" : `J-${u.days_until}`})</span>
              <span class="m-badge">${freqLabel(u.frequency)}</span>
            </div>
          </div>
          <div class="m-row-right">
            <div class="m-amount negative">-${fmtEur(u.expected_amount)}</div>
          </div>
        </div>`
        )
        .join("")
    : `<div class="muted" style="font-size:0.82rem;padding:6px 0;">Aucune échéance fixe confirmée dans les 30 prochains jours.</div>`;

  root.innerHTML = `
    ${expiringHtml}
    <div class="m-hero">
      <div class="m-hero-label">Patrimoine Net</div>
      <div class="m-hero-value ${(s.net_worth || 0) >= 0 ? "positive" : "negative"}">${fmtEur(s.net_worth || 0)}</div>
      <div class="m-hero-sub">Actifs ${fmtEur(totalAssets)} − Dettes ${fmtEur(s.loans_total || 0)}</div>
      <div class="m-kpi-row">
        <div class="m-kpi-tile" id="m-tile-cash" style="cursor:pointer;">
          <div class="lbl">Liquidités</div>
          <div class="val">${fmtEur(s.cash_total || 0)}</div>
        </div>
        <div class="m-kpi-tile" id="m-tile-inv" style="cursor:pointer;">
          <div class="lbl">Bourse</div>
          <div class="val positive">${fmtEur(s.investments_total || 0)}</div>
        </div>
        <div class="m-kpi-tile" id="m-tile-immo" style="cursor:pointer;">
          <div class="lbl">Immo net</div>
          <div class="val ${netImmo >= 0 ? "positive" : "negative"}">${fmtEur(netImmo)}</div>
        </div>
      </div>
    </div>

    <div class="m-card">
      <div class="m-section-head">
        <h2 class="m-section-title">Mes comptes (${mState.accounts.length + realEstate.length})</h2>
        <span class="muted" style="font-size:0.74rem;">Toucher pour ouvrir</span>
      </div>
      <div class="m-list">
        ${accRows || reRows ? accRows + reRows : `<div class="muted" style="font-size:0.84rem;padding:12px 0;">Aucun compte configuré.</div>`}
      </div>
    </div>

    <div class="m-card">
      <div class="m-section-head">
        <h2 class="m-section-title">🔮 Fin de mois & Échéances (30 j)</h2>
        <span class="m-badge">${cf.days_left_in_month ?? 0} j restants</span>
      </div>
      <div class="m-kpi-row-2" style="margin-bottom:10px;">
        <div class="m-kpi-tile">
          <div class="lbl">Reste à vivre estimé</div>
          <div class="val ${(cf.projected_month_end_cash ?? s.cash_total) >= 0 ? "positive" : "negative"}">${fmtEur(cf.projected_month_end_cash ?? s.cash_total)}</div>
        </div>
        <div class="m-kpi-tile">
          <div class="lbl">Fixes à venir (30 j)</div>
          <div class="val negative">-${fmtEur(cf.upcoming_30d_total || 0)}</div>
        </div>
      </div>
      <div class="m-list">${upcomingHtml}</div>
    </div>
  `;

  document.getElementById("m-tile-cash")?.addEventListener("click", () => {
    mState.txFilters.account_id = "";
    mState.txFilters.offset = 0;
    switchMobileTab("transactions");
  });
  document.getElementById("m-tile-inv")?.addEventListener("click", () => switchMobileTab("investments"));
  document.getElementById("m-tile-immo")?.addEventListener("click", () => switchMobileTab("more"));

  root.querySelectorAll(".m-acc-link").forEach((row) => {
    row.addEventListener("click", () => {
      const kind = row.dataset.kind;
      const id = row.dataset.id || "";
      if (kind === "investment") {
        mState.invFilters.account_id = id;
        mState.invFilters.security_id = "";
        switchMobileTab("investments");
      } else if (kind === "loan" || kind === "real_estate") {
        switchMobileTab("more");
      } else {
        mState.txFilters.account_id = id;
        mState.txFilters.offset = 0;
        switchMobileTab("transactions");
      }
    });
  });
}

// ---------------------------------------------------------------------------
// 2. OPÉRATIONS (Trouver une transaction ultra rapidement)
// ---------------------------------------------------------------------------
function countAdvancedFilters() {
  const f = mState.txFilters;
  let n = 0;
  if (f.account_id) n++;
  if ((f.category_ids || []).length) n++;
  if (f.date_from || f.date_to) n++;
  if (f.min_amount || f.max_amount) n++;
  if (f.sort && f.sort !== "date_desc") n++;
  return n;
}

async function renderTransactionsView(root) {
  if (!mState.accounts.length || !mState.categories.length) {
    const [accs, cats] = await Promise.all([api.accounts(), api.categories()]);
    mState.accounts = accs;
    mState.categories = cats;
  }

  const f = mState.txFilters;
  const advCount = countAdvancedFilters();
  const isAllQuick = !f.direction && f.amazon_filter === "all" && f.fixed_filter === "all";

  root.innerHTML = `
    <div class="m-search-sticky">
      <div class="m-search-box">
        <span style="opacity:0.65;">🔍</span>
        <input type="search" id="m-tx-search" placeholder="Rechercher tiers, libellé, note, Amazon, IBAN..." value="${esc(f.search)}" autocomplete="off" />
        <button type="button" class="m-search-clear ${f.search ? "" : "hidden"}" id="m-tx-search-clear" aria-label="Effacer">✕</button>
      </div>
      <div class="m-chips-row">
        <button type="button" class="m-chip ${isAllQuick ? "active" : ""}" data-quick="all">Tout</button>
        <button type="button" class="m-chip ${f.direction === "expense" ? "active" : ""}" data-quick="expense">Dépenses −</button>
        <button type="button" class="m-chip ${f.direction === "income" ? "active" : ""}" data-quick="income">Revenus +</button>
        <button type="button" class="m-chip ${f.amazon_filter === "amazon" ? "active" : ""}" data-quick="amazon">📦 Amazon</button>
        <button type="button" class="m-chip ${f.fixed_filter === "fixed" ? "active" : ""}" data-quick="fixed">🔁 Fixes</button>
        <button type="button" class="m-chip ${advCount > 0 ? "active" : ""}" id="m-btn-tx-filters">⚙ Filtres${advCount ? ` (${advCount})` : ""}</button>
      </div>
    </div>
    <div id="m-tx-summary" class="m-summary-strip"></div>
    <div id="m-tx-list"><div class="m-loading">Recherche en cours...</div></div>
  `;

  const searchInput = document.getElementById("m-tx-search");
  const clearBtn = document.getElementById("m-tx-search-clear");
  let debounceTimer = null;

  const refreshList = async (append = false) => {
    const listEl = document.getElementById("m-tx-list");
    const sumEl = document.getElementById("m-tx-summary");
    if (!append) {
      mState.txFilters.offset = 0;
      mState.txItems = [];
      if (listEl) listEl.innerHTML = `<div class="m-loading">Chargement...</div>`;
    }
    const resp = await api.transactions(mState.txFilters);
    mState.txTotal = resp.total || 0;
    mState.txSummary = resp.summary || { total_income: 0, total_expenses: 0, net_total: 0 };
    mState.txItems = append ? [...mState.txItems, ...(resp.items || [])] : (resp.items || []);

    const activeAcc = f.account_id ? mState.accounts.find((a) => String(a.id) === String(f.account_id)) : null;
    const accTag = activeAcc ? ` • <strong>${esc(activeAcc.name)}</strong>` : "";
    if (sumEl) {
      sumEl.innerHTML = `
        <span><strong>${mState.txTotal}</strong> opération(s)${accTag}</span>
        <span>
          <span class="positive">+${fmtEur(mState.txSummary.total_income)}</span>
          /
          <span class="negative">-${fmtEur(mState.txSummary.total_expenses)}</span>
        </span>`;
    }

    if (!listEl) return;
    if (!mState.txItems.length) {
      listEl.innerHTML = `
        <div class="m-card" style="text-align:center;padding:28px 16px;">
          <div class="muted" style="margin-bottom:10px;">Aucune opération trouvée.</div>
          <button type="button" class="m-btn m-btn-secondary m-btn-sm" id="m-tx-empty-reset">↺ Réinitialiser les filtres</button>
        </div>`;
      document.getElementById("m-tx-empty-reset")?.addEventListener("click", () => {
        resetTxFilters();
        renderTransactionsView(root);
      });
      return;
    }

    const cardsHtml = mState.txItems
      .map((t) => {
        const col = t.category_color || "#64748b";
        const pillBg = hexToRgba(col, 0.14);
        const pillBorder = hexToRgba(col, 0.42);
        return `
        <div class="m-tx-card" data-tx-id="${t.id}">
          <div class="m-row-main">
            <div class="m-row-title">${esc(t.counterparty || "—")}</div>
            <div class="m-tx-desc">${esc(t.description || "")}</div>
            ${t.notes ? `<div class="m-tx-note">📝 ${esc(t.notes)}</div>` : ""}
            <div class="m-row-meta" style="margin-top:6px;">
              <span>${fmtDate(t.booking_date)}</span>
              <span class="m-cat-pill" style="background:${pillBg};border-color:${pillBorder};">
                <span class="dot" style="background:${esc(col)};width:7px;height:7px;"></span>
                ${esc(t.category_name)}
              </span>
              ${t.is_fixed ? `<span class="m-badge m-badge-savings">🔁 Fixe</span>` : ""}
            </div>
          </div>
          <div class="m-row-right">
            <div class="m-amount ${t.amount >= 0 ? "positive" : "negative"}">${t.amount >= 0 ? "+" : ""}${fmtEur(t.amount)}</div>
            <div class="muted" style="font-size:0.69rem;margin-top:3px;">${esc(t.account_name)}</div>
          </div>
        </div>`;
      })
      .join("");

    const hasMore = mState.txItems.length < mState.txTotal;
    listEl.innerHTML =
      cardsHtml +
      (hasMore
        ? `<button type="button" class="m-btn m-btn-secondary m-btn-full" id="m-tx-more" style="margin-top:4px;">Charger plus (${mState.txItems.length}/${mState.txTotal})</button>`
        : "");

    listEl.querySelectorAll(".m-tx-card").forEach((card) => {
      card.addEventListener("click", () => openMobileTxDetail(Number(card.dataset.txId), () => refreshList(false)));
    });
    document.getElementById("m-tx-more")?.addEventListener("click", () => {
      mState.txFilters.offset = mState.txItems.length;
      refreshList(true);
    });
  };

  searchInput?.addEventListener("input", () => {
    mState.txFilters.search = searchInput.value;
    clearBtn?.classList.toggle("hidden", !searchInput.value);
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => refreshList(false), 260);
  });

  clearBtn?.addEventListener("click", () => {
    searchInput.value = "";
    mState.txFilters.search = "";
    clearBtn.classList.add("hidden");
    refreshList(false);
    searchInput.focus();
  });

  root.querySelectorAll(".m-chip[data-quick]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const q = btn.dataset.quick;
      if (q === "all") {
        f.direction = "";
        f.amazon_filter = "all";
        f.fixed_filter = "all";
      } else if (q === "expense") {
        f.direction = f.direction === "expense" ? "" : "expense";
      } else if (q === "income") {
        f.direction = f.direction === "income" ? "" : "income";
      } else if (q === "amazon") {
        f.amazon_filter = f.amazon_filter === "amazon" ? "all" : "amazon";
      } else if (q === "fixed") {
        f.fixed_filter = f.fixed_filter === "fixed" ? "all" : "fixed";
      }
      renderTransactionsView(root);
    });
  });

  document.getElementById("m-btn-tx-filters")?.addEventListener("click", () => {
    openTxFiltersSheet(() => renderTransactionsView(root));
  });

  await refreshList(false);
}

function resetTxFilters() {
  mState.txFilters = {
    search: "",
    account_id: "",
    category_ids: [],
    direction: "",
    fixed_filter: "all",
    amazon_filter: "all",
    date_from: "",
    date_to: "",
    min_amount: "",
    max_amount: "",
    sort: "date_desc",
    limit: 50,
    offset: 0,
  };
}

function openTxFiltersSheet(onApply) {
  const f = mState.txFilters;
  const checkAccs = mState.accounts.filter((a) => a.account_type === "checking" || a.account_type === "savings");
  const accOpts = checkAccs
    .map((a) => `<option value="${a.id}" ${String(a.id) === String(f.account_id) ? "selected" : ""}>${esc(a.name)}</option>`)
    .join("");
  const selCats = new Set((f.category_ids || []).map(String));
  const catChips = mState.categories
    .map((c) => {
      const active = selCats.has(String(c.id));
      return `
        <button type="button" class="m-cat-toggle ${active ? "checked" : ""}" data-cid="${c.id}"
          style="${active ? `background:${hexToRgba(c.color, 0.2)};border-color:${esc(c.color)};` : ""}">
          <span class="dot" style="background:${esc(c.color)}"></span>
          ${esc(c.name)}
        </button>`;
    })
    .join("");

  const body = `
    <div class="m-field">
      <label>Compte bancaire</label>
      <select id="mf-acc"><option value="">Tous les comptes</option>${accOpts}</select>
    </div>
    <div class="m-field">
      <label>Période (Du → Au)</label>
      <div class="m-chips-row" style="padding:0 0 8px;">
        <button type="button" class="m-chip mf-preset" data-p="30d">30 j</button>
        <button type="button" class="m-chip mf-preset" data-p="90d">90 j</button>
        <button type="button" class="m-chip mf-preset" data-p="month">Ce mois</button>
        <button type="button" class="m-chip mf-preset" data-p="ytd">Cette année</button>
        <button type="button" class="m-chip mf-preset" data-p="clear">Tout</button>
      </div>
      <div class="m-kpi-row-2">
        <input type="date" id="mf-from" value="${esc(f.date_from)}" />
        <input type="date" id="mf-to" value="${esc(f.date_to)}" />
      </div>
    </div>
    <div class="m-field">
      <label>Montant (€ min / max)</label>
      <div class="m-kpi-row-2">
        <input type="number" step="any" min="0" id="mf-min" placeholder="Min €" value="${esc(f.min_amount)}" />
        <input type="number" step="any" min="0" id="mf-max" placeholder="Max €" value="${esc(f.max_amount)}" />
      </div>
    </div>
    <div class="m-field">
      <label>Tri</label>
      <select id="mf-sort">
        <option value="date_desc" ${f.sort === "date_desc" ? "selected" : ""}>Plus récentes d'abord</option>
        <option value="date_asc" ${f.sort === "date_asc" ? "selected" : ""}>Plus anciennes d'abord</option>
        <option value="amount_desc" ${f.sort === "amount_desc" ? "selected" : ""}>Plus gros montants</option>
        <option value="amount_asc" ${f.sort === "amount_asc" ? "selected" : ""}>Plus petits montants</option>
      </select>
    </div>
    <div class="m-field">
      <label>Catégories (multi-sélection)</label>
      <div class="m-cat-grid" id="mf-cats">${catChips}</div>
    </div>
    <div class="m-kpi-row-2" style="margin-top:6px;">
      <button type="button" class="m-btn m-btn-secondary" id="mf-reset">↺ Réinitialiser</button>
      <button type="button" class="m-btn" id="mf-apply">✓ Appliquer</button>
    </div>
  `;

  openSheet(`<div class="m-section-title">⚙ Filtres avancés</div>`, body, (sheet) => {
    sheet.querySelectorAll(".m-cat-toggle").forEach((b) => {
      b.addEventListener("click", () => {
        b.classList.toggle("checked");
        const c = mState.categories.find((x) => String(x.id) === b.dataset.cid);
        if (b.classList.contains("checked") && c) {
          b.style.background = hexToRgba(c.color, 0.2);
          b.style.borderColor = c.color;
        } else {
          b.style.background = "";
          b.style.borderColor = "";
        }
      });
    });

    sheet.querySelectorAll(".mf-preset").forEach((b) => {
      b.addEventListener("click", () => {
        const now = new Date();
        const pad2 = (n) => String(n).padStart(2, "0");
        const iso = (d) => `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
        const p = b.dataset.p;
        let df = "";
        let dt = "";
        if (p === "30d") { df = iso(new Date(now - 30 * 86400000)); dt = iso(now); }
        else if (p === "90d") { df = iso(new Date(now - 90 * 86400000)); dt = iso(now); }
        else if (p === "month") { df = `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-01`; dt = iso(now); }
        else if (p === "ytd") { df = `${now.getFullYear()}-01-01`; dt = iso(now); }
        sheet.querySelector("#mf-from").value = df;
        sheet.querySelector("#mf-to").value = dt;
      });
    });

    sheet.querySelector("#mf-reset")?.addEventListener("click", () => {
      resetTxFilters();
      closeSheet();
      onApply();
    });

    sheet.querySelector("#mf-apply")?.addEventListener("click", () => {
      f.account_id = sheet.querySelector("#mf-acc").value;
      f.date_from = sheet.querySelector("#mf-from").value;
      f.date_to = sheet.querySelector("#mf-to").value;
      f.min_amount = sheet.querySelector("#mf-min").value;
      f.max_amount = sheet.querySelector("#mf-max").value;
      f.sort = sheet.querySelector("#mf-sort").value;
      f.category_ids = Array.from(sheet.querySelectorAll(".m-cat-toggle.checked")).map((b) => b.dataset.cid);
      f.offset = 0;
      closeSheet();
      onApply();
    });
  });
}

async function openMobileTxDetail(txId, onChanged) {
  openSheet(`<div class="m-section-title">Chargement...</div>`, `<div class="m-loading">Récupération des détails...</div>`);
  try {
    const [tx, categories] = await Promise.all([
      api.txDetail(txId),
      mState.categories.length ? Promise.resolve(mState.categories) : api.categories(),
    ]);
    mState.categories = categories;
    const isExp = Number(tx.amount || 0) < 0;
    const cp = tx.counterparty_account || {};
    const amz = tx.amazon_match;
    const sepa = tx.sepa_references || {};
    const catOpts = renderGroupedCategoryOptions(categories, tx.category_id);

    const amzLinks = Array.isArray(amz?.item_links) ? amz.item_links : [];
    const amzHtml = amz
      ? `<div class="m-detail-box" style="border-color:rgba(245,158,11,0.45);">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;">
            <div class="m-detail-lbl" style="margin:0;">📦 Commande Amazon</div>
            ${amz.order_url ? `<a class="m-btn m-btn-secondary m-btn-sm" href="${esc(amz.order_url)}" target="_blank" rel="noopener noreferrer" style="padding:3px 8px;font-size:0.72rem;">Commande ↗</a>` : ""}
          </div>
          ${amz.order_id ? `<div style="font-size:0.78rem;margin-bottom:6px;"><code>${esc(amz.order_id)}</code></div>` : ""}
          ${
            amzLinks.length
              ? `<div style="display:flex;flex-direction:column;gap:6px;">
                  ${amzLinks
                    .map(
                      (it) => `<a href="${esc(it.url)}" target="_blank" rel="noopener noreferrer" style="color:var(--primary);text-decoration:none;font-size:0.84rem;font-weight:500;">• ${esc(it.name)} ↗</a>`
                    )
                    .join("")}
                </div>`
              : ""
          }
        </div>`
      : "";

    const hasSepa = Boolean(sepa.mandate_id || sepa.creditor_id || sepa.end_to_end_id);
    const sepaHtml = hasSepa
      ? `<div class="m-detail-box">
          <div class="m-detail-lbl">🏦 Références SEPA</div>
          <div style="display:flex;flex-direction:column;gap:6px;font-size:0.8rem;">
            ${
              sepa.mandate_id
                ? `<div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
                    <span><span class="muted">Mandat :</span> <code>${esc(sepa.mandate_id)}</code></span>
                    <button type="button" class="m-btn m-btn-secondary m-btn-sm m-sepa-filter" data-q="${esc(sepa.mandate_id)}" style="padding:2px 7px;font-size:0.72rem;">🔍</button>
                  </div>`
                : ""
            }
            ${
              sepa.creditor_id
                ? `<div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
                    <span><span class="muted">Gläubiger :</span> <code>${esc(sepa.creditor_id)}</code></span>
                    <button type="button" class="m-btn m-btn-secondary m-btn-sm m-sepa-filter" data-q="${esc(sepa.creditor_id)}" style="padding:2px 7px;font-size:0.72rem;">🔍</button>
                  </div>`
                : ""
            }
            ${sepa.end_to_end_id ? `<div><span class="muted">E-Ref :</span> <code>${esc(sepa.end_to_end_id)}</code></div>` : ""}
          </div>
        </div>`
      : "";

    const titleHtml = `
      <div style="font-weight:750;font-size:1rem;word-break:break-word;">${esc(tx.counterparty || "Opération")}</div>
      <div class="muted" style="font-size:0.76rem;margin-top:2px;">
        ${fmtDate(tx.booking_date)} • ${esc(tx.account_name)}
        ${tx.is_fixed ? ` • <span class="positive">🔁 Fixe</span>` : ""}
      </div>
    `;

    const bodyHtml = `
      <div style="text-align:center;padding:4px 0;">
        <div class="${isExp ? "negative" : "positive"}" style="font-size:1.75rem;font-weight:800;font-variant-numeric:tabular-nums;">
          ${tx.amount >= 0 ? "+" : ""}${fmtEur(tx.amount)}
        </div>
      </div>

      <div class="m-field" style="margin-bottom:0;">
        <label>Catégorie</label>
        <select id="md-cat">${catOpts}</select>
        <button type="button" class="m-btn m-btn-secondary m-btn-sm" id="md-rule-btn" style="margin-top:6px;">⚡ Toujours classer ce tiers ainsi</button>
      </div>

      <div class="m-field" style="margin-bottom:0;">
        <label>📝 Note personnelle</label>
        <textarea id="md-notes" rows="2" placeholder="Ajouter une note...">${esc(tx.notes || "")}</textarea>
        <button type="button" class="m-btn m-btn-secondary m-btn-sm" id="md-save-note" style="margin-top:6px;">💾 Enregistrer la note</button>
      </div>

      ${amzHtml}

      <div class="m-detail-box">
        <div class="m-detail-lbl">Libellé complet</div>
        <div class="m-detail-val" style="white-space:pre-wrap;">${esc(tx.description || "—")}</div>
      </div>

      <div class="m-detail-box">
        <div class="m-detail-lbl">${isExp ? "📥 Compte destinataire" : "📤 Compte émetteur"}</div>
        <div class="m-detail-val">
          <strong>${esc(cp.matched_account_name || cp.name || tx.counterparty || "—")}</strong>
          ${cp.matched_account_name ? `<span class="m-badge m-badge-savings" style="margin-left:5px;">Mon compte</span>` : ""}
          ${cp.iban ? `<div style="margin-top:3px;"><code style="font-size:0.76rem;">${esc(cp.iban)}</code></div>` : `<div class="muted" style="font-size:0.75rem;margin-top:2px;">IBAN non renseigné</div>`}
        </div>
      </div>

      ${sepaHtml}
    `;

    openSheet(titleHtml, bodyHtml, (sheet) => {
      sheet.querySelector("#md-cat")?.addEventListener("change", async (e) => {
        await api.updateTxCategory(tx.id, e.target.value);
        tx.category_id = Number(e.target.value);
        mToast("Catégorie mise à jour.", "success");
        if (onChanged) onChanged();
      });

      sheet.querySelector("#md-save-note")?.addEventListener("click", async () => {
        const val = sheet.querySelector("#md-notes")?.value ?? "";
        await api.patchTransaction(tx.id, { notes: val });
        mToast(val.trim() ? "Note enregistrée." : "Note effacée.", "success");
        if (onChanged) onChanged();
      });

      sheet.querySelector("#md-rule-btn")?.addEventListener("click", async () => {
        const cid = Number(sheet.querySelector("#md-cat")?.value || tx.category_id);
        const cat = categories.find((c) => Number(c.id) === cid);
        if (!cat) return;
        const defPat = (tx.counterparty || tx.description || "").trim().slice(0, 40);
        const pat = window.prompt(`Motif pour classer automatiquement dans « ${cat.name} » :`, defPat);
        if (!pat || !pat.trim()) return;
        await api.createRule({
          name: `Auto: ${pat.trim().slice(0, 36)}`,
          pattern: pat.trim(),
          match_field: tx.counterparty ? "counterparty" : "any",
          category_id: cid,
          priority: 15,
          is_regex: false,
        });
        await api.updateTxCategory(tx.id, cid);
        const res = await api.applyRules();
        mToast(`Règle créée (${res.updated || 0} op. classée(s)) !`, "success");
        closeSheet();
        if (onChanged) onChanged();
      });

      sheet.querySelectorAll(".m-sepa-filter").forEach((b) => {
        b.addEventListener("click", () => {
          mState.txFilters.search = b.dataset.q || "";
          mState.txFilters.offset = 0;
          closeSheet();
          switchMobileTab("transactions");
        });
      });
    });
  } catch (err) {
    mToast(err.message || "Erreur chargement détails.", "error");
    closeSheet();
  }
}

// ---------------------------------------------------------------------------
// 3. ACTIONS & ETF (Statut des positions & évolution pondérée)
// ---------------------------------------------------------------------------
async function renderInvestmentsView(root) {
  root.innerHTML = `<div class="m-loading">Chargement du portefeuille...</div>`;
  const f = mState.invFilters;
  const [portfolio, accounts, histResp] = await Promise.all([
    api.portfolio(f.account_id),
    mState.accounts.length ? Promise.resolve(mState.accounts) : api.accounts(),
    api.investmentsHistory({ period: f.period, securityId: f.security_id, accountId: f.account_id }),
  ]);
  mState.accounts = accounts;
  const invAccounts = accounts.filter((a) => a.account_type === "investment");

  const accChips = [
    `<button type="button" class="m-chip ${!f.account_id ? "active" : ""}" data-inv-acc="">Tous (${invAccounts.length})</button>`,
    ...invAccounts.map(
      (a) =>
        `<button type="button" class="m-chip ${String(f.account_id) === String(a.id) ? "active" : ""}" data-inv-acc="${a.id}">${esc(a.name)}</button>`
    ),
  ].join("");

  const periodChips = [
    ["1m", "1M"], ["3m", "3M"], ["6m", "6M"], ["1y", "1A"], ["3y", "3A"], ["5y", "5A"], ["max", "Max"],
  ]
    .map(
      ([val, lbl]) =>
        `<button type="button" class="m-chip ${f.period === val ? "active" : ""}" data-inv-p="${val}" style="padding:5px 10px;">${lbl}</button>`
    )
    .join("");

  const holdingsHtml = (portfolio.holdings || []).length
    ? portfolio.holdings
        .map((h) => {
          const isSel = String(f.security_id) === String(h.security_id);
          const qtyTxt = Number(h.quantity || 0).toFixed(4).replace(/\.?0+$/, "");
          const pnlSign = h.unrealized_pnl >= 0 ? "+" : "";
          const pnlCls = h.unrealized_pnl >= 0 ? "positive" : "negative";
          return `
          <div class="m-holding-card ${isSel ? "selected" : ""}" data-sec-id="${h.security_id}">
            <div class="m-holding-top">
              <div class="m-row-main">
                <div class="m-row-title">${esc(h.name)}</div>
                <div class="m-row-meta">
                  <code>${esc(h.isin)}</code>
                  <span>• ${esc(h.account_name)}</span>
                </div>
              </div>
              <div class="m-row-right">
                <div class="m-amount">${fmtEur(h.market_value)}</div>
                <div class="${pnlCls}" style="font-size:0.78rem;font-weight:700;">
                  ${pnlSign}${fmtEur(h.unrealized_pnl)} (${pnlSign}${h.unrealized_pnl_pct}%)
                </div>
              </div>
            </div>
            <div class="m-holding-bottom">
              <span><strong>${qtyTxt}</strong> parts</span>
              <span>PRU : <strong>${fmtEur(h.avg_cost)}</strong></span>
              <span>Cours : <strong>${fmtEur(h.current_price)}</strong></span>
            </div>
          </div>`;
        })
        .join("")
    : `<div class="m-card muted" style="text-align:center;padding:24px;">Aucune position boursière enregistrée.</div>`;

  root.innerHTML = `
    <div class="m-chips-row" style="padding-top:0;margin-bottom:8px;">${accChips}</div>

    <div class="m-hero">
      <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
        <div>
          <div class="m-hero-label">Portefeuille Bourse</div>
          <div class="m-hero-value">${fmtEur(portfolio.total_value || 0)}</div>
          <div class="${(portfolio.total_pnl || 0) >= 0 ? "positive" : "negative"}" style="font-weight:750;font-size:0.92rem;">
            ${(portfolio.total_pnl || 0) >= 0 ? "+" : ""}${fmtEur(portfolio.total_pnl || 0)} (${(portfolio.total_pnl_pct || 0) >= 0 ? "+" : ""}${portfolio.total_pnl_pct || 0} %)
          </div>
        </div>
        <button type="button" class="m-btn m-btn-secondary m-btn-sm" id="m-btn-refresh-prices">↻ Cours</button>
      </div>
      <div class="m-kpi-row-2" style="margin-top:12px;">
        <div class="m-kpi-tile">
          <div class="lbl">Investi (PRU)</div>
          <div class="val">${fmtEur(portfolio.total_cost || 0)}</div>
        </div>
        <div class="m-kpi-tile">
          <div class="lbl">Dividendes reçus</div>
          <div class="val positive">${fmtEur(portfolio.total_dividends || 0)}</div>
        </div>
      </div>
    </div>

    <div class="m-card">
      <div class="m-section-head">
        <h2 class="m-section-title">📈 Évolution pondérée</h2>
        ${f.security_id ? `<button type="button" class="m-btn m-btn-secondary m-btn-sm" id="m-inv-show-all" style="padding:3px 8px;font-size:0.72rem;">← Tous</button>` : ""}
      </div>
      <div class="m-chips-row" style="padding:0 0 8px;">${periodChips}</div>
      ${renderSecurityPriceChart(histResp, { mode: "weighted" })}
    </div>

    <div class="m-section-head" style="padding:0 2px;">
      <h2 class="m-section-title">Positions (${(portfolio.holdings || []).length})</h2>
      <span class="muted" style="font-size:0.74rem;">Toucher pour filtrer la courbe</span>
    </div>
    ${holdingsHtml}
  `;

  root.querySelectorAll("[data-inv-acc]").forEach((b) => {
    b.addEventListener("click", () => {
      f.account_id = b.dataset.invAcc;
      f.security_id = "";
      renderInvestmentsView(root);
    });
  });

  root.querySelectorAll("[data-inv-p]").forEach((b) => {
    b.addEventListener("click", () => {
      f.period = b.dataset.invP;
      renderInvestmentsView(root);
    });
  });

  document.getElementById("m-inv-show-all")?.addEventListener("click", () => {
    f.security_id = "";
    renderInvestmentsView(root);
  });

  root.querySelectorAll(".m-holding-card").forEach((card) => {
    card.addEventListener("click", () => {
      const sid = card.dataset.secId;
      f.security_id = String(f.security_id) === String(sid) ? "" : sid;
      renderInvestmentsView(root);
    });
  });

  document.getElementById("m-btn-refresh-prices")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "⏳...";
    try {
      const res = await api.refreshPrices(false);
      mToast(res.message || "Cours mis à jour !", res.status === "error" ? "error" : "success");
      renderInvestmentsView(root);
    } catch (err) {
      mToast(err.message, "error");
      btn.disabled = false;
      btn.textContent = "↻ Cours";
    }
  });
}

// ---------------------------------------------------------------------------
// 4. PLUS (Immobilier & Crédit, Abonnements par fréquence, Outils Android)
// ---------------------------------------------------------------------------
async function renderMoreView(root) {
  root.innerHTML = `<div class="m-loading">Chargement...</div>`;
  const [loans, realEstate, rec] = await Promise.all([
    api.loans(),
    api.realEstate(),
    api.recurring(12),
  ]);

  const totalRe = realEstate.reduce((acc, r) => acc + Number(r.estimated_value || 0), 0);
  const totalLoan = loans.reduce((acc, l) => acc + Number(l.computed?.current_balance || 0), 0);
  const equity = totalRe - totalLoan;

  const loansHtml = loans
    .map((l) => {
      const c = l.computed || {};
      return `
      <div class="m-detail-box" style="margin-top:8px;">
        <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;">
          <strong>${esc(l.name)}</strong>
          <strong class="negative">-${fmtEur(c.current_balance)}</strong>
        </div>
        <div class="m-progress"><div class="m-progress-fill" style="width:${Math.min(100, c.progress_pct || 0)}%;"></div></div>
        <div class="muted" style="font-size:0.75rem;display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;">
          <span>Taux ${c.current_rate}% • ${fmtEur(c.monthly_payment)}/mois</span>
          <span>Fin : <strong>${fmtDate(c.payoff_date)}</strong> (${c.progress_pct}%)</span>
        </div>
      </div>`;
    })
    .join("");

  const freqSpecs = [
    ["monthly", "📅 Mensuelles", "/mois"],
    ["quarterly", "📆 Trimestrielles", "/trim."],
    ["yearly", "🗓️ Annuelles", "/an"],
    ["weekly", "⏱️ Hebdomadaires", "/sem."],
  ];
  const recBlocks = freqSpecs
    .map(([key, title, unit]) => {
      const items = (rec.confirmed || [])
        .filter((r) => r.frequency === key)
        .sort((a, b) => Number(b.expected_amount || 0) - Number(a.expected_amount || 0));
      if (!items.length) return "";
      const sum = items.reduce((acc, r) => acc + Number(r.expected_amount || 0), 0);
      return `
      <details class="m-collapse" style="border-top:1px solid var(--border);padding-top:8px;margin-top:8px;">
        <summary>
          <span>${title} <span class="m-badge">${items.length}</span></span>
          <span class="negative">-${fmtEur(sum)}${unit}</span>
        </summary>
        <div class="m-list" style="margin-top:6px;">
          ${items
            .map(
              (r) => `
            <div class="m-row">
              <div class="m-row-main">
                <div class="m-row-title">${esc(r.name)}</div>
                <div class="m-row-meta">
                  <span class="dot" style="background:${esc(r.category_color)}"></span>
                  <span>${esc(r.category_name)} • Prochain ${fmtDate(r.next_expected_date)}</span>
                </div>
              </div>
              <div class="m-row-right">
                <div class="m-amount negative">-${fmtEur(r.expected_amount)}</div>
              </div>
            </div>`
            )
            .join("")}
        </div>
      </details>`;
    })
    .join("");

  const hasAndroidBridge = Boolean(window.HAFinanceAndroid && typeof window.HAFinanceAndroid.openSettings === "function");

  root.innerHTML = `
    <div class="m-card">
      <div class="m-section-head">
        <h2 class="m-section-title">🏠 Immobilier & Crédit</h2>
      </div>
      <div class="m-kpi-row">
        <div class="m-kpi-tile">
          <div class="lbl">Valeur bien</div>
          <div class="val positive">${fmtEur(totalRe)}</div>
        </div>
        <div class="m-kpi-tile">
          <div class="lbl">Crédit restant</div>
          <div class="val negative">-${fmtEur(totalLoan)}</div>
        </div>
        <div class="m-kpi-tile">
          <div class="lbl">Équité nette</div>
          <div class="val ${equity >= 0 ? "positive" : "negative"}">${fmtEur(equity)}</div>
        </div>
      </div>
      ${loansHtml || `<div class="muted" style="font-size:0.82rem;margin-top:8px;">Aucun crédit enregistré.</div>`}
    </div>

    <div class="m-card">
      <div class="m-section-head">
        <h2 class="m-section-title">🔁 Charges fixes confirmées</h2>
        <strong class="negative">-${fmtEur(rec.summary?.monthly_total || 0)}/mois</strong>
      </div>
      <div class="muted" style="font-size:0.78rem;">Total annuel estimé : <strong>-${fmtEur(rec.summary?.yearly_total || 0)}/an</strong></div>
      ${recBlocks || `<div class="muted" style="font-size:0.82rem;margin-top:8px;">Aucun abonnement confirmé.</div>`}
    </div>

    <div class="m-card">
      <div class="m-section-head">
        <h2 class="m-section-title">⚙️ Outils & Application</h2>
      </div>
      <div style="display:flex;flex-direction:column;gap:8px;">
        ${hasAndroidBridge ? `<button type="button" class="m-btn m-btn-secondary m-btn-full" id="m-android-settings">📱 Paramètres serveur & Biométrie Android</button>` : ""}
        <a class="m-btn m-btn-secondary m-btn-full" href="${esc(api.backupDbUrl())}" download>💾 Télécharger sauvegarde (.db)</a>
        <a class="m-btn m-btn-secondary m-btn-full" href="../">🖥️ Ouvrir l'interface complète (Desktop)</a>
      </div>
    </div>
  `;

  document.getElementById("m-android-settings")?.addEventListener("click", () => {
    window.HAFinanceAndroid?.openSettings();
  });
}

// ---------------------------------------------------------------------------
// Bootstrap
// ---------------------------------------------------------------------------
function initMobileApp() {
  if (localStorage.getItem("hf_theme") === "light") {
    document.body.classList.add("light");
  }

  document.querySelectorAll("#m-tabbar .m-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchMobileTab(btn.dataset.tab));
  });

  document.getElementById("m-btn-theme")?.addEventListener("click", () => {
    document.body.classList.toggle("light");
    localStorage.setItem("hf_theme", document.body.classList.contains("light") ? "light" : "dark");
  });

  document.getElementById("m-btn-sync")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.classList.add("spinning");
    btn.disabled = true;
    try {
      const res = await api.ebSync();
      mToast(res.message || "Synchronisation terminée.", res.status === "error" ? "error" : "success");
      await renderMobileTab();
    } catch (err) {
      mToast(err.message || "Erreur de synchronisation.", "error");
    } finally {
      btn.classList.remove("spinning");
      btn.disabled = false;
    }
  });

  renderMobileTab();
}

initMobileApp();
