import { api } from "../api.js";
import { fmtDate, fmtEur, renderDonutChart } from "../charts.js";
import { accountTypeLabel, applyCategoryTintToRowAndSelect, blendWithThemeSurface, categoryRowStyle, categorySelectStyle, esc, freqLabel, hexToRgba, mountDateRangeCalendar, renderCurrentTab, renderGroupedCategoryOptions, setBanner, state, switchTab, toast } from "../shared.js";
import { openTransactionModal } from "./tx_modal.js";
import { openCreateRecurringModal } from "./recurring_modal.js";

export async function renderRecurring() {
  const root = document.getElementById("view-root");
  const actions = document.getElementById("topbar-actions");
  actions.innerHTML = `
    <button class="btn btn-sm" id="btn-rec-add-manual">+ Ajouter un abonnement</button>
    <select id="rec-months-select" style="width:auto;min-width:190px;padding:6px 10px;">
      <option value="12" ${state.recurringMonths === 12 ? "selected" : ""}>12 derniers mois (actifs)</option>
      <option value="24" ${state.recurringMonths === 24 ? "selected" : ""}>24 derniers mois</option>
      <option value="0" ${state.recurringMonths === 0 ? "selected" : ""}>Tout l'historique</option>
    </select>
    <button class="btn btn-secondary btn-sm" id="btn-rec-refresh">↻ Re-détecter</button>
    <button class="btn btn-danger btn-sm" id="btn-rec-reset" title="Remettre à zéro pour re-détecter proprement">↺ Réinitialiser</button>`;
  document.getElementById("btn-rec-add-manual")?.addEventListener("click", () => {
    openCreateRecurringModal({
      initialTxIds: [],
      onCreated: () => renderRecurring(),
    });
  });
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
              <tr class="tx-clickable-row rec-tx-item" data-tx-id="${t.id}" title="Cliquer pour ouvrir le détail complet de cette transaction">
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

  const freqSectionsSpec = (isIncome) => [
    { key: "monthly", icon: "📅", title: isIncome ? "Revenus mensuels" : "Dépenses mensuelles", unit: "/mois", badgeCls: isIncome ? "badge-savings" : "badge-checking" },
    { key: "quarterly", icon: "📆", title: isIncome ? "Revenus trimestriels" : "Dépenses trimestrielles", unit: "/trim.", badgeCls: "badge-investment" },
    { key: "yearly", icon: "🗓️", title: isIncome ? "Revenus annuels" : "Dépenses annuelles", unit: "/an", badgeCls: "badge-savings" },
    { key: "weekly", icon: "⏱️", title: isIncome ? "Revenus hebdomadaires" : "Dépenses hebdomadaires", unit: "/sem.", badgeCls: "badge-loan" },
  ];

  const renderConfirmedRow = (r, isMonthly, isIncome) => {
    const sign = isIncome ? "+" : "-";
    const amtCls = isIncome ? "positive" : "negative";
    const secondColVal = isMonthly
      ? `${fmtEur(Number(r.monthly_equivalent || 0) * 12)}/an`
      : `${fmtEur(r.monthly_equivalent)}/mois`;
    return `
      <tr class="rec-conf-row" data-freq="${esc(r.frequency)}">
        <td>
          <div style="font-weight:600;">
            ${esc(r.name)}
            ${r.is_overdue ? `<span class="badge badge-loan" style="margin-left:6px;">⚠️ ${isIncome ? "Plus de versement récent" : "Plus de débit récent"}</span>` : ""}
          </div>
          <div class="muted" style="font-size:0.76rem;display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <span>Motif : <code>${esc(r.match_pattern)}</code> • ${r.occurrences || 0} op.</span>
            <button type="button" class="btn btn-ghost btn-sm btn-toggle-rec-tx" data-target="conf-tx-${r.id}" style="padding:2px 7px;font-size:0.73rem;">👁 Voir (${(r.transactions || []).length})</button>
          </div>
        </td>
        <td><span class="dot" style="background:${esc(r.category_color)}"></span> ${esc(r.category_name)}</td>
        <td style="white-space:nowrap;">${esc(fmtDate(r.next_expected_date))}</td>
        <td class="num ${amtCls}" style="font-weight:700;">${sign}${fmtEur(r.expected_amount)}</td>
        <td class="num muted">${secondColVal}</td>
        <td class="num" style="white-space:nowrap;">
          <button class="btn btn-secondary btn-sm btn-rec-edit" data-id="${r.id}" data-name="${esc(r.name)}" data-pattern="${esc(r.match_pattern)}" title="Modifier le motif de détection (ex: numéro de contrat)">✏️</button>
          <button class="btn btn-secondary btn-sm btn-rec-archive" data-id="${r.id}" data-active="false" title="Marquer comme terminé / résilié">📦 Terminer</button>
          <button class="btn btn-danger btn-sm btn-rec-del" data-id="${r.id}">×</button>
        </td>
      </tr>
      <tr id="conf-tx-${r.id}" class="hidden rec-conf-detail" data-freq="${esc(r.frequency)}">
        <td colspan="6" style="padding:4px 8px 12px;border-bottom:1px solid var(--border);">${renderTxMiniTable(r.transactions)}</td>
      </tr>`;
  };

  const renderConfirmedTables = (items, isIncome) => {
    const sign = isIncome ? "+" : "-";
    const amtCls = isIncome ? "positive" : "negative";
    return freqSectionsSpec(isIncome)
      .map((spec) => {
        const group = items
          .filter((r) => r.frequency === spec.key)
          .sort((a, b) => Number(b.expected_amount || 0) - Number(a.expected_amount || 0));
        if (!group.length) return "";
        const isMonthly = spec.key === "monthly";
        const sumPeriod = group.reduce((acc, r) => acc + Number(r.expected_amount || 0), 0);
        const sumMonthly = group.reduce((acc, r) => acc + Number(r.monthly_equivalent || 0), 0);
        const sumYearly = sumMonthly * 12;
        const summaryPill = isMonthly
          ? `<strong class="${amtCls}">${sign}${fmtEur(sumPeriod)}/mois</strong> <span class="muted" style="font-size:0.8rem;">(${fmtEur(sumYearly)}/an)</span>`
          : `<strong class="${amtCls}">${sign}${fmtEur(sumPeriod)}${spec.unit}</strong> <span class="muted" style="font-size:0.8rem;">(lissé : ${fmtEur(sumMonthly)}/mois • ${fmtEur(sumYearly)}/an)</span>`;

        return `
        <div class="card rec-freq-card" data-freq="${spec.key}" style="margin-bottom:16px;">
          <details open>
            <summary style="cursor:pointer;list-style:none;display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;user-select:none;">
              <div style="display:flex;align-items:center;gap:8px;">
                <span class="rec-chev muted" style="font-size:0.85rem;">▾</span>
                <strong style="font-size:1.05rem;">${spec.icon} ${spec.title}</strong>
                <span class="badge ${spec.badgeCls}">${group.length} ${isIncome ? "source(s)" : "contrat(s)"}</span>
              </div>
              <div class="num">${summaryPill}</div>
            </summary>
            <div class="table-wrap" style="margin-top:12px;">
              <table>
                <thead>
                  <tr>
                    <th>${isIncome ? "Revenu fixe / Source" : "Abonnement / Contrat"}</th>
                    <th>Catégorie</th>
                    <th>Prochaine échéance</th>
                    <th class="num">Montant (${spec.unit.slice(1)})</th>
                    <th class="num">${isMonthly ? "Total/an" : "Lissé/mois"}</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>${group.map((r) => renderConfirmedRow(r, isMonthly, isIncome)).join("")}</tbody>
                <tfoot>
                  <tr style="font-weight:700;border-top:2px solid var(--border);">
                    <td colspan="3">Total ${spec.title.toLowerCase()} (${group.length})</td>
                    <td class="num ${amtCls}">${sign}${fmtEur(sumPeriod)}</td>
                    <td class="num muted">${isMonthly ? `${fmtEur(sumYearly)}/an` : `${fmtEur(sumMonthly)}/mois`}</td>
                    <td></td>
                  </tr>
                </tfoot>
              </table>
            </div>
          </details>
        </div>`;
      })
      .join("");
  };

  const confirmedIncomes = data.confirmed_incomes || [];
  const confirmedIncomeTablesHtml = confirmedIncomes.length
    ? renderConfirmedTables(confirmedIncomes, true)
    : "";

  // Category breakdown of active fixed expenses normalized to monthly equivalent
  const catBuckets = new Map();
  (data.confirmed || []).forEach((r) => {
    const monthly = Number(r.monthly_equivalent || 0);
    if (monthly <= 0) return;
    const key = r.category_name || "Non catégorisé";
    if (!catBuckets.has(key)) {
      catBuckets.set(key, {
        name: key,
        color: r.category_color || "#64748b",
        total: 0,
        count: 0,
      });
    }
    const b = catBuckets.get(key);
    b.total = Math.round((b.total + monthly) * 100) / 100;
    b.count += 1;
  });
  const fixedCatBreakdown = Array.from(catBuckets.values()).sort((a, b) => b.total - a.total);
  const fixedCatTotal = fixedCatBreakdown.reduce((acc, c) => acc + c.total, 0);

  const fixedDonutCardHtml = fixedCatBreakdown.length
    ? `
    <div class="card" style="margin-bottom:20px;">
      <div class="section-header" style="margin-bottom:12px;flex-wrap:wrap;gap:8px;">
        <div>
          <h2 style="margin:0;">🍩 Répartition des coûts fixes par catégorie (lissé au mois)</h2>
          <div class="muted" style="font-size:0.8rem;">Inclut les abonnements hebdomadaires (×52/12), mensuels, trimestriels (÷3) et annuels (÷12)</div>
        </div>
        <span class="badge badge-checking">${fixedCatBreakdown.length} catégorie(s) • ${fmtEur(fixedCatTotal)}/mois</span>
      </div>
      <div class="grid-2" style="align-items:center;">
        <div class="step-box" style="margin-bottom:0;">
          ${renderDonutChart(
            fixedCatBreakdown.map((c) => ({ name: esc(c.name), total: c.total, color: c.color })),
            "Fixes / mois"
          )}
        </div>
        <div class="step-box" style="margin-bottom:0;max-height:260px;overflow-y:auto;">
          ${fixedCatBreakdown
            .map((c) => {
              const pct = fixedCatTotal > 0 ? ((c.total / fixedCatTotal) * 100).toFixed(1) : "0.0";
              return `
              <div class="account-row" style="padding:7px 0;">
                <div style="flex:1;min-width:0;">
                  <div style="display:flex;align-items:center;gap:7px;">
                    <span class="dot" style="background:${esc(c.color)}"></span>
                    <strong style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(c.name)}</strong>
                    <span class="badge">${c.count}</span>
                  </div>
                  <div class="progress-track" style="height:5px;margin:5px 0 2px;">
                    <div class="progress-fill" style="width:${Math.min(100, Number(pct))}%;background:${esc(c.color)};"></div>
                  </div>
                </div>
                <div style="text-align:right;margin-left:12px;white-space:nowrap;">
                  <div class="num negative" style="font-weight:700;">-${fmtEur(c.total)}/mois</div>
                  <div class="muted" style="font-size:0.74rem;">${pct}% • ${fmtEur(c.total * 12)}/an</div>
                </div>
              </div>`;
            })
            .join("")}
        </div>
      </div>
    </div>`
    : "";

  const confirmedTablesHtml = data.confirmed.length
    ? renderConfirmedTables(data.confirmed, false)
    : `<div class="card" style="margin-bottom:20px;">
        <div class="section-header"><h2>✓ Mes dépenses récurrentes confirmées (0)</h2></div>
        <div class="muted" style="text-align:center;padding:22px;">Confirme tes premières dépenses récurrentes ci-dessus ou clique sur « + Ajouter un abonnement ».</div>
      </div>`;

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
                    <td class="num muted">${a.direction === "income" ? "+" : "-"}${fmtEur(a.expected_amount)}</td>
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
        <div class="kpi-sub">${fmtEur(s.yearly_total)}/an • ${s.confirmed_count} abonnement(s)</div>
      </div>
      ${
        s.income_confirmed_count > 0
          ? `<div class="card kpi-card">
              <div class="kpi-label">Revenus fixes mensuels (confirmés)</div>
              <div class="kpi-value positive">+${fmtEur(s.income_monthly_total || 0)}</div>
              <div class="kpi-sub">+${fmtEur(s.income_yearly_total || 0)}/an • ${s.income_confirmed_count} source(s)</div>
            </div>`
          : `<div class="card kpi-card">
              <div class="kpi-label">Total annuel estimé</div>
              <div class="kpi-value">-${fmtEur(s.yearly_total)}</div>
              <div class="kpi-sub">Sur 12 mois</div>
            </div>`
      }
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

    ${fixedDonutCardHtml}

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

    ${confirmedIncomeTablesHtml}

    ${confirmedTablesHtml}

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

  document.querySelectorAll(".rec-tx-item").forEach((row) => {
    row.addEventListener("click", () => {
      const txId = Number(row.dataset.txId);
      if (txId) openTransactionModal(txId);
    });
  });
}

