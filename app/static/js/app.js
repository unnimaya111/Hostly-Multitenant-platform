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
    pwBtn.setAttribute("aria-label", reveal ? "Hide password" : "Show password");
    return;
  }

  const tab = event.target.closest("[data-portal-tab]");
  if (tab) {
    const root = tab.closest("[data-portal-root]");
    if (!root) return;
    activatePortalTab(root, tab.getAttribute("data-portal-tab"));
    return;
  }

  const companySubTab = event.target.closest("[data-company-sub-tab]");
  if (companySubTab) {
    const subRoot = companySubTab.closest("[data-company-sub-root]");
    if (!subRoot) return;
    const picked = companySubTab.getAttribute("data-company-sub-tab");
    subRoot.querySelectorAll("[data-company-sub-tab]").forEach((btn) => {
      const active = btn.getAttribute("data-company-sub-tab") === picked;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    subRoot.querySelectorAll("[data-company-sub-panel]").forEach((panel) => {
      panel.hidden = panel.getAttribute("data-company-sub-panel") !== picked;
    });
    return;
  }

  const roleTab = event.target.closest("[data-role-tab]");
  if (roleTab) {
    const root = roleTab.closest("[data-role-root]");
    if (!root) return;
    activateRoleTab(root, roleTab.getAttribute("data-role-tab"));
    return;
  }

  const openDetails = event.target.closest("[data-open-details]");
  if (openDetails) {
    const targetId = openDetails.getAttribute("data-open-details") || "";
    const detailsEl = document.getElementById(targetId);
    if (detailsEl && detailsEl.tagName === "DETAILS") {
      detailsEl.open = true;
    }
  }

  const bellBtn = document.getElementById("notif-bell-btn");
  const bellPanel = document.getElementById("notif-bell-panel");
  if (bellBtn && bellPanel) {
    if (event.target.closest("#notif-bell-btn")) {
      const opening = bellPanel.hidden;
      bellPanel.hidden = !opening;
      bellBtn.setAttribute("aria-expanded", String(opening));
      return;
    }
    if (!bellPanel.hidden && !event.target.closest("#notif-bell-panel")) {
      bellPanel.hidden = true;
      bellBtn.setAttribute("aria-expanded", "false");
    }
  }
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    const bellBtn = document.getElementById("notif-bell-btn");
    const bellPanel = document.getElementById("notif-bell-panel");
    if (bellBtn && bellPanel && !bellPanel.hidden) {
      bellPanel.hidden = true;
      bellBtn.setAttribute("aria-expanded", "false");
      bellBtn.focus();
      return;
    }
  }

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
  const detectedBrowserTz = (() => {
    try {
      return (Intl.DateTimeFormat().resolvedOptions().timeZone || "").trim();
    } catch (_err) {
      return "";
    }
  })();
  if (detectedBrowserTz) {
    document.querySelectorAll("[data-browser-tz]").forEach((hiddenInput) => {
      if (!hiddenInput.value) hiddenInput.value = detectedBrowserTz;
    });
  }

  document.querySelectorAll("[data-use-device-tz]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.getAttribute("data-use-device-tz") || "";
      const selectEl = document.getElementById(targetId);
      const statusEl = btn.parentElement ? btn.parentElement.querySelector("[data-device-tz-status]") : null;
      if (!selectEl) return;
      if (!detectedBrowserTz) {
        if (statusEl) statusEl.textContent = "Could not detect device time zone in this browser.";
        return;
      }
      let matched = Array.from(selectEl.options).find((o) => o.value === detectedBrowserTz);
      if (!matched) {
        matched = document.createElement("option");
        matched.value = detectedBrowserTz;
        matched.textContent = `${detectedBrowserTz} (Device time zone)`;
        selectEl.prepend(matched);
      }
      selectEl.value = detectedBrowserTz;
      if (statusEl) statusEl.textContent = `Selected device time zone: ${detectedBrowserTz}`;
    });
  });

  document.querySelectorAll("[data-history-nav]").forEach((navWrap) => {
    const backBtn = navWrap.querySelector("[data-nav-back]");
    const fwdBtn = navWrap.querySelector("[data-nav-forward]");
    if (!backBtn || !fwdBtn) return;

    const navApi = window.navigation;
    const hasNavApi = Boolean(navApi && typeof navApi.canGoBack === "boolean");
    const syncNavButtons = () => {
      if (hasNavApi) {
        backBtn.disabled = !navApi.canGoBack;
        fwdBtn.disabled = !navApi.canGoForward;
      }
      if (navWrap.getAttribute("data-hide-on-first") === "true") {
        const atFirst = hasNavApi ? !navApi.canGoBack && !navApi.canGoForward : window.history.length <= 1;
        navWrap.hidden = atFirst;
      }
    };
    backBtn.addEventListener("click", () => window.history.back());
    fwdBtn.addEventListener("click", () => window.history.forward());
    if (hasNavApi && typeof navApi.addEventListener === "function") {
      navApi.addEventListener("currententrychange", syncNavButtons);
    }
    syncNavButtons();
  });

  document.querySelectorAll("[data-select-filter]").forEach((searchInput) => {
    const targetId = searchInput.getAttribute("data-select-filter") || "";
    const selectEl = document.getElementById(targetId);
    if (!selectEl) return;
    const allOptions = Array.from(selectEl.options).map((opt) => ({
      value: opt.value,
      label: opt.textContent || "",
    }));
    searchInput.addEventListener("input", () => {
      const q = searchInput.value.trim().toLowerCase();
      const currentVal = selectEl.value;
      const matches = q
        ? allOptions.filter(
            (o) =>
              o.label.toLowerCase().includes(q) ||
              o.value.toLowerCase().includes(q) ||
              o.value === currentVal
          )
        : allOptions;
      selectEl.innerHTML = "";
      matches.forEach((o) => {
        const opt = document.createElement("option");
        opt.value = o.value;
        opt.textContent = o.label;
        if (o.value === currentVal) opt.selected = true;
        selectEl.appendChild(opt);
      });
    });
  });

  document.querySelectorAll("[data-location-form]").forEach((section) => {
    const url = section.getAttribute("data-locations-url") || "";
    const countrySelect = section.querySelector('select[name="country"]');
    const stateSelect = section.querySelector('select[name="state_region"]');
    const citySelect = section.querySelector('select[name="city"]');
    const errorBox = section.querySelector("[data-location-error]");
    if (!url || !countrySelect || !stateSelect || !citySelect) return;

    const showLocationError = (msg) => {
      if (!errorBox) return;
      if (msg) {
        errorBox.textContent = msg;
        errorBox.classList.remove("is-hidden");
      } else {
        errorBox.textContent = "";
        errorBox.classList.add("is-hidden");
      }
    };

    const setOptions = (selectEl, placeholder, items, selectedVal) => {
      selectEl.innerHTML = "";
      const firstOpt = document.createElement("option");
      firstOpt.value = "";
      firstOpt.textContent = placeholder;
      selectEl.appendChild(firstOpt);
      items.forEach((name) => {
        const opt = document.createElement("option");
        opt.value = name;
        opt.textContent = name;
        if (selectedVal && name === selectedVal) opt.selected = true;
        selectEl.appendChild(opt);
      });
    };

    countrySelect.addEventListener("change", async () => {
      const country = (countrySelect.value || "").trim();
      showLocationError("");
      setOptions(stateSelect, country ? "Loading states…" : "Choose country first…", [], "");
      setOptions(citySelect, "Choose state first…", [], "");
      if (!country) {
        setOptions(stateSelect, "Choose country first…", [], "");
        return;
      }
      try {
        const params = new URLSearchParams({ country });
        const res = await fetch(`${url}?${params.toString()}`, {
          headers: { Accept: "application/json" },
        });
        const data = await res.json().catch(() => null);
        if (!res.ok || !data || !Array.isArray(data.states)) {
          setOptions(stateSelect, "Unable to load states", [], "");
          showLocationError((data && data.error) || "Unable to load states for that country.");
          return;
        }
        setOptions(stateSelect, "Choose state or region…", data.states, "");
      } catch (_err) {
        setOptions(stateSelect, "Unable to load states", [], "");
        showLocationError("Connection error while loading states for the selected country.");
      }
    });

    stateSelect.addEventListener("change", async () => {
      const country = (countrySelect.value || "").trim();
      const state = (stateSelect.value || "").trim();
      showLocationError("");
      setOptions(citySelect, state ? "Loading cities…" : "Choose state first…", [], "");
      if (!country || !state) {
        setOptions(citySelect, "Choose state first…", [], "");
        return;
      }
      try {
        const params = new URLSearchParams({ country, state });
        const res = await fetch(`${url}?${params.toString()}`, {
          headers: { Accept: "application/json" },
        });
        const data = await res.json().catch(() => null);
        if (!res.ok || !data || !Array.isArray(data.cities)) {
          setOptions(citySelect, "Unable to load cities", [], "");
          showLocationError((data && data.error) || "Unable to load cities for that state.");
          return;
        }
        setOptions(citySelect, "Choose city…", data.cities, "");
      } catch (_err) {
        setOptions(citySelect, "Unable to load cities", [], "");
        showLocationError("Connection error while loading cities for the selected state.");
      }
    });
  });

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

  document.querySelectorAll("[data-company-suggest]").forEach((wrap) => {
    const input = wrap.querySelector("input");
    const list = wrap.querySelector(".suggest-list");
    const url = wrap.getAttribute("data-suggest-url");
    if (!input || !list || !url) return;

    let items = [];
    let activeIdx = -1;
    let timerId = null;
    let controller = null;

    const closeList = () => {
      items = [];
      activeIdx = -1;
      list.innerHTML = "";
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.setAttribute("aria-activedescendant", "");
    };

    const pickItem = (idx) => {
      const picked = items[idx];
      if (!picked) return;
      input.value = picked.code;
      closeList();
      input.focus();
    };

    const renderList = () => {
      list.innerHTML = "";
      if (!items.length) {
        closeList();
        return;
      }
      items.forEach((item, idx) => {
        const li = document.createElement("li");
        li.id = `company-suggest-opt-${idx}`;
        li.className = `suggest-option${idx === activeIdx ? " is-active" : ""}`;
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", String(idx === activeIdx));

        const codeSpan = document.createElement("span");
        codeSpan.className = "suggest-code";
        codeSpan.textContent = item.code;

        const nameSpan = document.createElement("span");
        nameSpan.className = "suggest-name";
        nameSpan.textContent = item.name;

        li.append(codeSpan, nameSpan);
        li.addEventListener("mousedown", (e) => {
          e.preventDefault();
          pickItem(idx);
        });
        list.appendChild(li);
      });
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      input.setAttribute(
        "aria-activedescendant",
        activeIdx >= 0 ? `company-suggest-opt-${activeIdx}` : ""
      );
    };

    const fetchSuggestions = async (query) => {
      if (controller) controller.abort();
      controller = new AbortController();
      try {
        const res = await fetch(`${url}?q=${encodeURIComponent(query)}`, {
          signal: controller.signal,
          headers: { Accept: "application/json" },
        });
        if (!res.ok) return closeList();
        const data = await res.json();
        items = Array.isArray(data.companies) ? data.companies : [];
        activeIdx = -1;
        renderList();
      } catch (err) {
        if (err && err.name !== "AbortError") closeList();
      }
    };

    input.addEventListener("input", () => {
      const q = input.value.trim().toLowerCase();
      window.clearTimeout(timerId);
      if (q.length < 2 || !/^[a-z0-9-]+$/.test(q)) {
        closeList();
        return;
      }
      timerId = window.setTimeout(() => fetchSuggestions(q), 180);
    });

    input.addEventListener("keydown", (event) => {
      if (list.hidden || !items.length) return;
      if (event.key === "ArrowDown") {
        event.preventDefault();
        activeIdx = (activeIdx + 1) % items.length;
        renderList();
      } else if (event.key === "ArrowUp") {
        event.preventDefault();
        activeIdx = activeIdx <= 0 ? items.length - 1 : activeIdx - 1;
        renderList();
      } else if (event.key === "Enter" && activeIdx >= 0) {
        event.preventDefault();
        pickItem(activeIdx);
      } else if (event.key === "Escape") {
        event.preventDefault();
        closeList();
      }
    });

    document.addEventListener("click", (event) => {
      if (!wrap.contains(event.target)) closeList();
    });
  });

  document.querySelectorAll("[data-staffing-editor]").forEach((editor) => {
    const container = editor.querySelector("[data-staffing-rows]");
    const hint = editor.querySelector("[data-staffing-hint]");
    const customBox = editor.querySelector("[data-custom-dept-box]");
    const customInput = editor.querySelector("[data-custom-dept-input]");
    const customAddBtn = editor.querySelector("[data-custom-dept-add]");
    const customList = editor.querySelector("[data-custom-dept-list]");
    const customError = editor.querySelector("[data-custom-dept-error]");
    if (!container) return;

    const clampCount = (val) => {
      const parsed = Number.parseInt(val, 10);
      if (Number.isNaN(parsed) || parsed < 0) return 0;
      return Math.min(10000, parsed);
    };

    const normalizeDeptName = (raw) => String(raw || "").trim().replace(/\s+/g, " ");

    const showCustomError = (msg) => {
      if (!customError) return;
      if (msg) {
        customError.textContent = msg;
        customError.classList.remove("is-hidden");
        if (customInput) customInput.setAttribute("aria-invalid", "true");
      } else {
        customError.textContent = "";
        customError.classList.add("is-hidden");
        if (customInput) customInput.removeAttribute("aria-invalid");
      }
    };

    const customKeysSet = () => {
      const set = new Set();
      if (!customList) return set;
      customList.querySelectorAll("[data-custom-dept-value]").forEach((hidden) => {
        const key = normalizeDeptName(hidden.value).toLowerCase();
        if (key) set.add(key);
      });
      return set;
    };

    const predefinedKeysSet = () => {
      const set = new Set();
      container.querySelectorAll("[data-staffing-dept]").forEach((sel) => {
        const key = normalizeDeptName(sel.value).toLowerCase();
        if (key) set.add(key);
      });
      return set;
    };

    const syncCustomIndices = () => {
      if (!customList) return;
      customList.querySelectorAll("[data-custom-dept-item]").forEach((chip, idx) => {
        const rm = chip.querySelector("[data-custom-dept-remove]");
        if (rm) rm.value = `remove_custom:${idx}`;
      });
    };

    const addCustomDepartment = () => {
      if (!customInput || !customList) return;
      const cleaned = normalizeDeptName(customInput.value);
      if (!cleaned) {
        showCustomError("Enter a department name.");
        customInput.focus();
        return;
      }
      if (cleaned.length > 100) {
        showCustomError("Department name must be at most 100 characters.");
        customInput.focus();
        return;
      }
      if (cleaned.includes(",")) {
        showCustomError("Enter one department per entry (commas are not allowed).");
        customInput.focus();
        return;
      }
      const key = cleaned.toLowerCase();
      if (predefinedKeysSet().has(key) || customKeysSet().has(key)) {
        showCustomError(`Department '${cleaned}' has already been added.`);
        customInput.focus();
        return;
      }

      const chip = document.createElement("span");
      chip.className = "custom-dept-chip";
      chip.setAttribute("data-custom-dept-item", "");

      const hidden = document.createElement("input");
      hidden.type = "hidden";
      hidden.name = "custom_departments";
      hidden.value = cleaned;
      hidden.setAttribute("data-custom-dept-value", "");

      const lbl = document.createElement("span");
      lbl.textContent = cleaned;

      const rmBtn = document.createElement("button");
      rmBtn.type = "button";
      rmBtn.className = "custom-dept-remove";
      rmBtn.setAttribute("data-custom-dept-remove", "");
      rmBtn.setAttribute("aria-label", `Remove custom department ${cleaned}`);
      rmBtn.textContent = "×";

      chip.append(hidden, lbl, rmBtn);
      customList.appendChild(chip);
      syncCustomIndices();
      customInput.value = "";
      showCustomError("");
      customInput.focus();
    };

    const syncEditor = () => {
      const rows = Array.from(container.querySelectorAll("[data-staffing-row]"));
      const counts = new Map();
      const customKeys = customKeysSet();
      rows.forEach((row) => {
        const sel = row.querySelector("[data-staffing-dept]");
        const val = (sel ? sel.value : "").trim().toLowerCase();
        if (val) counts.set(val, (counts.get(val) || 0) + 1);
      });

      let hasDuplicate = false;
      rows.forEach((row, idx) => {
        const sel = row.querySelector("[data-staffing-dept]");
        const label = row.querySelector("label");
        const removeBtn = row.querySelector("[data-staffing-remove]");
        const actions = row.querySelector(".staffing-row-actions");
        if (sel) {
          const newId = `staff-dept-${idx}`;
          sel.id = newId;
          if (label) label.setAttribute("for", newId);
          const key = sel.value.trim().toLowerCase();
          const dup = Boolean(key && (counts.get(key) > 1 || customKeys.has(key)));
          sel.setAttribute("aria-invalid", dup ? "true" : "false");
          if (dup) hasDuplicate = true;
        }
        if (removeBtn) {
          removeBtn.value = `remove:${idx}`;
          removeBtn.disabled = rows.length <= 1;
        }
        const existingAdd = row.querySelector("[data-staffing-add]");
        if (idx === rows.length - 1) {
          if (!existingAdd && actions) {
            const addBtn = document.createElement("button");
            addBtn.className = "btn btn-quiet btn-sm staffing-add";
            addBtn.type = "submit";
            addBtn.name = "staff_action";
            addBtn.value = "add";
            addBtn.formNoValidate = true;
            addBtn.setAttribute("data-staffing-add", "");
            addBtn.setAttribute("aria-label", "Add department row");
            addBtn.textContent = "+";
            actions.appendChild(addBtn);
          }
        } else if (existingAdd) {
          existingAdd.remove();
        }
      });

      if (hint) {
        if (hasDuplicate) {
          hint.textContent = "Select each department only once.";
          hint.classList.remove("is-hidden");
        } else {
          hint.textContent = "";
          hint.classList.add("is-hidden");
        }
      }
    };

    if (customBox && customInput) {
      customInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          addCustomDepartment();
          syncEditor();
        }
      });
    }

    editor.addEventListener("click", (event) => {
      if (customAddBtn && event.target.closest("[data-custom-dept-add]")) {
        event.preventDefault();
        addCustomDepartment();
        syncEditor();
        return;
      }

      const customRemoveBtn = event.target.closest("[data-custom-dept-remove]");
      if (customRemoveBtn) {
        event.preventDefault();
        const chip = customRemoveBtn.closest("[data-custom-dept-item]");
        if (chip) chip.remove();
        syncCustomIndices();
        showCustomError("");
        syncEditor();
        return;
      }

      const stepBtn = event.target.closest("[data-step]");
      if (stepBtn) {
        const row = stepBtn.closest("[data-staffing-row]");
        const input = row ? row.querySelector("[data-staffing-count]") : null;
        if (!input) return;
        const delta = Number.parseInt(stepBtn.getAttribute("data-step") || "0", 10);
        input.value = String(clampCount(Number(input.value || 0) + delta));
        return;
      }

      const addBtn = event.target.closest("[data-staffing-add]");
      if (addBtn) {
        event.preventDefault();
        const rows = container.querySelectorAll("[data-staffing-row]");
        const template = rows[rows.length - 1];
        if (!template) return;
        const clone = template.cloneNode(true);
        const sel = clone.querySelector("[data-staffing-dept]");
        const cnt = clone.querySelector("[data-staffing-count]");
        if (sel) sel.selectedIndex = 0;
        if (cnt) cnt.value = "0";
        container.appendChild(clone);
        syncEditor();
        if (sel) sel.focus();
        return;
      }

      const remBtn = event.target.closest("[data-staffing-remove]");
      if (remBtn) {
        event.preventDefault();
        const rows = container.querySelectorAll("[data-staffing-row]");
        if (rows.length <= 1) return;
        const row = remBtn.closest("[data-staffing-row]");
        if (row) row.remove();
        syncEditor();
      }
    });

    editor.addEventListener("change", (event) => {
      if (event.target.matches("[data-staffing-count]")) {
        event.target.value = String(clampCount(event.target.value));
      }
      if (event.target.matches("[data-staffing-dept]")) {
        showCustomError("");
        syncEditor();
      }
    });
  });

  const tints = ["pastel-mint", "pastel-sand", "pastel-peach", "pastel-lavender"];
  document.querySelectorAll("[data-company-directory]").forEach((rootEl) => {
    const form = rootEl.querySelector("[data-company-search-form]");
    const input = rootEl.querySelector("[data-company-search-input]");
    const clearBtn = rootEl.querySelector("[data-company-clear]");
    const resultsBox = rootEl.querySelector("[data-company-results]");
    const searchUrl = rootEl.getAttribute("data-search-url");
    const headingTag = rootEl.getAttribute("data-heading-tag") === "h2" ? "h2" : "h3";
    if (!form || !input || !resultsBox || !searchUrl) return;

    const fullDirLink = resultsBox.querySelector('.find-directory-head a');
    let timerId = null;
    let controller = null;

    const syncClearVisibility = () => {
      if (!clearBtn) return;
      clearBtn.classList.toggle("is-hidden", input.value.trim().length === 0);
    };

    const buildCard = (item, index) => {
      const link = document.createElement("a");
      link.className = `panel ${tints[index % tints.length]} company-card-link`;
      link.href = item.url;

      const head = document.createElement("div");
      head.className = "company-card-head";

      if (item.logo_url) {
        const img = document.createElement("img");
        img.className = "company-logo-thumb";
        img.src = item.logo_url;
        img.width = 44;
        img.height = 44;
        img.alt = "";
        head.appendChild(img);
      } else {
        const mono = document.createElement("span");
        mono.className = "company-monogram";
        mono.setAttribute("aria-hidden", "true");
        mono.textContent = item.initials || "";
        head.appendChild(mono);
      }

      const textWrap = document.createElement("div");
      textWrap.className = "company-card-head-text";
      const title = document.createElement(headingTag);
      title.className = "card-title";
      title.textContent = item.name || "";
      textWrap.appendChild(title);
      if (item.legal_name) {
        const sub = document.createElement("p");
        sub.className = "muted";
        sub.textContent = item.legal_name;
        textWrap.appendChild(sub);
      }
      head.appendChild(textWrap);

      const chip = document.createElement("span");
      chip.className = "chip chip-approved";
      chip.textContent = item.status_label || "Active";
      head.appendChild(chip);
      link.appendChild(head);

      const metaRow = document.createElement("div");
      metaRow.className = "company-card-meta-row";
      const loc = document.createElement("span");
      loc.className = "company-card-location";
      loc.textContent = item.location || "Public company workspace";
      const cta = document.createElement("span");
      cta.className = "company-card-cta";
      cta.textContent = "Open company page";
      metaRow.append(loc, cta);
      link.appendChild(metaRow);

      return link;
    };

    const renderDirectory = (companies, query) => {
      const headRow = document.createElement("div");
      headRow.className = "find-directory-head";
      const statusP = document.createElement("p");
      statusP.className = "muted";
      statusP.setAttribute("data-company-status", "");
      if (companies.length) {
        const plural = companies.length === 1 ? "y" : "ies";
        statusP.textContent = query
          ? `Showing ${companies.length} matching active compan${plural}.`
          : `Showing ${companies.length} active compan${plural}.`;
      } else {
        statusP.textContent = query
          ? "No matching active companies found."
          : "No active companies are listed yet.";
      }
      headRow.appendChild(statusP);
      if (fullDirLink) headRow.appendChild(fullDirLink.cloneNode(true));

      resultsBox.innerHTML = "";
      resultsBox.appendChild(headRow);

      if (companies.length) {
        const grid = document.createElement("div");
        grid.className = "g company-cards-grid";
        grid.setAttribute("data-company-grid", "");
        companies.forEach((item, idx) => grid.appendChild(buildCard(item, idx)));
        resultsBox.appendChild(grid);
      } else {
        const emptyPanel = document.createElement("div");
        emptyPanel.className = "panel panel-glass";
        const emptyDiv = document.createElement("div");
        emptyDiv.className = "empty";
        const arch = document.createElement("div");
        arch.className = "arch";
        arch.setAttribute("aria-hidden", "true");
        const h3 = document.createElement("h3");
        h3.textContent = query ? "No company found" : "No approved companies yet";
        const p = document.createElement("p");
        p.textContent = query
          ? "Check the spelling or clear the search to view all active companies."
          : "Approved active companies will appear here automatically.";
        emptyDiv.append(arch, h3, p);
        emptyPanel.appendChild(emptyDiv);
        resultsBox.appendChild(emptyPanel);
      }
    };

    const runSearch = async (rawQuery) => {
      if (controller) controller.abort();
      controller = new AbortController();
      const q = (rawQuery || "").trim();
      try {
        const res = await fetch(`${searchUrl}?q=${encodeURIComponent(q)}`, {
          signal: controller.signal,
          headers: { Accept: "application/json" },
        });
        if (!res.ok) return;
        const data = await res.json();
        const items = Array.isArray(data.companies) ? data.companies : [];
        renderDirectory(items, data.query || q);
      } catch (err) {
        // Ignore aborts; leave current cards visible on transient error
      }
    };

    input.addEventListener("input", () => {
      syncClearVisibility();
      window.clearTimeout(timerId);
      timerId = window.setTimeout(() => runSearch(input.value), 160);
    });

    input.addEventListener("search", () => {
      syncClearVisibility();
      window.clearTimeout(timerId);
      runSearch(input.value);
    });

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      window.clearTimeout(timerId);
      syncClearVisibility();
      runSearch(input.value);
    });

    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        input.value = "";
        syncClearVisibility();
        runSearch("");
        input.focus();
      });
    }

    syncClearVisibility();
  });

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

  document.querySelectorAll("[data-tabs-root]").forEach((tabsRoot) => {
    const tabs = Array.from(tabsRoot.querySelectorAll("[data-vtab]"));
    const panels = Array.from(tabsRoot.querySelectorAll("[data-vpanel]"));
    if (!tabs.length || !panels.length) return;
    const selectTab = (name) => {
      tabs.forEach((btn) => {
        const on = btn.getAttribute("data-vtab") === name;
        btn.classList.toggle("is-active", on);
        btn.setAttribute("aria-selected", String(on));
        btn.setAttribute("tabindex", on ? "0" : "-1");
      });
      panels.forEach((panel) => {
        panel.hidden = panel.getAttribute("data-vpanel") !== name;
      });
    };
    tabsRoot.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-vtab]");
      if (!btn) return;
      selectTab(btn.getAttribute("data-vtab"));
    });
    tabsRoot.addEventListener("keydown", (event) => {
      const btn = event.target.closest("[data-vtab]");
      if (!btn) return;
      const idx = tabs.indexOf(btn);
      let next = -1;
      if (event.key === "ArrowRight") next = (idx + 1) % tabs.length;
      else if (event.key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = tabs.length - 1;
      if (next === -1) return;
      event.preventDefault();
      tabs[next].focus();
      selectTab(tabs[next].getAttribute("data-vtab"));
    });
  });

  document.querySelectorAll("[data-booking-form]").forEach((form) => {
    const slotsUrl = form.getAttribute("data-slots-url");
    const deptSelect = form.querySelector('select[name="department_id"]');
    const dateInput = form.querySelector('input[name="scheduled_date"]');
    const slotSelect = form.querySelector('select[name="slot_time"]');
    const slotChipsWrap = form.querySelector("[data-slot-chips]");
    const statusBox = form.querySelector("[data-slot-status]");
    const closedBanner = form.querySelector("[data-closed-banner]");
    const closedText = form.querySelector("[data-closed-text]");
    const noSlotsBox = form.querySelector("[data-no-slots-suggestion]");
    const checkRow = form.querySelector("[data-slots-check-row]");
    const slotWrap = form.querySelector("[data-slot-field-wrap]");
    const excludeInput = form.querySelector('input[name="exclude_id"]');
    const nextBtn = form.querySelector("[data-step-next]");
    const submitBtn = form.querySelector('[data-step-submit], button[type="submit"][value="submit"]');
    const tzShort = form.getAttribute("data-tz-short") || "";
    if (!slotsUrl || !deptSelect || !dateInput || (!slotSelect && !slotChipsWrap)) return;

    let controller = null;
    let wizardStep = 0;
    let dateClosed = Boolean(closedBanner && !closedBanner.hidden);
    const panels = Array.from(form.querySelectorAll("[data-step-panel]"));
    const totalSteps = panels.length;
    const hasWizard =
      form.hasAttribute("data-booking-wizard") &&
      form.getAttribute("data-has-errors") !== "true" &&
      totalSteps >= 3 &&
      Boolean(nextBtn);

    const getSelectedSlotValue = () => {
      if (slotChipsWrap) {
        const checked = slotChipsWrap.querySelector('input[name="slot_time"]:checked');
        return checked ? checked.value : "";
      }
      return slotSelect ? (slotSelect.value || "") : "";
    };

    const getSelectedSlotLabel = () => {
      if (slotChipsWrap) {
        const checked = slotChipsWrap.querySelector('input[name="slot_time"]:checked');
        const label = checked ? checked.closest(".slot-chip") : null;
        return label ? label.textContent.trim() : "";
      }
      if (slotSelect) {
        const sOpt = slotSelect.options[slotSelect.selectedIndex];
        return sOpt && sOpt.value ? sOpt.textContent : "";
      }
      return "";
    };

    const syncChipStates = () => {
      if (!slotChipsWrap) return;
      slotChipsWrap.querySelectorAll(".slot-chip").forEach((chip) => {
        const radio = chip.querySelector('input[name="slot_time"]');
        chip.classList.toggle("is-selected", Boolean(radio && radio.checked));
      });
    };

    const syncClosedControls = (isClosed) => {
      dateClosed = Boolean(isClosed);
      if (submitBtn) submitBtn.disabled = dateClosed;
      if (nextBtn) {
        let blockNext = false;
        if (hasWizard) {
          if (dateClosed && wizardStep === 1) blockNext = true;
          else if (wizardStep === 2 && totalSteps === 5 && (dateClosed || !getSelectedSlotValue())) blockNext = true;
        } else {
          blockNext = dateClosed;
        }
        nextBtn.disabled = blockNext;
      }
    };

    const updateNextDateWidgets = (container, nextDate, nextLabel) => {
      if (!container) return;
      let row = container.querySelector(".next-open-row");
      if (!nextDate || !nextLabel) {
        if (row) row.hidden = true;
        return;
      }
      if (!row) {
        row = document.createElement("div");
        row.className = "next-open-row";
        const span = document.createElement("span");
        span.textContent = "Next open day: ";
        const strong = document.createElement("strong");
        strong.className = "num";
        span.appendChild(strong);
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-secondary btn-sm";
        row.appendChild(span);
        row.appendChild(btn);
        container.appendChild(row);
      }
      row.hidden = false;
      const strong = row.querySelector("strong");
      const btn = row.querySelector("button");
      if (strong) strong.textContent = nextLabel;
      if (btn) {
        btn.setAttribute("data-use-next-date", nextDate);
        btn.textContent = `Use ${nextLabel}`;
      }
    };

    const renderSlotChips = (items, selectedVal) => {
      if (!slotChipsWrap) return;
      slotChipsWrap.innerHTML = "";
      items.forEach((slot) => {
        const label = document.createElement("label");
        label.className = "slot-chip";
        const radio = document.createElement("input");
        radio.type = "radio";
        radio.name = "slot_time";
        radio.value = slot.value;
        if (selectedVal && slot.value === selectedVal) {
          radio.checked = true;
          label.classList.add("is-selected");
        }
        const span = document.createElement("span");
        span.className = "num";
        span.textContent = slot.label;
        label.appendChild(radio);
        label.appendChild(span);
        slotChipsWrap.appendChild(label);
      });
    };

    if (slotChipsWrap) {
      slotChipsWrap.addEventListener("change", () => {
        syncChipStates();
        syncClosedControls(dateClosed);
      });
      syncChipStates();
    }

    form.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-use-next-date]");
      if (!btn) return;
      const nextDate = btn.getAttribute("data-use-next-date");
      if (!nextDate) return;
      dateInput.value = nextDate;
      refreshSlots();
    });

    const refreshSlots = async () => {
      const deptId = (deptSelect.value || "").trim();
      const dateVal = (dateInput.value || "").trim();
      if (!deptId || !dateVal) return;
      if (controller) controller.abort();
      controller = new AbortController();
      const prevVal = getSelectedSlotValue();
      const params = new URLSearchParams({ department_id: deptId, date: dateVal });
      if (excludeInput && excludeInput.value) params.set("exclude_id", excludeInput.value);
      try {
        const res = await fetch(`${slotsUrl}?${params.toString()}`, {
          signal: controller.signal,
          headers: { Accept: "application/json" },
        });
        const data = await res.json();
        const items = Array.isArray(data.slots) ? data.slots : [];
        const isClosed = Boolean(data.is_closed);
        const zone = data.tz_short || tzShort;
        if (slotSelect) {
          slotSelect.innerHTML = "";
          const placeholder = document.createElement("option");
          placeholder.value = "";
          placeholder.textContent = items.length ? "Choose a time slot…" : "No available slots";
          slotSelect.appendChild(placeholder);
          items.forEach((slot) => {
            const opt = document.createElement("option");
            opt.value = slot.value;
            opt.textContent = slot.label;
            slotSelect.appendChild(opt);
          });
          slotSelect.disabled = isClosed || !items.length;
        }
        if (slotChipsWrap) {
          renderSlotChips(items, prevVal);
        }
        if (closedBanner) {
          closedBanner.hidden = !isClosed;
          const msg = isClosed ? (data.message || "The company is closed on the selected date.") : "";
          if (closedText) {
            closedText.textContent = msg;
          } else {
            closedBanner.textContent = msg;
          }
          if (isClosed) {
            updateNextDateWidgets(closedBanner, data.next_open_date, data.next_open_label);
          }
        }
        if (noSlotsBox) {
          if (!isClosed && !items.length && data.next_open_date) {
            noSlotsBox.hidden = false;
            const nLabel = noSlotsBox.querySelector("[data-next-open-label]");
            const nBtn = noSlotsBox.querySelector("[data-use-next-date]");
            if (nLabel) nLabel.textContent = data.next_open_label || "";
            if (nBtn) {
              nBtn.setAttribute("data-use-next-date", data.next_open_date);
              nBtn.textContent = `Use ${data.next_open_label || "next open day"}`;
            }
          } else {
            noSlotsBox.hidden = true;
          }
        }
        if (checkRow) checkRow.hidden = isClosed;
        if (slotWrap) slotWrap.hidden = isClosed;
        if (statusBox) {
          statusBox.textContent = isClosed
            ? ""
            : (data.message || (items.length ? `${items.length} start time${items.length === 1 ? "" : "s"} available${zone ? ` (${zone})` : ""}.` : ""));
        }
        syncClosedControls(isClosed);
      } catch (err) {
        // Leave server-rendered slots intact on abort or transient failure
      }
    };

    deptSelect.addEventListener("change", refreshSlots);
    dateInput.addEventListener("change", refreshSlots);
    syncClosedControls(dateClosed);

    if (hasWizard) {
      const pills = Array.from(form.querySelectorAll("[data-step-bar]"));
      const prevBtn = form.querySelector("[data-step-prev]");
      const rDept = form.querySelector("[data-review-dept]");
      const rDate = form.querySelector("[data-review-date]");
      const rSlot = form.querySelector("[data-review-slot]");
      const rPurpose = form.querySelector("[data-review-purpose]");
      const purposeInput = form.querySelector('textarea[name="purpose"]');
      if (panels.length >= 3 && nextBtn && prevBtn && submitBtn) {
        let step = 0;
        const lastStep = panels.length - 1;
        const syncReview = () => {
          if (rDept) {
            const opt = deptSelect.options[deptSelect.selectedIndex];
            rDept.textContent = opt && opt.value ? opt.textContent : "Not selected";
          }
          if (rDate) rDate.textContent = dateInput.value || "Not selected";
          if (rSlot) {
            const lbl = getSelectedSlotLabel();
            rSlot.textContent = lbl ? (tzShort ? `${lbl} ${tzShort}` : lbl) : "Not selected";
          }
          if (rPurpose && purposeInput) {
            rPurpose.textContent = purposeInput.value.trim() || "Not entered";
          }
        };
        const showStep = (idx) => {
          step = Math.max(0, Math.min(lastStep, idx));
          wizardStep = step;
          panels.forEach((p, i) => {
            p.hidden = i !== step;
          });
          pills.forEach((pill, i) => {
            pill.classList.toggle("is-active", i <= step);
          });
          prevBtn.hidden = step === 0;
          nextBtn.hidden = step === lastStep;
          submitBtn.hidden = step !== lastStep;
          if (step === lastStep) syncReview();
          syncClosedControls(dateClosed);
        };
        nextBtn.addEventListener("click", () => {
          if (dateClosed && step === 1) return;
          if (step === 2 && totalSteps === 5 && (dateClosed || !getSelectedSlotValue())) return;
          showStep(step + 1);
        });
        prevBtn.addEventListener("click", () => showStep(step - 1));
        showStep(0);
      }
    }
  });

  document.querySelectorAll("[data-simple-hours-form]").forEach((formEl) => {
    const startMain = formEl.querySelector("[data-hours-shared-start]");
    const endMain = formEl.querySelector("[data-hours-shared-end]");
    const toggles = Array.from(formEl.querySelectorAll("[data-hours-day-toggle]"));

    toggles.forEach((btn) => {
      const idx = btn.getAttribute("data-hours-day-toggle");
      const dayChk = formEl.querySelector(`[data-day-open="${idx}"]`);
      if (!dayChk) return;
      btn.addEventListener("click", () => {
        const nextOpen = !dayChk.checked;
        dayChk.checked = nextOpen;
        btn.classList.toggle("is-on", nextOpen);
        btn.setAttribute("aria-pressed", String(nextOpen));
      });
      dayChk.addEventListener("change", () => {
        btn.classList.toggle("is-on", dayChk.checked);
        btn.setAttribute("aria-pressed", String(dayChk.checked));
      });
    });

    const syncSharedTimes = () => {
      formEl.querySelectorAll("[data-day-open]").forEach((chk) => {
        const idx = chk.getAttribute("data-day-open");
        const s = formEl.querySelector(`[data-day-start="${idx}"]`);
        const e = formEl.querySelector(`[data-day-end="${idx}"]`);
        if (chk.checked) {
          if (s && startMain && startMain.value) s.value = startMain.value;
          if (e && endMain && endMain.value) e.value = endMain.value;
        }
      });
    };
    if (startMain) startMain.addEventListener("change", syncSharedTimes);
    if (endMain) endMain.addEventListener("change", syncSharedTimes);
  });
});

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement)) return;
  const submitterConfirm =
    event.submitter && typeof event.submitter.getAttribute === "function"
      ? event.submitter.getAttribute("data-confirm")
      : null;
  const confirmMsg = submitterConfirm || form.getAttribute("data-confirm");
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

document.addEventListener("click", (event) => {
  const presetBtn = event.target.closest("[data-holiday-preset]");
  if (!presetBtn) return;
  const dateInput = document.getElementById("holiday_date");
  const nameInput = document.getElementById("holiday_name");
  const presetDate = presetBtn.getAttribute("data-preset-date") || "";
  const presetName = presetBtn.getAttribute("data-preset-name") || "";
  if (dateInput && presetDate) {
    dateInput.value = presetDate;
  }
  if (nameInput && presetName && (!nameInput.value.trim() || nameInput.dataset.presetFilled === "1")) {
    nameInput.value = presetName;
    nameInput.dataset.presetFilled = "1";
  }
});
