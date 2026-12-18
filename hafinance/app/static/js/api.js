/**
 * Ingress-safe relative API client.
 * Always resolves paths relative to current page URL so Home Assistant Ingress
 * (/api/hassio_ingress/<token>/) works identically to local dev (http://localhost:8099/).
 */

function apiUrl(path) {
  const clean = path.replace(/^\/+/, "");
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

export const api = {
  dashboard: () => apiRequest("api/dashboard"),
  accounts: () => apiRequest("api/accounts"),
  createAccount: (payload) => apiRequest("api/accounts", { method: "POST", body: payload }),
  deleteAccount: (id) => apiRequest(`api/accounts/${id}`, { method: "DELETE" }),

  transactions: (params = {}) => {
    const qs = new URLSearchParams();
    Object.entries(params).forEach(([k, v]) => {
      if (v !== null && v !== undefined && v !== "") qs.set(k, String(v));
    });
    return apiRequest(`api/transactions?${qs.toString()}`);
  },
  updateTxCategory: (txId, categoryId) =>
    apiRequest(`api/transactions/${txId}`, { method: "PATCH", body: { category_id: Number(categoryId) } }),

  categories: () => apiRequest("api/categories"),
  rules: () => apiRequest("api/rules"),
  createRule: (payload) => apiRequest("api/rules", { method: "POST", body: payload }),
  deleteRule: (id) => apiRequest(`api/rules/${id}`, { method: "DELETE" }),
  applyRules: () => apiRequest("api/rules/apply", { method: "POST" }),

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

  portfolio: () => apiRequest("api/investments/portfolio"),
  trades: () => apiRequest("api/investments/trades"),
  createTrade: (payload) => apiRequest("api/investments/trades", { method: "POST", body: payload }),
  deleteTrade: (id) => apiRequest(`api/investments/trades/${id}`, { method: "DELETE" }),
  refreshPrices: () => apiRequest("api/investments/prices/refresh", { method: "POST" }),

  importIngPdfs: (accountId, files) => {
    const fd = new FormData();
    fd.append("account_id", String(accountId));
    for (const f of files) fd.append("files", f);
    return apiRequest("api/imports/ing-pdf", { method: "POST", body: fd });
  },
  importSgCsv: (accountId, file) => {
    const fd = new FormData();
    fd.append("account_id", String(accountId));
    fd.append("file", file);
    return apiRequest("api/imports/sg-csv", { method: "POST", body: fd });
  },
  importBankCsv: (accountId, file) => {
    const fd = new FormData();
    fd.append("account_id", String(accountId));
    fd.append("file", file);
    return apiRequest("api/imports/bank-csv", { method: "POST", body: fd });
  },
  importFinanzguruXlsx: (file, fallbackAccountId = "") => {
    const fd = new FormData();
    fd.append("file", file);
    if (fallbackAccountId) fd.append("fallback_account_id", String(fallbackAccountId));
    fd.append("auto_create_accounts", "true");
    return apiRequest("api/imports/finanzguru-xlsx", { method: "POST", body: fd });
  },

  loans: () => apiRequest("api/loans"),
  createLoan: (payload) => apiRequest("api/loans", { method: "POST", body: payload }),
  deleteLoan: (id) => apiRequest(`api/loans/${id}`, { method: "DELETE" }),
  addLoanEvent: (loanId, payload) => apiRequest(`api/loans/${loanId}/events`, { method: "POST", body: payload }),
  deleteLoanEvent: (eventId) => apiRequest(`api/loans/events/${eventId}`, { method: "DELETE" }),

  syncRuns: () => apiRequest("api/sync-runs"),
  seedDemo: () => apiRequest("api/demo/seed", { method: "POST" }),
  clearDemo: () => apiRequest("api/demo/clear", { method: "POST" }),
};
