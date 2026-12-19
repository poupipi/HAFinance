import { api } from "../api.js";
import { fmtDate, fmtEur, renderDonutChart, renderSecurityPriceChart } from "../charts.js";
import { accountTypeLabel, applyCategoryTintToRowAndSelect, blendWithThemeSurface, categoryRowStyle, categorySelectStyle, esc, freqLabel, hexToRgba, mountDateRangeCalendar, renderCurrentTab, renderGroupedCategoryOptions, setBanner, state, switchTab, toast } from "../shared.js";

export async function renderInvestments() {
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
            <div class="field"><label>Quantité</label><input type="number" step="any" name="quantity" placeholder="10" required /></div>
            <div class="field"><label>Prix unitaire (€)</label><input type="number" step="any" name="unit_price" placeholder="125.50" required /></div>
            <div class="field"><label>Frais (€)</label><input type="number" step="any" name="fees" value="0" /></div>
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
                <td>
                  <div>${esc(tr.security_name)} <span class="muted">(${esc(tr.isin)})</span></div>
                  ${tr.notes ? `<div class="muted" style="font-size:0.75rem;">📝 ${esc(tr.notes)}</div>` : ""}
                </td>
                <td class="num">${tr.quantity}</td>
                <td class="num">${fmtEur(tr.total_amount)}</td>
                <td class="num" style="white-space:nowrap;">
                  <button class="btn btn-secondary btn-sm btn-edit-trade" data-id="${tr.id}" title="Modifier cet ordre">✏️</button>
                  <button class="btn btn-danger btn-sm btn-del-trade" data-id="${tr.id}" title="Supprimer cet ordre">×</button>
                </td>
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

  const tradeById = new Map(trades.map((tr) => [String(tr.id), tr]));

  const openEditTradeModal = (trade) => {
    document.getElementById("trade-edit-modal")?.remove();
    const backdrop = document.createElement("div");
    backdrop.id = "trade-edit-modal";
    backdrop.className = "modal-backdrop";

    const accOptsHtml = invAccounts
      .map(
        (a) =>
          `<option value="${a.id}" ${Number(a.id) === Number(trade.account_id) ? "selected" : ""}>${esc(a.name)}</option>`
      )
      .join("");
    const types = [
      ["buy", "Achat / Sparplan"],
      ["sell", "Vente"],
      ["dividend", "Dividende"],
      ["fee", "Frais"],
      ["transfer_in", "Position initiale / Transfert"],
    ];
    const typeOptsHtml = types
      .map(([v, l]) => `<option value="${v}" ${trade.trade_type === v ? "selected" : ""}>${l}</option>`)
      .join("");

    backdrop.innerHTML = `
      <div class="modal-card" role="dialog" aria-modal="true" style="max-width:580px;">
        <div class="modal-header">
          <div style="min-width:0;">
            <h3 style="margin:0;font-size:1.05rem;">✏️ Modifier l'ordre #${trade.id}</h3>
            <div class="muted" style="font-size:0.8rem;margin-top:3px;">
              ${esc(trade.security_name)} • <code>${esc(trade.isin)}</code>
            </div>
          </div>
          <button class="btn btn-ghost btn-sm" id="btn-close-trade-modal" aria-label="Fermer">✕</button>
        </div>
        <div class="modal-body">
          <form id="form-edit-trade">
            <div class="form-grid">
              <div class="field"><label>Compte</label><select name="account_id" required>${accOptsHtml}</select></div>
              <div class="field"><label>Date</label><input type="date" name="trade_date" value="${esc(String(trade.trade_date || "").slice(0, 10))}" required /></div>
              <div class="field"><label>Type</label><select name="trade_type" id="edit-tr-type">${typeOptsHtml}</select></div>
              <div class="field"><label>Quantité</label><input type="number" step="any" name="quantity" id="edit-tr-qty" value="${trade.quantity}" required /></div>
              <div class="field"><label>Prix unitaire (€)</label><input type="number" step="any" name="unit_price" id="edit-tr-price" value="${trade.unit_price}" required /></div>
              <div class="field"><label>Frais (€)</label><input type="number" step="any" name="fees" id="edit-tr-fees" value="${trade.fees || 0}" /></div>
              <div class="field"><label>Taxes (€)</label><input type="number" step="any" name="taxes" id="edit-tr-taxes" value="${trade.taxes || 0}" /></div>
              <div class="field"><label>Montant total (€)</label><input type="number" step="any" name="total_amount" id="edit-tr-total" value="${trade.total_amount}" required /></div>
            </div>
            <div class="field" style="margin-top:8px;">
              <label>Notes</label>
              <input type="text" name="notes" value="${esc(trade.notes || "")}" placeholder="Ex : Plan ESOP 2023 (51 achetées + 28 offertes)..." />
            </div>
            <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px;">
              <button type="button" class="btn btn-ghost btn-sm" id="btn-cancel-trade-modal">Annuler</button>
              <button type="submit" class="btn btn-sm">💾 Enregistrer les modifications</button>
            </div>
          </form>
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
    backdrop.querySelector("#btn-close-trade-modal")?.addEventListener("click", closeModal);
    backdrop.querySelector("#btn-cancel-trade-modal")?.addEventListener("click", closeModal);

    // Auto-recompute total_amount when qty / unit_price / fees change unless user manually edits total
    let totalManuallyEdited = false;
    const totalEl = backdrop.querySelector("#edit-tr-total");
    const recalcTotal = () => {
      if (totalManuallyEdited) return;
      const tType = backdrop.querySelector("#edit-tr-type")?.value;
      if (tType === "dividend") return;
      const q = Number(backdrop.querySelector("#edit-tr-qty")?.value || 0);
      const p = Number(backdrop.querySelector("#edit-tr-price")?.value || 0);
      const f = Number(backdrop.querySelector("#edit-tr-fees")?.value || 0);
      if (q > 0 && p > 0 && totalEl) {
        totalEl.value = (q * p + f).toFixed(2);
      }
    };
    totalEl?.addEventListener("input", () => {
      totalManuallyEdited = true;
    });
    ["#edit-tr-qty", "#edit-tr-price", "#edit-tr-fees"].forEach((sel) => {
      backdrop.querySelector(sel)?.addEventListener("input", recalcTotal);
    });

    backdrop.querySelector("#form-edit-trade")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await api.updateTrade(trade.id, {
          account_id: Number(fd.get("account_id")),
          trade_date: String(fd.get("trade_date")),
          trade_type: String(fd.get("trade_type")),
          quantity: Number(fd.get("quantity")),
          unit_price: Number(fd.get("unit_price")),
          fees: Number(fd.get("fees") || 0),
          taxes: Number(fd.get("taxes") || 0),
          total_amount: Number(fd.get("total_amount")),
          notes: String(fd.get("notes") || ""),
        });
        toast("Opération boursière mise à jour !", "success");
        closeModal();
        renderInvestments();
      } catch (err) {
        toast(err.message || "Erreur lors de la mise à jour.", "error");
      }
    });
  };

  document.querySelectorAll(".btn-edit-trade").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tr = tradeById.get(String(btn.dataset.id));
      if (tr) openEditTradeModal(tr);
    });
  });

  document.querySelectorAll(".btn-del-trade").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api.deleteTrade(btn.dataset.id);
      toast("Opération supprimée.", "success");
      renderInvestments();
    });
  });
}

