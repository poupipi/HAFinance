import { api } from "../api.js";
import { fmtDate, fmtEur } from "../charts.js";
import { esc, freqLabel, renderGroupedCategoryOptions, state, toast } from "../shared.js";

const FREQ_OPTIONS = ["weekly", "monthly", "quarterly", "yearly"];

/**
 * Open the manual recurring item creation modal (supports both Expenses & Incomes).
 * - If initialTxIds is non-empty (e.g. launched from Transactions bulk bar), previews those transactions directly.
 * - If initialTxIds is empty (e.g. launched from "+ Ajouter un abonnement" in Abonnements), shows an inline
 *   transaction search & multi-select picker so the user can pick 1 or more transactions.
 */
export async function openCreateRecurringModal({ initialTxIds = [], onCreated = null } = {}) {
  document.getElementById("rec-create-modal")?.remove();

  const categories = state.categories?.length ? state.categories : await api.categories();
  state.categories = categories;

  const pickerMode = !initialTxIds || initialTxIds.length === 0;
  const selectedIds = new Set((initialTxIds || []).map((id) => Number(id)).filter((id) => id > 0));
  const selectedTxCache = new Map();

  let currentPreview = null;
  let previewSeq = 0;
  let pickerSearchTimer = null;
  let userEditedName = false;
  let userEditedFreq = false;
  let userEditedCat = false;

  const backdrop = document.createElement("div");
  backdrop.id = "rec-create-modal";
  backdrop.className = "modal-backdrop";
  backdrop.innerHTML = `
    <div class="modal-card" role="dialog" aria-modal="true" style="max-width:760px;">
      <div class="modal-header" style="margin-bottom:12px;">
        <div>
          <h2 style="margin:0;font-size:1.12rem;">🔁 Créer un abonnement / revenu fixe</h2>
          <div class="muted" style="font-size:0.8rem;margin-top:3px;">
            Même destinataire requis • Montants cohérents à ±10 % • Fréquence détectée auto (±4 j) ou manuelle.
          </div>
        </div>
        <button type="button" class="btn btn-ghost btn-sm" id="btn-close-rec-modal" aria-label="Fermer">✕</button>
      </div>

      ${
        pickerMode
          ? `
        <div class="step-box" style="margin-bottom:14px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px;flex-wrap:wrap;">
            <div class="step-title" style="margin:0;">1. Définir à partir d'une ou plusieurs transactions</div>
            <div id="rec-pick-quick-wrap" style="display:flex;gap:6px;align-items:center;"></div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px;">
            <input type="text" id="rec-pick-search" placeholder="Rechercher un destinataire, libellé ou Mandatsreferenz..." style="flex:1;min-width:210px;" />
            <select id="rec-pick-dir" style="width:auto;min-width:155px;">
              <option value="">Dépenses & Revenus</option>
              <option value="expense">Dépenses uniquement (−)</option>
              <option value="income">Revenus uniquement (+)</option>
            </select>
          </div>
          <div id="rec-pick-selected-chips" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px;"></div>
          <div id="rec-pick-list" style="max-height:220px;overflow-y:auto;border:1px solid var(--border);border-radius:10px;background:var(--bg);">
            <div class="muted" style="padding:16px;text-align:center;font-size:0.84rem;">Chargement des transactions...</div>
          </div>
        </div>`
          : ""
      }

      <div id="rec-preview-status" style="margin-bottom:12px;"></div>

      <form id="rec-create-form" class="hidden">
        <div class="step-box" style="margin-bottom:14px;">
          <div class="step-title" style="margin-bottom:10px;">${pickerMode ? "2. Paramètres de l'abonnement" : "Paramètres de l'abonnement"}</div>
          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px;margin-bottom:10px;">
            <div>
              <label for="rec-new-name" style="display:block;font-size:0.78rem;margin-bottom:4px;" class="muted">Nom de l'abonnement / revenu fixe</label>
              <input type="text" id="rec-new-name" required maxlength="80" placeholder="Ex: Netflix, Kindergeld, Assurance..." />
            </div>
            <div>
              <label for="rec-new-freq" style="display:block;font-size:0.78rem;margin-bottom:4px;" class="muted">Fréquence *</label>
              <select id="rec-new-freq" required>
                <option value="">— Choisir la fréquence —</option>
                ${FREQ_OPTIONS.map((f) => `<option value="${f}">${esc(freqLabel(f))}</option>`).join("")}
              </select>
            </div>
            <div>
              <label for="rec-new-cat" style="display:block;font-size:0.78rem;margin-bottom:4px;" class="muted">Catégorie</label>
              <select id="rec-new-cat"></select>
            </div>
            <div>
              <label for="rec-new-notes" style="display:block;font-size:0.78rem;margin-bottom:4px;" class="muted">Notes (optionnel)</label>
              <input type="text" id="rec-new-notes" maxlength="160" placeholder="Ex: Contrat n°..., échéance..." />
            </div>
          </div>
          <label id="rec-new-rule-wrap" style="display:flex;align-items:center;gap:7px;font-size:0.82rem;color:var(--text-muted);cursor:pointer;">
            <input type="checkbox" id="rec-new-rule" checked style="width:auto;" />
            <span>Créer une règle automatique de catégorisation pour les futures opérations</span>
          </label>
        </div>

        <div id="rec-preview-txs" style="margin-bottom:14px;"></div>
      </form>

      <div style="display:flex;justify-content:flex-end;gap:8px;padding-top:10px;border-top:1px solid var(--border);">
        <button type="button" class="btn btn-secondary btn-sm" id="btn-cancel-rec-modal">Annuler</button>
        <button type="button" class="btn btn-success btn-sm" id="btn-rec-modal-submit" disabled>✓ Créer l'abonnement</button>
      </div>
    </div>`;

  document.body.appendChild(backdrop);

  const closeModal = () => {
    if (pickerSearchTimer) clearTimeout(pickerSearchTimer);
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
  backdrop.querySelector("#btn-close-rec-modal")?.addEventListener("click", closeModal);
  backdrop.querySelector("#btn-cancel-rec-modal")?.addEventListener("click", closeModal);

  const statusEl = backdrop.querySelector("#rec-preview-status");
  const formEl = backdrop.querySelector("#rec-create-form");
  const nameInput = backdrop.querySelector("#rec-new-name");
  const freqSelect = backdrop.querySelector("#rec-new-freq");
  const catSelect = backdrop.querySelector("#rec-new-cat");
  const notesInput = backdrop.querySelector("#rec-new-notes");
  const ruleCheckbox = backdrop.querySelector("#rec-new-rule");
  const ruleWrap = backdrop.querySelector("#rec-new-rule-wrap");
  const txListBox = backdrop.querySelector("#rec-preview-txs");
  const submitBtn = backdrop.querySelector("#btn-rec-modal-submit");

  const updateSubmitState = () => {
    const ok = Boolean(
      currentPreview?.valid &&
        selectedIds.size > 0 &&
        nameInput?.value?.trim() &&
        freqSelect?.value
    );
    submitBtn.disabled = !ok;
  };

  nameInput.addEventListener("input", () => {
    userEditedName = true;
    updateSubmitState();
  });
  freqSelect.addEventListener("change", () => {
    userEditedFreq = true;
    updateSubmitState();
  });
  catSelect.addEventListener("change", () => {
    userEditedCat = true;
  });

  const renderSelectedChips = () => {
    if (!pickerMode) return;
    const chipsEl = backdrop.querySelector("#rec-pick-selected-chips");
    const quickWrap = backdrop.querySelector("#rec-pick-quick-wrap");
    if (!chipsEl || !quickWrap) return;

    const idsArr = Array.from(selectedIds);
    if (!idsArr.length) {
      chipsEl.innerHTML = `<span class="muted" style="font-size:0.78rem;">Aucune transaction sélectionnée.</span>`;
      quickWrap.innerHTML = "";
      return;
    }

    const firstTx = selectedTxCache.get(idsArr[0]);
    quickWrap.innerHTML = `
      ${
        firstTx?.counterparty
          ? `<button type="button" class="btn btn-secondary btn-sm" id="btn-rec-filter-same-cp" style="padding:3px 8px;font-size:0.74rem;" title="Rechercher d'autres opérations de ce destinataire">🔍 Même destinataire</button>`
          : ""
      }
      <button type="button" class="btn btn-ghost btn-sm" id="btn-rec-clear-picks" style="padding:3px 8px;font-size:0.74rem;">Tout effacer (${idsArr.length})</button>`;

    quickWrap.querySelector("#btn-rec-filter-same-cp")?.addEventListener("click", () => {
      const inp = backdrop.querySelector("#rec-pick-search");
      if (inp && firstTx?.counterparty) {
        inp.value = firstTx.counterparty;
        loadPickerTransactions();
      }
    });
    quickWrap.querySelector("#btn-rec-clear-picks")?.addEventListener("click", () => {
      selectedIds.clear();
      syncPickerCheckboxes();
      renderSelectedChips();
      runPreview();
    });

    chipsEl.innerHTML = idsArr
      .map((id) => {
        const tx = selectedTxCache.get(id);
        const label = tx
          ? `${fmtDate(tx.booking_date)} • ${(tx.counterparty || "—").slice(0, 22)} • ${tx.amount >= 0 ? "+" : ""}${fmtEur(tx.amount)}`
          : `#${id}`;
        return `
          <span class="badge badge-checking" style="display:inline-flex;align-items:center;gap:5px;">
            ${esc(label)}
            <button type="button" class="btn-rm-pick" data-tx-id="${id}" style="background:none;border:0;color:inherit;cursor:pointer;padding:0 2px;font-weight:700;">✕</button>
          </span>`;
      })
      .join("");

    chipsEl.querySelectorAll(".btn-rm-pick").forEach((btn) => {
      btn.addEventListener("click", () => {
        selectedIds.delete(Number(btn.dataset.txId));
        syncPickerCheckboxes();
        renderSelectedChips();
        runPreview();
      });
    });
  };

  const syncPickerCheckboxes = () => {
    backdrop.querySelectorAll(".rec-pick-chk").forEach((chk) => {
      chk.checked = selectedIds.has(Number(chk.dataset.txId));
    });
  };

  const runPreview = async () => {
    const idsArr = Array.from(selectedIds);
    const seq = ++previewSeq;

    if (!idsArr.length) {
      currentPreview = null;
      formEl.classList.add("hidden");
      statusEl.innerHTML = `<div class="muted" style="font-size:0.84rem;padding:10px 12px;border:1px dashed var(--border);border-radius:10px;">
        Sélectionne 1 ou plusieurs transactions du même destinataire (dépenses à ±10 %, revenus tolérant les primes/bonus) pour créer l'abonnement ou revenu fixe.
      </div>`;
      updateSubmitState();
      return;
    }

    statusEl.innerHTML = `<div class="muted" style="font-size:0.84rem;padding:8px 0;">Analyse de ${idsArr.length} transaction(s)...</div>`;
    try {
      const res = await api.recurringPreviewFromTx(idsArr);
      if (seq !== previewSeq) return;
      currentPreview = res;

      (res.transactions || []).forEach((t) => selectedTxCache.set(Number(t.id), t));
      if (pickerMode) renderSelectedChips();

      if (!res.valid) {
        formEl.classList.add("hidden");
        statusEl.innerHTML = `
          <div style="padding:11px 14px;border-radius:10px;border:1px solid rgba(239,68,68,0.45);background:rgba(239,68,68,0.1);color:#fca5a5;font-size:0.85rem;">
            <strong>⚠️ Sélection non valide :</strong> ${esc(res.error || "Impossible de créer un abonnement avec ces transactions.")}
          </div>`;
        updateSubmitState();
        return;
      }

      const isIncome = res.direction === "income";
      const amtText = `${isIncome ? "+" : "-"}${fmtEur(res.expected_amount)}`;
      const dirBadge = isIncome
        ? `<span class="badge badge-savings">📈 Revenu fixe</span>`
        : `<span class="badge badge-checking">📉 Dépense fixe</span>`;
      const mrefBadge = res.mandate_id
        ? `<span class="badge badge-investment" title="Détection précise par référence de mandat SEPA">🔑 Mandat : ${esc(res.mandate_id)}</span>`
        : "";
      const freqBanner = res.frequency_auto
        ? `<div style="margin-top:6px;font-size:0.8rem;color:#86efac;">✅ ${esc(res.frequency_message)}</div>`
        : `<div style="margin-top:6px;font-size:0.8rem;color:#fcd34d;">⚠️ ${esc(res.frequency_message)}</div>`;
      const bonusBanner = res.bonus_warning
        ? `<div style="margin-top:6px;font-size:0.8rem;color:#93c5fd;">💡 ${esc(res.bonus_warning)}</div>`
        : "";

      statusEl.innerHTML = `
        <div style="padding:11px 14px;border-radius:10px;border:1px solid rgba(34,197,94,0.35);background:rgba(34,197,94,0.08);">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              ${dirBadge}
              <strong>${esc(res.counterparty)}</strong>
              <span class="badge">${res.occurrences} op. sélectionnée(s)</span>
              ${mrefBadge}
            </div>
            <strong class="num ${isIncome ? "positive" : "negative"}" style="font-size:1.05rem;">${amtText}</strong>
          </div>
          ${freqBanner}
          ${bonusBanner}
        </div>`;

      formEl.classList.remove("hidden");

      if (!userEditedName || !nameInput.value.trim()) {
        nameInput.value = res.suggested_name || res.counterparty || "";
        userEditedName = false;
      }
      if (!userEditedFreq) {
        freqSelect.value = res.detected_frequency || "";
      }
      if (!userEditedCat) {
        catSelect.innerHTML = renderGroupedCategoryOptions(categories, res.suggested_category_id);
      }

      if (res.mandate_id) {
        ruleWrap.classList.add("hidden");
        ruleCheckbox.checked = false;
      } else {
        ruleWrap.classList.remove("hidden");
      }

      if (!pickerMode && (res.transactions || []).length) {
        txListBox.innerHTML = `
          <div class="muted" style="font-size:0.78rem;margin-bottom:6px;">Transactions retenues (${res.transactions.length}) :</div>
          <div style="max-height:175px;overflow-y:auto;border:1px solid var(--border);border-radius:10px;background:var(--bg);">
            <table style="font-size:0.8rem;">
              <thead><tr><th>Date</th><th>Compte</th><th>Libellé</th><th class="num">Montant</th></tr></thead>
              <tbody>
                ${res.transactions
                  .map(
                    (t) => `
                  <tr>
                    <td style="white-space:nowrap;">${esc(fmtDate(t.booking_date))}</td>
                    <td><span class="badge">${esc(t.account_name || "—")}</span></td>
                    <td class="muted" style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(t.description || "—")}</td>
                    <td class="num ${t.amount >= 0 ? "positive" : "negative"}" style="font-weight:600;white-space:nowrap;">${t.amount >= 0 ? "+" : ""}${fmtEur(t.amount)}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>`;
      } else {
        txListBox.innerHTML = "";
      }

      updateSubmitState();
    } catch (err) {
      if (seq !== previewSeq) return;
      currentPreview = null;
      formEl.classList.add("hidden");
      statusEl.innerHTML = `
        <div style="padding:11px 14px;border-radius:10px;border:1px solid rgba(239,68,68,0.45);background:rgba(239,68,68,0.1);color:#fca5a5;font-size:0.85rem;">
          Erreur d'analyse : ${esc(err.message)}
        </div>`;
      updateSubmitState();
    }
  };

  const loadPickerTransactions = async () => {
    const listEl = backdrop.querySelector("#rec-pick-list");
    if (!listEl) return;
    const search = backdrop.querySelector("#rec-pick-search")?.value?.trim() || "";
    const direction = backdrop.querySelector("#rec-pick-dir")?.value || "";
    listEl.innerHTML = `<div class="muted" style="padding:14px;text-align:center;font-size:0.82rem;">Recherche...</div>`;
    try {
      const resp = await api.transactions({
        search,
        direction,
        limit: 50,
        offset: 0,
        sort: "date_desc",
      });
      const items = resp.items || [];
      if (!items.length) {
        listEl.innerHTML = `<div class="muted" style="padding:16px;text-align:center;font-size:0.82rem;">Aucune transaction trouvée.</div>`;
        return;
      }
      items.forEach((t) => selectedTxCache.set(Number(t.id), t));
      listEl.innerHTML = `
        <table style="font-size:0.8rem;">
          <tbody>
            ${items
              .map((t) => {
                const alreadyRec = Boolean(t.is_recurring_item);
                const checked = selectedIds.has(Number(t.id));
                return `
                  <tr class="${alreadyRec ? "muted" : "rec-pick-row"}" data-tx-id="${t.id}" style="${alreadyRec ? "opacity:0.55;" : "cursor:pointer;"}">
                    <td style="width:28px;padding-right:4px;">
                      <input type="checkbox" class="rec-pick-chk" data-tx-id="${t.id}" ${checked ? "checked" : ""} ${alreadyRec ? "disabled" : ""} style="width:auto;" />
                    </td>
                    <td style="white-space:nowrap;">${esc(fmtDate(t.booking_date))}</td>
                    <td>
                      <div style="font-weight:600;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                        <span>${esc(t.counterparty || "—")}</span>
                        ${alreadyRec ? `<span class="badge" style="font-size:0.68rem;" title="${esc(t.recurring_name || "Abonnement existant")}">Déjà abonné${t.recurring_name ? ` : ${esc(t.recurring_name)}` : ""}</span>` : ""}
                      </div>
                      <div class="muted" style="font-size:0.74rem;max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
                        ${esc(t.account_name || "")}${t.description ? ` • ${esc(t.description)}` : ""}
                      </div>
                    </td>
                    <td class="num ${t.amount >= 0 ? "positive" : "negative"}" style="font-weight:700;white-space:nowrap;">
                      ${t.amount >= 0 ? "+" : ""}${fmtEur(t.amount)}
                    </td>
                  </tr>`;
              })
              .join("")}
          </tbody>
        </table>`;

      listEl.querySelectorAll(".rec-pick-chk").forEach((chk) => {
        chk.addEventListener("click", (e) => e.stopPropagation());
        chk.addEventListener("change", () => {
          const id = Number(chk.dataset.txId);
          if (chk.checked) selectedIds.add(id);
          else selectedIds.delete(id);
          userEditedName = false;
          userEditedFreq = false;
          userEditedCat = false;
          renderSelectedChips();
          runPreview();
        });
      });

      listEl.querySelectorAll(".rec-pick-row").forEach((row) => {
        row.addEventListener("click", (e) => {
          if (e.target.closest("input")) return;
          const chk = row.querySelector(".rec-pick-chk");
          if (!chk || chk.disabled) return;
          chk.checked = !chk.checked;
          chk.dispatchEvent(new Event("change"));
        });
      });
    } catch (err) {
      listEl.innerHTML = `<div class="negative" style="padding:14px;text-align:center;font-size:0.82rem;">${esc(err.message)}</div>`;
    }
  };

  if (pickerMode) {
    backdrop.querySelector("#rec-pick-search")?.addEventListener("input", () => {
      if (pickerSearchTimer) clearTimeout(pickerSearchTimer);
      pickerSearchTimer = setTimeout(loadPickerTransactions, 260);
    });
    backdrop.querySelector("#rec-pick-dir")?.addEventListener("change", loadPickerTransactions);
    renderSelectedChips();
    loadPickerTransactions();
  }

  submitBtn.addEventListener("click", async () => {
    if (!currentPreview?.valid || !selectedIds.size) return;
    const freq = freqSelect.value;
    const name = nameInput.value.trim();
    if (!name) {
      toast("Indique un nom pour cet abonnement.", "error");
      return;
    }
    if (!freq) {
      toast("Choisis une fréquence avant de valider.", "error");
      return;
    }
    submitBtn.disabled = true;
    submitBtn.textContent = "Création...";
    try {
      const res = await api.recurringCreateFromTx({
        tx_ids: Array.from(selectedIds),
        name,
        frequency: freq,
        category_id: catSelect.value ? Number(catSelect.value) : null,
        create_rule: Boolean(ruleCheckbox.checked),
        apply_category: true,
        notes: notesInput.value.trim(),
      });
      const kindLbl = currentPreview.direction === "income" ? "Revenu fixe" : "Abonnement";
      toast(
        `${kindLbl} « ${name} » créé (${freqLabel(freq)})${res.rule_created ? " + règle auto créée" : ""} !`,
        "success"
      );
      closeModal();
      if (typeof onCreated === "function") onCreated(res);
    } catch (err) {
      toast(err.message || "Erreur lors de la création.", "error");
      submitBtn.textContent = "✓ Créer l'abonnement";
      updateSubmitState();
    }
  });

  await runPreview();
}
