import { api } from "../api.js";
import { fmtDate, fmtDateTime, fmtEur, fmtMonth } from "../charts.js";
import { accountTypeLabel, applyCategoryTintToRowAndSelect, blendWithThemeSurface, categoryRowStyle, categorySelectStyle, esc, freqLabel, hexToRgba, mountDateRangeCalendar, renderCurrentTab, renderGroupedCategoryOptions, setBanner, state, switchTab, toast } from "../shared.js";

export async function renderSync() {
  const root = document.getElementById("view-root");
  const actions = document.getElementById("topbar-actions");
  actions.innerHTML = "";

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

  const checkAccounts = accounts.filter((a) => a.account_type === "checking" || a.account_type === "savings");
  const invAccounts = accounts.filter((a) => a.account_type === "investment");
  const checkAccOpts = checkAccounts
    .map((a) => `<option value="${a.id}">${esc(a.name)}</option>`)
    .join("");
  const invAccOpts = invAccounts
    .map((a) => `<option value="${a.id}">${esc(a.name)}</option>`)
    .join("");
  const catOpts = categories.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
  const aiYearOpts = (aiStatus.available_years || [])
    .map((y) => `<option value="${esc(y.period)}">Année ${esc(y.period)} (${y.count} op.)</option>`)
    .join("");
  const aiMonthOpts = (aiStatus.available_months || [])
    .map((m) => `<option value="${esc(m.period)}">Mois ${esc(fmtMonth(m.period))} (${m.count} op.)</option>`)
    .join("");

  const connsHtml = ebConns.length
    ? ebConns
        .map(
          (c) => `
      <div class="account-row">
        <div>
          <strong>${esc(c.aspsp_name)}</strong> (${esc(c.aspsp_country)})
          <span class="badge">${esc(c.status)}</span>
          <div class="muted" style="font-size:0.78rem;">Valide jusqu'au : ${esc(fmtDate(c.valid_until))}</div>
        </div>
      </div>`
        )
        .join("")
    : `<div class="muted" style="font-size:0.85rem;">Aucune banque Enable Banking connectée pour l'instant.</div>`;

  root.innerHTML = `
    <div class="card" style="margin-bottom:20px;">
      <div class="section-header">
        <h2>1. Synchronisation automatique DKB — Enable Banking (API DSP2 gratuite)</h2>
        <span class="badge ${ebStatus.configured ? "badge-investment" : "badge-loan"}">
          ${ebStatus.configured ? "✓ Clé & App ID configurés" : "Non configuré"}
        </span>
      </div>

      <div class="grid-2" style="margin-bottom:0;">
        <div class="step-box">
          <div class="step-title">Étape A — Identifiants de ton app Enable Banking</div>
          <form id="form-eb-config">
            <div class="field" style="margin-bottom:8px;">
              <label>Application ID (UUID dans le Control Panel Enable Banking)</label>
              <input name="app_id" value="${esc(ebStatus.app_id)}" placeholder="xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx" />
            </div>
            <div class="field" style="margin-bottom:10px;">
              <label>Redirect URL (doit correspondre à celle déclarée dans Enable Banking, en https://)</label>
              <input name="redirect_url" value="${esc(ebStatus.redirect_url)}" />
            </div>
            <button class="btn btn-sm" type="submit">Enregistrer App ID & URL</button>
          </form>

          <hr style="border:0;border-top:1px solid var(--border);margin:14px 0;" />

          <form id="form-eb-key">
            <div class="field" style="margin-bottom:8px;">
              <label>Clé privée RSA (.pem) — stockée uniquement localement (${ebStatus.has_private_key ? "✓ présente" : "absente"})</label>
              <input type="file" name="file" accept=".pem,.key" required />
            </div>
            <button class="btn btn-secondary btn-sm" type="submit">Importer la clé .pem</button>
          </form>
        </div>

        <div class="step-box">
          <div class="step-title">Étape B — Connecter une banque (zéro port ouvert requis)</div>
          <div class="form-grid" style="margin-bottom:8px;">
            <div class="field"><label>Pays</label><input id="eb-country" value="DE" /></div>
            <div class="field"><label>Rechercher banque</label><input id="eb-search" value="DKB" /></div>
          </div>
          <div style="display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap;">
            <button class="btn btn-secondary btn-sm" id="btn-eb-find">🔎 Chercher banque</button>
            <button class="btn btn-sm" id="btn-eb-sync-now">↻ Synchroniser maintenant</button>
          </div>
          <div id="eb-aspsp-results" style="margin-bottom:10px;"></div>
          <div id="eb-auth-link-box" class="hidden" style="margin-bottom:10px;"></div>

          <form id="form-eb-complete">
            <div class="field" style="margin-bottom:8px;">
              <label>Après validation dans ton application bancaire, colle ici l'URL de retour (contenant <code>?code=...</code>) ou juste le code</label>
              <input name="code_or_url" placeholder="https://localhost:8099/api/enablebanking/callback?code=..." required />
            </div>
            <button class="btn btn-success btn-sm" type="submit">✓ Finaliser la connexion & synchroniser</button>
          </form>
        </div>
      </div>

      <div style="margin-top:12px;">
        <h3 style="font-size:0.9rem;margin:0 0 6px;">Connexions actives</h3>
        ${connsHtml}
      </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header" style="flex-wrap:wrap;gap:8px;">
        <div>
          <h3>1b. ING Allemagne — FinTS 3.0 (Extra-Konto + Direkt-Depot, lecture seule)</h3>
          <div class="muted" style="font-size:0.8rem;">
            Synchronise automatiquement tes <strong>Extra-Konten</strong> (soldes + transactions) et tes <strong>Direkt-Depots</strong> (positions ETF/actions et nouveaux achats / Sparpläne), même <strong>sans ING Girokonto</strong>.
          </div>
        </div>
        <span class="badge ${ingFints.configured ? "badge-savings" : "badge-loan"}">
          ${ingFints.configured ? "✓ Configuré (lecture seule)" : "Non configuré"}
        </span>
      </div>

      <form id="form-ing-fints-config" style="margin-bottom:10px;">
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
            ${ingFints.configured ? `<button type="button" class="btn btn-secondary btn-sm" id="btn-ing-fints-test">🔌 Tester & Lister comptes ING</button>` : ""}
            ${ingFints.pin_configured ? `<button type="button" class="btn btn-ghost btn-sm" id="btn-ing-fints-clear">🗑 Effacer PIN</button>` : ""}
          </div>
        </div>
      </form>

      ${
        ingFints.configured
          ? `
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding-top:10px;border-top:1px solid var(--border);">
          <select id="ing-fints-days" style="width:auto;min-width:170px;">
            <option value="30">30 derniers jours</option>
            <option value="90" selected>90 derniers jours</option>
            <option value="180">6 derniers mois</option>
            <option value="365">12 derniers mois</option>
          </select>
          <button type="button" class="btn btn-success btn-sm" id="btn-ing-fints-sync">↻ Synchroniser ING FinTS maintenant</button>
          ${
            ingFints.last_sync
              ? `<span class="muted" style="font-size:0.78rem;">Dernière synchro : ${esc(fmtDateTime(ingFints.last_sync))}${ingFints.last_status ? ` — ${esc(ingFints.last_status)}` : ""}</span>`
              : ""
          }
        </div>`
          : `<div class="muted" style="font-size:0.77rem;padding-top:8px;border-top:1px solid var(--border);">
              🔒 <strong>Sécurité :</strong> ING limite son serveur FinTS strictement à la <strong>lecture seule</strong> (aucun virement ni ordre de bourse possible). Tes identifiants restent chiffrés localement sur ton Home Assistant. Les dépôts sont associés automatiquement par <strong>Depotnummer</strong> et tes PRU existants sont préservés.
            </div>`
      }
      <div id="ing-fints-result-box" class="hidden" style="margin-top:10px;"></div>
    </div>

    <div class="grid-3">
      <div class="card">
        <div class="section-header"><h3>2. Import ING Direkt-Depot (CSV / PDF)</h3></div>
        <p class="muted" style="font-size:0.82rem;margin-top:0;">
          Importe ton export <strong>CSV <code>Depotübersicht</code></strong> (recommandé : 1 clic, met à jour toutes tes positions ETF + PRU + cours) ou tes relevés PDF (<em>Wertpapierabrechnung / Ertragsabrechnung</em>).
        </p>
        ${
          invAccounts.length
            ? `<form id="form-ing-pdf">
          <div class="field" style="margin-bottom:8px;">
            <label>Compte ING Depot (CSV : routage auto via Depotnummer)</label>
            <select name="account_id">
              <option value="">✨ Auto par Depotnummer (recommandé pour CSV ING)</option>
              ${invAccOpts}
            </select>
          </div>
          <div class="dropzone"><input type="file" name="files" accept=".csv,.pdf" multiple required /></div>
          <button class="btn btn-sm full-width" type="submit">📥 Importer CSV / PDF ING</button>
        </form>`
            : `<div class="muted" style="font-size:0.83rem;">Crée d'abord ton compte <strong>ING Direkt-Depot</strong> (type Bourse) ci-dessous.</div>`
        }
      </div>

      <div class="card">
        <div class="section-header"><h3>3. Import CSV Société Générale CTO</h3></div>
        <p class="muted" style="font-size:0.82rem;margin-top:0;">
          Importe ton export CSV d'opérations ou de positions SG CTO (détection auto ISIN, quantité, PRU, cours).
        </p>
        ${
          invAccounts.length
            ? `<form id="form-sg-csv">
          <div class="field" style="margin-bottom:8px;"><label>Compte SG CTO</label><select name="account_id">${invAccOpts}</select></div>
          <div class="dropzone"><input type="file" name="file" accept=".csv,.txt" required /></div>
          <button class="btn btn-sm full-width" type="submit">📊 Importer CSV SG CTO</button>
        </form>`
            : `<div class="muted" style="font-size:0.83rem;">Crée d'abord ton compte <strong>Société Générale CTO</strong> (type Bourse) ci-dessous.</div>`
        }
      </div>

      <div class="card">
        <div class="section-header"><h3>4. Historique Finanzguru (.xlsx) / DKB (.csv)</h3></div>
        <p class="muted" style="font-size:0.82rem;margin-top:0;">
          Importe directement ton export Excel <strong>Finanzguru (.xlsx)</strong> (routage auto par IBAN + catégories + anti-doublon Enable Banking) ou un CSV DKB.
        </p>
        <form id="form-bank-history">
          <div class="field" style="margin-bottom:8px;">
            <label>Compte cible (pour .xlsx Finanzguru : auto par IBAN par défaut)</label>
            <select name="account_id">
              <option value="">✨ Auto par IBAN (recommandé pour Finanzguru .xlsx)</option>
              ${checkAccOpts}
            </select>
          </div>
          <label style="display:flex;align-items:center;gap:7px;font-size:0.78rem;color:var(--text-muted);margin-bottom:8px;cursor:pointer;">
            <input type="checkbox" name="auto_create_accounts" ${checkAccounts.length ? "" : "checked"} style="width:auto;" />
            Créer aussi les comptes inconnus (décocher pour importer uniquement dans tes comptes DKB existants)
          </label>
          <div class="dropzone"><input type="file" name="file" accept=".xlsx,.csv" required /></div>
          <div style="display:flex;flex-direction:column;gap:6px;">
            <button class="btn btn-sm full-width" type="submit">📥 Importer Finanzguru (.xlsx) / CSV</button>
            <button class="btn btn-secondary btn-sm full-width" type="button" id="btn-fg-enrich" title="Met à jour uniquement l'IBAN/BIC destinataire, les références SEPA (Mandatsreferenz, Gläubiger-ID, E-Ref) et nettoie '| Vertrag: ...' sur tes transactions existantes — 0 doublon créé, catégories et notes intactes">
              🧹 Enrichir IBAN, SEPA & nettoyer libellés (.xlsx, sans réimporter)
            </button>
          </div>
        </form>
      </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header" style="flex-wrap:wrap;gap:8px;">
        <div>
          <h3 style="margin:0;">5. Enrichissement & Catégorisation Amazon (E-mails IMAP auto + CSV)</h3>
          <div class="muted" style="font-size:0.78rem;margin-top:2px;">
            ${amzImap.total_orders || 0} article(s) en base (${amzImap.matched_orders || 0} rapproché(s), ${amzImap.unmatched_orders || 0} en attente)
          </div>
        </div>
        <button class="btn btn-secondary btn-sm" id="btn-amazon-reconcile">↻ Re-rapprocher avec DKB / PayPal</button>
      </div>

      <div class="step-box" style="margin-top:12px;margin-bottom:14px;">
        <div class="section-header" style="margin-bottom:8px;flex-wrap:wrap;gap:8px;">
          <div>
            <strong>📧 Synchronisation automatique via e-mails de confirmation Amazon (IMAP lecture seule)</strong>
            <div class="muted" style="font-size:0.78rem;margin-top:2px;">
              Lit uniquement les confirmations de commande Amazon (sans jamais marquer lu ni modifier tes e-mails) pour inscrire le <strong>nom exact des articles</strong> dans le libellé de tes transactions Enable Banking.
            </div>
          </div>
          <span class="badge ${amzImap.enabled ? "badge-savings" : amzImap.configured ? "badge-checking" : ""}">
            ${amzImap.enabled ? "✅ Synchro auto active" : amzImap.configured ? "⏸ Configuré (manuel)" : "⚙️ Non configuré"}
          </span>
        </div>

        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px;align-items:center;">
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
              <label>Dossier IMAP (ex. INBOX ou Amazon)</label>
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

        ${
          amzImap.configured
            ? `
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding-top:10px;border-top:1px solid var(--border);">
            <select id="amazon-imap-days" style="width:auto;min-width:175px;">
              <option value="30">30 derniers jours</option>
              <option value="90" selected>90 derniers jours</option>
              <option value="365">12 derniers mois</option>
              <option value="730">2 dernières années</option>
              <option value="1825">5 dernières années (complet)</option>
            </select>
            <button type="button" class="btn btn-success btn-sm" id="btn-amazon-imap-sync">📧 Synchroniser les e-mails Amazon maintenant</button>
            ${
              amzImap.last_sync
                ? `<span class="muted" style="font-size:0.78rem;">Dernière synchro : ${esc(fmtDateTime(amzImap.last_sync))}${amzImap.last_status ? ` — ${esc(amzImap.last_status)}` : ""}</span>`
                : ""
            }
          </div>`
            : `<div class="muted" style="font-size:0.77rem;padding-top:8px;border-top:1px solid var(--border);">
                💡 <strong>Astuce sécurité (Gmail / iCloud) :</strong> active la double authentification puis crée un <em>Mot de passe d'application</em> dédié à HAFinance (ne saisis jamais ton mot de passe principal). Pour Gmail, si tu archives tes mails Amazon, tu peux aussi indiquer le dossier <code>[Gmail]/All Mail</code> ou un libellé dédié <code>Amazon</code>.
              </div>`
        }
      </div>

      <details>
        <summary style="cursor:pointer;font-size:0.84rem;font-weight:600;color:var(--text-muted);">
          📦 Alternative manuelle : Importer un export CSV Amazon (RGPD ou Order History Reporter)
        </summary>
        <p class="muted" style="font-size:0.82rem;margin:8px 0;">
          Importe ton export CSV Amazon (<strong>RGPD officiel</strong> <code>Retail.OrderHistory.1.csv</code> ou extension <strong>Amazon Order History Reporter</strong>).
          HAFinance associe automatiquement les achats Amazon aux débits DKB / PayPal et remplace le libellé générique par le <strong>nom des articles</strong>.
        </p>
        <form id="form-amazon-csv" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
          <input type="file" name="file" accept=".csv,.txt" required style="flex:1 1 260px;" />
          <button class="btn btn-secondary btn-sm" type="submit">📦 Importer & Rapprocher Amazon CSV</button>
        </form>
      </details>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header">
        <h3>6. Catégorisation IA — Gemini anonymisé</h3>
        <span class="badge ${aiStatus.configured ? "badge-investment" : "badge-loan"}">
          ${aiStatus.configured ? `✓ Clé configurée (${esc(aiStatus.key_masked)})` : "Clé API non configurée"}
        </span>
      </div>
      <p class="muted" style="font-size:0.83rem;margin-top:0;">
        <strong>Confidentialité stricte :</strong> avant tout appel Gemini, HAFinance supprime localement les IBAN, références, e-mails, dates et montants exacts (seule une tranche approximative ex. <code>15-50€</code> et des exemples de tes catégories sont transmis).
        <strong>${aiStatus.uncategorized_count}</strong> non classée(s) sur <strong>${aiStatus.total_transactions}</strong> op. •
        Amazon : <strong>${aiStatus.amazon_enriched_count || 0}/${aiStatus.amazon_count || 0}</strong> enrichie(s) avec le nom des produits.
      </p>

      <form id="form-ai-config" class="form-grid" style="align-items:end;">
        <div class="field">
          <label>Clé API Google AI Studio (Gemini) — stockée uniquement sur ton Pi</label>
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

      <div class="step-box" style="margin-top:12px;">
        <div class="step-title">Période à analyser (s'applique aux Étapes 1 et 2)</div>
        <select id="ai-period-select" style="max-width:360px;">
          <option value="">Toute la période (${aiStatus.total_transactions} op.)</option>
          ${aiYearOpts ? `<optgroup label="Par année">${aiYearOpts}</optgroup>` : ""}
          ${aiMonthOpts ? `<optgroup label="Par mois">${aiMonthOpts}</optgroup>` : ""}
        </select>
      </div>

      <div class="step-box">
        <div class="step-title">Étape 1 (recommandée) — Laisser l'IA proposer de nouvelles catégories adaptées à tes dépenses</div>
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
          <button class="btn btn-secondary btn-sm" type="button" id="btn-ai-taxonomy" ${aiStatus.configured ? "" : "disabled"}>
            🧠 Analyser & proposer des catégories
          </button>
          <span class="muted" style="font-size:0.8rem;">Ex : Enfants, Santé & Pharmacie, Bricolage, Cadeaux... (rien n'est créé sans ta validation)</span>
        </div>
        <div id="ai-taxonomy-box" class="hidden" style="margin-top:12px;"></div>
      </div>

      <div class="step-box" style="margin-bottom:0;">
        <div class="step-title">Étape 2 — Classer les transactions de la période choisie (par lots automatiques)</div>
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
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header">
        <h3>Gérer mes comptes (${accounts.length}) — Supprimer les doublons ou fusionner</h3>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Compte</th>
              <th>Type</th>
              <th>IBAN</th>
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

    <div class="grid-2">
      <div class="card">
        <div class="section-header"><h3>Créer un compte manuel (ING Depot, SG CTO, DKB...)</h3></div>
        <form id="form-new-account">
          <div class="form-grid">
            <div class="field"><label>Nom</label><input name="name" placeholder="ING Direkt-Depot" required /></div>
            <div class="field"><label>Banque</label><input name="institution" placeholder="ING / Société Générale / DKB" required /></div>
            <div class="field"><label>Type</label>
              <select name="account_type">
                <option value="investment">Bourse (ETF / CTO)</option>
                <option value="checking">Compte courant</option>
                <option value="savings">Épargne / Livret</option>
              </select>
            </div>
            <div class="field"><label>IBAN / Réf (optionnel)</label><input name="iban" placeholder="DE..." /></div>
          </div>
          <button class="btn btn-sm" type="submit">+ Créer le compte</button>
        </form>
      </div>

      <div class="card">
        <div class="section-header" style="flex-wrap:wrap;gap:8px;">
          <h3>Gérer mes catégories (${categories.length}) — Créer, Renommer, Fusionner</h3>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button class="btn btn-secondary btn-sm" id="btn-harmonize-colors" title="Attribuer des couleurs distinctes et les bons types (Revenu/Dépense) à toutes les catégories">🎨 Harmoniser couleurs</button>
            <button class="btn btn-secondary btn-sm" id="btn-cleanup-empty-cats" title="Supprimer toutes les catégories sans aucune transaction">🧹 Nettoyer vides (${categories.filter((c) => c.name !== "Non catégorisé" && (c.tx_count ?? 0) === 0).length})</button>
          </div>
        </div>
        <form id="form-new-category" style="margin-bottom:12px;">
          <div class="form-grid">
            <div class="field"><label>Nom de la catégorie</label><input name="name" placeholder="Ex: Enfants, Maison, Cadeaux..." required /></div>
            <div class="field"><label>Type</label>
              <select name="kind">
                <option value="expense">Dépense</option>
                <option value="income">Revenu</option>
                <option value="investment">Investissement / Épargne</option>
                <option value="transfer">Virement interne (exclu des stats)</option>
              </select>
            </div>
            <div class="field"><label>Couleur</label><input type="color" name="color" value="#3b82f6" style="height:36px;padding:2px 4px;" /></div>
          </div>
          <button class="btn btn-sm" type="submit">+ Créer la catégorie</button>
        </form>
        <div class="table-wrap" style="max-height:290px;overflow-y:auto;">
          <table style="font-size:0.82rem;">
            <thead><tr><th>Catégorie</th><th>Type</th><th class="num">Op.</th><th class="num">Actions (Fusionner / Renommer / Suppr.)</th></tr></thead>
            <tbody>
              ${categories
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
                      <select class="cat-merge-select" data-source-id="${c.id}" data-source-name="${esc(c.name)}" style="width:auto;max-width:150px;padding:3px 6px;font-size:0.75rem;margin-right:4px;">
                        <option value="">⇄ Fusionner vers...</option>${mergeOpts}
                      </select>
                      <button class="btn btn-secondary btn-sm btn-rename-category" data-id="${c.id}" data-name="${esc(c.name)}" title="Renommer" style="padding:3px 7px;">✏️</button>
                      <button class="btn btn-danger btn-sm btn-del-category" data-id="${c.id}" data-name="${esc(c.name)}" style="padding:3px 7px;">×</button>`
                        : `<span class="muted" style="font-size:0.75rem;">Par défaut</span>`
                    }
                  </td>
                </tr>`;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="section-header" style="flex-wrap:wrap;gap:8px;">
          <h3>Règles de catégorisation auto (${rules.length})</h3>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button class="btn btn-sm" id="btn-detect-transfers" title="Recalculer le type automatique (Virement interne, Achat/Vente actions, Remboursement crédit, Achat, Entrée) sur tout l'historique sans toucher à tes catégories">🔁 Recalculer les types auto</button>
            <button class="btn btn-secondary btn-sm" id="btn-learn-rules" title="Créer automatiquement des règles locales à partir des marchands déjà classés dans ton historique">✨ Apprendre de l'historique</button>
            <button class="btn btn-secondary btn-sm" id="btn-apply-rules">▶ Appliquer à tout</button>
          </div>
        </div>
        <form id="form-new-rule" style="margin-bottom:12px;">
          <div class="form-grid">
            <div class="field"><label>Nom</label><input name="name" placeholder="Ex: Boulangerie" required /></div>
            <div class="field"><label>Mot-clé ou Regex</label><input name="pattern" placeholder="BÄCKEREI|PAUL" required /></div>
            <div class="field"><label>Catégorie</label><select name="category_id">${catOpts}</select></div>
          </div>
          <button class="btn btn-sm" type="submit">+ Ajouter la règle</button>
        </form>
        <div style="max-height:180px;overflow-y:auto;">
          ${rules
            .map(
              (r) => `
            <div class="account-row" style="padding:6px 0;">
              <div><strong>${esc(r.name)}</strong> <code style="font-size:0.75rem;color:var(--text-muted);">${esc(r.pattern)}</code> → <span class="badge">${esc(r.category_name)}</span></div>
              <button class="btn btn-danger btn-sm btn-del-rule" data-id="${r.id}">×</button>
            </div>`
            )
            .join("")}
        </div>
      </div>
    </div>

    <div class="card" style="margin-bottom:20px;">
      <div class="section-header"><h3>Journal des synchronisations & imports</h3></div>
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
        <h3>🧹 Repartir sur une base saine (réinitialisation propre)</h3>
      </div>
      <p class="muted" style="font-size:0.83rem;margin-top:0;">
        Supprime toutes les <strong>transactions</strong>, <strong>investissements</strong>, <strong>prêts</strong>, <strong>abonnements</strong>,
        <strong>commandes Amazon</strong> et <strong>comptes manuels / Finanzguru</strong>.<br />
        <strong>Conservés intacts :</strong> ta clé privée <code>.pem</code> Enable Banking, ton App ID, ta clé API Gemini, toutes tes <strong>catégories</strong> et <strong>règles de catégorisation</strong>.
      </p>
      <label style="display:flex;align-items:center;gap:8px;font-size:0.83rem;margin-bottom:12px;cursor:pointer;">
        <input type="checkbox" id="chk-reset-keep-eb" checked style="width:auto;" />
        Garder ma session Enable Banking active et mes comptes DKB liés (tu n'auras qu'à cliquer sur « Synchroniser maintenant » sans revalider la DKB-App)
      </label>
      <button class="btn btn-danger btn-sm" id="btn-reset-data">🧹 Réinitialiser toutes les données financières</button>
    </div>

    <div class="card" style="margin-top:20px;border-color:rgba(16,185,129,0.35);">
      <div class="section-header" style="flex-wrap:wrap;gap:10px;">
        <div>
          <h2>💾 Sauvegarde complète de la base HAFinance</h2>
          <div class="muted" style="font-size:0.82rem;">
            Télécharge une copie à chaud cohérente (<code>SQLite .db</code>) contenant l'intégralité de tes transactions, catégories, règles, abonnements, investissements, biens immobiliers et crédit.
          </div>
        </div>
        <a class="btn btn-success btn-sm" href="${api.backupDbUrl()}" download>💾 Télécharger sauvegarde (.db)</a>
      </div>
    </div>
  `;

  // Event bindings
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

  document.getElementById("form-ing-pdf")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const accId = e.target.querySelector("select").value;
    const files = e.target.querySelector("input[type=file]").files;
    const res = await api.importIngPdfs(accId, files);
    const hasCsv = Array.from(files).some((f) => f.name.toLowerCase().endsWith(".csv"));
    const routedInfo = res.routed?.length ? ` → ${res.routed.join(", ")}` : "";
    toast(
      res.errors.length
        ? `Erreur import ING : ${res.errors.join(" | ")}`
        : hasCsv
        ? `${res.imported} position(s) ETF ING importée(s)${routedInfo} !`
        : `${res.imported} PDF ING importé(s), ${res.skipped} doublon(s).`,
      res.errors.length ? "error" : "success"
    );
    renderSync();
  });

  document.getElementById("form-sg-csv")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const accId = e.target.querySelector("select").value;
    const file = e.target.querySelector("input[type=file]").files[0];
    const res = await api.importSgCsv(accId, file);
    toast(`${res.imported} ligne(s) SG CTO importée(s), ${res.skipped} doublon(s).`, "success");
    renderSync();
  });

  document.getElementById("form-bank-history")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const accId = e.target.querySelector("select").value;
    const autoCreate = Boolean(e.target.querySelector("input[name=auto_create_accounts]")?.checked);
    const file = e.target.querySelector("input[type=file]").files[0];
    if (!file) return;
    try {
      if (file.name.toLowerCase().endsWith(".xlsx")) {
        const res = await api.importFinanzguruXlsx(file, accId, autoCreate);
        toast(res.message, "success");
      } else {
        if (!accId) {
          toast("Sélectionne un compte cible pour un import CSV.", "error");
          return;
        }
        const res = await api.importBankCsv(accId, file);
        toast(`${res.imported} opération(s) CSV importée(s), ${res.skipped} doublon(s).`, "success");
      }
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  document.getElementById("btn-fg-enrich")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const form = document.getElementById("form-bank-history");
    const file = form?.querySelector("input[type=file]")?.files?.[0];
    if (!file || !file.name.toLowerCase().endsWith(".xlsx")) {
      toast("Sélectionne d'abord ton fichier Excel Finanzguru (.xlsx) ci-dessus.", "error");
      return;
    }
    const accId = form.querySelector("select[name=account_id]")?.value || "";
    btn.disabled = true;
    try {
      const res = await api.enrichFinanzguruXlsx(file, accId);
      toast(res.message, "success");
      renderSync();
    } catch (err) {
      toast(err.message || "Erreur lors de l'enrichissement Finanzguru.", "error");
    } finally {
      btn.disabled = false;
    }
  });

  document.getElementById("btn-reset-data")?.addEventListener("click", async () => {
    const keepEb = Boolean(document.getElementById("chk-reset-keep-eb")?.checked);
    const msg = keepEb
      ? "Effacer toutes les transactions, prêts, investissements, abonnements et comptes manuels ? (Tes clés, catégories, règles et comptes DKB Enable Banking seront conservés)"
      : "Effacer TOUTES les données financières ET les connexions Enable Banking ? (Seules tes clés, catégories et règles seront conservées)";
    if (!window.confirm(msg)) return;
    try {
      const res = await api.resetData(keepEb);
      toast(
        `Base réinitialisée (${res.deleted.transactions} opérations supprimées). Tu peux maintenant cliquer sur « Synchroniser maintenant » puis importer Finanzguru !`,
        "success"
      );
      renderSync();
    } catch (err) {
      toast(err.message, "error");
    }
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

  document.querySelectorAll(".btn-rename-category").forEach((b) =>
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

  document.querySelectorAll(".cat-merge-select").forEach((sel) =>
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

  document.querySelectorAll(".btn-del-category").forEach((b) =>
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

  document.getElementById("form-new-rule")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    await api.createRule({
      name: fd.get("name"),
      pattern: fd.get("pattern"),
      category_id: Number(fd.get("category_id")),
      is_regex: String(fd.get("pattern")).includes("|"),
    });
    toast("Règle ajoutée !", "success");
    renderSync();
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
    const res = await api.applyRules();
    toast(`${res.updated} opération(s) recatégorisée(s).`, "success");
  });

  document.querySelectorAll(".btn-del-rule").forEach((b) =>
    b.addEventListener("click", async () => {
      await api.deleteRule(b.dataset.id);
      toast("Règle supprimée.", "success");
      renderSync();
    })
  );
}
