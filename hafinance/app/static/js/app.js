import { api } from "./api.js";
import { TAB_META, esc, registerNavigation, state, toast } from "./shared.js";
import { renderDashboard } from "./views/dashboard.js";
import { renderTransactions } from "./views/transactions.js";
import { renderAnalytics } from "./views/analytics.js";
import { renderRecurring } from "./views/recurring.js";
import { renderInvestments } from "./views/investments.js";
import { renderLoans } from "./views/loans.js";
import { renderSync } from "./views/sync.js";

async function renderCurrentTab() {
  const [title, subtitle] = TAB_META[state.tab] || ["HAFinance", ""];
  document.getElementById("page-title").textContent = title;
  document.getElementById("page-subtitle").textContent = subtitle;
  document.querySelectorAll("[data-tab]").forEach((el) => {
    el.classList.toggle("active", el.dataset.tab === state.tab);
  });

  try {
    if (state.tab === "dashboard") await renderDashboard();
    else if (state.tab === "transactions") await renderTransactions();
    else if (state.tab === "analytics") await renderAnalytics();
    else if (state.tab === "recurring") await renderRecurring();
    else if (state.tab === "investments") await renderInvestments();
    else if (state.tab === "loans") await renderLoans();
    else if (state.tab === "sync") await renderSync();
  } catch (err) {
    document.getElementById("view-root").innerHTML = `<div class="card negative">Erreur : ${esc(err.message)}</div>`;
    toast(err.message, "error");
  }
}

function switchTab(tab) {
  state.tab = tab;
  renderCurrentTab();
}

registerNavigation({ switchTab, renderCurrentTab });

function init() {
  if (localStorage.getItem("hf_theme") === "light") document.body.classList.add("light");

  document.querySelectorAll("[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("btn-theme-toggle")?.addEventListener("click", () => {
    document.body.classList.toggle("light");
    localStorage.setItem("hf_theme", document.body.classList.contains("light") ? "light" : "dark");
    renderCurrentTab();
  });

  document.getElementById("btn-quick-sync")?.addEventListener("click", async () => {
    try {
      const res = await api.ebSync();
      toast(res.message, res.status === "error" ? "error" : "success");
      renderCurrentTab();
    } catch (err) {
      toast(err.message, "error");
    }
  });

  renderCurrentTab();
}

init();
