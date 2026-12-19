import { api } from "../api.js";
import { computeLinearRegression, fmtDate, fmtEur, fmtMonth, renderCategoryTrendLineChart, renderGroupedStackedBarChart } from "../charts.js";
import { accountTypeLabel, applyCategoryTintToRowAndSelect, blendWithThemeSurface, categoryRowStyle, categorySelectStyle, esc, freqLabel, hexToRgba, mountDateRangeCalendar, renderCurrentTab, renderGroupedCategoryOptions, setBanner, state, switchTab, toast } from "../shared.js";
import { openTransactionModal } from "./tx_modal.js";

export async function renderAnalytics() {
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

