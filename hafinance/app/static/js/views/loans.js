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
      const isBankDriven = c.source === "bank";
      const matchedTxs = loan.matched_transactions || [];
      const instCount = matchedTxs.filter((t) => t.kind === "installment").length;
      const stCount = matchedTxs.filter((t) => t.kind === "sondertilgung").length;
      const ioCount = matchedTxs.filter((t) => t.kind === "interest_only").length;
      const discoveredTxt = loan.discovered_contracts?.length
        ? ` • Contrat(s) : ${esc(loan.discovered_contracts.join(", "))}`
        : "";

      const bankStatusHtml = isBankDriven
        ? `
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:0.82rem;">
            <span class="badge badge-savings">🏦 Piloté exclusivement par les relevés bancaires (${matchedTxs.length} op.)</span>
            <span class="muted">${instCount} mensualité(s), ${stCount} Sondertilgung(en), ${ioCount} intercalaire(s)${discoveredTxt}</span>
          </div>`
        : `<div class="muted" style="font-size:0.82rem;">Aucune transaction bancaire rapprochée pour le moment. Renseigne l'IBAN du crédit ou le n° de contrat puis clique sur <strong>🔄 Enregistrer & Actualiser</strong>.</div>`;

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
          <div class="step-box">
            <div class="kpi-label">Capital restant dû</div>
            <div style="font-size:1.35rem;font-weight:700;" class="negative">${fmtEur(c.current_balance)}</div>
            <div class="muted" style="font-size:0.74rem;">${isBankDriven ? `Exact d'après ${matchedTxs.length} op. bancaire(s)` : "Échéancier initial (en attente de relevés)"}</div>
          </div>
          <div class="step-box">
            <div class="kpi-label">Capital remboursé (${c.progress_pct}%)</div>
            <div style="font-size:1.35rem;font-weight:700;" class="positive">${fmtEur(c.principal_paid_to_date)}</div>
            <div class="muted" style="font-size:0.74rem;">${c.sondertilgung_to_date > 0 ? `dont ${fmtEur(c.sondertilgung_to_date)} de Sondertilgung` : "Sur capital initial " + fmtEur(c.initial_principal)}</div>
          </div>
          <div class="step-box">
            <div class="kpi-label">Intérêts payés / restants</div>
            <div style="font-size:1.05rem;font-weight:700;">${fmtEur(c.interest_paid_to_date)} <span class="muted">/ ${fmtEur(c.remaining_interest)}</span></div>
          </div>
          <div class="step-box">
            <div class="kpi-label">Fin estimée</div>
            <div style="font-size:1.25rem;font-weight:700;">${esc(fmtDate(c.payoff_date))}</div>
            <div class="muted" style="font-size:0.76rem;">${Math.floor(c.remaining_months / 12)} ans ${c.remaining_months % 12} mois</div>
          </div>
        </div>

        <div class="progress-track"><div class="progress-fill" style="width:${Math.min(100, c.progress_pct)}%"></div></div>

        <div class="step-box" style="margin:18px 0;border:1px solid var(--border);">
          <div class="section-header" style="margin-bottom:10px;flex-wrap:wrap;gap:8px;">
            <div>
              <h3 style="margin:0;font-size:0.98rem;">🧮 Simulateur Sondertilgung & Mensualité (multi-scénarios sauvegardés)</h3>
              <div class="muted" style="font-size:0.78rem;">La courbe grise (sans Sondertilgung, mensualité actuelle constante) est toujours affichée. Ajoute et sauvegarde autant de simulations que souhaité à partir d'aujourd'hui.</div>
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              <button type="button" class="btn btn-secondary btn-sm btn-sim-preset" data-loan-id="${loan.id}" data-annual="5000">+5 000 €/an</button>
              <button type="button" class="btn btn-secondary btn-sm btn-sim-preset" data-loan-id="${loan.id}" data-annual="10000">+10 000 €/an</button>
              <button type="button" class="btn btn-secondary btn-sm btn-sim-preset" data-loan-id="${loan.id}" data-annual="max">⚡ Max contrat</button>
            </div>
          </div>
          <form class="form-loan-sim" data-loan-id="${loan.id}" style="margin-bottom:12px;">
            <input type="hidden" name="editing_scenario_id" value="" />
            <div class="form-grid">
              <div class="field">
                <label>Nom de la courbe (optionnel)</label>
                <input type="text" name="name" maxlength="80" placeholder="Ex: ST 5 000 €/an, Mensualité 2 800 €..." />
              </div>
              <div class="field">
                <label>Sondertilgung annuelle (€/an)</label>
                <input type="number" step="any" min="0" name="annual_sondertilgung" value="5000" />
              </div>
              <div class="field">
                <label>Nouvelle mensualité dès prochaine échéance (€/mois)</label>
                <input type="number" step="any" min="0" name="new_monthly_payment" value="${c.monthly_payment}" />
              </div>
              <div class="field">
                <label>Plafond annuel contrat (€/an)</label>
                <input type="number" step="any" min="0" name="max_annual_sondertilgung" value="${Math.round(loan.initial_principal * 0.05)}" title="ING autorise en général 5 % du capital initial par an (modifiable selon ton contrat)" />
              </div>
              <div class="field">
                <label>Sondertilgung ponctuelle (€)</label>
                <input type="number" step="any" min="0" name="one_time_sondertilgung" value="0" />
              </div>
              <div class="field">
                <label>Taux après fin taux fixe (%)</label>
                <input type="number" step="any" min="0" max="15" name="post_fixed_rate" value="${c.current_rate}" title="Simule le taux de refinancement (Anschlussfinanzierung) après ${loan.fixed_rate_end_date ? fmtDate(loan.fixed_rate_end_date) : "la période fixe"}" />
              </div>
              <div class="field" style="max-width:95px;">
                <label>Couleur</label>
                <input type="color" name="color" value="#10b981" style="height:36px;padding:2px 4px;cursor:pointer;" />
              </div>
              <div class="field" style="display:flex;align-items:flex-end;gap:6px;">
                <button class="btn btn-sm full-width btn-loan-sim-submit" type="submit">+ Enregistrer la courbe</button>
                <button class="btn btn-ghost btn-sm hidden btn-loan-sim-cancel" type="button">Annuler</button>
              </div>
            </div>
          </form>
          <div class="loan-sim-result" id="loan-sim-result-${loan.id}">
            <div class="muted" style="font-size:0.82rem;">Chargement des simulations sauvegardées…</div>
          </div>
        </div>

        <div class="step-box" style="margin:18px 0 0;border:1px solid var(--border);">
          <div class="section-header" style="margin-bottom:10px;flex-wrap:wrap;gap:8px;">
            <div>
              <h3 style="margin:0;font-size:0.98rem;">🔗 Liaison bancaire (source unique des paiements)</h3>
              <div class="muted" style="font-size:0.78rem;">Le capital restant dû, les mensualités, leurs évolutions et les Sondertilgungen sont calculés exclusivement à partir de tes transactions bancaires détectées.</div>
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
                <button class="btn btn-sm full-width" type="submit">🔄 Enregistrer & Actualiser</button>
              </div>
            </div>
          </form>
          <div class="loan-detect-result" id="loan-detect-result-${loan.id}">
            ${bankStatusHtml}
          </div>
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

  document.querySelectorAll(".btn-del-loan").forEach((b) =>
    b.addEventListener("click", async () => {
      await api.deleteLoan(b.dataset.id);
      toast("Crédit supprimé.", "success");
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

  const SCENARIO_PALETTE = ["#10b981", "#3b82f6", "#f59e0b", "#a855f7", "#06b6d4", "#f43f5e", "#84cc16", "#ec4899"];

  const nextScenarioColor = (scenarios = []) => {
    const used = new Set(scenarios.map((s) => String(s.color || "").toLowerCase()));
    return SCENARIO_PALETTE.find((c) => !used.has(c.toLowerCase())) || SCENARIO_PALETTE[scenarios.length % SCENARIO_PALETTE.length];
  };

  const fmtMonthsDelta = (monthsSaved) => {
    const n = Number(monthsSaved || 0);
    if (n === 0) return "Identique";
    const abs = Math.abs(n);
    const y = Math.floor(abs / 12);
    const m = abs % 12;
    const sign = n > 0 ? "-" : "+";
    return `${sign}${y > 0 ? `${y} an${y > 1 ? "s" : ""}${m > 0 ? " " : ""}` : ""}${m > 0 ? `${m} mois` : ""}`;
  };

  const resetSimForm = (loanId) => {
    const form = document.querySelector(`.form-loan-sim[data-loan-id="${loanId}"]`);
    const st = getLoanUi(loanId);
    if (!form) return;
    form.querySelector('input[name="editing_scenario_id"]').value = "";
    form.querySelector('input[name="name"]').value = "";
    form.querySelector('input[name="annual_sondertilgung"]').value = "5000";
    form.querySelector('input[name="one_time_sondertilgung"]').value = "0";
    if (st.sim?.current_monthly_payment) {
      form.querySelector('input[name="new_monthly_payment"]').value = String(st.sim.current_monthly_payment);
    }
    if (st.sim?.current_rate != null) {
      form.querySelector('input[name="post_fixed_rate"]').value = String(st.sim.current_rate);
    }
    form.querySelector('input[name="color"]').value = nextScenarioColor(st.sim?.scenarios || []);
    const subBtn = form.querySelector(".btn-loan-sim-submit");
    if (subBtn) subBtn.textContent = "+ Enregistrer la courbe";
    form.querySelector(".btn-loan-sim-cancel")?.classList.add("hidden");
  };

  const renderLoanSimAndHistory = (loanId) => {
    const out = document.getElementById(`loan-sim-result-${loanId}`);
    const st = getLoanUi(loanId);
    if (!out || !st.sim) return;
    const sim = st.sim;
    const base = sim.baseline;
    const scenarios = sim.scenarios || [];
    const hasFixedEnd = base.balance_at_fixed_end !== null && sim.fixed_rate_end_date;

    // Auto-suggest next unused color when form is not editing an existing scenario
    const formEl = document.querySelector(`.form-loan-sim[data-loan-id="${loanId}"]`);
    if (formEl && !formEl.querySelector('input[name="editing_scenario_id"]')?.value) {
      const colInput = formEl.querySelector('input[name="color"]');
      if (colInput) colInput.value = nextScenarioColor(scenarios);
    }

    const { items: execItems, tiers } = enrichLoanExecutedTransactions(
      st.matchedTxs && st.matchedTxs.length ? st.matchedTxs : [],
      base.past_payments || []
    );

    const txKindBadge = (it) => {
      if (it.kind === "sondertilgung") return `<span class="badge badge-savings">⚡ Sondertilgung</span>`;
      if (it.kind === "interest_only") return `<span class="badge badge-loan">Intérêts intercalaires</span>`;
      return `<span class="badge">Mensualité</span>${it.payment_changed ? ` <span class="badge" style="border:1px solid ${esc(it.color)};color:${esc(it.color)};">↗ Changement</span>` : ""}`;
    };

    const scenRowsHtml = scenarios
      .map((sc) => {
        const p = sc.params || {};
        const r = sc.simulated || {};
        const cmp = sc.comparison || {};
        const cfgParts = [];
        if (p.annual_sondertilgung > 0) cfgParts.push(`ST ${fmtEur(p.annual_sondertilgung)}/an`);
        if (p.new_monthly_payment && Math.abs(p.new_monthly_payment - sim.current_monthly_payment) >= 0.01) {
          cfgParts.push(`Mens. ${fmtEur(p.new_monthly_payment)}/mois`);
        }
        if (p.one_time_sondertilgung > 0) cfgParts.push(`+${fmtEur(p.one_time_sondertilgung)} ponctuel`);
        if (p.post_fixed_rate != null && Math.abs(p.post_fixed_rate - sim.current_rate) >= 0.01) {
          cfgParts.push(`Taux post-fixe ${p.post_fixed_rate}%`);
        }
        if (p.was_capped) cfgParts.push(`Plafonné ${fmtEur(p.max_annual_sondertilgung)}`);
        const cfgSummary = cfgParts.length ? cfgParts.join(" • ") : "Identique à l'actuel";

        const intCls = cmp.interest_saved > 0 ? "positive" : cmp.interest_saved < 0 ? "negative" : "muted";
        const intDiffTxt =
          Math.abs(cmp.interest_saved || 0) >= 1
            ? `${cmp.interest_saved > 0 ? "-" : "+"}${fmtEur(Math.abs(cmp.interest_saved))}`
            : "0 €";
        const durCls = cmp.months_saved > 0 ? "positive" : cmp.months_saved < 0 ? "negative" : "muted";

        return `
          <tr style="${sc.is_visible ? "" : "opacity:0.5;"}">
            <td style="width:28px;">
              <input type="checkbox" class="chk-loan-scen-vis" data-loan-id="${esc(loanId)}" data-scen-id="${sc.id}" ${sc.is_visible ? "checked" : ""} style="width:auto;cursor:pointer;" title="Afficher / masquer cette courbe sur le graphique" />
            </td>
            <td>
              <div style="display:flex;align-items:center;gap:7px;font-weight:600;">
                <span class="dot" style="background:${esc(sc.color)};flex-shrink:0;"></span>
                <span>${esc(sc.name)}</span>
              </div>
              <div class="muted" style="font-size:0.74rem;margin-top:2px;">${esc(cfgSummary)}</div>
            </td>
            <td style="white-space:nowrap;">
              <div style="font-weight:600;">${esc(fmtDate(r.payoff_date))}</div>
              <div class="${durCls}" style="font-size:0.75rem;font-weight:600;">${esc(fmtMonthsDelta(cmp.months_saved))}</div>
            </td>
            <td class="num" style="white-space:nowrap;">
              <div style="font-weight:600;">${fmtEur(r.total_interest)}</div>
              <div class="${intCls}" style="font-size:0.75rem;font-weight:700;">${intDiffTxt} d'intérêts</div>
            </td>
            ${
              hasFixedEnd
                ? `<td class="num" style="white-space:nowrap;">
                    <div style="font-weight:600;">${r.balance_at_fixed_end !== null ? fmtEur(r.balance_at_fixed_end) : "—"}</div>
                    <div class="muted" style="font-size:0.74rem;">${cmp.fixed_end_balance_diff ? (cmp.fixed_end_balance_diff > 0 ? `-${fmtEur(cmp.fixed_end_balance_diff)}` : `+${fmtEur(Math.abs(cmp.fixed_end_balance_diff))}`) : "—"}</div>
                  </td>`
                : ""
            }
            <td class="num" style="white-space:nowrap;">
              <button type="button" class="btn btn-secondary btn-sm btn-edit-loan-scen" data-loan-id="${esc(loanId)}" data-scen-id="${sc.id}" style="padding:2px 7px;font-size:0.75rem;" title="Modifier cette courbe">✏️</button>
              <button type="button" class="btn btn-danger btn-sm btn-del-loan-scen" data-loan-id="${esc(loanId)}" data-scen-id="${sc.id}" style="padding:2px 7px;font-size:0.75rem;" title="Supprimer cette courbe">×</button>
            </td>
          </tr>`;
      })
      .join("");

    const scenariosTableHtml = `
      <div class="table-wrap" style="margin-bottom:14px;">
        <table style="font-size:0.81rem;">
          <thead>
            <tr>
              <th style="width:28px;"></th>
              <th>Courbe / Configuration</th>
              <th>Fin estimée</th>
              <th class="num">Intérêts totaux</th>
              ${hasFixedEnd ? `<th class="num">Restschuld (${esc(fmtDate(sim.fixed_rate_end_date))})</th>` : ""}
              <th style="width:74px;"></th>
            </tr>
          </thead>
          <tbody>
            <tr style="background:rgba(100,116,139,0.08);">
              <td><span title="Toujours affichée" style="opacity:0.75;">🔒</span></td>
              <td>
                <div style="display:flex;align-items:center;gap:7px;font-weight:650;">
                  <span class="dot" style="background:#64748b;flex-shrink:0;"></span>
                  <span>Actuel — Sans Sondertilgung (mensualité constante)</span>
                </div>
                <div class="muted" style="font-size:0.74rem;margin-top:2px;">
                  Mensualité ${fmtEur(sim.current_monthly_payment)}/mois • Taux ${sim.current_rate}% • Prochaine échéance : ${esc(fmtDate(sim.next_installment_date))}
                </div>
              </td>
              <td style="white-space:nowrap;">
                <div style="font-weight:600;">${esc(fmtDate(base.payoff_date))}</div>
                <div class="muted" style="font-size:0.74rem;">${Math.floor(base.remaining_months / 12)} ans ${base.remaining_months % 12} mois</div>
              </td>
              <td class="num" style="white-space:nowrap;">
                <div style="font-weight:600;">${fmtEur(base.total_interest)}</div>
                <div class="muted" style="font-size:0.74rem;">Référence</div>
              </td>
              ${
                hasFixedEnd
                  ? `<td class="num" style="white-space:nowrap;">
                      <div style="font-weight:600;">${fmtEur(base.balance_at_fixed_end)}</div>
                      <div class="muted" style="font-size:0.74rem;">Référence</div>
                    </td>`
                  : ""
              }
              <td></td>
            </tr>
            ${scenRowsHtml}
          </tbody>
        </table>
      </div>
      ${
        !scenarios.length
          ? `<div class="muted" style="font-size:0.8rem;margin:-6px 0 12px;">💡 Ajoute une ou plusieurs simulations ci-dessus (ex. <em>+5 000 €/an</em>, <em>+10 000 €/an</em> ou une hausse de mensualité) pour comparer les courbes sur le graphique — elles sont sauvegardées automatiquement.</div>`
          : ""
      }`;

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
      ${scenariosTableHtml}
      ${renderLoanComparisonChart(sim, execItems, { loanId, tiers })}
      ${historyTableHtml}
    `;

    // Bind saved scenario actions (toggle visibility, edit, delete)
    out.querySelectorAll(".chk-loan-scen-vis").forEach((chk) => {
      chk.addEventListener("change", async () => {
        try {
          const updated = await api.patchLoanScenario(chk.dataset.scenId, { is_visible: chk.checked });
          st.sim = updated;
          renderLoanSimAndHistory(loanId);
        } catch (err) {
          toast(err.message, "error");
        }
      });
    });

    out.querySelectorAll(".btn-edit-loan-scen").forEach((btn) => {
      btn.addEventListener("click", () => {
        const sc = scenarios.find((s) => String(s.id) === String(btn.dataset.scenId));
        const form = document.querySelector(`.form-loan-sim[data-loan-id="${loanId}"]`);
        if (!sc || !form) return;
        const p = sc.params || {};
        form.querySelector('input[name="editing_scenario_id"]').value = String(sc.id);
        form.querySelector('input[name="name"]').value = sc.name || "";
        form.querySelector('input[name="annual_sondertilgung"]').value = String(p.raw_annual_sondertilgung ?? p.annual_sondertilgung ?? 0);
        form.querySelector('input[name="max_annual_sondertilgung"]').value = p.max_annual_sondertilgung != null ? String(p.max_annual_sondertilgung) : "";
        form.querySelector('input[name="one_time_sondertilgung"]').value = String(p.one_time_sondertilgung ?? 0);
        form.querySelector('input[name="new_monthly_payment"]').value = String(p.new_monthly_payment ?? sim.current_monthly_payment);
        form.querySelector('input[name="post_fixed_rate"]').value = String(p.post_fixed_rate ?? sim.current_rate);
        form.querySelector('input[name="color"]').value = sc.color || "#10b981";
        const subBtn = form.querySelector(".btn-loan-sim-submit");
        if (subBtn) subBtn.textContent = "✓ Mettre à jour";
        form.querySelector(".btn-loan-sim-cancel")?.classList.remove("hidden");
        form.scrollIntoView({ behavior: "smooth", block: "nearest" });
      });
    });

    out.querySelectorAll(".btn-del-loan-scen").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const updated = await api.deleteLoanScenario(btn.dataset.scenId);
          st.sim = updated;
          toast("Simulation supprimée.", "success");
          renderLoanSimAndHistory(loanId);
        } catch (err) {
          toast(err.message, "error");
        }
      });
    });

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

  // Load saved scenarios + grey baseline for a loan
  const loadLoanScenarios = async (loanId) => {
    const out = document.getElementById(`loan-sim-result-${loanId}`);
    if (!out) return;
    try {
      const data = await api.loanScenarios(loanId);
      const st = getLoanUi(loanId);
      st.sim = data;
      renderLoanSimAndHistory(loanId);
    } catch (err) {
      out.innerHTML = `<div class="negative">${esc(err.message)}</div>`;
    }
  };

  // Seed matched bank transactions immediately from GET /api/loans so chart & table stay 100% synced with top KPIs
  loans.forEach((loan) => {
    const st = getLoanUi(loan.id);
    st.matchedTxs = loan.matched_transactions || [];
  });

  document.querySelectorAll(".form-loan-sim").forEach((form) => {
    const loanId = form.dataset.loanId;
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(form);
      const editingId = (fd.get("editing_scenario_id") || "").trim();
      const maxCap = Number(fd.get("max_annual_sondertilgung") || 0);
      const newPmtRaw = fd.get("new_monthly_payment");
      const newPmt = newPmtRaw !== "" && Number(newPmtRaw) > 0 ? Number(newPmtRaw) : null;
      const postRateRaw = fd.get("post_fixed_rate");
      const payload = {
        name: (fd.get("name") || "").trim() || null,
        color: (fd.get("color") || "").trim() || null,
        annual_sondertilgung: Number(fd.get("annual_sondertilgung") || 0),
        annual_sondertilgung_month: 6,
        max_annual_sondertilgung: maxCap > 0 ? maxCap : null,
        one_time_sondertilgung: Number(fd.get("one_time_sondertilgung") || 0),
        new_monthly_payment: newPmt,
        post_fixed_rate: postRateRaw !== "" ? Number(postRateRaw) : null,
      };
      try {
        const updated = editingId
          ? await api.patchLoanScenario(editingId, payload)
          : await api.createLoanScenario(loanId, payload);
        const st = getLoanUi(loanId);
        st.sim = updated;
        toast(editingId ? "Simulation mise à jour !" : "Simulation enregistrée !", "success");
        resetSimForm(loanId);
        renderLoanSimAndHistory(loanId);
      } catch (err) {
        toast(err.message || "Erreur lors de l'enregistrement.", "error");
      }
    });

    form.querySelector(".btn-loan-sim-cancel")?.addEventListener("click", () => resetSimForm(loanId));

    // Load grey baseline + all saved scenarios on page load
    loadLoanScenarios(loanId);
  });

  document.querySelectorAll(".btn-sim-preset").forEach((btn) =>
    btn.addEventListener("click", () => {
      const form = document.querySelector(`.form-loan-sim[data-loan-id="${btn.dataset.loanId}"]`);
      if (!form) return;
      const annualInput = form.querySelector('input[name="annual_sondertilgung"]');
      const maxInput = form.querySelector('input[name="max_annual_sondertilgung"]');
      const nameInput = form.querySelector('input[name="name"]');
      if (btn.dataset.annual === "max") {
        const val = maxInput?.value || "21000";
        annualInput.value = val;
        if (nameInput && !nameInput.value.trim()) nameInput.value = `ST max (${val} €/an)`;
      } else {
        annualInput.value = btn.dataset.annual;
        if (nameInput && !nameInput.value.trim()) nameInput.value = `ST ${Number(btn.dataset.annual).toLocaleString("fr-FR")} €/an`;
      }
      annualInput.focus();
    })
  );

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
      toast("Liaison bancaire enregistrée — capital restant dû actualisé !", "success");
      renderLoans();
    });
  });
}

