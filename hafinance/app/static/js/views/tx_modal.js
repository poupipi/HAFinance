import { api } from "../api.js";
import { fmtDate, fmtDateTime, fmtEur } from "../charts.js";
import { accountTypeLabel, applyCategoryTintToRowAndSelect, blendWithThemeSurface, categoryRowStyle, categorySelectStyle, esc, freqLabel, hexToRgba, mountDateRangeCalendar, renderCurrentTab, renderGroupedCategoryOptions, setBanner, state, switchTab, toast, txTypeBadgeHtml } from "../shared.js";

export function flattenRawFields(obj, prefix = "", out = []) {
  if (!obj || typeof obj !== "object") return out;
  for (const [k, v] of Object.entries(obj)) {
    if (k === "amazon_match") continue;
    const label = prefix ? `${prefix}.${k}` : k;
    if (v === null || v === undefined || v === "") continue;
    if (Array.isArray(v)) {
      const joined = v
        .map((it) => (typeof it === "object" ? JSON.stringify(it) : String(it)))
        .filter(Boolean)
        .join(" | ");
      if (joined) out.push([label, joined]);
    } else if (typeof v === "object") {
      flattenRawFields(v, label, out);
    } else {
      out.push([label, String(v)]);
    }
  }
  return out;
}

export async function openTransactionModal(txId) {
  document.getElementById("tx-detail-modal")?.remove();
  const backdrop = document.createElement("div");
  backdrop.id = "tx-detail-modal";
  backdrop.className = "modal-backdrop";
  backdrop.innerHTML = `
    <div class="modal-card" role="dialog" aria-modal="true">
      <div class="modal-header">
        <div class="muted">Chargement des détails...</div>
        <button class="btn btn-ghost btn-sm" id="btn-close-tx-modal" aria-label="Fermer">✕</button>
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
  backdrop.querySelector("#btn-close-tx-modal")?.addEventListener("click", closeModal);

  try {
    const [tx, categories] = await Promise.all([
      api.txDetail(txId),
      state.categories?.length ? Promise.resolve(state.categories) : api.categories(),
    ]);

    const srcBadge =
      tx.source === "enable_banking"
        ? `<span class="badge badge-investment">Enable Banking</span>`
        : tx.source === "finanzguru"
        ? `<span class="badge badge-loan">Finanzguru</span>`
        : `<span class="badge">CSV / Manuel</span>`;

    const modalCat = categories.find((c) => c.id === tx.category_id);
    const catOpts = renderGroupedCategoryOptions(categories, tx.category_id);

    const amz = tx.amazon_match;
    const amzItemLinks = Array.isArray(amz?.item_links) && amz.item_links.length
      ? amz.item_links
      : Array.isArray(amz?.items)
      ? amz.items.map((nm) => ({
          name: nm,
          asin: null,
          url: `https://www.${amz.website || "amazon.de"}/s?k=${encodeURIComponent(nm)}`,
          is_direct: false,
        }))
      : [];
    const amzHtml = amz
      ? `
      <div class="step-box" style="margin:0;border-color:rgba(245,158,11,0.45);">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
          <div class="step-title" style="margin:0;">📦 Commande Amazon associée</div>
          ${
            amz.order_url
              ? `<a class="btn btn-secondary btn-sm" href="${esc(amz.order_url)}" target="_blank" rel="noopener noreferrer" style="padding:2px 9px;font-size:0.76rem;">Voir la commande sur ${esc(amz.website || "amazon.de")} ↗</a>`
              : ""
          }
        </div>
        <div style="font-size:0.83rem;display:flex;gap:14px;flex-wrap:wrap;margin-bottom:8px;">
          ${
            amz.order_id
              ? `<span><strong>N° :</strong> ${
                  amz.order_url
                    ? `<a href="${esc(amz.order_url)}" target="_blank" rel="noopener noreferrer" style="color:var(--primary);text-decoration:underline;"><code>${esc(amz.order_id)}</code></a>`
                    : `<code>${esc(amz.order_id)}</code>`
                }</span>`
              : ""
          }
          ${amz.order_date ? `<span><strong>Date :</strong> ${esc(fmtDate(amz.order_date))}</span>` : ""}
          ${amz.total !== undefined && amz.total !== null ? `<span><strong>Total :</strong> ${fmtEur(amz.total)}</span>` : ""}
        </div>
        ${
          amzItemLinks.length
            ? `<ul style="margin:0;padding-left:18px;font-size:0.84rem;display:flex;flex-direction:column;gap:5px;">
                ${amzItemLinks
                  .map(
                    (it) => `
                  <li>
                    <a href="${esc(it.url)}" target="_blank" rel="noopener noreferrer" style="color:var(--primary);text-decoration:none;font-weight:500;" title="${it.is_direct ? `Ouvrir la fiche produit directe (ASIN ${esc(it.asin)})` : "Rechercher ce produit sur Amazon"}">
                      ${esc(it.name)} <span style="font-size:0.76rem;opacity:0.85;">↗</span>
                    </a>
                    ${it.asin ? `<span class="badge" style="margin-left:5px;font-size:0.68rem;">${esc(it.asin)}</span>` : ""}
                  </li>`
                  )
                  .join("")}
              </ul>`
            : `<div class="muted" style="font-size:0.82rem;">Aucun détail d'article enregistré (importe ton CSV Amazon dans Synchro & Imports).</div>`
        }
      </div>`
      : "";

    const extraFields =
      tx.raw_data && typeof tx.raw_data === "object" ? flattenRawFields(tx.raw_data) : [];
    const extraHtml = extraFields.length
      ? `
      <div>
        <div class="detail-label" style="margin-bottom:6px;">Données bancaires / import supplémentaires (${extraFields.length})</div>
        <div class="table-wrap" style="max-height:220px;overflow-y:auto;">
          <table style="font-size:0.79rem;">
            <thead><tr><th>Champ</th><th>Valeur</th></tr></thead>
            <tbody>
              ${extraFields
                .map(
                  ([k, v]) =>
                    `<tr><td><code>${esc(k)}</code></td><td style="word-break:break-word;">${esc(v)}</td></tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>`
      : "";

    const rawJsonHtml =
      tx.raw_data !== null && tx.raw_data !== undefined
        ? `
      <details>
        <summary style="cursor:pointer;font-size:0.82rem;color:var(--text-muted);font-weight:600;">
          🔍 Voir le JSON brut complet
        </summary>
        <pre class="raw-json-pre">${esc(typeof tx.raw_data === "string" ? tx.raw_data : JSON.stringify(tx.raw_data, null, 2))}</pre>
      </details>`
        : "";

    const sepa = tx.sepa_references || {};
    const hasSepa = Boolean(sepa.mandate_id || sepa.creditor_id || sepa.end_to_end_id || sepa.fg_buchungs_id);
    const sepaFilterBtn = (val, label) =>
      val
        ? `<button type="button" class="btn btn-ghost btn-sm btn-modal-sepa-filter" data-query="${esc(val)}" style="padding:1px 6px;font-size:0.72rem;margin-left:6px;" title="Afficher toutes les opérations partageant ${esc(label)}">🔍 Filtrer</button>`
        : "";
    const sepaHtml = hasSepa
      ? `
      <div class="detail-item">
        <div class="detail-label">🏦 Références SEPA & Identifiants</div>
        <div style="display:flex;flex-direction:column;gap:5px;font-size:0.82rem;margin-top:4px;">
          ${sepa.mandate_id ? `<div><span class="muted">Mandatsreferenz :</span> <code>${esc(sepa.mandate_id)}</code>${sepaFilterBtn(sepa.mandate_id, "cette Mandatsreferenz")}</div>` : ""}
          ${sepa.creditor_id ? `<div><span class="muted">Gläubiger-ID :</span> <code>${esc(sepa.creditor_id)}</code>${sepaFilterBtn(sepa.creditor_id, "cette Gläubiger-ID")}</div>` : ""}
          ${sepa.end_to_end_id ? `<div><span class="muted">E-Ref (End-to-End) :</span> <code>${esc(sepa.end_to_end_id)}</code></div>` : ""}
          ${sepa.fg_buchungs_id ? `<div><span class="muted">Buchungs-ID (Finanzguru) :</span> <code style="font-size:0.75rem;">${esc(sepa.fg_buchungs_id)}</code></div>` : ""}
        </div>
      </div>`
      : "";

    const isExpense = Number(tx.amount || 0) < 0;
    const cpAcc = tx.counterparty_account || {};
    const ownAccountHtml = `
      <div><strong>${esc(tx.account_name)}</strong> <span class="muted">• ${esc(tx.institution)}</span></div>
      ${tx.account_iban ? `<div><code style="font-size:0.76rem;">${esc(tx.account_iban)}</code></div>` : ""}
    `;
    const cpDisplayName = cpAcc.matched_account_name
      ? `<strong>${esc(cpAcc.matched_account_name)}</strong> <span class="badge badge-savings" style="font-size:0.7rem;">Mon compte</span>${cpAcc.matched_institution ? ` <span class="muted">• ${esc(cpAcc.matched_institution)}</span>` : ""}`
      : `<strong>${esc(cpAcc.name || tx.counterparty || "Non renseigné")}</strong>`;
    const cpMetaHtml = cpAcc.iban
      ? `<div><code style="font-size:0.76rem;">${esc(cpAcc.iban)}</code>${cpAcc.bic ? ` <span class="muted">• BIC <code>${esc(cpAcc.bic)}</code></span>` : ""}</div>`
      : `<div class="muted" style="font-size:0.75rem;">IBAN non transmis par la banque (ex. paiement carte ou export sans IBAN)</div>`;
    const otherAccountHtml = `<div>${cpDisplayName}</div>${cpMetaHtml}`;

    const senderHtml = isExpense ? ownAccountHtml : otherAccountHtml;
    const recipientHtml = isExpense ? otherAccountHtml : ownAccountHtml;

    backdrop.querySelector(".modal-card").innerHTML = `
      <div class="modal-header">
        <div style="min-width:0;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <h3 style="margin:0;font-size:1.08rem;word-break:break-word;">${esc(tx.counterparty || "Transaction sans tiers")}</h3>
            ${txTypeBadgeHtml(tx.tx_type, false)}
            ${srcBadge}
            <span class="badge">${esc(tx.status || "BOOK")}</span>
            ${tx.is_fixed ? `<span class="badge badge-savings">🔁 Fixe</span>` : `<span class="badge">⚡ Variable</span>`}
          </div>
          <div class="muted" style="font-size:0.8rem;margin-top:4px;">
            Opération #${tx.id} • ${esc(tx.account_name)} (${esc(tx.institution)})
          </div>
        </div>
        <div style="display:flex;align-items:center;gap:12px;flex-shrink:0;">
          <div class="${tx.amount >= 0 ? "positive" : "negative"}" style="font-size:1.25rem;font-weight:750;white-space:nowrap;">
            ${tx.amount >= 0 ? "+" : ""}${fmtEur(tx.amount)}
          </div>
          <button class="btn btn-ghost btn-sm" id="btn-close-tx-modal" aria-label="Fermer" style="font-size:1.05rem;">✕</button>
        </div>
      </div>
      <div class="modal-body">
        <div class="detail-grid" style="margin-bottom:2px;">
          <div class="detail-item" style="border-left:3px solid ${isExpense ? "var(--danger, #ef4444)" : "var(--text-muted)"};">
            <div class="detail-label">📤 Compte émetteur ${isExpense ? "(débité)" : "(origine)"}</div>
            <div class="detail-value">${senderHtml}</div>
          </div>
          <div class="detail-item" style="border-left:3px solid ${!isExpense ? "var(--success, #10b981)" : "var(--primary, #3b82f6)"};">
            <div class="detail-label">📥 Compte destinataire ${!isExpense ? "(crédité)" : "(bénéficiaire)"}</div>
            <div class="detail-value">${recipientHtml}</div>
          </div>
        </div>

        <div class="detail-item">
          <div class="detail-label">Libellé complet</div>
          <div class="detail-value" style="white-space:pre-wrap;">${esc(tx.description || "—")}</div>
        </div>

        <div class="detail-item">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:6px;">
            <div class="detail-label" style="margin:0;">📝 Note personnelle (recherchable)</div>
            <button type="button" class="btn btn-secondary btn-sm" id="btn-modal-save-note" style="padding:3px 10px;font-size:0.78rem;">💾 Enregistrer</button>
          </div>
          <textarea id="modal-tx-notes" rows="2" placeholder="Ex : remboursé par note de frais, cadeau anniversaire, garantie 2 ans..." style="width:100%;resize:vertical;font-size:0.84rem;">${esc(tx.notes || "")}</textarea>
        </div>

        <div class="detail-grid">
          <div class="detail-item">
            <div class="detail-label">Date comptable / Date valeur</div>
            <div class="detail-value">${esc(fmtDate(tx.booking_date))} ${tx.value_date && tx.value_date !== tx.booking_date ? `<span class="muted">(valeur : ${esc(fmtDate(tx.value_date))})</span>` : ""}</div>
          </div>
          <div class="detail-item">
            <div class="detail-label">Type système (automatique, lecture seule)</div>
            <div class="detail-value">${txTypeBadgeHtml(tx.tx_type, false) || `<span class="muted">—</span>`}</div>
          </div>
          <div class="detail-item">
            <div class="detail-label">Catégorie (personnalisable)</div>
            <div class="detail-value" style="display:flex;flex-direction:column;gap:6px;">
              <select id="modal-tx-cat-select" style="width:100%;padding:5px 8px;font-size:0.84rem;${categorySelectStyle(modalCat)}">${catOpts}</select>
              <div id="modal-rule-status-box"></div>
            </div>
          </div>
          <div class="detail-item">
            <div class="detail-label">Récurrence / Coût fixe</div>
            <div class="detail-value">${tx.is_fixed ? `🔁 <strong>${esc(tx.recurring_name || "Coût / revenu fixe")}</strong>` : `<span class="muted">Non rattaché à un abonnement</span>`}</div>
          </div>
          <div class="detail-item">
            <div class="detail-label">ID externe banque</div>
            <div class="detail-value"><code style="font-size:0.78rem;">${esc(tx.external_id || "—")}</code></div>
          </div>
          <div class="detail-item">
            <div class="detail-label">Importé le / Hash dédup</div>
            <div class="detail-value" style="font-size:0.8rem;">${esc(fmtDateTime(tx.created_at))} <span class="muted">• <code>${esc((tx.dedup_hash || "").slice(0, 12))}</code></span></div>
          </div>
        </div>

        ${sepaHtml}
        ${amzHtml}
        ${extraHtml}
        ${rawJsonHtml}
      </div>
    `;

    backdrop.querySelector("#btn-close-tx-modal")?.addEventListener("click", closeModal);
    backdrop.querySelectorAll(".btn-modal-sepa-filter").forEach((btn) => {
      btn.addEventListener("click", () => {
        const q = btn.dataset.query || "";
        if (!q) return;
        state.txFilters.search = q;
        state.txFilters.offset = 0;
        state.txViewMode = "list";
        closeModal();
        switchTab("transactions");
      });
    });
    const renderModalRuleBox = () => {
      const box = backdrop.querySelector("#modal-rule-status-box");
      if (!box) return;
      const selEl = backdrop.querySelector("#modal-tx-cat-select");
      const selectedCatId = Number(selEl?.value || tx.category_id || 0);
      const chosenCat = categories.find((c) => Number(c.id) === selectedCatId);
      const activeRule = tx.matching_rule || null;
      const extraRulesCount = Math.max(0, (tx.matching_rules?.length || 0) - 1);

      if (activeRule) {
        const sameCat = Number(activeRule.category_id) === selectedCatId;
        const condSummary = [
          activeRule.tx_type ? txTypeBadgeHtml(activeRule.tx_type, false) : "",
          activeRule.pattern ? `<code>${esc(activeRule.pattern)}</code>` : "",
          activeRule.creditor_iban ? `IBAN créditeur` : "",
          activeRule.debtor_iban ? `IBAN débiteur` : "",
          activeRule.amount_min !== null && activeRule.amount_min !== undefined
            ? `≥ ${fmtEur(activeRule.amount_min)}`
            : "",
          activeRule.amount_max !== null && activeRule.amount_max !== undefined
            ? `≤ ${fmtEur(activeRule.amount_max)}`
            : "",
        ]
          .filter(Boolean)
          .join(" • ");

        box.innerHTML = `
          <div style="font-size:0.77rem;padding:6px 8px;border-radius:8px;background:rgba(59,130,246,0.09);border:1px solid rgba(59,130,246,0.28);display:flex;flex-direction:column;gap:5px;">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
              <span>⚡ Règle active : <strong>${esc(activeRule.name)}</strong> → <strong>${esc(activeRule.category_name)}</strong>${extraRulesCount ? ` <span class="muted">(+${extraRulesCount} autre${extraRulesCount > 1 ? "s" : ""})</span>` : ""}</span>
              <button type="button" class="btn btn-ghost btn-sm" id="btn-modal-open-rule" style="padding:1px 7px;font-size:0.73rem;" title="Ouvrir cette règle dans Synchro & Réglages">✏️ Voir / éditer</button>
            </div>
            ${condSummary ? `<div class="muted" style="font-size:0.73rem;">Condition : ${condSummary}</div>` : ""}
            ${
              sameCat
                ? `<div class="muted" style="font-size:0.73rem;">✓ Cette opération est déjà couverte par cette règle automatique.</div>`
                : `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:2px;">
                    <button type="button" class="btn btn-secondary btn-sm" id="btn-modal-update-rule" style="padding:3px 8px;font-size:0.75rem;" title="Mettre à jour la règle existante au lieu d'en créer une en doublon">
                      🔄 Mettre à jour la règle vers « ${esc(chosenCat?.name || "")} »
                    </button>
                  </div>`
            }
          </div>`;

        box.querySelector("#btn-modal-open-rule")?.addEventListener("click", () => {
          state.syncSubTab = "categories";
          state.syncRuleFilter = {
            ...(state.syncRuleFilter || { pattern: "", cond: "", category: "", sortCol: "", sortDir: "asc" }),
            name: activeRule.name,
            pattern: "",
            cond: "",
            category: "",
          };
          closeModal();
          switchTab("sync");
        });

        box.querySelector("#btn-modal-update-rule")?.addEventListener("click", async () => {
          if (!chosenCat) return;
          try {
            await api.patchRule(activeRule.id, { category_id: selectedCatId });
            await api.updateTxCategory(tx.id, selectedCatId);
            const res = await api.applySingleRule(activeRule.id, false);
            tx.matching_rule = { ...activeRule, category_id: selectedCatId, category_name: chosenCat.name };
            toast(
              `Règle « ${activeRule.name} » mise à jour → ${chosenCat.name} (${res.updated || 0} autre(s) opération(s) mise(s) à jour) !`,
              "success"
            );
            renderModalRuleBox();
            renderCurrentTab();
          } catch (err) {
            toast(err.message || "Impossible de mettre à jour la règle.", "error");
          }
        });
      } else {
        box.innerHTML = `
          <button type="button" class="btn btn-ghost btn-sm" id="btn-modal-create-rule" style="align-self:flex-start;padding:3px 8px;font-size:0.76rem;" title="Créer une règle automatique pour classer ce tiers et les futurs achats similaires">
            ⚡ Toujours classer ce tiers dans cette catégorie
          </button>`;

        box.querySelector("#btn-modal-create-rule")?.addEventListener("click", async () => {
          if (!chosenCat) {
            toast("Sélectionne d'abord une catégorie.", "error");
            return;
          }
          const hasCp = Boolean((tx.counterparty || "").trim());
          const defaultPattern = hasCp
            ? tx.counterparty.trim()
            : (tx.description || "").trim().slice(0, 40);
          const pattern = window.prompt(
            `Motif à reconnaître pour classer automatiquement dans « ${chosenCat.name} » :\n(insensible à la casse, tu peux raccourcir pour couvrir plus de variantes)`,
            defaultPattern
          );
          if (!pattern || !pattern.trim()) return;
          const cleanPattern = pattern.trim();
          try {
            const createdRule = await api.createRule({
              name: `Auto: ${cleanPattern.slice(0, 36)}`,
              pattern: cleanPattern,
              match_field: hasCp ? "counterparty" : "any",
              category_id: selectedCatId,
              priority: 15,
              is_regex: false,
            });
            await api.updateTxCategory(tx.id, selectedCatId);
            const res = await api.applySingleRule(createdRule.id, false);
            toast(
              `Règle « ${cleanPattern} » → ${chosenCat.name} créée et appliquée (${res.updated || 0} autre(s) opération(s) mise(s) à jour) !`,
              "success"
            );
            closeModal();
            renderCurrentTab();
          } catch (err) {
            toast(err.message || "Impossible de créer la règle.", "error");
          }
        });
      }
    };

    backdrop.querySelector("#modal-tx-cat-select")?.addEventListener("change", async (e) => {
      const newCatId = e.target.value;
      await api.updateTxCategory(tx.id, newCatId);
      tx.category_id = Number(newCatId);
      applyCategoryTintToRowAndSelect(tx.id, newCatId);
      const chosen = categories.find((c) => String(c.id) === String(newCatId));
      if (chosen) {
        const isLight = document.body.classList.contains("light");
        e.target.style.backgroundColor = blendWithThemeSurface(chosen.color, isLight ? 0.16 : 0.24);
        e.target.style.borderLeft = `4px solid ${chosen.color}`;
      }
      renderModalRuleBox();
      toast("Catégorie mise à jour.", "success");
    });

    renderModalRuleBox();

    const saveNote = async () => {
      const btn = backdrop.querySelector("#btn-modal-save-note");
      const val = backdrop.querySelector("#modal-tx-notes")?.value ?? "";
      try {
        if (btn) btn.disabled = true;
        await api.patchTransaction(tx.id, { notes: val });
        tx.notes = val.trim();
        toast(tx.notes ? "Note enregistrée." : "Note effacée.", "success");
        if (state.tab === "transactions") {
          renderCurrentTab();
        }
      } catch (err) {
        toast(err.message || "Erreur lors de l'enregistrement de la note.", "error");
      } finally {
        if (btn) btn.disabled = false;
      }
    };
    backdrop.querySelector("#btn-modal-save-note")?.addEventListener("click", saveNote);
    backdrop.querySelector("#modal-tx-notes")?.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        saveNote();
      }
    });
  } catch (err) {
    toast(err.message || "Impossible de charger les détails.", "error");
    closeModal();
  }
}

