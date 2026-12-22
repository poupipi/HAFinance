import { api } from "../api.js";
import { fmtDate, fmtEur, fmtMonth, renderDonutChart } from "../charts.js";
import { TX_TYPE_LIST, TX_TYPE_META, accountTypeLabel, applyCategoryTintToRowAndSelect, blendWithThemeSurface, categoryRowStyle, categorySelectStyle, esc, freqLabel, hexToRgba, mountDateRangeCalendar, renderCurrentTab, renderGroupedCategoryOptions, setBanner, state, switchTab, toast, txTypeBadgeHtml } from "../shared.js";
import { openTransactionModal } from "./tx_modal.js";
import { openCreateRecurringModal } from "./recurring_modal.js";

export async function renderTransactions() {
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
  document.getElementById("btn-tx-go-ai")?.addEventListener("click", () => {
    state.syncSubTab = "categories";
    switchTab("sync");
  });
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

  const selectedTxTypes = (state.txFilters.tx_types || []).filter((k) => Boolean(TX_TYPE_META[k]));
  const selectedTxTypeSet = new Set(selectedTxTypes);
  const multiTypeOptsHtml = TX_TYPE_LIST.map((tm) => {
    const checked = selectedTxTypeSet.has(tm.key);
    return `
      <label class="multi-cat-opt" style="${checked ? `background:${hexToRgba(tm.color, 0.16)};` : ""}">
        <input type="checkbox" class="tx-type-multi-chk" value="${tm.key}" ${checked ? "checked" : ""} />
        <span>${tm.icon}</span>
        <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(tm.label)}</span>
      </label>`;
  }).join("");
  let multiTypeTriggerHtml = `<span>Tous les types</span>`;
  if (selectedTxTypes.length === 1) {
    const tm = TX_TYPE_META[selectedTxTypes[0]];
    multiTypeTriggerHtml = `<span style="display:inline-flex;align-items:center;gap:5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${tm.icon} <strong>${esc(tm.short)}</strong></span>`;
  } else if (selectedTxTypes.length > 1) {
    const icons = selectedTxTypes
      .slice(0, 3)
      .map((k) => TX_TYPE_META[k].icon)
      .join("");
    multiTypeTriggerHtml = `<span style="display:inline-flex;align-items:center;gap:5px;">${icons} <strong>${selectedTxTypes.length} types</strong></span>`;
  }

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
  for (const tk of selectedTxTypes) {
    const tm = TX_TYPE_META[tk];
    activeChips.push(`
      <span class="filter-chip" style="background:${hexToRgba(tm.color, 0.14)};border-color:${hexToRgba(tm.color, 0.45)};">
        ${tm.icon} ${esc(tm.label)}
        <button type="button" class="btn-rm-type-chip" data-tx-type="${esc(tk)}" title="Retirer ce type">×</button>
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
  const amzChipLabels = {
    amazon: "📦 Commandes Amazon",
    amazon_matched: "📦 Amazon (avec produits)",
    amazon_unmatched: "📦 Amazon (sans produits)",
    non_amazon: "Hors Amazon",
  };
  if (state.txFilters.amazon_filter && state.txFilters.amazon_filter !== "all") {
    activeChips.push(`
      <span class="filter-chip" style="border-color:rgba(245,158,11,0.55);background:rgba(245,158,11,0.12);">
        ${amzChipLabels[state.txFilters.amazon_filter] || "Amazon"}
        <button type="button" id="btn-clear-amz-filter" title="Retirer le filtre Amazon">×</button>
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
          <td style="width:32px;padding-right:4px;">
            <input type="checkbox" class="tx-bulk-chk" data-tx-id="${t.id}" data-counterparty="${esc(t.counterparty || "")}" data-is-recurring="${t.is_recurring_item ? "1" : "0"}" style="width:auto;cursor:pointer;" aria-label="Sélectionner l'opération ${t.id}" />
          </td>
          <td style="white-space:nowrap;">${esc(fmtDate(t.booking_date))}</td>
          <td>
            <div style="font-weight:600;display:flex;align-items:center;gap:5px;">
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:440px;">${esc(t.counterparty || "—")}</span>
              ${t.is_fixed ? `<span title="${esc(t.recurring_name || "Coût fixe / Abonnement")}" style="font-size:0.8rem;opacity:0.88;flex-shrink:0;">🔁</span>` : ""}
            </div>
            <div class="muted" style="font-size:0.77rem;max-width:460px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(t.description)}</div>
            ${t.notes ? `<div style="font-size:0.75rem;color:var(--primary, #60a5fa);margin-top:2px;max-width:460px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${esc(t.notes)}">📝 ${esc(t.notes)}</div>` : ""}
          </td>
          <td style="width:215px;">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:5px;margin-bottom:3px;">
              <span class="muted" style="font-size:0.73rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:125px;" title="${esc(t.account_name)}">${esc(t.account_name)}</span>
              ${txTypeBadgeHtml(t.tx_type, true)}
            </div>
            <select class="tx-cat-select" data-tx-id="${t.id}" style="width:100%;min-width:165px;padding:4px 7px;font-size:0.8rem;${categorySelectStyle(rowCat)}">
              ${selectOpts}
            </select>
          </td>
          <td class="num ${t.amount >= 0 ? "positive" : "negative"}" style="font-weight:700;white-space:nowrap;">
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

  const bulkCatOpts = renderGroupedCategoryOptions(categories, null);
  const listViewHtml = `
    <div id="tx-bulk-bar" class="step-box bulk-action-bar hidden">
      <div style="font-size:0.86rem;font-weight:600;">
        ☑ <span id="tx-bulk-count">0</span> opération(s) sélectionnée(s)
      </div>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <select id="tx-bulk-cat" style="min-width:200px;padding:5px 8px;font-size:0.84rem;">
          <option value="">— Choisir la catégorie à appliquer —</option>
          ${bulkCatOpts}
        </select>
        <button type="button" class="btn btn-sm" id="btn-tx-bulk-apply">✓ Appliquer en masse</button>
        <button type="button" class="btn btn-secondary btn-sm hidden" id="btn-tx-bulk-recurring">🔁 Créer un abonnement</button>
        <button type="button" class="btn btn-ghost btn-sm" id="btn-tx-bulk-clear">Annuler</button>
      </div>
    </div>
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
          <tr>
            <th style="width:32px;padding-right:4px;">
              <input type="checkbox" id="tx-bulk-all" title="Tout sélectionner sur cette page" style="width:auto;cursor:pointer;" />
            </th>
            <th>Date</th><th>Tiers & Libellé</th><th>Compte / Catégorie</th><th class="num">Montant</th>
          </tr>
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
        <input type="text" id="tx-search" placeholder="Rechercher tiers, libellé, note, IBAN ou Mandatsreferenz..." value="${esc(state.txFilters.search)}" />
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
        <div class="multi-cat-wrap" id="tx-type-multi-wrap">
          <button type="button" class="multi-cat-trigger" id="tx-type-multi-btn" title="${selectedTxTypes.length ? esc(selectedTxTypes.map((k) => TX_TYPE_META[k].label).join(", ")) : "Filtrer par type automatique (Virement interne, Achat, Entrée, Actions, Crédit)"}">
            ${multiTypeTriggerHtml}
            <span style="opacity:0.7;font-size:0.75rem;">▾</span>
          </button>
          <div class="multi-cat-panel hidden" id="tx-type-multi-panel">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;padding:2px 4px 8px;border-bottom:1px solid var(--border);margin-bottom:4px;">
              <button type="button" class="btn btn-ghost btn-sm" id="btn-type-multi-clear" style="padding:3px 8px;font-size:0.75rem;">Tout décocher</button>
              <button type="button" class="btn btn-sm" id="btn-type-multi-apply" style="padding:3px 10px;font-size:0.75rem;">✓ Appliquer</button>
            </div>
            ${multiTypeOptsHtml}
          </div>
        </div>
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
        <select id="tx-amazon-filter">
          <option value="all" ${(state.txFilters.amazon_filter || "all") === "all" ? "selected" : ""}>Amazon : Tous</option>
          <option value="amazon" ${state.txFilters.amazon_filter === "amazon" ? "selected" : ""}>📦 Commandes Amazon uniquement</option>
          <option value="amazon_matched" ${state.txFilters.amazon_filter === "amazon_matched" ? "selected" : ""}>📦 Amazon rapprochées (avec produits)</option>
          <option value="amazon_unmatched" ${state.txFilters.amazon_filter === "amazon_unmatched" ? "selected" : ""}>📦 Amazon non rapprochées</option>
          <option value="non_amazon" ${state.txFilters.amazon_filter === "non_amazon" ? "selected" : ""}>Hors Amazon</option>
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
  const readCheckedTxTypes = () =>
    Array.from(document.querySelectorAll(".tx-type-multi-chk:checked")).map((chk) => chk.value);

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
    state.txFilters.tx_types = readCheckedTxTypes();
    state.txFilters.direction = document.getElementById("tx-dir-filter").value;
    state.txFilters.fixed_filter = document.getElementById("tx-fixed-filter").value;
    state.txFilters.amazon_filter = document.getElementById("tx-amazon-filter").value;
    state.txFilters.min_amount = document.getElementById("tx-min-amt").value;
    state.txFilters.max_amount = document.getElementById("tx-max-amt").value;
    state.txFilters.sort = document.getElementById("tx-sort-filter").value;
    state.txFilters.offset = 0;
    renderTransactions();
  };
  document.getElementById("btn-tx-filter")?.addEventListener("click", () => applyFilter());
  document.getElementById("btn-tx-reset")?.addEventListener("click", () => {
    state.txFilters = {
      account_id: "", category_ids: [], tx_types: [], period: "", date_from: "", date_to: "", search: "",
      direction: "", fixed_filter: "all", amazon_filter: "all", min_amount: "", max_amount: "", sort: "date_desc", limit: 100, offset: 0,
    };
    renderTransactions();
  });
  document.getElementById("tx-period-filter")?.addEventListener("change", () => applyFilter("period"));
  ["tx-acc-filter", "tx-dir-filter", "tx-fixed-filter", "tx-amazon-filter", "tx-sort-filter"].forEach((id) => {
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

  // Multi-type & multi-category dropdown toggles & click-outside auto-apply
  const mtWrap = document.getElementById("tx-type-multi-wrap");
  const mtPanel = document.getElementById("tx-type-multi-panel");
  const mtBtn = document.getElementById("tx-type-multi-btn");
  let mtDirty = false;
  const mcWrap = document.getElementById("tx-cat-multi-wrap");
  const mcPanel = document.getElementById("tx-cat-multi-panel");
  const mcBtn = document.getElementById("tx-cat-multi-btn");
  let mcDirty = false;
  if (window._hfMultiCatOutsideHandler) {
    document.removeEventListener("click", window._hfMultiCatOutsideHandler);
  }
  mtBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    drPanel?.classList.add("hidden");
    mcPanel?.classList.add("hidden");
    const willClose = !mtPanel.classList.contains("hidden");
    mtPanel.classList.toggle("hidden");
    if (willClose && mtDirty) applyFilter();
  });
  mtPanel?.addEventListener("click", (e) => e.stopPropagation());
  mtPanel?.querySelectorAll(".tx-type-multi-chk").forEach((chk) => {
    chk.addEventListener("change", () => {
      mtDirty = true;
    });
  });
  document.getElementById("btn-type-multi-clear")?.addEventListener("click", () => {
    mtPanel?.querySelectorAll(".tx-type-multi-chk").forEach((chk) => {
      chk.checked = false;
    });
    mtDirty = true;
    applyFilter();
  });
  document.getElementById("btn-type-multi-apply")?.addEventListener("click", () => {
    mtPanel?.classList.add("hidden");
    applyFilter();
  });
  mcBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    drPanel?.classList.add("hidden");
    mtPanel?.classList.add("hidden");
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
    if (mtWrap && !mtWrap.contains(e.target) && mtPanel && !mtPanel.classList.contains("hidden")) {
      mtPanel.classList.add("hidden");
      if (mtDirty) applyFilter();
    }
    if (mcWrap && !mcWrap.contains(e.target) && mcPanel && !mcPanel.classList.contains("hidden")) {
      mcPanel.classList.add("hidden");
      if (mcDirty) applyFilter();
    }
  };
  document.addEventListener("click", window._hfMultiCatOutsideHandler);

  document.querySelectorAll(".btn-rm-type-chip").forEach((btn) =>
    btn.addEventListener("click", () => {
      const rmType = String(btn.dataset.txType);
      state.txFilters.tx_types = (state.txFilters.tx_types || []).filter((k) => k !== rmType);
      state.txFilters.offset = 0;
      renderTransactions();
    })
  );

  document.getElementById("btn-clear-date-range")?.addEventListener("click", () => {
    state.txFilters.date_from = "";
    state.txFilters.date_to = "";
    state.txFilters.offset = 0;
    renderTransactions();
  });
  document.getElementById("btn-clear-amz-filter")?.addEventListener("click", () => {
    state.txFilters.amazon_filter = "all";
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

  // Bulk category editing controls (with Shift+Click range selection)
  const bulkBar = document.getElementById("tx-bulk-bar");
  const bulkCountEl = document.getElementById("tx-bulk-count");
  const bulkAllChk = document.getElementById("tx-bulk-all");
  const bulkRecBtn = document.getElementById("btn-tx-bulk-recurring");
  const bulkChks = Array.from(document.querySelectorAll(".tx-bulk-chk"));
  let lastBulkIdx = -1;

  const normCounterparty = (raw) =>
    String(raw || "")
      .toLowerCase()
      .replace(/ä/g, "ae")
      .replace(/ö/g, "oe")
      .replace(/ü/g, "ue")
      .replace(/ß/g, "ss")
      .replace(/\s+/g, " ")
      .trim();

  const syncBulkBar = () => {
    const checked = bulkChks.filter((c) => c.checked);
    if (bulkCountEl) bulkCountEl.textContent = String(checked.length);
    if (bulkBar) bulkBar.classList.toggle("hidden", checked.length === 0);
    if (bulkAllChk) {
      bulkAllChk.checked = bulkChks.length > 0 && checked.length === bulkChks.length;
      bulkAllChk.indeterminate = checked.length > 0 && checked.length < bulkChks.length;
    }
    if (bulkRecBtn) {
      const noExistingRec = checked.length >= 1 && checked.every((c) => c.dataset.isRecurring === "0");
      const cps = checked.map((c) => normCounterparty(c.dataset.counterparty));
      const sameCp = cps.length >= 1 && cps.every(Boolean) && new Set(cps).size === 1;
      bulkRecBtn.classList.toggle("hidden", !(noExistingRec && sameCp));
    }
  };

  bulkRecBtn?.addEventListener("click", () => {
    const ids = bulkChks.filter((c) => c.checked).map((c) => Number(c.dataset.txId));
    if (!ids.length) return;
    openCreateRecurringModal({
      initialTxIds: ids,
      onCreated: () => renderTransactions(),
    });
  });

  bulkAllChk?.addEventListener("change", () => {
    bulkChks.forEach((c) => {
      c.checked = bulkAllChk.checked;
    });
    syncBulkBar();
  });

  bulkChks.forEach((chk, idx) => {
    chk.addEventListener("click", (e) => {
      e.stopPropagation();
      if (e.shiftKey && lastBulkIdx >= 0 && lastBulkIdx !== idx) {
        const [a, b] = lastBulkIdx < idx ? [lastBulkIdx, idx] : [idx, lastBulkIdx];
        for (let i = a; i <= b; i++) {
          bulkChks[i].checked = chk.checked;
        }
      }
      lastBulkIdx = idx;
      syncBulkBar();
    });
  });

  document.getElementById("btn-tx-bulk-clear")?.addEventListener("click", () => {
    bulkChks.forEach((c) => {
      c.checked = false;
    });
    lastBulkIdx = -1;
    syncBulkBar();
  });

  document.getElementById("btn-tx-bulk-apply")?.addEventListener("click", async () => {
    const ids = bulkChks.filter((c) => c.checked).map((c) => Number(c.dataset.txId));
    const catId = document.getElementById("tx-bulk-cat")?.value;
    if (!ids.length) {
      toast("Aucune opération sélectionnée.", "info");
      return;
    }
    if (!catId) {
      toast("Choisis d'abord une catégorie à appliquer.", "error");
      return;
    }
    try {
      const res = await api.bulkUpdateTxCategory(ids, catId);
      toast(`${res.updated} opération(s) classée(s) dans « ${res.category_name} » !`, "success");
      renderTransactions();
    } catch (err) {
      toast(err.message || "Erreur lors de la mise à jour en masse.", "error");
    }
  });

  document.querySelectorAll(".tx-clickable-row").forEach((row) => {
    row.addEventListener("click", (e) => {
      if (e.target.closest("select, button, input, a")) return;
      openTransactionModal(Number(row.dataset.txId));
    });
  });
}

