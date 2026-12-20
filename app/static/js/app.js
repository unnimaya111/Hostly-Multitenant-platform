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
    if (!container) return;

    const clampCount = (val) => {
      const parsed = Number.parseInt(val, 10);
      if (Number.isNaN(parsed) || parsed < 0) return 0;
      return Math.min(10000, parsed);
    };

    const syncEditor = () => {
      const rows = Array.from(container.querySelectorAll("[data-staffing-row]"));
      const counts = new Map();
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
          const dup = Boolean(key && counts.get(key) > 1);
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

    editor.addEventListener("click", (event) => {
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
    const statusBox = form.querySelector("[data-slot-status]");
    const excludeInput = form.querySelector('input[name="exclude_id"]');
    if (!slotsUrl || !deptSelect || !dateInput || !slotSelect) return;

    let controller = null;
    const refreshSlots = async () => {
      const deptId = (deptSelect.value || "").trim();
      const dateVal = (dateInput.value || "").trim();
      if (!deptId || !dateVal) return;
      if (controller) controller.abort();
      controller = new AbortController();
      const params = new URLSearchParams({ department_id: deptId, date: dateVal });
      if (excludeInput && excludeInput.value) params.set("exclude_id", excludeInput.value);
      try {
        const res = await fetch(`${slotsUrl}?${params.toString()}`, {
          signal: controller.signal,
          headers: { Accept: "application/json" },
        });
        const data = await res.json();
        const items = Array.isArray(data.slots) ? data.slots : [];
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
        if (statusBox) {
          statusBox.textContent = data.message || (items.length ? `${items.length} time slot(s) available.` : "");
        }
      } catch (err) {
        // Leave server-rendered slots intact on abort or transient failure
      }
    };

    deptSelect.addEventListener("change", refreshSlots);
    dateInput.addEventListener("change", refreshSlots);

    if (form.hasAttribute("data-booking-wizard") && form.getAttribute("data-has-errors") !== "true") {
      const panels = Array.from(form.querySelectorAll("[data-step-panel]"));
      const pills = Array.from(form.querySelectorAll("[data-step-bar]"));
      const nextBtn = form.querySelector("[data-step-next]");
      const prevBtn = form.querySelector("[data-step-prev]");
      const submitBtn = form.querySelector("[data-step-submit]");
      const rDept = form.querySelector("[data-review-dept]");
      const rDate = form.querySelector("[data-review-date]");
      const rSlot = form.querySelector("[data-review-slot]");
      const rPurpose = form.querySelector("[data-review-purpose]");
      const purposeInput = form.querySelector('textarea[name="purpose"]');
      if (panels.length === 3 && nextBtn && prevBtn && submitBtn) {
        let step = 0;
        const syncReview = () => {
          if (rDept) {
            const opt = deptSelect.options[deptSelect.selectedIndex];
            rDept.textContent = opt && opt.value ? opt.textContent : "Not selected";
          }
          if (rDate) rDate.textContent = dateInput.value || "Not selected";
          if (rSlot) {
            const sOpt = slotSelect.options[slotSelect.selectedIndex];
            rSlot.textContent = sOpt && sOpt.value ? sOpt.textContent : "Not selected";
          }
          if (rPurpose && purposeInput) {
            rPurpose.textContent = purposeInput.value.trim() || "Not entered";
          }
        };
        const showStep = (idx) => {
          step = Math.max(0, Math.min(2, idx));
          panels.forEach((p, i) => {
            p.hidden = i !== step;
          });
          pills.forEach((pill, i) => {
            pill.classList.toggle("is-active", i <= step);
          });
          prevBtn.hidden = step === 0;
          nextBtn.hidden = step === 2;
          submitBtn.hidden = step !== 2;
          if (step === 2) syncReview();
        };
        nextBtn.addEventListener("click", () => showStep(step + 1));
        prevBtn.addEventListener("click", () => showStep(step - 1));
        showStep(0);
      }
    }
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
