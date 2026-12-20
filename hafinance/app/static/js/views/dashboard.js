import { api } from "../api.js";
import { fmtDate, fmtEur, fmtMonth, renderCashflowChart, renderDonutChart, renderNetWorthChart } from "../charts.js";
import { accountTypeLabel, applyCategoryTintToRowAndSelect, blendWithThemeSurface, categoryRowStyle, categorySelectStyle, esc, freqLabel, hexToRgba, mountDateRangeCalendar, renderCurrentTab, renderGroupedCategoryOptions, setBanner, state, switchTab, toast } from "../shared.js";

export async function renderDashboard() {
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
      <div class="account-row clickable dash-account-link" data-kind="real_estate" title="Ouvrir dans Immobilier & Crédit">
        <div>
          <div class="account-name">${esc(re.name)}</div>
          <div class="account-meta">
            <span class="badge badge-savings">🏠 Immobilier</span>
            ${re.valuation_date ? `Estimé le ${esc(fmtDate(re.valuation_date))}` : "Estimation manuelle"}
          </div>
        </div>
        <div class="num positive" style="font-weight:700;font-size:1rem;">
          ${fmtEur(re.estimated_value)} <span class="muted" style="font-size:0.8rem;margin-left:2px;">→</span>
        </div>
      </div>`
    )
    .join("");

  const accountsHtml = data.accounts.length || realEstateList.length
    ? data.accounts
        .map((a) => {
          const tip =
            a.account_type === "investment"
              ? "Voir ce compte dans Investissements"
              : a.account_type === "loan"
              ? "Voir ce crédit dans Immobilier & Crédit"
              : "Voir les transactions de ce compte";
          return `
      <div class="account-row clickable dash-account-link" data-kind="${esc(a.account_type)}" data-account-id="${a.id}" title="${tip}">
        <div>
          <div class="account-name">${esc(a.name)}</div>
          <div class="account-meta">
            <span class="badge badge-${esc(a.account_type)}">${accountTypeLabel(a.account_type)}</span>
            ${esc(a.institution)} ${a.iban ? `• ${esc(a.iban.slice(-6))}` : ""}
          </div>
        </div>
        <div class="num ${a.balance < 0 ? "negative" : ""}" style="font-weight:700;font-size:1rem;">
          ${fmtEur(a.balance)} <span class="muted" style="font-size:0.8rem;margin-left:2px;">→</span>
        </div>
      </div>`;
        })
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

  const cf = data.cash_forecast || {};
  const upcoming30d = cf.upcoming_30d || [];
  const upcomingHtml = upcoming30d.length
    ? upcoming30d
        .slice(0, 6)
        .map(
          (u) => `
      <div class="account-row" style="padding:7px 0;">
        <div>
          <div style="font-weight:600;font-size:0.88rem;">
            ${esc(u.name)}
            <span class="badge ${u.frequency === "yearly" || u.frequency === "quarterly" ? "badge-loan" : ""}" style="margin-left:4px;">${freqLabel(u.frequency)}</span>
            ${u.in_current_month ? `<span class="badge badge-checking" style="margin-left:3px;">Ce mois</span>` : ""}
          </div>
          <div class="muted" style="font-size:0.76rem;">
            <span class="dot" style="background:${esc(u.category_color)}"></span>
            ${esc(fmtDate(u.next_expected_date))} (${u.days_until === 0 ? "aujourd'hui" : `dans ${u.days_until} j`})
          </div>
        </div>
        <div class="num negative" style="font-weight:700;">-${fmtEur(u.expected_amount)}</div>
      </div>`
        )
        .join("")
    : `<div class="muted" style="font-size:0.83rem;padding:8px 0;">Aucune échéance fixe confirmée dans les 30 prochains jours.</div>`;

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
        <div class="section-header"><h2>📈 Évolution du Patrimoine Net</h2></div>
        ${renderNetWorthChart(data.snapshots, s)}
      </div>
      <div class="card">
        <div class="section-header">
          <h2>🔮 Prévision fin de mois & Échéances (30 j)</h2>
          <span class="badge">${cf.days_left_in_month ?? 0} j restants</span>
        </div>
        <div class="kpi-grid" style="margin-bottom:10px;grid-template-columns:repeat(2,minmax(0,1fr));">
          <div class="step-box" style="margin-bottom:0;">
            <div class="kpi-label">Reste à vivre estimé (fin de mois)</div>
            <div style="font-size:1.25rem;font-weight:750;" class="${(cf.projected_month_end_cash ?? s.cash_total) >= 0 ? "positive" : "negative"}">
              ${fmtEur(cf.projected_month_end_cash ?? s.cash_total)}
            </div>
            <div class="muted" style="font-size:0.74rem;">Solde ${fmtEur(s.cash_total)} − Fixes restants ${fmtEur(cf.remaining_fixed_this_month || 0)}</div>
          </div>
          <div class="step-box" style="margin-bottom:0;">
            <div class="kpi-label">Prélèvements fixes (30 prochains j)</div>
            <div style="font-size:1.25rem;font-weight:750;" class="negative">-${fmtEur(cf.upcoming_30d_total || 0)}</div>
            <div class="muted" style="font-size:0.74rem;">${upcoming30d.length} échéance(s) confirmée(s)</div>
          </div>
        </div>
        ${upcomingHtml}
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="section-header"><h2>Trésorerie mensuelle (6 mois)</h2></div>
        <div class="chart-box">${renderCashflowChart(data.monthly_cashflow)}</div>
      </div>
      <div class="card">
        <div class="section-header"><h2>Dépenses par catégorie (${esc(fmtMonth(data.active_month))})</h2></div>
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

  document.querySelectorAll(".dash-account-link").forEach((row) => {
    row.addEventListener("click", () => {
      const kind = row.dataset.kind;
      const accId = row.dataset.accountId || "";
      if (kind === "investment") {
        state.invFilters.account_id = accId;
        state.invFilters.security_id = "";
        switchTab("investments");
      } else if (kind === "loan" || kind === "real_estate") {
        switchTab("loans");
      } else {
        state.txFilters.account_id = accId;
        state.txFilters.offset = 0;
        state.txViewMode = "list";
        switchTab("transactions");
      }
    });
  });
}

