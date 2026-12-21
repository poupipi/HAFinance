import { api } from "../api.js";
import { enrichLoanExecutedTransactions, fmtDate, fmtDateTime, fmtEur, renderLoanComparisonChart, renderMarketRatesChart } from "../charts.js";
import { accountTypeLabel, applyCategoryTintToRowAndSelect, blendWithThemeSurface, categoryRowStyle, categorySelectStyle, esc, freqLabel, hexToRgba, mountDateRangeCalendar, renderCurrentTab, renderGroupedCategoryOptions, setBanner, state, switchTab, toast } from "../shared.js";
import { openTransactionModal } from "./tx_modal.js";

export async function renderLoans() {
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
        <div id="loan-pending-banner-${loan.id}" class="hidden" style="margin-top:12px;"></div>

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

  // Per-loan interactive state linking simulator chart points <-> executed transactions table
  const loanUiState = new Map();
  const getLoanUi = (loanId) => {
    const key = String(loanId);
    if (!loanUiState.has(key)) {
      loanUiState.set(key, { sim: null, matchedTxs: null, selectedKey: null });
    }
    return loanUiState.get(key);
  };

  const applyLoanTxHighlight = (loanId, txKey, { scrollTable = false } = {}) => {
    const st = getLoanUi(loanId);
    st.selectedKey = txKey || null;
    const container = document.getElementById(`loan-sim-result-${loanId}`);
    if (!container) return;

    // 1. Highlight matching table row
    let matchedRow = null;
    container.querySelectorAll(".loan-tx-row").forEach((tr) => {
      const isMatch = Boolean(st.selectedKey && tr.dataset.txKey === st.selectedKey);
      tr.classList.toggle("is-highlighted", isMatch);
      if (isMatch) matchedRow = tr;
    });
    if (scrollTable && matchedRow) {
      matchedRow.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }

    // 2. Highlight matching point on SVG via top active layer (halo + enlarged dot + callout pill)
    const svg = container.querySelector(".loan-sim-svg");
    const activeLayer = svg?.querySelector(".loan-tx-active-layer");
    if (!svg || !activeLayer) return;
    activeLayer.innerHTML = "";
    if (!st.selectedKey) return;

    const ptEl = Array.from(svg.querySelectorAll(".loan-tx-point")).find(
      (g) => g.dataset.txKey === st.selectedKey
    );
    if (!ptEl) return;

    const px = Number(ptEl.dataset.x);
    const py = Number(ptEl.dataset.y);
    const baseR = Number(ptEl.dataset.r || 4.3);
    const col = ptEl.dataset.color || "#3b82f6";
    const callout = ptEl.dataset.callout || "";

    const ns = "http://www.w3.org/2000/svg";
    const mk = (tag, attrs) => {
      const el = document.createElementNS(ns, tag);
      Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, String(v)));
      return el;
    };

    // Soft outer halo + crisp highlighted dot
    activeLayer.appendChild(mk("circle", { cx: px, cy: py, r: baseR + 4.2, fill: col, opacity: "0.28" }));
    activeLayer.appendChild(mk("circle", { cx: px, cy: py, r: baseR + 1.5, fill: col, stroke: "#ffffff", "stroke-width": "1.6" }));

    // Compact callout badge positioned cleanly inside SVG bounds (viewBox width = 780)
    if (callout) {
      const boxW = Math.max(118, callout.length * 6.4 + 18);
      const boxH = 22;
      let bx = px - boxW / 2;
      bx = Math.max(72, Math.min(760 - boxW, bx));
      const placeBelow = py < 56;
      const by = placeBelow ? py + baseR + 10 : py - baseR - boxH - 10;

      activeLayer.appendChild(
        mk("rect", {
          x: bx.toFixed(1),
          y: by.toFixed(1),
          width: boxW.toFixed(1),
          height: boxH,
          rx: 6,
          fill: "var(--bg-elevated, #0f172a)",
          stroke: col,
          "stroke-width": "1.6",
        })
      );
      const txt = mk("text", {
        x: (bx + boxW / 2).toFixed(1),
        y: (by + 14.5).toFixed(1),
        "text-anchor": "middle",
        "font-size": "10.5",
        "font-weight": "700",
        fill: "var(--text, #f1f5f9)",
      });
      txt.textContent = callout;
      activeLayer.appendChild(txt);
    }
  };

  const renderLoanSimAndHistory = (loanId) => {
    const out = document.getElementById(`loan-sim-result-${loanId}`);
    const st = getLoanUi(loanId);
    if (!out || !st.sim) return;
    const sim = st.sim;
    const cmp = sim.comparison;
    const base = sim.baseline;
    const res = sim.simulated;
    const yrsSaved = Math.floor(cmp.months_saved / 12);
    const mosSaved = cmp.months_saved % 12;
    const savedTimeTxt =
      cmp.months_saved > 0
        ? `-${yrsSaved > 0 ? `${yrsSaved} an${yrsSaved > 1 ? "s" : ""} ` : ""}${mosSaved} mois`
        : "Identique";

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

    const { items: execItems, tiers } = enrichLoanExecutedTransactions(
      st.matchedTxs && st.matchedTxs.length ? st.matchedTxs : [],
      base.past_payments || []
    );

    const txKindBadge = (it) => {
      if (it.kind === "sondertilgung") return `<span class="badge badge-savings">⚡ Sondertilgung</span>`;
      if (it.kind === "interest_only") return `<span class="badge badge-loan">Intérêts intercalaires</span>`;
      return `<span class="badge">Mensualité</span>${it.payment_changed ? ` <span class="badge" style="border:1px solid ${esc(it.color)};color:${esc(it.color)};">↗ Changement</span>` : ""}`;
    };

    const historyTableHtml = execItems.length
      ? `
      <div style="margin-top:16px;padding-top:14px;border-top:1px solid var(--border);">
        <div class="section-header" style="margin-bottom:8px;flex-wrap:wrap;gap:6px;">
          <div>
            <strong style="font-size:0.9rem;">📋 Transactions déjà effectuées (${execItems.length})</strong>
            <span class="muted" style="font-size:0.76rem;margin-left:6px;">
              ${execItems[0].source === "bank" ? "Relevés bancaires rapprochés" : "Échéancier théorique"} • Clique sur une ligne ou un point du graphe pour les mettre en correspondance
            </span>
          </div>
        </div>
        <div class="table-wrap" style="max-height:300px;overflow-y:auto;">
          <table style="font-size:0.81rem;">
            <thead>
              <tr>
                <th style="width:24px;"></th>
                <th>Date</th>
                <th>Type</th>
                <th>Source</th>
                <th class="num">Montant</th>
                <th class="num">Intérêts</th>
                <th class="num">Capital</th>
                <th class="num">Restant dû</th>
                <th style="width:34px;"></th>
              </tr>
            </thead>
            <tbody>
              ${execItems
                .slice()
                .reverse()
                .map((it) => {
                  const isSt = it.kind === "sondertilgung";
                  const dotSize = isSt ? 9 : 6;
                  return `
                <tr class="loan-tx-row" data-loan-id="${esc(loanId)}" data-tx-key="${esc(it.tx_key)}" style="--loan-hl-color:${esc(it.color)};" title="Cliquer pour mettre en valeur ce point sur le graphique">
                  <td style="text-align:center;">
                    <span class="dot" style="display:inline-block;width:${dotSize}px;height:${dotSize}px;background:${esc(it.color)};${isSt ? "border:1.5px solid #fff;" : ""}"></span>
                  </td>
                  <td style="white-space:nowrap;font-weight:600;">${esc(fmtDate(it.date))}</td>
                  <td>${txKindBadge(it)}</td>
                  <td class="muted">${esc(it.account_name)}</td>
                  <td class="num" style="font-weight:700;">${fmtEur(it.amount)}</td>
                  <td class="num muted">${it.interest !== null ? fmtEur(it.interest) : "—"}</td>
                  <td class="num positive">${it.principal !== null ? fmtEur(it.principal) : "—"}</td>
                  <td class="num">${it.remaining_balance !== null ? fmtEur(it.remaining_balance) : "—"}</td>
                  <td class="num">
                    ${
                      it.tx_id
                        ? `<button type="button" class="btn btn-ghost btn-sm btn-loan-tx-detail" data-tx-id="${it.tx_id}" style="padding:2px 6px;font-size:0.75rem;" title="Voir le détail de la transaction bancaire">🔍</button>`
                        : ""
                    }
                  </td>
                </tr>`;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      </div>`
      : `<div class="muted" style="font-size:0.8rem;margin-top:12px;">Aucune transaction déjà effectuée sur ce prêt pour le moment.</div>`;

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
      ${renderLoanComparisonChart(sim, execItems, { loanId, tiers })}
      ${historyTableHtml}
    `;

    // Bind bidirectional click listeners: SVG point <-> table row
    out.querySelectorAll(".loan-tx-point").forEach((pt) => {
      pt.addEventListener("click", (e) => {
        e.stopPropagation();
        const k = pt.dataset.txKey;
        const nextKey = st.selectedKey === k ? null : k;
        applyLoanTxHighlight(loanId, nextKey, { scrollTable: true });
      });
    });

    out.querySelectorAll(".loan-tx-row").forEach((tr) => {
      tr.addEventListener("click", (e) => {
        if (e.target.closest("button")) return;
        const k = tr.dataset.txKey;
        const nextKey = st.selectedKey === k ? null : k;
        applyLoanTxHighlight(loanId, nextKey, { scrollTable: false });
      });
    });

    out.querySelectorAll(".btn-loan-tx-detail").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        openTransactionModal(Number(btn.dataset.txId));
      });
    });

    if (st.selectedKey) {
      applyLoanTxHighlight(loanId, st.selectedKey, { scrollTable: false });
    }
  };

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
      const st = getLoanUi(loanId);
      st.sim = sim;
      renderLoanSimAndHistory(loanId);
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

      const st = getLoanUi(loanId);
      st.matchedTxs = txs;
      if (st.sim) {
        renderLoanSimAndHistory(loanId);
      }

      const pendingBanner = document.getElementById(`loan-pending-banner-${loanId}`);
      if (pendingBanner) {
        if (props.length) {
          const summaryTxt = props
            .map((p) => {
              const lbl = p.event_type === "sondertilgung" ? "Sondertilgung" : "Nouvelle mensualité";
              const amt = p.event_type === "sondertilgung" ? p.amount : p.new_value;
              return `${lbl} ${fmtEur(amt)} (${fmtDate(p.event_date)})`;
            })
            .join(" • ");
          pendingBanner.classList.remove("hidden");
          pendingBanner.innerHTML = `
            <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;padding:10px 14px;border-radius:10px;border:1px solid rgba(16,185,129,0.5);background:rgba(16,185,129,0.1);">
              <div style="font-size:0.84rem;">
                <strong>⚡ ${props.length} événement(s) bancaire(s) détecté(s) non intégré(s) au capital restant dû :</strong>
                <span class="muted" style="margin-left:4px;">${esc(summaryTxt)}</span>
              </div>
              <button type="button" class="btn btn-success btn-sm btn-apply-loan-detected-top" data-loan-id="${loanId}">✅ Intégrer au capital restant dû</button>
            </div>`;
        } else {
          pendingBanner.classList.add("hidden");
          pendingBanner.innerHTML = "";
        }
      }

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
      `;

      const applyDetected = async () => {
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
      };
      out.querySelector(".btn-apply-loan-detected")?.addEventListener("click", applyDetected);
      document
        .querySelector(`#loan-pending-banner-${loanId} .btn-apply-loan-detected-top`)
        ?.addEventListener("click", applyDetected);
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

