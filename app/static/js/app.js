/* Hostly UI interactions (loaded externally under CSP script-src 'self'). */
function activatePortalTab(root, tabName) {
  const tabs = root.querySelectorAll("[data-portal-tab]");
  const panels = root.querySelectorAll("[data-portal-panel]");
  if (!tabs.length || !panels.length) return;

  tabs.forEach((tab) => {
    const selected = tab.getAttribute("data-portal-tab") === tabName;
    tab.classList.toggle("is-active", selected);
    tab.setAttribute("aria-selected", String(selected));
    tab.setAttribute("tabindex", selected ? "0" : "-1");
  });

  panels.forEach((panel) => {
    const selected = panel.getAttribute("data-portal-panel") === tabName;
    panel.hidden = !selected;
  });
}

document.addEventListener("click", (event) => {
  const toggle = event.target.closest(".menu");
  if (toggle) {
    const container = toggle.closest(".site-header, .shell");
    if (!container) return;
    const isOpen = container.classList.toggle("open");
    toggle.setAttribute("aria-expanded", String(isOpen));
    return;
  }

  const tab = event.target.closest("[data-portal-tab]");
  if (tab) {
    const root = tab.closest("[data-portal-root]");
    if (!root) return;
    activatePortalTab(root, tab.getAttribute("data-portal-tab"));
  }
});

document.addEventListener("keydown", (event) => {
  const tab = event.target.closest("[data-portal-tab]");
  if (!tab) return;
  const root = tab.closest("[data-portal-root]");
  if (!root) return;
  const tabs = Array.from(root.querySelectorAll("[data-portal-tab]"));
  const index = tabs.indexOf(tab);
  if (index === -1) return;

  let next = -1;
  if (event.key === "ArrowRight") next = (index + 1) % tabs.length;
  else if (event.key === "ArrowLeft") next = (index - 1 + tabs.length) % tabs.length;
  else if (event.key === "Home") next = 0;
  else if (event.key === "End") next = tabs.length - 1;
  if (next === -1) return;

  event.preventDefault();
  tabs[next].focus();
  activatePortalTab(root, tabs[next].getAttribute("data-portal-tab"));
});

document.addEventListener("DOMContentLoaded", () => {
  const root = document.querySelector("[data-portal-root]");
  if (!root) return;
  const serverTab = root.getAttribute("data-active-tab");
  const queryTab = new URLSearchParams(window.location.search).get("tab");
  const target = serverTab || (["platform", "company", "visitor"].includes(queryTab) ? queryTab : "platform");
  activatePortalTab(root, target);
});

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement)) return;
  const confirmMsg = form.getAttribute("data-confirm");
  if (confirmMsg && !window.confirm(confirmMsg)) {
    event.preventDefault();
    return;
  }
  if ((form.method || "get").toLowerCase() !== "post") return;
  window.setTimeout(() => {
    form.querySelectorAll('button[type="submit"], input[type="submit"]').forEach((btn) => {
      btn.disabled = true;
    });
  }, 0);
});

window.addEventListener("pageshow", (event) => {
  if (!event.persisted) return;
  document.querySelectorAll('form button[type="submit"][disabled]').forEach((btn) => {
    btn.disabled = false;
  });
});
