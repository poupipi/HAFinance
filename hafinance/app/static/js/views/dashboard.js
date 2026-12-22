import { api } from "../api.js";
import { fmtDate, fmtEur, fmtMonth, renderCashflowChart, renderCashflowForecastChart, renderDonutChart, renderNetWorthChart } from "../charts.js";
import { accountTypeLabel, applyCategoryTintToRowAndSelect, blendWithThemeSurface, categoryRowStyle, categorySelectStyle, esc, freqLabel, hexToRgba, mountDateRangeCalendar, renderCurrentTab, renderGroupedCategoryOptions, setBanner, state, switchTab, toast } from "../shared.js";

export async function renderDashboard() {
  const root = document.getElementById("view-root");
  const actions = document.getElementById("topbar-actions");
  const cfState = state.cashflowForecast;
  const [data, initialForecast] = await Promise.all([
    api.dashboard(),
    api.cashflowForecast({
      days: cfState.days || 60,
      accountId: cfState.account_id || "",
      includeDetectedIncomes: cfState.include_detected_incomes !== false,
    }),
  ]);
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

  const renderForecastBody = (fc) => {
    const fs = fc.summary || {};
    const evs = fc.events || [];
    const alertLevel = fs.alert_level ?? 0;

    const breachHtml = fs.below_threshold
      ? `
      <div style="margin-bottom:12px;padding:10px 14px;border-radius:10px;border:1px solid rgba(239,68,68,0.45);background:rgba(239,68,68,0.1);color:#fca5a5;font-size:0.84rem;">
        ⚠️ <strong>Alerte trésorerie :</strong> le solde prévisionnel passe sous
        <strong>${fmtEur(alertLevel)}</strong> dès le <strong>${esc(fmtDate(fs.first_breach_date))}</strong>
        (point bas estimé : <strong>${fmtEur(fs.min_balance)}</strong> le ${esc(fmtDate(fs.min_balance_date))}).
      </div>`
      : "";

    const sourceBadge = (ev) => {
      if (ev.source_kind === "detected_income") return `<span class="badge badge-savings" title="Revenu régulier détecté automatiquement">Revenu auto</span>`;
      if (ev.source_kind === "detected_transfer") return `<span class="badge" title="Virement permanent récurrent détecté">Virement perm.</span>`;
      const cls = ev.frequency === "yearly" || ev.frequency === "quarterly" ? "badge-loan" : "";
      return `<span class="badge ${cls}">${freqLabel(ev.frequency)}</span>`;
    };

    const eventsTableHtml = evs.length
      ? `
      <details style="margin-top:14px;" ${evs.length <= 12 ? "open" : ""}>
        <summary style="cursor:pointer;font-weight:600;font-size:0.86rem;user-select:none;">
          📋 Calendrier détaillé des ${evs.length} échéance(s) sur ${fc.days} jours
        </summary>
        <div class="table-wrap" style="max-height:280px;overflow-y:auto;margin-top:8px;">
          <table style="font-size:0.81rem;">
            <thead>
              <tr>
                <th>Date</th>
                <th>Opération</th>
                ${fc.selected_account_id === null ? "<th>Compte</th>" : ""}
                <th class="num">Montant</th>
                <th class="num">Solde après</th>
              </tr>
            </thead>
            <tbody>
              ${evs
                .map((ev) => {
                  const isLow = Number(ev.running_balance) < alertLevel;
                  return `
                <tr style="${isLow ? "background:rgba(239,68,68,0.08);" : ""}">
                  <td style="white-space:nowrap;font-weight:600;">
                    ${esc(fmtDate(ev.date))}
                    <span class="muted" style="font-size:0.72rem;">(${ev.days_until === 0 ? "auj." : `J+${ev.days_until}`})</span>
                  </td>
                  <td>
                    <span class="dot" style="background:${esc(ev.category_color || "#64748b")};margin-right:4px;"></span>
                    <strong>${esc(ev.name)}</strong>
                    <span style="margin-left:5px;">${sourceBadge(ev)}</span>
                  </td>
                  ${fc.selected_account_id === null ? `<td class="muted">${esc(ev.account_name || "—")}</td>` : ""}
                  <td class="num ${ev.amount >= 0 ? "positive" : "negative"}" style="font-weight:700;white-space:nowrap;">
                    ${ev.amount >= 0 ? "+" : ""}${fmtEur(ev.amount)}
                  </td>
                  <td class="num ${isLow ? "negative" : ""}" style="font-weight:600;white-space:nowrap;">
                    ${fmtEur(ev.running_balance)}
                  </td>
                </tr>`;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      </details>`
      : `<div class="muted" style="font-size:0.83rem;margin-top:12px;">Aucune échéance fixe prévue sur les ${fc.days} prochains jours pour cette sélection. Confirme tes abonnements dans l'onglet <strong>Abonnements</strong> pour enrichir la prévision.</div>`;

    return `
      ${breachHtml}
      <div class="kpi-grid" style="margin-bottom:12px;">
        <div class="step-box" style="margin-bottom:0;">
          <div class="kpi-label">Solde actuel</div>
          <div style="font-size:1.22rem;font-weight:750;" class="${fs.starting_balance < 0 ? "negative" : ""}">${fmtEur(fs.starting_balance)}</div>
          <div class="muted" style="font-size:0.74rem;">Au ${esc(fmtDate(fc.as_of))}</div>
        </div>
        <div class="step-box" style="margin-bottom:0;${fs.below_threshold ? "border-color:rgba(239,68,68,0.5);" : ""}">
          <div class="kpi-label">Point bas (creux)</div>
          <div style="font-size:1.22rem;font-weight:750;" class="${fs.below_threshold ? "negative" : "positive"}">${fmtEur(fs.min_balance)}</div>
          <div class="muted" style="font-size:0.74rem;">Le ${esc(fmtDate(fs.min_balance_date))}</div>
        </div>
        <div class="step-box" style="margin-bottom:0;">
          <div class="kpi-label">Entrées / Sorties (${fc.days} j)</div>
          <div style="font-size:1.05rem;font-weight:750;">
            <span class="positive">+${fmtEur(fs.total_inflows)}</span>
            <span class="muted"> / </span>
            <span class="negative">-${fmtEur(fs.total_outflows)}</span>
          </div>
          <div class="muted" style="font-size:0.74rem;">${fs.events_count} opération(s) prévue(s)</div>
        </div>
        <div class="step-box" style="margin-bottom:0;">
          <div class="kpi-label">Solde estimé à J+${fc.days}</div>
          <div style="font-size:1.22rem;font-weight:750;" class="${fs.ending_balance >= alertLevel ? "positive" : "negative"}">${fmtEur(fs.ending_balance)}</div>
          <div class="muted" style="font-size:0.74rem;">Variation : ${fs.net_change >= 0 ? "+" : ""}${fmtEur(fs.net_change)}</div>
        </div>
      </div>
      ${renderCashflowForecastChart(fc)}
      ${eventsTableHtml}
    `;
  };

  const fcAccounts = initialForecast.accounts || [];
  const fcAccountOpts = fcAccounts
    .map(
      (a) =>
        `<option value="${a.id}" ${String(cfState.account_id) === String(a.id) ? "selected" : ""}>${esc(a.name)} (${fmtEur(a.balance)})</option>`
    )
    .join("");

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

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header" style="flex-wrap:wrap;gap:10px;margin-bottom:12px;">
        <div>
          <h2 style="margin:0;">🔮 Prévision de trésorerie (30 / 60 / 90 jours)</h2>
          <div class="muted" style="font-size:0.78rem;margin-top:2px;">
            Projette tes revenus fixes, abonnements mensuels, échéances trimestrielles/annuelles et virements permanents par compte
          </div>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <select id="cf-account-select" style="width:auto;min-width:210px;padding:5px 9px;">
            <option value="">Tous les comptes courants (${fcAccounts.length})</option>
            ${fcAccountOpts}
          </select>
          <div style="display:inline-flex;gap:4px;">
            ${[30, 60, 90]
              .map(
                (d) =>
                  `<button type="button" class="btn btn-sm ${(cfState.days || 60) === d ? "" : "btn-secondary"} btn-cf-days" data-days="${d}">${d} j</button>`
              )
              .join("")}
          </div>
          <div style="display:inline-flex;align-items:center;gap:4px;">
            <input type="number" step="50" id="cf-threshold-input" value="${initialForecast.threshold !== null && initialForecast.threshold !== undefined ? esc(initialForecast.threshold) : ""}" placeholder="Seuil €" style="width:92px;padding:5px 7px;font-size:0.82rem;" title="Seuil d'alerte de trésorerie pour ce compte (aussi publié vers Home Assistant)" />
            <button type="button" class="btn btn-secondary btn-sm" id="btn-cf-save-threshold" title="Enregistrer le seuil d'alerte">💾</button>
          </div>
          <label style="display:inline-flex;align-items:center;gap:5px;font-size:0.78rem;color:var(--text-muted);cursor:pointer;">
            <input type="checkbox" id="chk-cf-detected-inc" ${cfState.include_detected_incomes !== false ? "checked" : ""} style="width:auto;" />
            Revenus auto
          </label>
        </div>
      </div>
      <div id="dash-cashflow-forecast-body">
        ${renderForecastBody(initialForecast)}
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="section-header"><h2>📈 Évolution du Patrimoine Net</h2></div>
        ${renderNetWorthChart(data.snapshots, s)}
      </div>
      <div class="card">
        <div class="section-header">
          <h2>Mes comptes</h2>
          <button class="btn btn-secondary btn-sm" id="btn-dash-add-acc">+ Compte</button>
        </div>
        ${accountsHtml}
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

    <div class="card">
      <div class="section-header">
        <h2>Abonnements confirmés ${data.recurring_monthly_total ? `(${fmtEur(data.recurring_monthly_total)}/mois)` : ""}</h2>
        <button class="btn ${data.recurring_proposals_count > 0 ? "" : "btn-secondary"} btn-sm" id="btn-dash-go-rec">
          ${data.recurring_proposals_count > 0 ? `🔔 ${data.recurring_proposals_count} à confirmer` : "Gérer →"}
        </button>
      </div>
      ${recurringHtml}
    </div>
  `;

  const refreshForecast = async () => {
    const bodyEl = document.getElementById("dash-cashflow-forecast-body");
    if (!bodyEl) return;
    bodyEl.style.opacity = "0.6";
    try {
      const fc = await api.cashflowForecast({
        days: cfState.days || 60,
        accountId: cfState.account_id || "",
        includeDetectedIncomes: cfState.include_detected_incomes !== false,
      });
      bodyEl.innerHTML = renderForecastBody(fc);
      const thrInp = document.getElementById("cf-threshold-input");
      if (thrInp) thrInp.value = fc.threshold !== null && fc.threshold !== undefined ? String(fc.threshold) : "";
      document.querySelectorAll(".btn-cf-days").forEach((b) => {
        b.classList.toggle("btn-secondary", Number(b.dataset.days) !== Number(cfState.days));
      });
    } catch (err) {
      toast(err.message, "error");
    } finally {
      bodyEl.style.opacity = "1";
    }
  };

  document.getElementById("cf-account-select")?.addEventListener("change", (e) => {
    cfState.account_id = e.target.value;
    refreshForecast();
  });
  document.querySelectorAll(".btn-cf-days").forEach((btn) => {
    btn.addEventListener("click", () => {
      cfState.days = Number(btn.dataset.days);
      refreshForecast();
    });
  });
  document.getElementById("chk-cf-detected-inc")?.addEventListener("change", (e) => {
    cfState.include_detected_incomes = Boolean(e.target.checked);
    refreshForecast();
  });
  document.getElementById("btn-cf-save-threshold")?.addEventListener("click", async () => {
    const raw = document.getElementById("cf-threshold-input")?.value?.trim() ?? "";
    const val = raw === "" ? null : Number(raw);
    if (val !== null && Number.isNaN(val)) {
      toast("Seuil invalide.", "error");
      return;
    }
    try {
      await api.setCashflowThreshold(cfState.account_id || null, val);
      toast(val === null ? "Seuil d'alerte supprimé." : `Seuil d'alerte enregistré : ${fmtEur(val)}`, "success");
      refreshForecast();
    } catch (err) {
      toast(err.message, "error");
    }
  });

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

