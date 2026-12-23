/**
 * Ingress-safe relative API client.
 * Always resolves paths relative to current page URL so Home Assistant Ingress
 * (/api/hassio_ingress/<token>/) works identically to local dev (http://localhost:8099/).
 */

function apiUrl(path) {
  const clean = path.replace(/^\/+/, "");
  const u = new URL(window.location.href);
  if (/\/m\/?$/.test(u.pathname)) {
    u.pathname = u.pathname.replace(/\/m\/?$/, "/");
    u.search = "";
    u.hash = "";
    return new URL(clean, u.toString()).toString();
  }
  return new URL(clean, window.location.href).toString();
}

export async function apiRequest(path, options = {}) {
  const { body, headers = {}, ...rest } = options;
  const isFormData = body instanceof FormData;
  const finalHeaders = { ...headers };
  if (body && !isFormData && !finalHeaders["Content-Type"]) {
    finalHeaders["Content-Type"] = "application/json";
  }

  const resp = await fetch(apiUrl(path), {
    ...rest,
    headers: finalHeaders,
    body: body && !isFormData && typeof body !== "string" ? JSON.stringify(body) : body,
  });

  let data = null;
  const text = await resp.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { message: text };
    }
  }

  if (!resp.ok) {
    const detail = data?.detail || data?.message || `Erreur HTTP ${resp.status}`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

const CHUNK_SIZE = 256 * 1024; // 256 KB per request -> bypasses Nginx / HA Ingress 413 limits

async function uploadFileChunked(file, target, meta = {}) {
  const { upload_id } = await apiRequest("api/uploads/init", { method: "POST" });
  for (let offset = 0; offset < file.size; offset += CHUNK_SIZE) {
    const slice = file.slice(offset, offset + CHUNK_SIZE);
    const buf = await slice.arrayBuffer();
    const resp = await fetch(apiUrl(`api/uploads/${upload_id}/chunk`), {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: buf,
    });
    if (!resp.ok) {
      throw new Error(`Échec envoi morceau (${resp.status})`);
    }
  }
  return apiRequest(`api/uploads/${upload_id}/finalize`, {
    method: "POST",
    body: {
      target,
      filename: file.name,
      ...meta,
    },
  });
}

export const api = {
  dashboard: () => apiRequest("api/dashboard"),
  cashflowForecast: ({ days = 60, accountId = "", includeDetectedIncomes = true } = {}) => {
    const qs = new URLSearchParams({
      days: String(days),
      include_detected_incomes: includeDetectedIncomes ? "true" : "false",
    });
    if (accountId !== "" && accountId !== null && accountId !== undefined) {
      qs.set("account_id", String(accountId));
    }
    return apiRequest(`api/cashflow/forecast?${qs.toString()}`);
  },
  setCashflowThreshold: (accountId, threshold) =>
    apiRequest("api/cashflow/threshold", {
      method: "POST",
      body: {
        account_id: accountId !== "" && accountId !== null && accountId !== undefined ? Number(accountId) : null,
        threshold: threshold !== "" && threshold !== null && threshold !== undefined ? Number(threshold) : null,
      },
    }),
  analytics: (params = {}) => {
    const qs = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== null && v !== undefined && v !== "") qs.set(k, String(v));
    });
    return apiRequest(`api/analytics?${qs.toString()}`);
  },
  accounts: () => apiRequest("api/accounts"),
  createAccount: (payload) => apiRequest("api/accounts", { method: "POST", body: payload }),
  patchAccount: (id, payload) => apiRequest(`api/accounts/${id}`, { method: "PATCH", body: payload }),
  deleteAccount: (id) => apiRequest(`api/accounts/${id}`, { method: "DELETE" }),
  mergeAccount: (sourceId, targetAccountId) =>
    apiRequest(`api/accounts/${sourceId}/merge`, {
      method: "POST",
      body: { target_account_id: Number(targetAccountId) },
    }),

  transactions: (params = {}) => {
    const qs = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (Array.isArray(v)) {
        if (v.length) qs.set(k, v.join(","));
      } else if (v !== null && v !== undefined && v !== "") {
        qs.set(k, String(v));
      }
    });
    return apiRequest(`api/transactions?${qs.toString()}`);
  },
  updateTxCategory: (txId, categoryId) =>
    apiRequest(`api/transactions/${txId}`, { method: "PATCH", body: { category_id: Number(categoryId) } }),
  patchTransaction: (txId, payload) =>
    apiRequest(`api/transactions/${txId}`, { method: "PATCH", body: payload }),
  bulkUpdateTxCategory: (txIds, categoryId) =>
    apiRequest("api/transactions/bulk-category", {
      method: "POST",
      body: { tx_ids: txIds.map(Number), category_id: Number(categoryId) },
    }),
  txDetail: (txId) => apiRequest(`api/transactions/${txId}`),
  txExportCsvUrl: (params = {}) => {
    const qs = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (k === "limit" || k === "offset") return;
      if (Array.isArray(v)) {
        if (v.length) qs.set(k, v.join(","));
      } else if (v !== null && v !== undefined && v !== "") {
        qs.set(k, String(v));
      }
    });
    return apiUrl(`api/transactions/export.csv?${qs.toString()}`);
  },
  txExportAnonCsvUrl: (params = {}) => {
    const qs = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (k === "limit" || k === "offset" || k === "sort") return;
      if (Array.isArray(v)) {
        if (v.length) qs.set(k, v.join(","));
      } else if (v !== null && v !== undefined && v !== "") {
        qs.set(k, String(v));
      }
    });
    return apiUrl(`api/transactions/export-anonymized.csv?${qs.toString()}`);
  },
  importCategoriesCsv: (file) => uploadFileChunked(file, "categories_csv"),
  txDuplicates: () => apiRequest("api/transactions/duplicates"),
  txDeleteDuplicates: (deleteIds, preservePairs = []) =>
    apiRequest("api/transactions/duplicates/delete", {
      method: "POST",
      body: { delete_ids: deleteIds, preserve_pairs: preservePairs },
    }),
  txDismissDuplicates: (groupKeys) =>
    apiRequest("api/transactions/duplicates/dismiss", {
      method: "POST",
      body: { group_keys: groupKeys },
    }),
  txRestoreDuplicates: () => apiRequest("api/transactions/duplicates/restore", { method: "POST" }),

  categories: () => apiRequest("api/categories"),
  createCategory: (payload) => apiRequest("api/categories", { method: "POST", body: payload }),
  patchCategory: (id, payload) => apiRequest(`api/categories/${id}`, { method: "PATCH", body: payload }),
  mergeCategory: (sourceId, targetCategoryId) =>
    apiRequest(`api/categories/${sourceId}/merge`, {
      method: "POST",
      body: { target_category_id: Number(targetCategoryId) },
    }),
  deleteCategory: (id) => apiRequest(`api/categories/${id}`, { method: "DELETE" }),
  createCategoriesBulk: (categories) => apiRequest("api/categories/bulk", { method: "POST", body: { categories } }),
  cleanupEmptyCategories: () => apiRequest("api/categories/cleanup-empty", { method: "POST" }),
  harmonizeCategoryColors: () => apiRequest("api/categories/harmonize-colors", { method: "POST" }),
  rules: () => apiRequest("api/rules"),
  createRule: (payload) => apiRequest("api/rules", { method: "POST", body: payload }),
  patchRule: (id, payload) => apiRequest(`api/rules/${id}`, { method: "PATCH", body: payload }),
  previewRule: (payload) => apiRequest("api/rules/preview", { method: "POST", body: payload }),
  deleteRule: (id) => apiRequest(`api/rules/${id}`, { method: "DELETE" }),
  applySingleRule: (id, onlyUncategorized = false) =>
    apiRequest(`api/rules/${id}/apply?only_uncategorized=${onlyUncategorized ? "true" : "false"}`, { method: "POST" }),
  applyRules: (onlyUncategorized = true) =>
    apiRequest(`api/rules/apply?only_uncategorized=${onlyUncategorized ? "true" : "false"}`, { method: "POST" }),
  detectAccountTransfers: () => apiRequest("api/rules/detect-account-transfers", { method: "POST" }),
  recomputeTxTypes: () => apiRequest("api/transactions/recompute-types", { method: "POST" }),
  learnRulesFromHistory: () => apiRequest("api/rules/learn-from-history", { method: "POST" }),

  aiStatus: () => apiRequest("api/ai/status"),
  aiModels: () => apiRequest("api/ai/models"),
  aiSaveConfig: (payload) => apiRequest("api/ai/config", { method: "POST", body: payload }),
  aiClearKey: () => apiRequest("api/ai/key", { method: "DELETE" }),
  aiProposeTaxonomy: (period = "") =>
    apiRequest(`api/ai/propose-taxonomy?period=${encodeURIComponent(period)}`, { method: "POST" }),
  aiPreview: ({ maxGroups = 35, scope = "uncategorized", offset = 0, period = "" } = {}) =>
    apiRequest(
      `api/ai/categorize/preview?max_groups=${maxGroups}&scope=${encodeURIComponent(scope)}&offset=${offset}&period=${encodeURIComponent(period)}`,
      { method: "POST" }
    ),
  aiApply: (items) => apiRequest("api/ai/categorize/apply", { method: "POST", body: { items } }),

  recurring: (months = 12) => apiRequest(`api/recurring?months=${months}`),
  recurringPreviewFromTx: (txIds) =>
    apiRequest("api/recurring/from-transactions/preview", {
      method: "POST",
      body: { tx_ids: txIds.map(Number) },
    }),
  recurringCreateFromTx: (payload) =>
    apiRequest("api/recurring/from-transactions", { method: "POST", body: payload }),
  recurringConfirm: (payload) => apiRequest("api/recurring/confirm", { method: "POST", body: payload }),
  recurringIgnore: (payload) => apiRequest("api/recurring/ignore", { method: "POST", body: payload }),
  recurringDelete: (id) => apiRequest(`api/recurring/${id}`, { method: "DELETE" }),
  recurringPatch: (id, payload) => apiRequest(`api/recurring/${id}`, { method: "PATCH", body: payload }),
  recurringArchive: (id, isActive = false) =>
    apiRequest(`api/recurring/${id}/archive?is_active=${isActive ? "true" : "false"}`, { method: "POST" }),
  recurringReset: () => apiRequest("api/recurring/reset", { method: "POST" }),

  ebStatus: () => apiRequest("api/enablebanking/status"),
  ebSaveConfig: (payload) => apiRequest("api/enablebanking/config", { method: "POST", body: payload }),
  ebUploadKey: (file) => {
    const fd = new FormData();
    fd.append("file", file);
    return apiRequest("api/enablebanking/key", { method: "POST", body: fd });
  },
  ebAspsps: (country = "DE", search = "") =>
    apiRequest(`api/enablebanking/aspsps?country=${encodeURIComponent(country)}&search=${encodeURIComponent(search)}`),
  ebStartAuth: (payload) => apiRequest("api/enablebanking/auth/start", { method: "POST", body: payload }),
  ebCompleteAuth: (codeOrUrl) =>
    apiRequest("api/enablebanking/auth/complete", { method: "POST", body: { code_or_url: codeOrUrl } }),
  ebConnections: () => apiRequest("api/enablebanking/connections"),
  ebSync: () => apiRequest("api/enablebanking/sync", { method: "POST" }),

  ingFintsStatus: () => apiRequest("api/ing-fints/status"),
  ingFintsSaveConfig: (payload) => apiRequest("api/ing-fints/config", { method: "POST", body: payload }),
  ingFintsClearPin: () => apiRequest("api/ing-fints/pin", { method: "DELETE" }),
  ingFintsTest: () => apiRequest("api/ing-fints/test", { method: "POST" }),
  ingFintsSync: (daysBack = 90) => apiRequest(`api/ing-fints/sync?days_back=${daysBack}`, { method: "POST" }),
  ingFintsConfirmTan: (tanId, tan = "") =>
    apiRequest("api/ing-fints/confirm-tan", { method: "POST", body: { tan_id: tanId, tan } }),

  portfolio: (accountId = "") =>
    apiRequest(accountId ? `api/investments/portfolio?account_id=${encodeURIComponent(accountId)}` : "api/investments/portfolio"),
  trades: (accountId = "") =>
    apiRequest(accountId ? `api/investments/trades?account_id=${encodeURIComponent(accountId)}` : "api/investments/trades"),
  investmentsHistory: ({ period = "1y", securityId = "", accountId = "" } = {}) => {
    const qs = new URLSearchParams({ period });
    if (securityId) qs.set("security_id", String(securityId));
    if (accountId) qs.set("account_id", String(accountId));
    return apiRequest(`api/investments/history?${qs.toString()}`);
  },
  createTrade: (payload) => apiRequest("api/investments/trades", { method: "POST", body: payload }),
  updateTrade: (id, payload) => apiRequest(`api/investments/trades/${id}`, { method: "PATCH", body: payload }),
  deleteTrade: (id) => apiRequest(`api/investments/trades/${id}`, { method: "DELETE" }),
  refreshPrices: (fullHistory = false) =>
    apiRequest(`api/investments/prices/refresh?full_history=${fullHistory ? "true" : "false"}`, { method: "POST" }),

  importIngDepotCsv: (accountId, file) =>
    uploadFileChunked(file, "ing_depot_csv", { account_id: accountId ? Number(accountId) : null }),
  importIngPdfs: async (accountId, files) => {
    let imported = 0;
    let skipped = 0;
    const routed = [];
    const errors = [];
    for (const f of files) {
      try {
        const target = f.name.toLowerCase().endsWith(".csv") ? "ing_depot_csv" : "ing_pdf";
        const r = await uploadFileChunked(f, target, { account_id: accountId ? Number(accountId) : null });
        imported += r.imported || 0;
        skipped += r.skipped || 0;
        if (r.account_name) routed.push(`${r.account_name} (${r.imported})`);
      } catch (err) {
        errors.push(`${f.name}: ${err.message}`);
      }
    }
    return { imported, skipped, routed, errors };
  },
  importSgCsv: (accountId, file) =>
    uploadFileChunked(file, "sg_csv", { account_id: Number(accountId) }),
  importBankCsv: (accountId, file) =>
    uploadFileChunked(file, "bank_csv", { account_id: Number(accountId) }),
  importFinanzguruXlsx: (file, fallbackAccountId = "", autoCreateAccounts = false) =>
    uploadFileChunked(file, "finanzguru_xlsx", {
      fallback_account_id: fallbackAccountId ? Number(fallbackAccountId) : null,
      auto_create_accounts: Boolean(autoCreateAccounts),
    }),
  enrichFinanzguruXlsx: (file, fallbackAccountId = "") =>
    uploadFileChunked(file, "finanzguru_enrich", {
      fallback_account_id: fallbackAccountId ? Number(fallbackAccountId) : null,
    }),
  importAmazonCsv: (file) => uploadFileChunked(file, "amazon_csv"),
  reconcileAmazon: () => apiRequest("api/amazon/reconcile", { method: "POST" }),
  amazonImapStatus: () => apiRequest("api/amazon/imap/status"),
  amazonImapSaveConfig: (payload) => apiRequest("api/amazon/imap/config", { method: "POST", body: payload }),
  amazonImapClearPassword: () => apiRequest("api/amazon/imap/password", { method: "DELETE" }),
  amazonImapTest: () => apiRequest("api/amazon/imap/test", { method: "POST" }),
  amazonImapSync: (daysBack = 90) =>
    apiRequest(`api/amazon/imap/sync?days_back=${encodeURIComponent(daysBack)}`, { method: "POST" }),

  loans: () => apiRequest("api/loans"),
  createLoan: (payload) => apiRequest("api/loans", { method: "POST", body: payload }),
  patchLoan: (id, payload) => apiRequest(`api/loans/${id}`, { method: "PATCH", body: payload }),
  deleteLoan: (id) => apiRequest(`api/loans/${id}`, { method: "DELETE" }),
  addLoanEvent: (loanId, payload) => apiRequest(`api/loans/${loanId}/events`, { method: "POST", body: payload }),
  deleteLoanEvent: (eventId) => apiRequest(`api/loans/events/${eventId}`, { method: "DELETE" }),
  simulateLoan: (loanId, payload) => apiRequest(`api/loans/${loanId}/simulate`, { method: "POST", body: payload }),
  loanScenarios: (loanId) => apiRequest(`api/loans/${loanId}/scenarios`),
  createLoanScenario: (loanId, payload) => apiRequest(`api/loans/${loanId}/scenarios`, { method: "POST", body: payload }),
  patchLoanScenario: (scenarioId, payload) =>
    apiRequest(`api/loans/scenarios/${scenarioId}`, { method: "PATCH", body: payload }),
  deleteLoanScenario: (scenarioId) => apiRequest(`api/loans/scenarios/${scenarioId}`, { method: "DELETE" }),
  detectLoanTransactions: (loanId) => apiRequest(`api/loans/${loanId}/detect-transactions`),
  applyLoanDetectedEvents: (loanId, events) =>
    apiRequest(`api/loans/${loanId}/apply-detected-events`, { method: "POST", body: { events } }),

  marketRates: () => apiRequest("api/market-rates"),
  refreshMarketRates: () => apiRequest("api/market-rates/refresh", { method: "POST" }),

  realEstate: () => apiRequest("api/real-estate"),
  createRealEstate: (payload) => apiRequest("api/real-estate", { method: "POST", body: payload }),
  updateRealEstate: (id, payload) => apiRequest(`api/real-estate/${id}`, { method: "PATCH", body: payload }),
  deleteRealEstate: (id) => apiRequest(`api/real-estate/${id}`, { method: "DELETE" }),

  syncRuns: () => apiRequest("api/sync-runs"),
  backupDbUrl: () => apiUrl("api/admin/backup.db"),
  seedDemo: () => apiRequest("api/demo/seed", { method: "POST" }),
  clearDemo: () => apiRequest("api/demo/clear", { method: "POST" }),
  resetData: (keepEbConnections = true) =>
    apiRequest("api/admin/reset-data", {
      method: "POST",
      body: { keep_eb_connections: Boolean(keepEbConnections) },
    }),
};
