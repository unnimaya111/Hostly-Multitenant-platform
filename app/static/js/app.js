/* Hostly UI interactions (loaded externally under CSP script-src 'self'). */
function activatePortalTab(root, tabName) {
  const tabs = root.querySelectorAll("[data-portal-tab]");
  const panels = root.querySelectorAll("[data-portal-panel]");
  if (!tabs.length || !panels.length) return;
  root.setAttribute("data-active-tab", tabName);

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

function activateRoleTab(root, roleName) {
  const tabs = root.querySelectorAll("[data-role-tab]");
  const panels = root.querySelectorAll("[data-role-panel]");
  if (!tabs.length || !panels.length) return;

  tabs.forEach((tab) => {
    const selected = tab.getAttribute("data-role-tab") === roleName;
    tab.classList.toggle("is-active", selected);
    tab.setAttribute("aria-selected", String(selected));
    tab.setAttribute("tabindex", selected ? "0" : "-1");
  });

  panels.forEach((panel) => {
    const selected = panel.getAttribute("data-role-panel") === roleName;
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

  const pwBtn = event.target.closest("[data-password-toggle]");
  if (pwBtn) {
    const input = document.getElementById(pwBtn.getAttribute("aria-controls") || "");
    if (!input) return;
    const reveal = input.type === "password";
    input.type = reveal ? "text" : "password";
    pwBtn.textContent = reveal ? "Hide" : "Show";
    pwBtn.setAttribute("aria-pressed", String(reveal));
    return;
  }

  const tab = event.target.closest("[data-portal-tab]");
  if (tab) {
    const root = tab.closest("[data-portal-root]");
    if (!root) return;
    activatePortalTab(root, tab.getAttribute("data-portal-tab"));
    return;
  }

  const roleTab = event.target.closest("[data-role-tab]");
  if (roleTab) {
    const root = roleTab.closest("[data-role-root]");
    if (!root) return;
    activateRoleTab(root, roleTab.getAttribute("data-role-tab"));
  }
});

document.addEventListener("keydown", (event) => {
  const tab = event.target.closest("[data-portal-tab], [data-role-tab]");
  if (!tab) return;
  const isRole = tab.hasAttribute("data-role-tab");
  const root = tab.closest(isRole ? "[data-role-root]" : "[data-portal-root]");
  if (!root) return;
  const tabs = Array.from(root.querySelectorAll(isRole ? "[data-role-tab]" : "[data-portal-tab]"));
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
  if (isRole) activateRoleTab(root, tabs[next].getAttribute("data-role-tab"));
  else activatePortalTab(root, tabs[next].getAttribute("data-portal-tab"));
});

document.addEventListener("DOMContentLoaded", () => {
  const root = document.querySelector("[data-portal-root]");
  if (root) {
    const serverTab = root.getAttribute("data-active-tab");
    const queryTab = new URLSearchParams(window.location.search).get("tab");
    const target = serverTab || (["platform", "company", "visitor"].includes(queryTab) ? queryTab : "platform");
    activatePortalTab(root, target);
  }

  const roleRoot = document.querySelector("[data-role-root]");
  if (roleRoot) {
    const serverRole = roleRoot.getAttribute("data-active-role");
    activateRoleTab(roleRoot, serverRole === "receptionist" ? "receptionist" : "company_admin");
  }

  document.querySelectorAll("[data-dept-group]").forEach((group) => {
    const summary = group.querySelector("[data-dept-summary]");
    if (!summary) return;
    const updateSummary = () => {
      const chosen = Array.from(group.querySelectorAll('input[type="checkbox"]:checked')).map((el) => el.value);
      summary.textContent = chosen.length
        ? `Selected (${chosen.length}): ${chosen.join(", ")}`
        : "No departments selected yet.";
    };
    group.addEventListener("change", updateSummary);
    updateSummary();
  });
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
