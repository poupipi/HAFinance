import { api } from "../api.js";
import { fmtDate, fmtDateTime, fmtEur, fmtMonth } from "../charts.js";
import { accountTypeLabel, esc, state, toast } from "../shared.js";
import { openTransactionModal } from "./tx_modal.js";

const VALID_SUBTABS = ["connections", "accounts", "categories", "maintenance"];

function normSearch(val) {
  return String(val ?? "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

const RULE_FIELD_LABELS = { counterparty: "Tiers seul", description: "Libellé seul" };
const RULE_DIR_LABELS = { debit: "Débit (sortie)", credit: "Crédit (entrée)" };
const RULE_TX_TYPE_LABELS = {
  achat: "🛒 Achat",
  entree: "💶 Entrée",
  virement_interne: "🔁 Virement interne",
  achat_actions: "📈 Achat d'actions",
  vente_actions: "📉 Vente d'actions",
  remboursement_credit: "🏠 Remboursement crédit",
};

function ruleConditionChips(r) {
  const chips = [];
  if ((r.tx_type || "").trim()) {
    chips.push(RULE_TX_TYPE_LABELS[r.tx_type] || r.tx_type);
  }
  if (r.match_field && r.match_field !== "any" && (r.pattern || "").trim()) {
    chips.push(`🔤 ${RULE_FIELD_LABELS[r.match_field] || r.match_field}`);
  }
  if (r.direction && r.direction !== "any") chips.push(r.direction === "debit" ? "➖ Débit" : "➕ Crédit");
  const hasMin = r.amount_min !== null && r.amount_min !== undefined;
  const hasMax = r.amount_max !== null && r.amount_max !== undefined;
  if (hasMin && hasMax) chips.push(`💶 ${fmtEur(r.amount_min)} – ${fmtEur(r.amount_max)}`);
  else if (hasMin) chips.push(`💶 ≥ ${fmtEur(r.amount_min)}`);
  else if (hasMax) chips.push(`💶 ≤ ${fmtEur(r.amount_max)}`);
  if ((r.creditor_iban || "").trim()) chips.push(`⬅ Créditeur : ${r.creditor_iban}`);
  if ((r.debtor_iban || "").trim()) chips.push(`➡ Débiteur : ${r.debtor_iban}`);
  return chips;
}

function ruleAdvancedFieldsHtml(r = {}) {
  const mf = r.match_field || "any";
  const dir = r.direction || "any";
  const tt = r.tx_type || "";
  const numVal = (v) => (v === null || v === undefined ? "" : esc(v));
  const txTypeOpts = Object.entries(RULE_TX_TYPE_LABELS)
    .map(([k, lbl]) => `<option value="${k}" ${tt === k ? "selected" : ""}>${esc(lbl)}</option>`)
    .join("");
  return `
    <div class="form-grid" style="align-items:end;margin-top:8px;margin-bottom:0;">
      <div class="field">
        <label>Type d'opération</label>
        <select class="rule-adv-tx-type">
          <option value="" ${!tt ? "selected" : ""}>Tous les types</option>
          ${txTypeOpts}
        </select>
      </div>
      <div class="field">
        <label>Mot-clé appliqué sur</label>
        <select class="rule-adv-field">
          <option value="any" ${mf === "any" ? "selected" : ""}>Tiers + Libellé (recommandé)</option>
          <option value="counterparty" ${mf === "counterparty" ? "selected" : ""}>Tiers (nom) uniquement</option>
          <option value="description" ${mf === "description" ? "selected" : ""}>Libellé uniquement</option>
        </select>
      </div>
      <div class="field">
        <label>Sens</label>
        <select class="rule-adv-direction">
          <option value="any" ${dir === "any" ? "selected" : ""}>Débit et crédit</option>
          <option value="debit" ${dir === "debit" ? "selected" : ""}>${RULE_DIR_LABELS.debit}</option>
          <option value="credit" ${dir === "credit" ? "selected" : ""}>${RULE_DIR_LABELS.credit}</option>
        </select>
      </div>
      <div class="field">
        <label>Montant min (€, valeur absolue)</label>
        <input type="number" step="0.01" min="0" class="rule-adv-min" value="${numVal(r.amount_min)}" placeholder="ex. 3900" />
      </div>
      <div class="field">
        <label>Montant max (€, valeur absolue)</label>
        <input type="number" step="0.01" min="0" class="rule-adv-max" value="${numVal(r.amount_max)}" placeholder="ex. 3900" />
      </div>
      <div class="field">
        <label>IBAN créditeur (bénéficiaire)</label>
        <input type="text" class="rule-adv-cred" value="${esc(r.creditor_iban || "")}" placeholder="DE12 3456… (plusieurs : séparer par ,)" style="font-family:monospace;" />
      </div>
      <div class="field">
        <label>IBAN débiteur (émetteur)</label>
        <input type="text" class="rule-adv-deb" value="${esc(r.debtor_iban || "")}" placeholder="DE98 7654… (plusieurs : séparer par ,)" style="font-family:monospace;" />
      </div>
    </div>`;
}

function readRuleAdvanced(container) {
  const num = (sel) => {
    const raw = String(container.querySelector(sel)?.value ?? "").trim().replace(",", ".");
    if (!raw) return null;
    const n = Number(raw);
    return Number.isFinite(n) ? Math.abs(n) : null;
  };
  return {
    tx_type: container.querySelector(".rule-adv-tx-type")?.value || "",
    match_field: container.querySelector(".rule-adv-field")?.value || "any",
    direction: container.querySelector(".rule-adv-direction")?.value || "any",
    amount_min: num(".rule-adv-min"),
    amount_max: num(".rule-adv-max"),
    creditor_iban: String(container.querySelector(".rule-adv-cred")?.value || "").trim(),
    debtor_iban: String(container.querySelector(".rule-adv-deb")?.value || "").trim(),
  };
}

function ruleHasAnyCondition(pattern, adv) {
  return Boolean(
    (pattern || "").trim() ||
      (adv.tx_type || "").trim() ||
      adv.amount_min !== null ||
      adv.amount_max !== null ||
      adv.creditor_iban ||
      adv.debtor_iban
  );
}

export async function renderSync() {
  const root = document.getElementById("view-root");
  const actions = document.getElementById("topbar-actions");
  actions.innerHTML = "";

  const subTab = VALID_SUBTABS.includes(state.syncSubTab) ? state.syncSubTab : "connections";
  state.syncSubTab = subTab;

  const [ebStatus, ebConns, accounts, categories, rules, syncRuns, aiStatus, amzImap, ingFints] = await Promise.all([
    api.ebStatus(),
    api.ebConnections(),
    api.accounts(),
    api.categories(),
    api.rules(),
    api.syncRuns(),
    api.aiStatus(),
    api.amazonImapStatus(),
    api.ingFintsStatus(),
  ]);

  const catOpts = categories.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  const aiYearOpts = (aiStatus.available_years || [])
    .map((y) => `<option value="${esc(y.period)}">Année ${esc(y.period)} (${y.count} op.)</option>`)
    .join("");
  const aiMonthOpts = (aiStatus.available_months || [])
    .map((m) => `<option value="${esc(m.period)}">Mois ${esc(fmtMonth(m.period))} (${m.count} op.)</option>`)
    .join("");

  const subTabBarHtml = `
    <div class="card" style="padding:10px 14px;margin-bottom:18px;">
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
        <button type="button" class="btn btn-sm btn-sync-subtab ${subTab === "connections" ? "" : "btn-ghost"}" data-subtab="connections">
          🔌 Connexions
        </button>
        <button type="button" class="btn btn-sm btn-sync-subtab ${subTab === "accounts" ? "" : "btn-ghost"}" data-subtab="accounts">
          🏦 Comptes (${accounts.length})
        </button>
        <button type="button" class="btn btn-sm btn-sync-subtab ${subTab === "categories" ? "" : "btn-ghost"}" data-subtab="categories">
          🏷️ Catégories, Règles & IA
        </button>
        <button type="button" class="btn btn-sm btn-sync-subtab ${subTab === "maintenance" ? "" : "btn-ghost"}" data-subtab="maintenance">
          ⚙️ Sauvegarde & Journaux
        </button>
      </div>
    </div>`;

  let bodyHtml = "";

  if (subTab === "connections") {
    const connsHtml = ebConns.length
      ? ebConns
          .map(
            (c) => `
        <div class="account-row" style="padding:6px 0;">
          <div>
            <strong>${esc(c.aspsp_name)}</strong> (${esc(c.aspsp_country)})
            <span class="badge">${esc(c.status)}</span>
            <div class="muted" style="font-size:0.78rem;">Valide jusqu'au : ${esc(fmtDate(c.valid_until))}</div>
          </div>
        </div>`
          )
          .join("")
      : `<div class="muted" style="font-size:0.84rem;">Aucune banque Enable Banking connectée pour l'instant.</div>`;

    bodyHtml = `
      <div class="card" style="margin-bottom:20px;">
        <div class="section-header" style="flex-wrap:wrap;gap:10px;">
          <div>
            <h2 style="margin:0;">🏦 DKB — Enable Banking (API DSP2)</h2>
            <div class="muted" style="font-size:0.8rem;margin-top:2px;">
              Synchronisation automatique des comptes courants bancaires (soldes + transactions).
            </div>
          </div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <span class="badge ${ebStatus.configured ? "badge-investment" : "badge-loan"}">
              ${ebStatus.configured ? "✓ Clé & App ID configurés" : "Non configuré"}
            </span>
            <button type="button" class="btn btn-success btn-sm" id="btn-eb-sync-now">↻ Synchroniser maintenant</button>
          </div>
        </div>

        <div style="margin-top:10px;">
          <div class="muted" style="font-size:0.78rem;font-weight:600;margin-bottom:4px;">Connexions actives</div>
          ${connsHtml}
        </div>

        <details ${!ebStatus.configured || !ebConns.length ? "open" : ""} style="margin-top:14px;padding-top:12px;border-top:1px solid var(--border);">
          <summary style="cursor:pointer;font-size:0.84rem;font-weight:600;color:var(--text-muted);">
            ⚙️ Paramètres techniques Enable Banking & ajout de banque
          </summary>
          <div class="grid-2" style="margin-top:12px;margin-bottom:0;">
            <div class="step-box" style="margin-bottom:0;">
              <div class="step-title">Étape A — Identifiants de ton app Enable Banking</div>
              <form id="form-eb-config">
                <div class="field" style="margin-bottom:8px;">
                  <label>Application ID (UUID dans le Control Panel Enable Banking)</label>
                  <input name="app_id" value="${esc(ebStatus.app_id)}" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" />
                </div>
                <div class="field" style="margin-bottom:10px;">
                  <label>Redirect URL (déclarée dans Enable Banking, en https://)</label>
                  <input name="redirect_url" value="${esc(ebStatus.redirect_url)}" />
                </div>
                <button class="btn btn-sm" type="submit">Enregistrer App ID & URL</button>
              </form>

              <hr style="border:0;border-top:1px solid var(--border);margin:14px 0;" />

              <form id="form-eb-key">
                <div class="field" style="margin-bottom:8px;">
                  <label>Clé privée RSA (.pem) — stockée localement (${ebStatus.has_private_key ? "✓ présente" : "absente"})</label>
                  <input type="file" name="file" accept=".pem,.key" required />
                </div>
                <button class="btn btn-secondary btn-sm" type="submit">Importer la clé .pem</button>
              </form>
            </div>

            <div class="step-box" style="margin-bottom:0;">
              <div class="step-title">Étape B — Connecter une banque (zéro port ouvert requis)</div>
              <div class="form-grid" style="margin-bottom:8px;">
                <div class="field"><label>Pays</label><input id="eb-country" value="DE" /></div>
                <div class="field"><label>Rechercher banque</label><input id="eb-search" value="DKB" /></div>
              </div>
              <div style="display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap;">
                <button type="button" class="btn btn-secondary btn-sm" id="btn-eb-find">🔎 Chercher banque</button>
              </div>
              <div id="eb-aspsp-results" style="margin-bottom:10px;"></div>
              <div id="eb-auth-link-box" class="hidden" style="margin-bottom:10px;"></div>

              <form id="form-eb-complete">
                <div class="field" style="margin-bottom:8px;">
                  <label>Après validation dans ton app bancaire, colle ici l'URL de retour (<code>?code=...</code>) ou le code</label>
                  <input name="code_or_url" placeholder="https://localhost:8099/api/enablebanking/callback?code=..." required />
                </div>
                <button class="btn btn-success btn-sm" type="submit">✓ Finaliser la connexion & synchroniser</button>
              </form>
            </div>
          </div>
        </details>
      </div>

      <div class="card" style="margin-bottom:20px;">
        <div class="section-header" style="flex-wrap:wrap;gap:10px;">
          <div>
            <h2 style="margin:0;">🦁 ING Allemagne — FinTS 3.0 (Extra-Konto + Direkt-Depot)</h2>
            <div class="muted" style="font-size:0.8rem;margin-top:2px;">
              Synchronise automatiquement tes <strong>Extra-Konten</strong> (soldes + transactions) et tes <strong>Direkt-Depots</strong> (positions ETF/actions, achats / Sparpläne) en lecture seule.
            </div>
          </div>
          <span class="badge ${ingFints.configured ? "badge-savings" : "badge-loan"}">
            ${ingFints.configured ? "✓ Configuré (lecture seule)" : "Non configuré"}
          </span>
        </div>

        ${
          ingFints.configured
            ? `
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px;">
            <select id="ing-fints-days" style="width:auto;min-width:170px;">
              <option value="30">30 derniers jours</option>
              <option value="90" selected>90 derniers jours</option>
              <option value="180">6 derniers mois</option>
              <option value="365">12 derniers mois</option>
            </select>
            <button type="button" class="btn btn-success btn-sm" id="btn-ing-fints-sync">↻ Synchroniser ING FinTS maintenant</button>
            <button type="button" class="btn btn-secondary btn-sm" id="btn-ing-fints-test">🔌 Tester & Lister comptes ING</button>
            ${
              ingFints.last_sync
                ? `<span class="muted" style="font-size:0.78rem;">Dernière synchro : ${esc(fmtDateTime(ingFints.last_sync))}${ingFints.last_status ? ` — ${esc(ingFints.last_status)}` : ""}</span>`
                : ""
            }
          </div>`
            : ""
        }

        <div id="ing-fints-result-box" class="hidden" style="margin-top:10px;"></div>

        <details ${!ingFints.configured ? "open" : ""} style="margin-top:14px;padding-top:12px;border-top:1px solid var(--border);">
          <summary style="cursor:pointer;font-size:0.84rem;font-weight:600;color:var(--text-muted);">
            ⚙️ Paramètres ING FinTS (identifiants, serveur, synchro auto 12 h)
          </summary>
          <form id="form-ing-fints-config" style="margin-top:12px;">
            <div class="form-grid">
              <div class="field">
                <label>Identifiant ING (Benutzername)</label>
                <input name="user_id" value="${esc(ingFints.user_id || "")}" placeholder="Ton Benutzername ING" required autocomplete="username" />
              </div>
              <div class="field">
                <label>Mot de passe / PIN ING (stocké localement)</label>
                <input type="password" name="pin" placeholder="${ingFints.pin_configured ? "•••••••• (laisser vide pour conserver)" : "Mot de passe / PIN ING"}" autocomplete="new-password" />
              </div>
              <div class="field">
                <label>Product-ID FinTS (optionnel — gratuit sur fints.org)</label>
                <input name="product_id" value="${esc(ingFints.product_id || "")}" placeholder="Optionnel (si exigé par ING)" />
              </div>
              <div class="field">
                <label>Serveur FinTS ING</label>
                <input name="url" value="${esc(ingFints.url || "https://fints.ing.de/fints/")}" placeholder="https://fints.ing.de/fints/" />
              </div>
            </div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-top:8px;">
              <label style="display:flex;align-items:center;gap:7px;font-size:0.82rem;cursor:pointer;">
                <input type="checkbox" name="enabled" ${ingFints.enabled ? "checked" : ""} style="width:auto;" />
                <span>Synchroniser automatiquement ING Extra-Konto & Direkt-Depot toutes les 12 h</span>
              </label>
              <div style="display:flex;gap:8px;flex-wrap:wrap;">
                <button class="btn btn-sm" type="submit">💾 Enregistrer</button>
                ${ingFints.pin_configured ? `<button type="button" class="btn btn-ghost btn-sm" id="btn-ing-fints-clear">🗑 Effacer PIN</button>` : ""}
              </div>
            </div>
          </form>
          <div class="muted" style="font-size:0.77rem;margin-top:10px;">
            🔒 <strong>Sécurité :</strong> ING limite son serveur FinTS strictement à la <strong>lecture seule</strong> (aucun virement ni ordre de bourse possible). Les dépôts sont associés automatiquement par <strong>Depotnummer</strong> et tes PRU existants sont préservés.
          </div>
        </details>
      </div>

      <div class="card">
        <div class="section-header" style="flex-wrap:wrap;gap:10px;">
          <div>
            <h2 style="margin:0;">📦 Amazon — Enrichissement par e-mails IMAP</h2>
            <div class="muted" style="font-size:0.8rem;margin-top:2px;">
              ${amzImap.total_orders || 0} article(s) en base (${amzImap.matched_orders || 0} rapproché(s), ${amzImap.unmatched_orders || 0} en attente) — inscrit le nom exact des articles dans tes opérations bancaires.
            </div>
          </div>
          <span class="badge ${amzImap.enabled ? "badge-savings" : amzImap.configured ? "badge-checking" : ""}">
            ${amzImap.enabled ? "✅ Synchro auto active" : amzImap.configured ? "⏸ Configuré (manuel)" : "⚙️ Non configuré"}
          </span>
        </div>

        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px;">
          ${
            amzImap.configured
              ? `
            <select id="amazon-imap-days" style="width:auto;min-width:175px;">
              <option value="30">30 derniers jours</option>
              <option value="90" selected>90 derniers jours</option>
              <option value="365">12 derniers mois</option>
              <option value="730">2 dernières années</option>
              <option value="1825">5 dernières années (complet)</option>
            </select>
            <button type="button" class="btn btn-success btn-sm" id="btn-amazon-imap-sync">📧 Synchroniser les e-mails Amazon maintenant</button>`
              : ""
          }
          <button type="button" class="btn btn-secondary btn-sm" id="btn-amazon-reconcile">↻ Re-rapprocher avec DKB / PayPal</button>
          ${
            amzImap.last_sync
              ? `<span class="muted" style="font-size:0.78rem;">Dernière synchro : ${esc(fmtDateTime(amzImap.last_sync))}${amzImap.last_status ? ` — ${esc(amzImap.last_status)}` : ""}</span>`
              : ""
          }
        </div>

        <details ${!amzImap.configured ? "open" : ""} style="margin-top:14px;padding-top:12px;border-top:1px solid var(--border);">
          <summary style="cursor:pointer;font-size:0.84rem;font-weight:600;color:var(--text-muted);">
            ⚙️ Paramètres IMAP (serveur, dossier, mot de passe d'application)
          </summary>

          <div style="display:flex;gap:6px;flex-wrap:wrap;margin:12px 0 10px;align-items:center;">
            <span class="muted" style="font-size:0.76rem;">Pré-remplir :</span>
            <button type="button" class="btn btn-ghost btn-sm btn-imap-preset" data-host="imap.gmail.com" data-port="993" data-folder="INBOX">Gmail</button>
            <button type="button" class="btn btn-ghost btn-sm btn-imap-preset" data-host="imap.mail.me.com" data-port="993" data-folder="INBOX">iCloud</button>
            <button type="button" class="btn btn-ghost btn-sm btn-imap-preset" data-host="imap.gmx.net" data-port="993" data-folder="INBOX">GMX</button>
            <button type="button" class="btn btn-ghost btn-sm btn-imap-preset" data-host="imap.web.de" data-port="993" data-folder="INBOX">Web.de</button>
            <button type="button" class="btn btn-ghost btn-sm btn-imap-preset" data-host="outlook.office365.com" data-port="993" data-folder="INBOX">Outlook</button>
          </div>

          <form id="form-amazon-imap-config" style="margin-bottom:10px;">
            <div class="form-grid">
              <div class="field">
                <label>Serveur IMAP (SSL/TLS)</label>
                <input name="host" value="${esc(amzImap.host || "")}" placeholder="imap.gmail.com" required />
              </div>
              <div class="field" style="max-width:110px;">
                <label>Port</label>
                <input type="number" name="port" value="${esc(amzImap.port || 993)}" min="1" max="65535" required />
              </div>
              <div class="field">
                <label>Adresse e-mail</label>
                <input type="email" name="username" value="${esc(amzImap.username || "")}" placeholder="prenom.nom@gmail.com" required />
              </div>
              <div class="field">
                <label>Mot de passe d'application (stocké localement)</label>
                <input type="password" name="password" placeholder="${amzImap.password_configured ? "•••••••• (laisser vide pour conserver)" : "Mot de passe d'application 16 car."}" autocomplete="new-password" />
              </div>
              <div class="field">
                <label>Dossier IMAP (ex. INBOX ou Shopping/Amazon)</label>
                <input name="folder" value="${esc(amzImap.folder || "INBOX")}" placeholder="INBOX" />
              </div>
            </div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-top:8px;">
              <label style="display:flex;align-items:center;gap:7px;font-size:0.82rem;cursor:pointer;">
                <input type="checkbox" name="enabled" ${amzImap.enabled ? "checked" : ""} style="width:auto;" />
                <span>Synchroniser automatiquement les e-mails Amazon à chaque synchro DKB</span>
              </label>
              <div style="display:flex;gap:8px;flex-wrap:wrap;">
                <button class="btn btn-sm" type="submit">💾 Enregistrer</button>
                ${amzImap.configured ? `<button type="button" class="btn btn-secondary btn-sm" id="btn-amazon-imap-test">🔌 Tester</button>` : ""}
                ${amzImap.password_configured ? `<button type="button" class="btn btn-ghost btn-sm" id="btn-amazon-imap-clear">🗑 Effacer mdp</button>` : ""}
              </div>
            </div>
          </form>

          <div class="muted" style="font-size:0.77rem;">
            💡 <strong>Astuce sécurité (Gmail / iCloud) :</strong> crée un <em>Mot de passe d'application</em> dédié à HAFinance. Lecture seule stricte : tes e-mails ne sont jamais marqués comme lus ni modifiés.
          </div>
        </details>

        <details style="margin-top:10px;">
          <summary style="cursor:pointer;font-size:0.8rem;color:var(--text-muted);">
            📎 Import ponctuel CSV Amazon (RGPD ou Order History Reporter)
          </summary>
          <form id="form-amazon-csv" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:8px;">
            <input type="file" name="file" accept=".csv,.txt" required style="flex:1 1 260px;" />
            <button class="btn btn-secondary btn-sm" type="submit">📦 Importer & Rapprocher Amazon CSV</button>
          </form>
        </details>
      </div>`;
  } else if (subTab === "accounts") {
    bodyHtml = `
      <div class="card" style="margin-bottom:20px;">
        <div class="section-header">
          <h2 style="margin:0;">🏦 Mes comptes (${accounts.length}) — Renommer, IBAN, Fusionner</h2>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Compte</th>
                <th>Type</th>
                <th>IBAN / N° dépôt</th>
                <th class="num">Opérations</th>
                <th class="num">Solde</th>
                <th class="num">Actions</th>
              </tr>
            </thead>
            <tbody>
              ${
                accounts.length
                  ? accounts
                      .map((a) => {
                        const count = (a.tx_count || 0) + (a.trade_count || 0);
                        const mergeTargets = accounts
                          .filter((other) => other.id !== a.id && other.account_type === a.account_type)
                          .map((other) => `<option value="${other.id}">${esc(other.name)}</option>`)
                          .join("");
                        return `
                    <tr>
                      <td>
                        <div style="display:inline-flex;align-items:center;gap:6px;">
                          <strong>${esc(a.name)}</strong>
                          <button type="button" class="btn btn-ghost btn-sm btn-rename-account" data-id="${a.id}" data-name="${esc(a.name)}" style="padding:1px 6px;font-size:0.74rem;" title="Renommer ce compte">✏️</button>
                        </div>
                        <div class="muted" style="font-size:0.75rem;">${esc(a.institution)}</div>
                      </td>
                      <td><span class="badge badge-${esc(a.account_type)}">${accountTypeLabel(a.account_type)}</span></td>
                      <td>
                        <div style="display:inline-flex;align-items:center;gap:6px;">
                          <code style="font-size:0.76rem;">${esc(a.iban || "—")}</code>
                          <button type="button" class="btn btn-ghost btn-sm btn-edit-account-iban" data-id="${a.id}" data-name="${esc(a.name)}" data-iban="${esc(a.iban || "")}" data-type="${esc(a.account_type)}" style="padding:1px 6px;font-size:0.74rem;" title="Renseigner ou modifier l'IBAN / N° de dépôt">✏️</button>
                        </div>
                      </td>
                      <td class="num"><span class="badge">${count} op.</span></td>
                      <td class="num ${a.balance < 0 ? "negative" : ""}">${fmtEur(a.balance)}</td>
                      <td class="num" style="white-space:nowrap;">
                        ${
                          mergeTargets
                            ? `<select class="merge-target-select" data-source-id="${a.id}" style="width:auto;max-width:165px;padding:4px 6px;font-size:0.78rem;margin-right:4px;">
                                <option value="">⇄ Fusionner vers...</option>${mergeTargets}
                              </select>`
                            : ""
                        }
                        <button class="btn btn-danger btn-sm btn-del-account" data-id="${a.id}" data-name="${esc(a.name)}" data-count="${count}">🗑 Supprimer</button>
                      </td>
                    </tr>`;
                      })
                      .join("")
                  : `<tr><td colspan="6" class="muted" style="text-align:center;">Aucun compte.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="section-header"><h3 style="margin:0;">➕ Créer un compte manuel (CTO, Épargne, Crédit...)</h3></div>
        <form id="form-new-account">
          <div class="form-grid">
            <div class="field"><label>Nom</label><input name="name" placeholder="Ex: Société Générale CTO" required /></div>
            <div class="field"><label>Banque</label><input name="institution" placeholder="Ex: Société Générale / ING / DKB" required /></div>
            <div class="field"><label>Type</label>
              <select name="account_type">
                <option value="investment">Bourse (ETF / CTO)</option>
                <option value="checking">Compte courant</option>
                <option value="savings">Épargne / Livret</option>
              </select>
            </div>
            <div class="field"><label>IBAN / Réf (optionnel)</label><input name="iban" placeholder="DE... ou FR..." /></div>
          </div>
          <button class="btn btn-sm" type="submit">+ Créer le compte</button>
        </form>
      </div>`;
  } else if (subTab === "categories") {
    const rf = state.syncRuleFilter || (state.syncRuleFilter = { name: "", pattern: "", cond: "", category: "", sortCol: "", sortDir: "asc" });
    const cf = state.syncCatFilter || (state.syncCatFilter = { name: "", kind: "", usage: "", sortCol: "", sortDir: "asc" });
    const ruleCatNames = Array.from(new Set(rules.map((r) => r.category_name).filter(Boolean))).sort((a, b) =>
      a.localeCompare(b, "fr")
    );
    const ruleCatFilterOpts = ruleCatNames
      .map((cn) => `<option value="${esc(cn)}" ${rf.category === cn ? "selected" : ""}>${esc(cn)}</option>`)
      .join("");

    bodyHtml = `
      <div class="card" style="margin-bottom:20px;">
        <div class="section-header" style="flex-wrap:wrap;gap:8px;">
          <h2 style="margin:0;">⚡ Règles automatiques (<span id="rules-filter-count">${rules.length}</span>)</h2>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            <label style="display:inline-flex;align-items:center;gap:6px;font-size:0.79rem;cursor:pointer;padding:4px 9px;border:1px solid var(--border);border-radius:8px;background:var(--bg);" title="Par défaut, l'application d'une règle ne touche qu'aux opérations 'Non catégorisé'. Coche cette case pour remplacer aussi la catégorie existante des opérations correspondantes.">
              <input type="checkbox" id="chk-rules-overwrite" style="width:auto;" />
              <span>Remplacer catégories existantes</span>
            </label>
            <button class="btn btn-sm" id="btn-detect-transfers" title="Recalculer le type automatique (Virement interne, Achat/Vente actions, Remboursement crédit, Achat, Entrée) sur tout l'historique sans toucher à tes catégories">🔁 Recalculer les types auto</button>
            <button class="btn btn-secondary btn-sm" id="btn-learn-rules" title="Créer automatiquement des règles locales à partir des marchands déjà classés dans ton historique">✨ Apprendre de l'historique</button>
            <button class="btn btn-secondary btn-sm" id="btn-apply-rules" title="Appliquer toutes les règles (uniquement aux non catégorisées, ou en remplaçant si la case est cochée)">▶ Appliquer à tout</button>
          </div>
        </div>
        <form id="form-new-rule" style="margin-bottom:14px;">
          <div class="form-grid" style="align-items:end;">
            <div class="field"><label>Nom</label><input name="name" placeholder="Ex: Boulangerie" required /></div>
            <div class="field"><label>Mot-clé ou Regex (optionnel si autre condition)</label><input name="pattern" placeholder="BÄCKEREI|PAUL" /></div>
            <div class="field"><label>Catégorie</label><select name="category_id">${catOpts}</select></div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;">
              <button class="btn btn-sm" type="submit">+ Ajouter la règle</button>
              <button class="btn btn-secondary btn-sm" type="button" id="btn-test-new-rule" title="Prévisualiser les opérations qui correspondent à cette règle sans rien modifier">🧪 Tester</button>
            </div>
          </div>
          <details style="margin-top:4px;">
            <summary style="cursor:pointer;font-size:0.82rem;font-weight:600;color:var(--text-muted);">
              ➕ Conditions avancées (type d'opération, IBAN créditeur / débiteur, montant, sens, champ du mot-clé)
            </summary>
            ${ruleAdvancedFieldsHtml()}
            <div class="muted" style="font-size:0.76rem;margin-top:6px;">
              Toutes les conditions renseignées doivent être vraies (ET). Le montant est comparé en valeur absolue ; combine-le avec le <strong>Sens</strong> pour distinguer dépenses et revenus.
            </div>
          </details>
        </form>
        <div id="rule-test-box" class="hidden" style="margin-bottom:14px;"></div>
        <div class="table-wrap" style="max-height:460px;overflow-y:auto;">
          <table style="font-size:0.84rem;">
            <thead>
              <tr>
                <th class="th-sort-rule" data-col="name" style="cursor:pointer;user-select:none;">Nom <span class="sort-ind" data-for="rule-name"></span></th>
                <th class="th-sort-rule" data-col="pattern" style="cursor:pointer;user-select:none;">Mot-clé / Regex <span class="sort-ind" data-for="rule-pattern"></span></th>
                <th>Conditions</th>
                <th class="th-sort-rule" data-col="category_name" style="cursor:pointer;user-select:none;">Catégorie <span class="sort-ind" data-for="rule-category_name"></span></th>
                <th class="num">Action</th>
              </tr>
              <tr>
                <th style="padding:6px 8px;text-transform:none;letter-spacing:0;">
                  <input id="filter-rule-name" type="search" value="${esc(rf.name)}" placeholder="🔎 Filtrer par nom…" style="padding:5px 8px;font-size:0.79rem;width:100%;" />
                </th>
                <th style="padding:6px 8px;text-transform:none;letter-spacing:0;">
                  <input id="filter-rule-pattern" type="search" value="${esc(rf.pattern)}" placeholder="🔎 Filtrer par mot-clé / regex…" style="padding:5px 8px;font-size:0.79rem;width:100%;" />
                </th>
                <th style="padding:6px 8px;text-transform:none;letter-spacing:0;">
                  <input id="filter-rule-cond" type="search" value="${esc(rf.cond || "")}" placeholder="🔎 IBAN, montant, débit…" style="padding:5px 8px;font-size:0.79rem;width:100%;" />
                </th>
                <th style="padding:6px 8px;text-transform:none;letter-spacing:0;">
                  <select id="filter-rule-cat" style="padding:5px 8px;font-size:0.79rem;width:100%;">
                    <option value="">Toutes les catégories</option>
                    ${ruleCatFilterOpts}
                  </select>
                </th>
                <th class="num" style="padding:6px 8px;text-transform:none;letter-spacing:0;">
                  <button type="button" class="btn btn-ghost btn-sm hidden" id="btn-clear-rule-filters" title="Effacer les filtres des règles" style="padding:4px 8px;font-size:0.75rem;">× Effacer</button>
                </th>
              </tr>
            </thead>
            <tbody id="rules-tbody"></tbody>
          </table>
        </div>
      </div>

      <div class="card" style="margin-bottom:20px;">
        <div class="section-header" style="flex-wrap:wrap;gap:8px;">
          <h2 style="margin:0;">🏷️ Gérer mes catégories (<span id="cats-filter-count">${categories.length}</span>)</h2>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button class="btn btn-secondary btn-sm" id="btn-harmonize-colors" title="Attribuer des couleurs distinctes et les bons types (Revenu/Dépense) à toutes les catégories">🎨 Harmoniser couleurs</button>
            <button class="btn btn-secondary btn-sm" id="btn-cleanup-empty-cats" title="Supprimer toutes les catégories sans aucune transaction">🧹 Nettoyer vides (${categories.filter((c) => c.name !== "Non catégorisé" && (c.tx_count ?? 0) === 0).length})</button>
          </div>
        </div>
        <form id="form-new-category" style="margin-bottom:14px;">
          <div class="form-grid" style="align-items:end;">
            <div class="field"><label>Nom de la catégorie</label><input name="name" placeholder="Ex: Enfants, Maison, Cadeaux..." required /></div>
            <div class="field"><label>Type</label>
              <select name="kind">
                <option value="expense">Dépense</option>
                <option value="income">Revenu</option>
                <option value="investment">Investissement / Épargne</option>
                <option value="transfer">Virement interne</option>
              </select>
            </div>
            <div class="field" style="max-width:110px;"><label>Couleur</label><input type="color" name="color" value="#3b82f6" style="height:36px;padding:2px 4px;" /></div>
            <div><button class="btn btn-sm" type="submit">+ Créer la catégorie</button></div>
          </div>
        </form>
        <div class="table-wrap" style="max-height:460px;overflow-y:auto;">
          <table style="font-size:0.84rem;">
            <thead>
              <tr>
                <th class="th-sort-cat" data-col="name" style="cursor:pointer;user-select:none;">Catégorie <span class="sort-ind" data-for="cat-name"></span></th>
                <th class="th-sort-cat" data-col="kind" style="cursor:pointer;user-select:none;">Type <span class="sort-ind" data-for="cat-kind"></span></th>
                <th class="num th-sort-cat" data-col="tx_count" style="cursor:pointer;user-select:none;">Opérations <span class="sort-ind" data-for="cat-tx_count"></span></th>
                <th class="num">Actions</th>
              </tr>
              <tr>
                <th style="padding:6px 8px;text-transform:none;letter-spacing:0;">
                  <input id="filter-cat-name" type="search" value="${esc(cf.name)}" placeholder="🔎 Filtrer par nom…" style="padding:5px 8px;font-size:0.79rem;width:100%;" />
                </th>
                <th style="padding:6px 8px;text-transform:none;letter-spacing:0;">
                  <select id="filter-cat-kind" style="padding:5px 8px;font-size:0.79rem;width:100%;">
                    <option value="">Tous les types</option>
                    <option value="expense" ${cf.kind === "expense" ? "selected" : ""}>Dépense</option>
                    <option value="income" ${cf.kind === "income" ? "selected" : ""}>Revenu</option>
                    <option value="investment" ${cf.kind === "investment" ? "selected" : ""}>Investissement</option>
                    <option value="transfer" ${cf.kind === "transfer" ? "selected" : ""}>Virement</option>
                  </select>
                </th>
                <th class="num" style="padding:6px 8px;text-transform:none;letter-spacing:0;">
                  <select id="filter-cat-usage" style="padding:5px 8px;font-size:0.79rem;width:auto;min-width:115px;">
                    <option value="">Toutes</option>
                    <option value="used" ${cf.usage === "used" ? "selected" : ""}>Utilisées (&gt; 0)</option>
                    <option value="empty" ${cf.usage === "empty" ? "selected" : ""}>Vides (0)</option>
                  </select>
                </th>
                <th class="num" style="padding:6px 8px;text-transform:none;letter-spacing:0;">
                  <button type="button" class="btn btn-ghost btn-sm hidden" id="btn-clear-cat-filters" title="Effacer les filtres des catégories" style="padding:4px 8px;font-size:0.75rem;">× Effacer</button>
                </th>
              </tr>
            </thead>
            <tbody id="categories-tbody"></tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="section-header" style="flex-wrap:wrap;gap:8px;">
          <div>
            <h2 style="margin:0;">🤖 Catégorisation IA — Gemini anonymisé</h2>
            <div class="muted" style="font-size:0.8rem;margin-top:2px;">
              <strong>${aiStatus.uncategorized_count}</strong> non classée(s) sur <strong>${aiStatus.total_transactions}</strong> op. •
              Amazon : <strong>${aiStatus.amazon_enriched_count || 0}/${aiStatus.amazon_count || 0}</strong> enrichie(s) •
              Confidentialité stricte : IBAN, dates, références et montants exacts supprimés localement avant envoi.
            </div>
          </div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            ${
              aiStatus.configured && aiStatus.auto_categorize_new
                ? `<span class="badge badge-savings">✨ Auto-catégorisation active</span>`
                : ""
            }
            <span class="badge ${aiStatus.configured ? "badge-investment" : "badge-loan"}">
              ${aiStatus.configured ? `✓ Clé configurée (${esc(aiStatus.key_masked)})` : "Clé API non configurée"}
            </span>
          </div>
        </div>

        <div class="step-box" style="margin-top:12px;">
          <label style="display:flex;align-items:flex-start;gap:10px;cursor:${aiStatus.configured ? "pointer" : "not-allowed"};">
            <input type="checkbox" id="chk-ai-auto-new" ${aiStatus.auto_categorize_new ? "checked" : ""} ${aiStatus.configured ? "" : "disabled"} style="width:auto;margin-top:3px;" />
            <div>
              <div style="font-weight:600;font-size:0.86rem;">
                ✨ Catégoriser automatiquement par IA les nouvelles opérations non classées après chaque synchro
              </div>
              <div class="muted" style="font-size:0.79rem;margin-top:2px;">
                Envoie à Gemini <strong>uniquement les nouvelles opérations</strong> importées (DKB / ING, après enrichissement Amazon IMAP) qui n'ont pas été reconnues par tes règles automatiques. Ne touche jamais à l'ancien historique et ne crée aucune règle silencieuse.
              </div>
              ${
                aiStatus.last_auto_sync
                  ? `<div class="muted" style="font-size:0.76rem;margin-top:4px;">Dernière exécution auto : ${esc(fmtDateTime(aiStatus.last_auto_sync))}${aiStatus.last_auto_status ? ` — ${esc(aiStatus.last_auto_status)}` : ""}</div>`
                  : ""
              }
            </div>
          </label>
        </div>

        <details ${!aiStatus.configured ? "open" : ""} style="margin:12px 0;padding-bottom:10px;border-bottom:1px solid var(--border);">
          <summary style="cursor:pointer;font-size:0.84rem;font-weight:600;color:var(--text-muted);">
            🔑 Clé API Google AI Studio & modèle Gemini (<code>${esc(aiStatus.model)}</code>)
          </summary>
          <form id="form-ai-config" class="form-grid" style="align-items:end;margin-top:10px;">
            <div class="field">
              <label>Clé API Google AI Studio (Gemini) — stockée localement</label>
              <input type="password" name="api_key" placeholder="${aiStatus.configured ? "Laisser vide pour garder la clé actuelle" : "AIzaSy..."}" />
            </div>
            <div class="field">
              <label>Modèle Gemini (libre ou depuis la liste)</label>
              <input name="model" id="ai-model-input" list="gemini-models-list" value="${esc(aiStatus.model)}" placeholder="gemini-3.5-flash-lite" />
              <datalist id="gemini-models-list">
                <option value="gemini-3.5-flash-lite"></option>
                <option value="gemini-3.5-flash"></option>
                <option value="gemini-3-flash-preview"></option>
                <option value="gemini-2.5-flash-lite"></option>
              </datalist>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <button class="btn btn-secondary btn-sm" type="submit">Enregistrer clé & modèle</button>
              <button class="btn btn-ghost btn-sm" type="button" id="btn-ai-models" ${aiStatus.configured ? "" : "disabled"}>↻ Modèles dispo</button>
            </div>
          </form>
        </details>

        <div class="step-box">
          <div class="step-title">Période à analyser (s'applique aux Étapes 1 et 2)</div>
          <select id="ai-period-select" style="max-width:360px;">
            <option value="">Toute la période (${aiStatus.total_transactions} op.)</option>
            ${aiYearOpts ? `<optgroup label="Par année">${aiYearOpts}</optgroup>` : ""}
            ${aiMonthOpts ? `<optgroup label="Par mois">${aiMonthOpts}</optgroup>` : ""}
          </select>
        </div>

        <div class="step-box">
          <div class="step-title">Étape 1 (optionnelle) — Laisser l'IA proposer de nouvelles catégories</div>
          <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
            <button class="btn btn-secondary btn-sm" type="button" id="btn-ai-taxonomy" ${aiStatus.configured ? "" : "disabled"}>
              🧠 Analyser & proposer des catégories
            </button>
            <span class="muted" style="font-size:0.8rem;">Ex : Enfants, Santé, Bricolage, Cadeaux... (rien n'est créé sans ta validation)</span>
          </div>
          <div id="ai-taxonomy-box" class="hidden" style="margin-top:12px;"></div>
        </div>

        <div class="step-box" style="margin-bottom:0;">
          <div class="step-title">Étape 2 — Classer les transactions par lots automatiques</div>
          <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
            <select id="ai-scope-select" style="width:auto;min-width:250px;">
              <option value="all">TOUTES les transactions de la période</option>
              <option value="uncategorized" ${aiStatus.uncategorized_count > 0 ? "selected" : ""}>Non catégorisées uniquement</option>
              <option value="amazon">📦 Commandes Amazon uniquement (${aiStatus.amazon_count || 0} op.)</option>
            </select>
            <select id="ai-cap-select" style="width:auto;min-width:195px;">
              <option value="135">Top 135 marchands (~80% des op.)</option>
              <option value="315">Top 315 marchands (~95% des op.)</option>
              <option value="1800">Tous les marchands (complet)</option>
            </select>
            <button class="btn btn-sm" type="button" id="btn-ai-preview" ${aiStatus.configured ? "" : "disabled"}>
              🤖 Lancer l'analyse par lots
            </button>
          </div>
          <div id="ai-preview-box" class="hidden" style="margin-top:14px;"></div>
        </div>
      </div>`;
  } else {
    bodyHtml = `
      <div class="card" style="margin-bottom:20px;border-color:rgba(16,185,129,0.35);">
        <div class="section-header" style="flex-wrap:wrap;gap:10px;">
          <div>
            <h2 style="margin:0;">💾 Sauvegarde complète de la base HAFinance</h2>
            <div class="muted" style="font-size:0.82rem;margin-top:2px;">
              Télécharge une copie à chaud cohérente (<code>SQLite .db</code>) contenant toutes tes transactions, catégories, règles, abonnements, investissements, biens immobiliers et crédit.
            </div>
          </div>
          <a class="btn btn-success btn-sm" href="${api.backupDbUrl()}" download>💾 Télécharger sauvegarde (.db)</a>
        </div>
      </div>

      <div class="card" style="margin-bottom:20px;">
        <div class="section-header"><h3 style="margin:0;">📜 Journal des synchronisations</h3></div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Date (UTC)</th><th>Source</th><th>Statut</th><th class="num">Importés</th><th class="num">Doublons</th><th>Détail</th></tr></thead>
            <tbody>
              ${
                syncRuns.length
                  ? syncRuns
                      .map(
                        (sr) => `
                    <tr>
                      <td>${esc(fmtDateTime(sr.finished_at || sr.started_at))}</td>
                      <td><code>${esc(sr.source)}</code></td>
                      <td><span class="badge">${esc(sr.status)}</span></td>
                      <td class="num">${sr.items_imported}</td>
                      <td class="num">${sr.items_skipped}</td>
                      <td class="muted">${esc(sr.message)}</td>
                    </tr>`
                      )
                      .join("")
                  : `<tr><td colspan="6" class="muted" style="text-align:center;">Aucune exécution enregistrée.</td></tr>`
              }
            </tbody>
          </table>
        </div>
      </div>

      <div class="card" style="border-color:rgba(239,68,68,0.4);">
        <div class="section-header">
          <h3 style="margin:0;">🧹 Zone de réinitialisation</h3>
        </div>
        <p class="muted" style="font-size:0.83rem;margin-top:4px;">
          Supprime toutes les <strong>transactions</strong>, <strong>investissements</strong>, <strong>prêts</strong>, <strong>abonnements</strong>,
          <strong>commandes Amazon</strong> et <strong>comptes manuels</strong>.<br />
          <strong>Conservés intacts :</strong> ta clé privée <code>.pem</code> Enable Banking, ton App ID, ta clé API Gemini, toutes tes <strong>catégories</strong> et <strong>règles de catégorisation</strong>.
        </p>
        <label style="display:flex;align-items:center;gap:8px;font-size:0.83rem;margin-bottom:12px;cursor:pointer;">
          <input type="checkbox" id="chk-reset-keep-eb" checked style="width:auto;" />
          Garder ma session Enable Banking active et mes comptes DKB liés (tu n'auras qu'à cliquer sur « Synchroniser maintenant » sans revalider l'app bancaire)
        </label>
        <button class="btn btn-danger btn-sm" id="btn-reset-data">🧹 Réinitialiser toutes les données financières</button>
      </div>`;
  }

  root.innerHTML = `${subTabBarHtml}${bodyHtml}`;

  // Sub-tab switching
  root.querySelectorAll(".btn-sync-subtab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const next = btn.dataset.subtab;
      if (!next || next === state.syncSubTab) return;
      state.syncSubTab = next;
      renderSync();
    });
  });

  // === Connections sub-tab handlers ===
  document.getElementById("form-eb-config")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api.ebSaveConfig({ app_id: fd.get("app_id"), redirect_url: fd.get("redirect_url") });
    toast("Configuration Enable Banking enregistrée.", "success");
    renderSync();
  });

  document.getElementById("form-eb-key")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = e.target.querySelector("input[type=file]").files[0];
    try {
      await api.ebUploadKey(file);
      toast("Clé privée .pem validée et enregistrée localement !", "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-eb-find")?.addEventListener("click", async () => {
    const country = document.getElementById("eb-country").value;
    const search = document.getElementById("eb-search").value;
    const box = document.getElementById("eb-aspsp-results");
    try {
      const list = await api.ebAspsps(country, search);
      if (!list.length) {
        box.innerHTML = `<div class="muted">Aucune banque trouvée pour "${esc(search)}" (${esc(country)}).</div>`;
        return;
      }
      box.innerHTML = `<div style="max-height:280px;overflow-y:auto;">${list
        .slice(0, 20)
        .map(
          (b) => `
        <div class="account-row" style="padding:6px 0;">
          <span><strong>${esc(b.name)}</strong> (${esc(b.country)})${b.bic ? ` <code style="font-size:0.74rem;opacity:0.75;">${esc(b.bic)}</code>` : ""}</span>
          <button class="btn btn-sm btn-start-aspsp" data-name="${esc(b.name)}" data-country="${esc(b.country)}">Connecter →</button>
        </div>`
        )
        .join("")}</div>`;

      box.querySelectorAll(".btn-start-aspsp").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            const res = await api.ebStartAuth({
              aspsp_name: btn.dataset.name,
              aspsp_country: btn.dataset.country,
            });
            const linkBox = document.getElementById("eb-auth-link-box");
            linkBox.classList.remove("hidden");
            linkBox.innerHTML = `<a class="btn btn-success btn-sm" href="${esc(res.auth_url)}" target="_blank" rel="noopener">
              🔐 Ouvrir la page d'autorisation ${esc(btn.dataset.name)}
            </a>`;
            toast(`Lien d'autorisation généré ! Valide dans l'app ${btn.dataset.name} puis colle l'URL de retour.`, "success");
          } catch (err) {
            toast(err.message, "error");
          }
        });
      });
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("form-eb-complete")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const res = await api.ebCompleteAuth(fd.get("code_or_url"));
      toast(
        `Banque connectée (${res.connection.accounts.length} compte(s)) — ${res.sync.imported} opération(s) importée(s) !`,
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-eb-sync-now")?.addEventListener("click", async () => {
    try {
      const res = await api.ebSync();
      toast(res.message, res.status === "error" ? "error" : "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  const ingBox = document.getElementById("ing-fints-result-box");
  const handleIngFintsResponse = (res) => {
    if (!ingBox) return;
    ingBox.classList.remove("hidden");
    if (res.status === "need_tan") {
      const isDecoupled = Boolean(res.decoupled);
      ingBox.innerHTML = `
        <div class="step-box" style="margin:0;border:1px solid rgba(59,130,246,0.5);background:rgba(59,130,246,0.08);">
          <div style="font-weight:700;margin-bottom:6px;">🔐 Validation ING requise</div>
          <div style="font-size:0.84rem;margin-bottom:10px;">${esc(res.challenge || "Valide la demande dans ton app ING Banking to go.")}</div>
          <form id="form-ing-fints-tan" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            ${
              isDecoupled
                ? `<button type="submit" class="btn btn-success btn-sm">✓ J'ai validé dans l'app ING</button>`
                : `<input name="tan" placeholder="Code TAN ING" required style="width:auto;min-width:160px;" />
                   <button type="submit" class="btn btn-success btn-sm">✓ Valider le TAN</button>`
            }
          </form>
        </div>`;
      document.getElementById("form-ing-fints-tan")?.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const fd = new FormData(ev.target);
        const submitBtn = ev.target.querySelector("button[type='submit']");
        if (submitBtn) submitBtn.disabled = true;
        try {
          const nextRes = await api.ingFintsConfirmTan(res.tan_id, fd.get("tan") || "");
          handleIngFintsResponse(nextRes);
        } catch (err) {
          toast(err.message, "error");
          if (submitBtn) submitBtn.disabled = false;
        }
      });
      return;
    }

    if (res.ok && Array.isArray(res.accounts)) {
      const rowsHtml = res.accounts
        .map(
          (a) =>
            `<div class="account-row" style="padding:4px 0;font-size:0.82rem;">
              <span><strong>${esc(a.product_name)}</strong> ${a.owner_name ? `<span class="muted">(${esc(a.owner_name)})</span>` : ""}</span>
              <span><span class="badge badge-${esc(a.account_type)}">${accountTypeLabel(a.account_type)}</span> <code style="font-size:0.75rem;">${esc(a.iban || a.account_number)}</code></span>
            </div>`
        )
        .join("");
      ingBox.innerHTML = `
        <div class="step-box" style="margin:0;border:1px solid rgba(34,197,94,0.45);background:rgba(34,197,94,0.08);">
          <div style="font-weight:700;color:#86efac;margin-bottom:6px;">✅ ${esc(res.message)}</div>
          ${rowsHtml || `<div class="muted" style="font-size:0.8rem;">Aucun compte retourné.</div>`}
        </div>`;
      toast(res.message, "success");
      return;
    }

    ingBox.innerHTML = `
      <div class="step-box" style="margin:0;border:1px solid rgba(34,197,94,0.45);background:rgba(34,197,94,0.08);font-size:0.83rem;">
        ✅ ${esc(res.message || "Synchronisation ING FinTS terminée !")}
      </div>`;
    toast(res.message || "Synchronisation ING FinTS terminée !", "success");
    renderSync();
  };

  document.getElementById("form-ing-fints-config")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api.ingFintsSaveConfig({
        user_id: String(fd.get("user_id") || "").trim(),
        pin: String(fd.get("pin") || "") || null,
        product_id: String(fd.get("product_id") || "").trim(),
        url: String(fd.get("url") || "").trim(),
        enabled: fd.get("enabled") === "on",
      });
      toast("Configuration ING FinTS enregistrée !", "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-ing-fints-test")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "⏳ Connexion ING…";
    try {
      const res = await api.ingFintsTest();
      handleIngFintsResponse(res);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "🔌 Tester & Lister comptes ING";
    }
  });

  document.getElementById("btn-ing-fints-sync")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const days = Number(document.getElementById("ing-fints-days")?.value || 90);
    btn.disabled = true;
    btn.textContent = "⏳ Synchro ING en cours…";
    try {
      const res = await api.ingFintsSync(days);
      handleIngFintsResponse(res);
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "↻ Synchroniser ING FinTS maintenant";
    }
  });

  document.getElementById("btn-ing-fints-clear")?.addEventListener("click", async () => {
    if (!window.confirm("Effacer le PIN ING FinTS enregistré localement et désactiver la synchro auto ?")) return;
    await api.ingFintsClearPin();
    toast("PIN ING FinTS effacé.", "info");
    renderSync();
  });

  document.querySelectorAll(".btn-imap-preset").forEach((btn) => {
    btn.addEventListener("click", () => {
      const form = document.getElementById("form-amazon-imap-config");
      if (!form) return;
      form.querySelector('input[name="host"]').value = btn.dataset.host || "";
      form.querySelector('input[name="port"]').value = btn.dataset.port || "993";
      form.querySelector('input[name="folder"]').value = btn.dataset.folder || "INBOX";
      form.querySelector('input[name="username"]')?.focus();
    });
  });

  document.getElementById("form-amazon-imap-config")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const pwd = String(fd.get("password") || "");
    const payload = {
      host: String(fd.get("host") || "").trim(),
      port: Number(fd.get("port") || 993),
      username: String(fd.get("username") || "").trim(),
      folder: String(fd.get("folder") || "INBOX").trim() || "INBOX",
      enabled: Boolean(e.target.querySelector('input[name="enabled"]')?.checked),
    };
    if (pwd) payload.password = pwd;
    try {
      await api.amazonImapSaveConfig(payload);
      toast("Configuration Amazon IMAP enregistrée !", "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-amazon-imap-test")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Test…";
    try {
      const res = await api.amazonImapTest();
      toast(res.message || "Connexion IMAP réussie !", "success");
    } catch (err) {
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "🔌 Tester";
    }
  });

  document.getElementById("btn-amazon-imap-clear")?.addEventListener("click", async () => {
    if (!window.confirm("Supprimer le mot de passe IMAP enregistré et désactiver la synchro auto ?")) return;
    await api.amazonImapClearPassword();
    toast("Mot de passe IMAP effacé.", "info");
    renderSync();
  });

  document.getElementById("btn-amazon-imap-sync")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const days = Number(document.getElementById("amazon-imap-days")?.value || 90);
    btn.disabled = true;
    btn.textContent = "Analyse des e-mails…";
    try {
      const res = await api.amazonImapSync(days);
      toast(res.message || "Synchronisation Amazon IMAP terminée !", "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
      btn.disabled = false;
      btn.textContent = "📧 Synchroniser les e-mails Amazon maintenant";
    }
  });

  document.getElementById("form-amazon-csv")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const file = e.target.querySelector("input[type=file]").files[0];
    if (!file) return;
    try {
      const res = await api.importAmazonCsv(file);
      toast(res.message, "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-amazon-reconcile")?.addEventListener("click", async () => {
    try {
      const res = await api.reconcileAmazon();
      toast(
        `${res.matched_transactions} transaction(s) enrichie(s), ${res.categorized} catégorisée(s) (${res.unmatched_items} article(s) en attente).`,
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  // === Accounts sub-tab handlers ===
  document.querySelectorAll(".btn-del-account").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const count = Number(btn.dataset.count || 0);
      const msg =
        count > 0
          ? `Supprimer le compte "${btn.dataset.name}" et ses ${count} opération(s) ?`
          : `Supprimer le compte vide "${btn.dataset.name}" ?`;
      if (!window.confirm(msg)) return;
      try {
        await api.deleteAccount(btn.dataset.id);
        toast(`Compte "${btn.dataset.name}" supprimé.`, "success");
        renderSync();
      } catch (err) {
        toast(err.message, "error");
      }
    });
  });

  document.querySelectorAll(".merge-target-select").forEach((sel) => {
    sel.addEventListener("change", async () => {
      const targetId = sel.value;
      if (!targetId) return;
      const targetLabel = sel.options[sel.selectedIndex].text;
      if (!window.confirm(`Fusionner ce compte dans "${targetLabel}" (les doublons seront ignorés) puis le supprimer ?`)) {
        sel.value = "";
        return;
      }
      try {
        const res = await api.mergeAccount(sel.dataset.sourceId, targetId);
        toast(
          `Fusion terminée : ${res.moved_transactions} opération(s) déplacée(s), ${res.skipped_duplicates} doublon(s) ignoré(s).`,
          "success"
        );
        renderSync();
      } catch (err) {
        toast(err.message, "error");
        sel.value = "";
      }
    });
  });

  document.querySelectorAll(".btn-rename-account").forEach((b) =>
    b.addEventListener("click", async () => {
      const nextName = window.prompt(`Nouveau nom pour le compte "${b.dataset.name}" :`, b.dataset.name || "");
      if (nextName === null || !nextName.trim() || nextName.trim() === b.dataset.name) return;
      try {
        await api.patchAccount(b.dataset.id, { name: nextName.trim() });
        toast(`Compte renommé en "${nextName.trim()}" !`, "success");
        renderSync();
      } catch (err) {
        toast(err.message, "error");
      }
    })
  );

  document.querySelectorAll(".btn-edit-account-iban").forEach((b) =>
    b.addEventListener("click", async () => {
      const label = b.dataset.type === "investment" ? "IBAN ou N° de dépôt" : "IBAN";
      const nextIban = window.prompt(`${label} du compte "${b.dataset.name}" :`, b.dataset.iban || "");
      if (nextIban === null) return;
      try {
        await api.patchAccount(b.dataset.id, { iban: nextIban.trim() });
        toast(`${label} mis à jour pour "${b.dataset.name}" !`, "success");
        renderSync();
      } catch (err) {
        toast(err.message, "error");
      }
    })
  );

  document.getElementById("form-new-account")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api.createAccount({
      name: fd.get("name"),
      institution: fd.get("institution"),
      account_type: fd.get("account_type"),
      iban: fd.get("iban") || "",
    });
    toast("Compte créé !", "success");
    renderSync();
  });

  // === Categories, Rules & AI sub-tab handlers ===
  const applySingleRuleAction = async (ruleObj, overwrite) => {
    if (!ruleObj) return;
    if (overwrite) {
      const ok = window.confirm(
        `Appliquer la règle "${ruleObj.name}" (→ ${ruleObj.category_name}) en REMPLAÇANT aussi la catégorie existante de toutes les opérations correspondantes ?`
      );
      if (!ok) return;
    }
    try {
      const res = await api.applySingleRule(ruleObj.id, !overwrite);
      toast(
        res.updated > 0
          ? `Règle "${ruleObj.name}" appliquée : ${res.updated} opération(s) mise(s) à jour.`
          : `Règle "${ruleObj.name}" : aucune opération à modifier (${overwrite ? "toutes déjà dans cette catégorie ou aucune correspondance" : "aucune opération non catégorisée correspondante"}).`,
        res.updated > 0 ? "success" : "info"
      );
      if (res.updated > 0) renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  };

  const runRulePreview = async (ruleLabel, payload, existingRule = null) => {
    const box = document.getElementById("rule-test-box");
    if (!box) return;
    if (!ruleHasAnyCondition(payload.pattern, payload)) {
      toast("Ajoute au moins une condition (mot-clé, montant ou IBAN) avant de tester.", "error");
      return;
    }
    box.classList.remove("hidden");
    box.innerHTML = `<div class="step-box" style="margin:0;"><span class="muted">🧪 Test de la règle <strong>${esc(ruleLabel || "en cours")}</strong>…</span></div>`;
    try {
      const res = await api.previewRule(payload);
      const rowsHtml = res.items.length
        ? res.items
            .map(
              (t) => `
            <tr class="rule-preview-tx-row" data-tx-id="${t.id}" style="cursor:pointer;" title="Cliquer pour voir le détail de cette opération">
              <td style="white-space:nowrap;">${esc(fmtDate(t.booking_date))}</td>
              <td><span class="badge">${esc(t.account_name)}</span></td>
              <td>
                <div style="font-weight:600;">${esc(t.counterparty || "—")}</div>
                <div class="muted" style="font-size:0.76rem;max-width:420px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(t.description || "")}</div>
              </td>
              <td><span class="dot" style="background:${esc(t.category_color)}"></span> ${esc(t.category_name)}</td>
              <td class="num ${t.amount >= 0 ? "positive" : "negative"}" style="font-weight:600;">${t.amount >= 0 ? "+" : ""}${fmtEur(t.amount)}</td>
            </tr>`
            )
            .join("")
        : `<tr><td colspan="5" class="muted" style="text-align:center;padding:14px;">Aucune opération ne correspond à cette règle.</td></tr>`;

      box.innerHTML = `
        <div class="step-box" style="margin:0;border:1px solid rgba(59,130,246,0.45);background:rgba(59,130,246,0.06);">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px;">
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
              <strong>🧪 Test : ${esc(ruleLabel || "Nouvelle règle")}</strong>
              <span class="badge badge-checking">${res.total_matched} opération(s) trouvée(s)</span>
              ${res.uncategorized_matched ? `<span class="badge badge-loan">${res.uncategorized_matched} non catégorisée(s)</span>` : ""}
              ${
                res.target_category_name
                  ? `<span class="muted" style="font-size:0.79rem;">→ <strong>${esc(res.target_category_name)}</strong> (${res.would_change} changement(s), ${res.already_target} déjà classée(s))</span>`
                  : ""
              }
            </div>
            <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
              ${
                existingRule && res.uncategorized_matched > 0
                  ? `<button type="button" class="btn btn-success btn-sm" id="btn-preview-apply-uncat" style="padding:3px 9px;" title="Appliquer cette règle uniquement aux opérations non catégorisées">▶ Appliquer (${res.uncategorized_matched} non cat.)</button>`
                  : ""
              }
              ${
                existingRule && res.would_change > res.uncategorized_matched
                  ? `<button type="button" class="btn btn-secondary btn-sm" id="btn-preview-apply-overwrite" style="padding:3px 9px;" title="Appliquer cette règle et remplacer aussi les catégories existantes">▶ Appliquer &amp; remplacer (${res.would_change} op.)</button>`
                  : ""
              }
              <button type="button" class="btn btn-ghost btn-sm" id="btn-close-rule-test" style="padding:3px 9px;">✕ Fermer</button>
            </div>
          </div>
          <div class="table-wrap" style="max-height:280px;overflow-y:auto;">
            <table style="font-size:0.8rem;">
              <thead><tr><th>Date</th><th>Compte</th><th>Tiers &amp; Libellé</th><th>Catégorie actuelle</th><th class="num">Montant</th></tr></thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>
          ${res.total_matched > res.items.length ? `<div class="muted" style="font-size:0.75rem;margin-top:6px;">Affichage des ${res.items.length} opérations les plus récentes sur ${res.total_matched} correspondantes.</div>` : ""}
        </div>`;

      document.getElementById("btn-preview-apply-uncat")?.addEventListener("click", () =>
        applySingleRuleAction(existingRule, false)
      );
      document.getElementById("btn-preview-apply-overwrite")?.addEventListener("click", () =>
        applySingleRuleAction(existingRule, true)
      );
      document.getElementById("btn-close-rule-test")?.addEventListener("click", () => {
        box.classList.add("hidden");
        box.innerHTML = "";
      });
      box.querySelectorAll(".rule-preview-tx-row").forEach((tr) =>
        tr.addEventListener("click", () => openTransactionModal(Number(tr.dataset.txId), { categories }))
      );
      box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) {
      box.innerHTML = `<div class="step-box" style="margin:0;border-color:rgba(239,68,68,0.45);"><span class="negative">Erreur : ${esc(err.message)}</span></div>`;
      toast(err.message, "error");
    }
  };

  const renderRulesTable = () => {
    const tbody = document.getElementById("rules-tbody");
    if (!tbody) return;
    const rf = state.syncRuleFilter || (state.syncRuleFilter = { name: "", pattern: "", cond: "", category: "", sortCol: "", sortDir: "asc" });
    const qName = normSearch(rf.name);
    const qPat = normSearch(rf.pattern);
    const qCond = normSearch(rf.cond || "");
    const qCat = rf.category || "";

    let list = rules.filter((r) => {
      if (qName && !normSearch(r.name).includes(qName)) return false;
      if (qPat && !normSearch(r.pattern).includes(qPat)) return false;
      if (qCond) {
        const condText = normSearch(ruleConditionChips(r).join(" ")).replace(/\s+/g, "");
        if (!condText.includes(qCond.replace(/\s+/g, ""))) return false;
      }
      if (qCat && r.category_name !== qCat) return false;
      return true;
    });

    if (rf.sortCol) {
      const dir = rf.sortDir === "desc" ? -1 : 1;
      list = [...list].sort((a, b) =>
        String(a[rf.sortCol] || "").localeCompare(String(b[rf.sortCol] || ""), "fr", { sensitivity: "base" }) * dir
      );
    }

    const countEl = document.getElementById("rules-filter-count");
    const hasFilter = Boolean(qName || qPat || qCond || qCat);
    if (countEl) countEl.textContent = hasFilter ? `${list.length} / ${rules.length}` : String(rules.length);
    document.getElementById("btn-clear-rule-filters")?.classList.toggle("hidden", !hasFilter);
    ["name", "pattern", "category_name"].forEach((col) => {
      const ind = root.querySelector(`.sort-ind[data-for="rule-${col}"]`);
      if (ind) ind.textContent = rf.sortCol === col ? (rf.sortDir === "desc" ? "▼" : "▲") : "";
    });

    let editingRuleId = null;

    const drawRulesRows = () => {
      tbody.innerHTML = list.length
        ? list
            .map((r) => {
              if (editingRuleId === r.id) {
                const editCatOpts = categories
                  .map((c) => `<option value="${c.id}" ${c.id === r.category_id ? "selected" : ""}>${esc(c.name)}</option>`)
                  .join("");
                return `
                  <tr data-edit-rule-id="${r.id}" style="background:rgba(59,130,246,0.08);">
                    <td><input type="text" class="edit-rule-name" value="${esc(r.name)}" style="padding:5px 8px;font-size:0.82rem;width:100%;" /></td>
                    <td>
                      <div style="display:flex;gap:6px;align-items:center;">
                        <input type="text" class="edit-rule-pattern" value="${esc(r.pattern)}" style="padding:5px 8px;font-size:0.8rem;font-family:monospace;flex:1;" />
                        <label style="display:inline-flex;align-items:center;gap:4px;font-size:0.75rem;white-space:nowrap;cursor:pointer;" title="Interpréter le motif comme une expression régulière">
                          <input type="checkbox" class="edit-rule-regex" ${r.is_regex ? "checked" : ""} style="width:auto;" />
                          <span>Regex</span>
                        </label>
                      </div>
                    </td>
                    <td class="muted" style="font-size:0.76rem;">⬇ Conditions ci-dessous</td>
                    <td><select class="edit-rule-cat" style="padding:5px 8px;font-size:0.82rem;width:100%;">${editCatOpts}</select></td>
                    <td class="num" style="white-space:nowrap;">
                      <button type="button" class="btn btn-secondary btn-sm btn-test-edit-rule" title="Tester cette règle avant d'enregistrer" style="padding:4px 8px;margin-right:4px;">🧪</button>
                      <button type="button" class="btn btn-success btn-sm btn-save-rule" data-id="${r.id}" title="Enregistrer (Entrée)" style="padding:4px 9px;">✓</button>
                      <button type="button" class="btn btn-ghost btn-sm btn-cancel-rule" title="Annuler (Échap)" style="padding:4px 8px;">✕</button>
                    </td>
                  </tr>
                  <tr data-edit-rule-adv="${r.id}" style="background:rgba(59,130,246,0.08);">
                    <td colspan="5" style="padding-top:0;">${ruleAdvancedFieldsHtml(r)}</td>
                  </tr>`;
              }
              return `
                <tr>
                  <td><strong>${esc(r.name)}</strong></td>
                  <td>
                    ${
                      (r.pattern || "").trim()
                        ? `<code style="font-size:0.78rem;color:var(--text-muted);word-break:break-word;">${esc(r.pattern)}</code>`
                        : `<span class="muted" style="font-size:0.76rem;">— aucun mot-clé</span>`
                    }
                    ${r.is_regex && (r.pattern || "").trim() ? `<span class="badge" style="font-size:0.68rem;margin-left:4px;opacity:0.8;">regex</span>` : ""}
                  </td>
                  <td>
                    <div style="display:flex;flex-wrap:wrap;gap:4px;">
                      ${
                        ruleConditionChips(r)
                          .map((c) => `<span class="badge" style="font-size:0.7rem;font-weight:500;word-break:break-all;">${esc(c)}</span>`)
                          .join("") || `<span class="muted" style="font-size:0.76rem;">—</span>`
                      }
                    </div>
                  </td>
                  <td><span class="badge">${esc(r.category_name)}</span></td>
                  <td class="num" style="white-space:nowrap;">
                    <button type="button" class="btn btn-secondary btn-sm btn-test-rule" data-id="${r.id}" title="Tester cette règle (afficher les opérations correspondantes)" style="padding:4px 8px;margin-right:4px;">🧪</button>
                    <button type="button" class="btn btn-success btn-sm btn-apply-one-rule" data-id="${r.id}" title="Appliquer uniquement cette règle (suit la case « Remplacer catégories existantes »)" style="padding:4px 8px;margin-right:4px;">▶</button>
                    <button type="button" class="btn btn-secondary btn-sm btn-edit-rule" data-id="${r.id}" title="Modifier cette règle" style="padding:4px 8px;margin-right:4px;">✏️</button>
                    <button type="button" class="btn btn-danger btn-sm btn-del-rule" data-id="${r.id}" title="Supprimer cette règle" style="padding:4px 8px;">🗑</button>
                  </td>
                </tr>`;
            })
            .join("")
        : `<tr><td colspan="5" class="muted" style="text-align:center;padding:16px;">${rules.length ? "Aucune règle ne correspond aux filtres." : "Aucune règle définie."}</td></tr>`;

      tbody.querySelectorAll(".btn-test-rule").forEach((b) =>
        b.addEventListener("click", () => {
          const r = rules.find((x) => x.id === Number(b.dataset.id));
          if (!r) return;
          runRulePreview(
            r.name,
            {
              pattern: r.pattern || "",
              match_field: r.match_field || "any",
              category_id: r.category_id,
              is_regex: Boolean(r.is_regex),
              direction: r.direction || "any",
              amount_min: r.amount_min ?? null,
              amount_max: r.amount_max ?? null,
              creditor_iban: r.creditor_iban || "",
              debtor_iban: r.debtor_iban || "",
              tx_type: r.tx_type || "",
            },
            r
          );
        })
      );

      tbody.querySelectorAll(".btn-apply-one-rule").forEach((b) =>
        b.addEventListener("click", () => {
          const r = rules.find((x) => x.id === Number(b.dataset.id));
          const overwrite = Boolean(document.getElementById("chk-rules-overwrite")?.checked);
          applySingleRuleAction(r, overwrite);
        })
      );

      tbody.querySelectorAll(".btn-edit-rule").forEach((b) =>
        b.addEventListener("click", () => {
          editingRuleId = Number(b.dataset.id);
          drawRulesRows();
          tbody.querySelector(`tr[data-edit-rule-id="${editingRuleId}"] .edit-rule-name`)?.focus();
        })
      );

      const editRow = tbody.querySelector("tr[data-edit-rule-id]");
      if (editRow) {
        const saveEdit = async () => {
          const id = Number(editRow.dataset.editRuleId);
          const name = editRow.querySelector(".edit-rule-name")?.value.trim() || "";
          const pattern = editRow.querySelector(".edit-rule-pattern")?.value.trim() || "";
          const category_id = Number(editRow.querySelector(".edit-rule-cat")?.value);
          const is_regex = Boolean(editRow.querySelector(".edit-rule-regex")?.checked);
          const adv = readRuleAdvanced(tbody);
          if (!ruleHasAnyCondition(pattern, adv)) {
            toast("Ajoute au moins une condition : mot-clé, montant, IBAN créditeur ou débiteur.", "error");
            return;
          }
          try {
            await api.patchRule(id, { name, pattern, category_id, is_regex, ...adv });
            toast(`Règle "${name}" mise à jour !`, "success");
            renderSync();
          } catch (err) {
            toast(err.message, "error");
          }
        };
        editRow.querySelector(".btn-test-edit-rule")?.addEventListener("click", () => {
          const name = editRow.querySelector(".edit-rule-name")?.value.trim() || "Règle en cours d'édition";
          const pattern = editRow.querySelector(".edit-rule-pattern")?.value.trim() || "";
          const category_id = Number(editRow.querySelector(".edit-rule-cat")?.value) || null;
          const is_regex = Boolean(editRow.querySelector(".edit-rule-regex")?.checked);
          const adv = readRuleAdvanced(tbody);
          runRulePreview(name, { pattern, category_id, is_regex, ...adv });
        });
        editRow.querySelector(".btn-save-rule")?.addEventListener("click", saveEdit);
        editRow.querySelector(".btn-cancel-rule")?.addEventListener("click", () => {
          editingRuleId = null;
          drawRulesRows();
        });
        editRow.querySelector(".edit-rule-pattern")?.addEventListener("input", (ev) => {
          const chk = editRow.querySelector(".edit-rule-regex");
          if (chk && String(ev.target.value).includes("|")) chk.checked = true;
        });
        [editRow, tbody.querySelector("tr[data-edit-rule-adv]")].filter(Boolean).forEach((rowEl) => rowEl.addEventListener("keydown", (ev) => {
          if (ev.key === "Enter") {
            ev.preventDefault();
            saveEdit();
          } else if (ev.key === "Escape") {
            ev.preventDefault();
            editingRuleId = null;
            drawRulesRows();
          }
        }));
      }

      tbody.querySelectorAll(".btn-del-rule").forEach((b) =>
        b.addEventListener("click", async () => {
          await api.deleteRule(b.dataset.id);
          toast("Règle supprimée.", "success");
          renderSync();
        })
      );
    };

    drawRulesRows();
  };

  const renderCategoriesTable = () => {
    const tbody = document.getElementById("categories-tbody");
    if (!tbody) return;
    const cf = state.syncCatFilter || (state.syncCatFilter = { name: "", kind: "", usage: "", sortCol: "", sortDir: "asc" });
    const qName = normSearch(cf.name);
    const qKind = cf.kind || "";
    const qUsage = cf.usage || "";

    let list = categories.filter((c) => {
      if (qName && !normSearch(c.name).includes(qName)) return false;
      if (qKind && c.kind !== qKind) return false;
      const cnt = c.tx_count ?? 0;
      if (qUsage === "used" && cnt <= 0) return false;
      if (qUsage === "empty" && cnt !== 0) return false;
      return true;
    });

    if (cf.sortCol) {
      const dir = cf.sortDir === "desc" ? -1 : 1;
      list = [...list].sort((a, b) => {
        if (cf.sortCol === "tx_count") {
          return ((a.tx_count ?? 0) - (b.tx_count ?? 0)) * dir;
        }
        return String(a[cf.sortCol] || "").localeCompare(String(b[cf.sortCol] || ""), "fr", { sensitivity: "base" }) * dir;
      });
    }

    const countEl = document.getElementById("cats-filter-count");
    const hasFilter = Boolean(qName || qKind || qUsage);
    if (countEl) countEl.textContent = hasFilter ? `${list.length} / ${categories.length}` : String(categories.length);
    document.getElementById("btn-clear-cat-filters")?.classList.toggle("hidden", !hasFilter);
    ["name", "kind", "tx_count"].forEach((col) => {
      const ind = root.querySelector(`.sort-ind[data-for="cat-${col}"]`);
      if (ind) ind.textContent = cf.sortCol === col ? (cf.sortDir === "desc" ? "▼" : "▲") : "";
    });

    tbody.innerHTML = list.length
      ? list
          .map((c) => {
            const mergeOpts = categories
              .filter((other) => other.id !== c.id)
              .map((other) => `<option value="${other.id}">${esc(other.name)}</option>`)
              .join("");
            const isDefault = c.name === "Non catégorisé";
            return `
          <tr>
            <td><span class="dot" style="background:${esc(c.color)}"></span> <strong>${esc(c.name)}</strong></td>
            <td><span class="badge">${esc(c.kind)}</span></td>
            <td class="num muted">${c.tx_count ?? 0}</td>
            <td class="num" style="white-space:nowrap;">
              ${
                !isDefault
                  ? `
                <select class="cat-merge-select" data-source-id="${c.id}" data-source-name="${esc(c.name)}" style="width:auto;max-width:210px;padding:4px 8px;font-size:0.78rem;margin-right:6px;">
                  <option value="">⇄ Fusionner vers...</option>${mergeOpts}
                </select>
                <button class="btn btn-secondary btn-sm btn-rename-category" data-id="${c.id}" data-name="${esc(c.name)}" title="Renommer" style="padding:4px 8px;">✏️</button>
                <button class="btn btn-danger btn-sm btn-del-category" data-id="${c.id}" data-name="${esc(c.name)}" title="Supprimer" style="padding:4px 8px;">🗑</button>`
                  : `<span class="muted" style="font-size:0.78rem;">Par défaut</span>`
              }
            </td>
          </tr>`;
          })
          .join("")
      : `<tr><td colspan="4" class="muted" style="text-align:center;padding:16px;">Aucune catégorie ne correspond aux filtres.</td></tr>`;

    tbody.querySelectorAll(".btn-rename-category").forEach((b) =>
      b.addEventListener("click", async () => {
        const nextName = window.prompt("Nouveau nom de la catégorie :", b.dataset.name);
        if (!nextName || !nextName.trim() || nextName.trim() === b.dataset.name) return;
        try {
          await api.patchCategory(b.dataset.id, { name: nextName.trim() });
          toast(`Catégorie renommée en "${nextName.trim()}" !`, "success");
          renderSync();
        } catch (err) {
          toast(err.message, "error");
        }
      })
    );

    tbody.querySelectorAll(".cat-merge-select").forEach((sel) =>
      sel.addEventListener("change", async () => {
        const targetId = sel.value;
        if (!targetId) return;
        const targetLabel = sel.options[sel.selectedIndex].text;
        if (!window.confirm(`Fusionner "${sel.dataset.sourceName}" dans "${targetLabel}" ? (Toutes ses transactions, règles et abonnements seront déplacés)`)) {
          sel.value = "";
          return;
        }
        try {
          const res = await api.mergeCategory(sel.dataset.sourceId, targetId);
          toast(
            `Fusion terminée : ${res.moved_transactions} op., ${res.moved_rules} règle(s) déplacée(s) vers "${targetLabel}" !`,
            "success"
          );
          renderSync();
        } catch (err) {
          toast(err.message, "error");
          sel.value = "";
        }
      })
    );

    tbody.querySelectorAll(".btn-del-category").forEach((b) =>
      b.addEventListener("click", async () => {
        if (!window.confirm(`Supprimer la catégorie "${b.dataset.name}" ? (Les transactions associées repasseront en "Non catégorisé")`)) return;
        try {
          await api.deleteCategory(b.dataset.id);
          toast(`Catégorie "${b.dataset.name}" supprimée.`, "success");
          renderSync();
        } catch (err) {
          toast(err.message, "error");
        }
      })
    );
  };

  if (subTab === "categories") {
    renderRulesTable();
    renderCategoriesTable();

    document.getElementById("filter-rule-name")?.addEventListener("input", (e) => {
      state.syncRuleFilter.name = e.target.value;
      renderRulesTable();
    });
    document.getElementById("filter-rule-pattern")?.addEventListener("input", (e) => {
      state.syncRuleFilter.pattern = e.target.value;
      renderRulesTable();
    });
    document.getElementById("filter-rule-cond")?.addEventListener("input", (e) => {
      state.syncRuleFilter.cond = e.target.value;
      renderRulesTable();
    });
    document.getElementById("filter-rule-cat")?.addEventListener("change", (e) => {
      state.syncRuleFilter.category = e.target.value;
      renderRulesTable();
    });
    document.getElementById("btn-clear-rule-filters")?.addEventListener("click", () => {
      state.syncRuleFilter.name = "";
      state.syncRuleFilter.pattern = "";
      state.syncRuleFilter.category = "";
      state.syncRuleFilter.cond = "";
      const condInput = document.getElementById("filter-rule-cond");
      if (condInput) condInput.value = "";
      const n = document.getElementById("filter-rule-name");
      const p = document.getElementById("filter-rule-pattern");
      const c = document.getElementById("filter-rule-cat");
      if (n) n.value = "";
      if (p) p.value = "";
      if (c) c.value = "";
      renderRulesTable();
    });
    root.querySelectorAll(".th-sort-rule").forEach((th) =>
      th.addEventListener("click", () => {
        const col = th.dataset.col;
        if (state.syncRuleFilter.sortCol === col) {
          state.syncRuleFilter.sortDir = state.syncRuleFilter.sortDir === "asc" ? "desc" : "asc";
        } else {
          state.syncRuleFilter.sortCol = col;
          state.syncRuleFilter.sortDir = "asc";
        }
        renderRulesTable();
      })
    );

    document.getElementById("filter-cat-name")?.addEventListener("input", (e) => {
      state.syncCatFilter.name = e.target.value;
      renderCategoriesTable();
    });
    document.getElementById("filter-cat-kind")?.addEventListener("change", (e) => {
      state.syncCatFilter.kind = e.target.value;
      renderCategoriesTable();
    });
    document.getElementById("filter-cat-usage")?.addEventListener("change", (e) => {
      state.syncCatFilter.usage = e.target.value;
      renderCategoriesTable();
    });
    document.getElementById("btn-clear-cat-filters")?.addEventListener("click", () => {
      state.syncCatFilter.name = "";
      state.syncCatFilter.kind = "";
      state.syncCatFilter.usage = "";
      const n = document.getElementById("filter-cat-name");
      const k = document.getElementById("filter-cat-kind");
      const u = document.getElementById("filter-cat-usage");
      if (n) n.value = "";
      if (k) k.value = "";
      if (u) u.value = "";
      renderCategoriesTable();
    });
    root.querySelectorAll(".th-sort-cat").forEach((th) =>
      th.addEventListener("click", () => {
        const col = th.dataset.col;
        if (state.syncCatFilter.sortCol === col) {
          state.syncCatFilter.sortDir = state.syncCatFilter.sortDir === "asc" ? "desc" : "asc";
        } else {
          state.syncCatFilter.sortCol = col;
          state.syncCatFilter.sortDir = col === "tx_count" ? "desc" : "asc";
        }
        renderCategoriesTable();
      })
    );
  }

  document.getElementById("form-new-category")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api.createCategory({
        name: fd.get("name"),
        kind: fd.get("kind"),
        color: fd.get("color") || "#3b82f6",
      });
      toast(`Catégorie "${fd.get("name")}" créée !`, "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-test-new-rule")?.addEventListener("click", () => {
    const form = document.getElementById("form-new-rule");
    if (!form) return;
    const fd = new FormData(form);
    const name = String(fd.get("name") || "").trim() || "Nouvelle règle";
    const pattern = String(fd.get("pattern") || "").trim();
    const category_id = Number(fd.get("category_id")) || null;
    const adv = readRuleAdvanced(form);
    runRulePreview(name, {
      pattern,
      category_id,
      is_regex: pattern.includes("|"),
      ...adv,
    });
  });

  document.getElementById("form-new-rule")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const pattern = String(fd.get("pattern") || "").trim();
    const adv = readRuleAdvanced(e.target);
    if (!ruleHasAnyCondition(pattern, adv)) {
      toast("Ajoute au moins une condition : mot-clé, montant, IBAN créditeur ou débiteur.", "error");
      return;
    }
    try {
      await api.createRule({
        name: fd.get("name"),
        pattern,
        category_id: Number(fd.get("category_id")),
        is_regex: pattern.includes("|"),
        ...adv,
      });
      toast("Règle ajoutée !", "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-harmonize-colors")?.addEventListener("click", async () => {
    try {
      const res = await api.harmonizeCategoryColors();
      toast(`${res.updated} catégorie(s) harmonisée(s) (couleurs + types) !`, "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-cleanup-empty-cats")?.addEventListener("click", async () => {
    if (!window.confirm("Supprimer toutes les catégories vides (0 opération) et leurs anciennes règles associées ?")) return;
    try {
      const res = await api.cleanupEmptyCategories();
      toast(
        res.deleted > 0
          ? `${res.deleted} catégorie(s) vide(s) supprimée(s) !`
          : "Aucune catégorie vide à supprimer.",
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-detect-transfers")?.addEventListener("click", async () => {
    try {
      const res = await api.recomputeTxTypes();
      const c = res.counts || {};
      toast(
        `Types recalculés (${res.updated} mis à jour, 0 catégorie modifiée) : ${c.virement_interne || 0} virements internes, ${c.achat_actions || 0} achats titres, ${c.vente_actions || 0} ventes titres, ${c.remboursement_credit || 0} crédit.`,
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-learn-rules")?.addEventListener("click", async () => {
    try {
      const res = await api.learnRulesFromHistory();
      toast(
        `Règles générées : ${res.created} créée(s), ${res.updated} mise(s) à jour (${res.merchants_learned} marchands appris sur ${res.categories_covered} catégories) !`,
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-apply-rules")?.addEventListener("click", async () => {
    const overwrite = Boolean(document.getElementById("chk-rules-overwrite")?.checked);
    if (
      overwrite &&
      !window.confirm(
        "Appliquer TOUTES les règles automatiques en remplaçant aussi les catégories déjà définies sur les opérations correspondantes ?"
      )
    ) {
      return;
    }
    try {
      const res = await api.applyRules(!overwrite);
      toast(`${res.updated} opération(s) recatégorisée(s).`, "success");
      if (res.updated > 0) renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("chk-ai-auto-new")?.addEventListener("change", async (e) => {
    const chk = e.currentTarget;
    const nextVal = Boolean(chk.checked);
    chk.disabled = true;
    try {
      await api.aiSaveConfig({ auto_categorize_new: nextVal });
      toast(
        nextVal
          ? "Auto-catégorisation IA activée pour les nouvelles opérations non classées !"
          : "Auto-catégorisation IA désactivée.",
        nextVal ? "success" : "info"
      );
      renderSync();
    } catch (err) {
      chk.checked = !nextVal;
      chk.disabled = false;
      toast(err.message, "error");
    }
  });

  document.getElementById("form-ai-config")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api.aiSaveConfig({ api_key: fd.get("api_key") || null, model: fd.get("model") });
      toast("Configuration Gemini enregistrée localement.", "success");
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-ai-models")?.addEventListener("click", async () => {
    try {
      const models = await api.aiModels();
      const dl = document.getElementById("gemini-models-list");
      dl.innerHTML = models.map((m) => `<option value="${esc(m)}"></option>`).join("");
      toast(`${models.length} modèle(s) Gemini disponible(s) chargés dans la liste !`, "success");
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-ai-taxonomy")?.addEventListener("click", async (e) => {
    const btn = e.target;
    const box = document.getElementById("ai-taxonomy-box");
    const period = document.getElementById("ai-period-select")?.value || "";
    btn.disabled = true;
    box.classList.remove("hidden");
    box.innerHTML = `<div class="muted" style="padding:10px;">🧠 Analyse anonymisée (${esc(period || "toute la période")}) par Gemini...</div>`;
    try {
      const res = await api.aiProposeTaxonomy(period);
      const suggs = res.suggested_categories || [];
      if (!suggs.length) {
        box.innerHTML = `<div class="muted">${esc(res.summary || "Tes catégories actuelles couvrent déjà bien ton historique !")}</div>`;
        return;
      }
      const rows = suggs
        .map(
          (s, i) => `
        <div class="account-row" style="padding:7px 0;">
          <label style="display:flex;align-items:center;gap:10px;cursor:pointer;">
            <input type="checkbox" class="ai-tax-chk" data-idx="${i}" checked style="width:auto;" />
            <span class="dot" style="background:${esc(s.color)};width:12px;height:12px;"></span>
            <div>
              <strong>${esc(s.name)}</strong> <span class="badge">${esc(s.kind)}</span>
              <div class="muted" style="font-size:0.78rem;">${esc(s.reason)}</div>
            </div>
          </label>
        </div>`
        )
        .join("");

      box.innerHTML = `
        ${res.summary ? `<p style="margin:0 0 10px;font-size:0.86rem;">💡 ${esc(res.summary)}</p>` : ""}
        <div>${rows}</div>
        <div style="margin-top:10px;">
          <button class="btn btn-success btn-sm" id="btn-ai-create-cats">✓ Créer les catégories cochées</button>
        </div>`;

      document.getElementById("btn-ai-create-cats")?.addEventListener("click", async () => {
        const chosen = suggs.filter((_, i) => box.querySelector(`.ai-tax-chk[data-idx="${i}"]`)?.checked);
        if (!chosen.length) return;
        const r = await api.createCategoriesBulk(
          chosen.map((c) => ({ name: c.name, kind: c.kind, color: c.color }))
        );
        toast(`${r.created} nouvelle(s) catégorie(s) créée(s) ! Tu peux maintenant lancer l'Étape 2.`, "success");
        renderSync();
      });
    } catch (err) {
      box.innerHTML = `<div class="negative">${esc(err.message)}</div>`;
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  let currentAiProposals = [];
  document.getElementById("btn-ai-preview")?.addEventListener("click", async (e) => {
    const btn = e.target;
    const box = document.getElementById("ai-preview-box");
    const scope = document.getElementById("ai-scope-select")?.value || "uncategorized";
    const period = document.getElementById("ai-period-select")?.value || "";
    const maxCap = Number(document.getElementById("ai-cap-select")?.value || 135);
    btn.disabled = true;
    box.classList.remove("hidden");
    currentAiProposals = [];
    let stopRequested = false;
    let partialWarning = "";

    try {
      const batchSize = 45;
      let offset = 0;
      let totalGroups = 0;
      let batchNum = 0;

      while (offset < maxCap && batchNum < 40 && !stopRequested) {
        batchNum += 1;
        const targetCap = totalGroups > 0 ? Math.min(totalGroups, maxCap) : maxCap;
        const pct = targetCap > 0 ? Math.min(99, Math.round((offset / targetCap) * 100)) : 10;
        box.innerHTML = `
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:6px;flex-wrap:wrap;">
            <span class="muted" style="font-size:0.85rem;">
              🤖 Analyse Gemini (${esc(period || "toute la période")}) — lot #${batchNum} (${offset}${totalGroups ? ` / ${targetCap}` : ""} groupes)...
            </span>
            <button class="btn btn-secondary btn-sm" type="button" id="btn-ai-stop">⏹ Arrêter & afficher (${currentAiProposals.length} prêts)</button>
          </div>
          <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>`;
        document.getElementById("btn-ai-stop")?.addEventListener("click", () => {
          stopRequested = true;
          toast("Arrêt demandé après ce lot...", "info");
        });

        try {
          const res = await api.aiPreview({ maxGroups: batchSize, scope, offset, period });
          totalGroups = res.total_groups || 0;
          if (res.proposals && res.proposals.length) {
            currentAiProposals.push(...res.proposals);
          }
          if (!res.has_more || !res.proposals || !res.proposals.length) break;
          offset = res.next_offset;
        } catch (batchErr) {
          if (currentAiProposals.length > 0) {
            partialWarning = `Analyse interrompue au lot #${batchNum} (${batchErr.message}), mais les ${currentAiProposals.length} groupes déjà analysés sont conservés ci-dessous !`;
            toast(partialWarning, "error");
            break;
          }
          throw batchErr;
        }
      }

      if (!currentAiProposals.length) {
        box.innerHTML = `<div class="muted">Aucune transaction à analyser dans ce périmètre !</div>`;
        return;
      }

      const totalTxImpacted = currentAiProposals.reduce((acc, p) => acc + (p.tx_count || 0), 0);
      const changedCount = currentAiProposals.filter((p) => p.changed).length;

      const renderAiTxMini = (txs, totalCount) => {
        if (!txs || !txs.length) return `<div class="muted" style="font-size:0.78rem;">Aucun détail disponible.</div>`;
        return `
          <div style="background:var(--bg);border:1px solid var(--border);border-radius:10px;padding:8px 10px;">
            <table style="font-size:0.79rem;">
              <thead><tr><th>Date</th><th>Compte</th><th>Tiers</th><th>Libellé complet</th><th class="num">Montant</th></tr></thead>
              <tbody>
                ${txs
                  .map(
                    (t) => `
                  <tr>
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
            ${totalCount > txs.length ? `<div class="muted" style="font-size:0.74rem;margin-top:6px;">Affichage des ${txs.length} plus récentes sur ${totalCount} opérations regroupées.</div>` : ""}
          </div>`;
      };

      const rows = currentAiProposals
        .map((p, idx) => {
          const opts = categories
            .map((c) => `<option value="${c.id}" ${c.id === p.suggested_category_id ? "selected" : ""}>${esc(c.name)}</option>`)
            .join("");
          const shouldPrecheck = scope === "uncategorized" || p.changed;
          return `
          <tr>
            <td><input type="checkbox" class="ai-chk-apply" data-idx="${idx}" ${shouldPrecheck ? "checked" : ""} style="width:auto;" /></td>
            <td>
              <div style="font-weight:600;">${esc(p.anon_counterparty || "—")}</div>
              <div class="muted" style="font-size:0.76rem;max-width:280px;overflow:hidden;text-overflow:ellipsis;">${esc(p.anon_description)}</div>
            </td>
            <td class="num" style="white-space:nowrap;">
              <button type="button" class="btn btn-ghost btn-sm btn-toggle-ai-tx" data-target="ai-tx-${idx}" style="padding:2px 8px;font-size:0.75rem;">
                👁 ${p.tx_count} op.
              </button>
            </td>
            <td class="muted" style="font-size:0.8rem;">${esc(p.current_category || "—")}</td>
            <td><select class="ai-cat-sel" data-idx="${idx}" style="min-width:155px;padding:4px 6px;">${opts}</select></td>
            <td>
              ${
                p.rule_pattern
                  ? `<label style="display:flex;align-items:center;gap:6px;font-size:0.78rem;cursor:pointer;">
                      <input type="checkbox" class="ai-chk-rule" data-idx="${idx}" ${shouldPrecheck ? "checked" : ""} style="width:auto;" />
                      <code>${esc(p.rule_pattern)}</code>
                    </label>`
                  : `<span class="muted" style="font-size:0.76rem;">—</span>`
              }
            </td>
          </tr>
          <tr id="ai-tx-${idx}" class="hidden">
            <td colspan="6" style="padding:4px 8px 10px;">${renderAiTxMini(p.transactions, p.tx_count)}</td>
          </tr>`;
        })
        .join("");

      box.innerHTML = `
        ${partialWarning ? `<div class="warning-text" style="font-size:0.82rem;margin-bottom:8px;">⚠️ ${esc(partialWarning)}</div>` : ""}
        <div class="section-header" style="margin-bottom:8px;">
          <span class="muted" style="font-size:0.84rem;">
            <strong>${currentAiProposals.length} groupe(s)</strong> (${totalTxImpacted} opérations) analysés —
            <strong>${changedCount}</strong> changement(s) proposé(s) pré-coché(s).
          </span>
          <button class="btn btn-success btn-sm" id="btn-ai-apply">✓ Appliquer la sélection</button>
        </div>
        <div class="table-wrap" style="max-height:460px;overflow-y:auto;">
          <table>
            <thead><tr><th>OK</th><th>Marchand / Libellé anonymisé</th><th class="num">Nb</th><th>Actuelle</th><th>Proposition IA</th><th>Règle auto</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>`;

      box.querySelectorAll(".btn-toggle-ai-tx").forEach((b) => {
        b.addEventListener("click", () => {
          const row = document.getElementById(b.dataset.target);
          if (row) row.classList.toggle("hidden");
        });
      });

      document.getElementById("btn-ai-apply")?.addEventListener("click", async () => {
        const itemsToApply = [];
        currentAiProposals.forEach((p, idx) => {
          const chk = box.querySelector(`.ai-chk-apply[data-idx="${idx}"]`);
          if (!chk || !chk.checked) return;
          const catSel = box.querySelector(`.ai-cat-sel[data-idx="${idx}"]`);
          const ruleChk = box.querySelector(`.ai-chk-rule[data-idx="${idx}"]`);
          itemsToApply.push({
            tx_ids: p.tx_ids,
            category_id: Number(catSel.value),
            create_rule: Boolean(ruleChk && ruleChk.checked),
            rule_pattern: p.rule_pattern || "",
            rule_name: `IA: ${p.rule_pattern || p.anon_counterparty}`,
          });
        });
        const applyRes = await api.aiApply(itemsToApply);
        toast(
          `${applyRes.updated_transactions} opération(s) catégorisée(s) et ${applyRes.created_rules} règle(s) créée(s) !`,
          "success"
        );
        renderSync();
      });
    } catch (err) {
      box.innerHTML = `<div class="negative">${esc(err.message)}</div>`;
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  // === Maintenance sub-tab handlers ===
  document.getElementById("btn-reset-data")?.addEventListener("click", async () => {
    const keepEb = Boolean(document.getElementById("chk-reset-keep-eb")?.checked);
    const msg = keepEb
      ? "Effacer toutes les transactions, prêts, investissements, abonnements et comptes manuels ? (Tes clés, catégories, règles et comptes DKB Enable Banking seront conservés)"
      : "Effacer TOUTES les données financières ET les connexions Enable Banking ? (Seules tes clés, catégories et règles seront conservées)";
    if (!window.confirm(msg)) return;
    try {
      const res = await api.resetData(keepEb);
      toast(
        `Base réinitialisée (${res.deleted.transactions} opérations supprimées). Tu peux maintenant relancer tes synchronisations automatiques !`,
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });
}
