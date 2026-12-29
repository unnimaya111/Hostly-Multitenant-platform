/* Hostly AI Assistant UI controller (CSP-compliant external script, safe DOM textContent rendering). */
document.addEventListener("DOMContentLoaded", () => {
  const fab = document.getElementById("ha-fab");
  const panel = document.getElementById("ha-panel");
  const closeBtn = document.getElementById("ha-close");
  const accBtn = document.getElementById("ha-acc-btn");
  const accBox = document.getElementById("ha-acc");
  const log = document.getElementById("ha-log");
  const langBar = document.getElementById("ha-lang");
  const chips = document.getElementById("ha-chips");
  const form = document.getElementById("ha-form");
  const input = document.getElementById("ha-input");
  const sendBtn = document.getElementById("ha-send");
  if (!fab || !panel || !log || !form || !input) return;

  const endpoint = panel.getAttribute("data-endpoint") || "";
  const csrfToken = panel.getAttribute("data-csrf") || "";
  const persisted = panel.getAttribute("data-persisted") === "true";
  const feedUrl = panel.getAttribute("data-feed-url") || "";
  const unreadUrl = panel.getAttribute("data-unread-url") || "";
  const viewerRole = panel.getAttribute("data-role") || "";
  const initialGreeting = panel.getAttribute("data-greeting") || "";
  const resetBtn = document.getElementById("ha-reset");
  const fabBadge = document.getElementById("ha-fab-badge");
  const tabAssistant = document.getElementById("ha-tab-assistant");
  const tabConversations = document.getElementById("ha-tab-conversations");
  const paneAssistant = document.getElementById("ha-pane-assistant");
  const paneConversations = document.getElementById("ha-pane-conversations");
  const convBadge = document.getElementById("ha-conv-badge");
  const convChannelsEl = document.getElementById("ha-conv-channels");
  const convListEl = document.getElementById("ha-conv-list");
  const convNewBtn = document.getElementById("ha-conv-new");
  const humanTrigger = document.querySelector("[data-ha-human-open]");
  const humanDrawer = document.getElementById("ha-human-drawer");
  const humanClose = document.getElementById("ha-human-close");
  const humanCloseThreadBtn = document.getElementById("ha-human-close-thread");
  const humanTitle = document.getElementById("ha-human-title");
  const humanCompanyWrap = document.getElementById("ha-human-company-wrap");
  const humanCompanySel = document.getElementById("ha-human-company");
  const humanMsgs = document.getElementById("ha-human-msgs");
  const humanStatus = document.getElementById("ha-human-status");
  const humanErr = document.getElementById("ha-human-err");
  const humanInput = document.getElementById("ha-human-input");
  const humanSend = document.getElementById("ha-human-send");
  let selectedLang = panel.getAttribute("data-lang") || "auto";
  let conversationToken = "";
  let busy = false;
  let activeThreadId = "";
  let activeThreadObj = null;
  let activeChannel = "";
  let composeMode = false;
  let composeChannel = "";
  let composePreferredSlug = "";
  let composeProvidedList = null;
  let feedData = null;
  let humanBusy = false;

  const updateUnreadIndicators = (count) => {
    const unread = Number(count || 0);
    fab.classList.toggle("has-unread", unread > 0);
    [fabBadge, convBadge].forEach((b) => {
      if (!b) return;
      b.textContent = unread || "";
      b.hidden = !unread;
    });
  };

  async function refreshUnread() {
    if (!unreadUrl) return;
    try {
      const r = await fetch(unreadUrl, {
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      if (!r.ok) return;
      const data = await r.json().catch(() => null);
      if (data && typeof data.unread === "number") {
        updateUnreadIndicators(data.unread);
      }
    } catch (_err) {
      /* Ignore transient polling errors */
    }
  }

  const switchAssistantTab = (tabName) => {
    if (!paneAssistant || !paneConversations) return;
    const isConv = tabName === "conversations";
    paneAssistant.hidden = isConv;
    paneConversations.hidden = !isConv;
    if (tabAssistant) {
      tabAssistant.classList.toggle("is-active", !isConv);
      tabAssistant.setAttribute("aria-selected", String(!isConv));
    }
    if (tabConversations) {
      tabConversations.classList.toggle("is-active", isConv);
      tabConversations.setAttribute("aria-selected", String(isConv));
    }
  };

  const clearBellThreadNotice = (threadId) => {
    if (!threadId) return;
    const bellItem = document.querySelector(`[data-msg-thread="${CSS.escape(String(threadId))}"]`);
    if (bellItem && bellItem.classList.contains("is-unread")) {
      bellItem.classList.remove("is-unread");
      const pill = bellItem.querySelector(".pill");
      if (pill) pill.textContent = "Read";
      const badge = document.querySelector("#notif-bell-btn .notif-bell-badge");
      if (badge) {
        const nextVal = Math.max(0, Number.parseInt(badge.textContent || "0", 10) - 1);
        if (nextVal <= 0) badge.remove();
        else badge.textContent = String(nextVal);
      }
    }
  };

  const markThreadOpened = async (thread) => {
    if (!thread || !thread.unread || !thread.detail_url) return;
    thread.unread = false;
    try {
      const res = await fetch(thread.detail_url, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      if (res.ok && feedData && Array.isArray(feedData.threads)) {
        const unreadNow = feedData.threads.filter((item) => item.unread).length;
        feedData.unread_count = unreadNow;
        updateUnreadIndicators(unreadNow);
        clearBellThreadNotice(thread.id);
      }
    } catch (_err) {
      /* Preserve current display */
    }
  };

  const renderHumanThread = (thread) => {
    if (!humanMsgs || !thread) return;
    composeMode = false;
    composeChannel = "";
    composePreferredSlug = "";
    composeProvidedList = null;
    activeThreadObj = thread;
    activeThreadId = thread.id || "";
    if (thread.channel_type) activeChannel = thread.channel_type;
    if (humanTitle) {
      humanTitle.textContent = thread.title || (thread.company_name ? `Reception · ${thread.company_name}` : "Conversation");
    }
    if (activeThreadId) {
      if (humanCompanyWrap) humanCompanyWrap.hidden = true;
      if (humanCompanySel) humanCompanySel.disabled = true;
    }
    if (humanStatus) humanStatus.textContent = thread.status_label || "";
    if (humanCloseThreadBtn) {
      humanCloseThreadBtn.hidden = !thread.close_url || thread.status === "closed";
    }
    if (humanInput && humanSend) {
      const closed = thread.status === "closed";
      humanInput.disabled = closed;
      humanSend.disabled = closed;
      humanInput.placeholder = closed ? "Conversation closed" : "Write a reply";
    }
    humanMsgs.replaceChildren();
    (thread.messages || []).forEach((m) => {
      const item = document.createElement("div");
      const isMine = typeof m.is_me === "boolean" ? m.is_me : m.sender_role === viewerRole;
      item.className = `ha-human-msg ${isMine ? "is-me" : "is-staff"}`;
      const meta = document.createElement("span");
      meta.className = "ha-human-meta";
      meta.textContent = `${m.sender_label || m.sender_role} · ${m.created_at || ""}`;
      const body = document.createElement("p");
      body.textContent = m.body || "";
      item.append(meta, body);
      humanMsgs.appendChild(item);
    });
    humanMsgs.scrollTop = humanMsgs.scrollHeight;
  };

  const resolveSelectedCompanyLabel = (preferredSlug, providedList) => {
    if (humanCompanySel && humanCompanySel.tagName === "SELECT" && humanCompanySel.selectedIndex >= 0) {
      const opt = humanCompanySel.options[humanCompanySel.selectedIndex];
      if (opt && opt.value) return opt.textContent || "";
    }
    const list = providedList || (feedData && feedData.companies) || [];
    if (preferredSlug && Array.isArray(list)) {
      const hit = list.find((c) => c && (c.slug === preferredSlug || String(c.id) === preferredSlug));
      if (hit && hit.name) return hit.name;
    }
    return "";
  };

  const startNewComposeMode = async (channelKey, preferredSlug, providedList) => {
    activeThreadId = "";
    activeThreadObj = null;
    if (channelKey) activeChannel = channelKey;
    const chans = (feedData && feedData.channels) || [];
    const chanMeta = chans.find((c) => c.key === activeChannel) || chans[0] || null;
    if (chanMeta && !chanMeta.can_start) {
      composeMode = false;
      composeChannel = "";
      composePreferredSlug = "";
      composeProvidedList = null;
      if (humanTitle) humanTitle.textContent = chanMeta.label || "Waiting queue";
      if (humanStatus) humanStatus.textContent = "";
      if (humanCompanyWrap) humanCompanyWrap.hidden = true;
      if (humanInput) {
        humanInput.disabled = true;
        humanInput.placeholder = "Choose a waiting conversation above to reply";
      }
      if (humanSend) humanSend.disabled = true;
      if (humanCloseThreadBtn) humanCloseThreadBtn.hidden = true;
      if (humanMsgs) {
        humanMsgs.replaceChildren();
        const empty = document.createElement("p");
        empty.className = "muted";
        empty.textContent = "Waiting visitor conversations appear above when a visitor reaches out.";
        humanMsgs.appendChild(empty);
      }
      return;
    }
    composeMode = true;
    composeChannel = activeChannel;
    if (preferredSlug) composePreferredSlug = preferredSlug;
    if (Array.isArray(providedList) && providedList.length) composeProvidedList = providedList;
    if (humanStatus) humanStatus.textContent = "";
    if (humanCloseThreadBtn) humanCloseThreadBtn.hidden = true;
    if (humanInput) {
      humanInput.disabled = false;
      humanInput.placeholder = "Write a message";
    }
    if (humanSend) humanSend.disabled = false;
    if (humanMsgs) humanMsgs.replaceChildren();
    const canChooseCompany = viewerRole === "visitor" || viewerRole === "super_admin";
    const needsCompany = canChooseCompany && (chanMeta ? Boolean(chanMeta.needs_company) : viewerRole === "visitor");
    if (humanCompanySel) humanCompanySel.disabled = !needsCompany;
    if (needsCompany) {
      await loadHumanCompanies(composePreferredSlug, composeProvidedList || (feedData && feedData.companies) || null);
    } else if (humanCompanyWrap) {
      humanCompanyWrap.hidden = true;
    }
    if (humanTitle) {
      const compLabel = resolveSelectedCompanyLabel(composePreferredSlug, composeProvidedList);
      const baseTitle = chanMeta ? `New message · ${chanMeta.label}` : "New conversation";
      humanTitle.textContent = compLabel ? `${baseTitle} · ${compLabel}` : baseTitle;
    }
  };

  const renderFeedUI = (desiredThreadId, desiredChannel, preferredSlug, providedList) => {
    if (!feedData) return;
    updateUnreadIndicators(feedData.unread_count || 0);
    const chans = Array.isArray(feedData.channels) ? feedData.channels : [];
    const threads = Array.isArray(feedData.threads) ? feedData.threads : [];

    let selectedThread = null;
    if (desiredThreadId) {
      selectedThread = threads.find((t) => t.id === desiredThreadId) || null;
    }

    if (selectedThread && selectedThread.channel_type) {
      activeChannel = selectedThread.channel_type;
    } else if (desiredChannel && chans.some((c) => c.key === desiredChannel)) {
      activeChannel = desiredChannel;
    } else if (!activeChannel || !chans.some((c) => c.key === activeChannel)) {
      const unreadThread = threads.find((t) => t.unread);
      const nonClosedVis = threads.some(
        (t) => t.channel_type === "visitor_reception" && t.status !== "closed",
      );
      const hasAdminChan = chans.some((c) => c.key === "reception_admin");
      if (unreadThread) {
        activeChannel = unreadThread.channel_type;
      } else if (viewerRole === "receptionist" && !nonClosedVis && hasAdminChan) {
        activeChannel = "reception_admin";
      } else {
        activeChannel = (chans[0] && chans[0].key) || "";
      }
    }

    if (convChannelsEl) {
      convChannelsEl.replaceChildren();
      chans.forEach((ch) => {
        const chThreads = threads.filter((t) => t.channel_type === ch.key);
        const chUnread = chThreads.filter((t) => t.unread).length;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `ha-conv-chan-btn${ch.key === activeChannel ? " is-active" : ""}`;
        btn.textContent = chUnread > 0 ? `${ch.label} (${chUnread})` : ch.label;
        btn.addEventListener("click", () => {
          composeMode = false;
          composeChannel = "";
          composePreferredSlug = "";
          composeProvidedList = null;
          activeChannel = ch.key;
          activeThreadId = "";
          renderFeedUI("", ch.key, "", null);
        });
        convChannelsEl.appendChild(btn);
      });
    }

    const activeChanMeta = chans.find((c) => c.key === activeChannel) || chans[0] || null;
    if (convNewBtn) {
      convNewBtn.hidden = !(activeChanMeta && activeChanMeta.can_start);
    }

    const filteredThreads = activeChannel
      ? threads.filter((t) => t.channel_type === activeChannel)
      : threads;

    if (!selectedThread && preferredSlug) {
      selectedThread =
        filteredThreads.find(
          (t) => t.company_slug === preferredSlug && t.status !== "closed",
        ) || null;
    } else if (!selectedThread && desiredThreadId !== "__new__" && activeThreadId) {
      selectedThread = filteredThreads.find((t) => t.id === activeThreadId) || null;
    }
    if (!selectedThread && desiredThreadId !== "__new__" && !preferredSlug && filteredThreads.length) {
      selectedThread =
        filteredThreads.find((t) => t.unread) ||
        filteredThreads.find((t) => t.status !== "closed") ||
        null;
    }

    if (convListEl) {
      convListEl.replaceChildren();
      const hasClosed = filteredThreads.some((t) => t.status === "closed");
      if (filteredThreads.length <= 1 && !hasClosed) {
        convListEl.hidden = true;
      } else {
        convListEl.hidden = false;
        filteredThreads.forEach((t) => {
          const item = document.createElement("button");
          item.type = "button";
          item.className = `ha-conv-item${t.unread ? " is-unread" : ""}${selectedThread && selectedThread.id === t.id ? " is-selected" : ""}`;
          const head = document.createElement("div");
          head.className = "ha-conv-item-head";
          const titleEl = document.createElement("strong");
          titleEl.textContent = t.title || t.subject || "Conversation";
          const statEl = document.createElement("span");
          statEl.className = "pill";
          statEl.textContent = t.status_label || t.status;
          head.append(titleEl, statEl);
          const sub = document.createElement("div");
          sub.className = "ha-conv-item-sub";
          sub.textContent = `${t.preview || t.subtitle || ""} · ${t.last_message_at || ""}`;
          item.append(head, sub);
          item.addEventListener("click", async () => {
            if (t.detail_url) {
              try {
                const res = await fetch(t.detail_url, {
                  headers: { Accept: "application/json" },
                  credentials: "same-origin",
                });
                const data = await res.json().catch(() => null);
                if (res.ok && data && data.thread) {
                  t.unread = false;
                  renderHumanThread(data.thread);
                  renderFeedUI(data.thread.id, activeChannel, "", null);
                  clearBellThreadNotice(data.thread.id);
                  refreshUnread();
                  return;
                }
              } catch (_err) {
                /* fallback to cached thread object */
              }
            }
            renderHumanThread(t);
          });
          convListEl.appendChild(item);
        });
      }
    }

    if (selectedThread) {
      renderHumanThread(selectedThread);
      if (selectedThread.unread) {
        markThreadOpened(selectedThread);
      }
    } else {
      startNewComposeMode(activeChannel, preferredSlug, providedList);
    }
  };

  const loadConversationsFeed = async (desiredThreadId = "", desiredChannel = "", preferredSlug = "", providedList = null) => {
    if (!feedUrl) return;
    try {
      const res = await fetch(feedUrl, {
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      if (!res.ok) return;
      feedData = await res.json();
      renderFeedUI(desiredThreadId, desiredChannel, preferredSlug, providedList);
    } catch (_err) {
      /* Preserve current view */
    }
  };

  const loadHumanCompanies = async (preferredSlug, providedList) => {
    if (!humanCompanySel) return;
    if (humanCompanySel.tagName !== "SELECT") {
      if (humanCompanyWrap) humanCompanyWrap.hidden = true;
      return;
    }
    if (preferredSlug) {
      let items = Array.isArray(providedList) && providedList.length ? providedList : null;
      if (!items && feedData && Array.isArray(feedData.companies) && feedData.companies.length) {
        items = feedData.companies;
      }
      humanCompanySel.replaceChildren();
      if (items && items.length > 1) {
        const blank = document.createElement("option");
        blank.value = "";
        blank.textContent = "Choose a company";
        humanCompanySel.appendChild(blank);
        items.forEach((c) => {
          const opt = document.createElement("option");
          opt.value = c.id || c.slug;
          opt.setAttribute("data-slug", c.slug || "");
          opt.textContent = c.name;
          if (c.slug === preferredSlug || String(c.id) === preferredSlug) {
            opt.selected = true;
          }
          humanCompanySel.appendChild(opt);
        });
        if (humanCompanyWrap) humanCompanyWrap.hidden = false;
        return;
      }
      if (humanCompanyWrap) humanCompanyWrap.hidden = true;
      const matched = Array.isArray(items)
        ? items.find((c) => c && (c.slug === preferredSlug || String(c.id) === preferredSlug))
        : null;
      const opt = document.createElement("option");
      opt.value = (matched && matched.id) || preferredSlug;
      opt.setAttribute("data-slug", (matched && matched.slug) || preferredSlug);
      opt.textContent = (matched && matched.name) || preferredSlug;
      opt.selected = true;
      humanCompanySel.appendChild(opt);
      return;
    }
    if (!humanCompanyWrap) return;
    let items = Array.isArray(providedList) && providedList.length ? providedList : null;
    if (!items) {
      try {
        const res = await fetch("/visitor/messages/companies", {
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        });
        if (res.ok) {
          const data = await res.json();
          items = data.companies || [];
        }
      } catch (_err) {
        items = [];
      }
    }
    humanCompanySel.replaceChildren();
    if (!items || !items.length) {
      humanCompanyWrap.hidden = true;
      return;
    }
    if (items.length === 1) {
      const only = items[0];
      const opt = document.createElement("option");
      opt.value = only.id || only.slug;
      opt.setAttribute("data-slug", only.slug || "");
      opt.textContent = only.name;
      opt.selected = true;
      humanCompanySel.appendChild(opt);
      humanCompanyWrap.hidden = true;
      return;
    }
    const blank = document.createElement("option");
    blank.value = "";
    blank.textContent = "Choose a company";
    humanCompanySel.appendChild(blank);
    items.forEach((c) => {
      const opt = document.createElement("option");
      opt.value = c.id || c.slug;
      opt.setAttribute("data-slug", c.slug || "");
      opt.textContent = c.name;
      humanCompanySel.appendChild(opt);
    });
    humanCompanyWrap.hidden = false;
  };

  const openHumanDrawer = async (preferredSlug, providedList, desiredThreadId = "", desiredChannel = "") => {
    setOpen(true);
    switchAssistantTab("conversations");
    if (desiredChannel) activeChannel = desiredChannel;
    if (preferredSlug) {
      composePreferredSlug = preferredSlug;
      composeProvidedList = Array.isArray(providedList) ? providedList : null;
    } else if (!desiredThreadId) {
      composeMode = false;
      composeChannel = "";
      composePreferredSlug = "";
      composeProvidedList = null;
    }
    if (humanDrawer) humanDrawer.hidden = false;
    if (humanTrigger) humanTrigger.setAttribute("aria-expanded", "true");
    if (humanErr) {
      humanErr.hidden = true;
      humanErr.textContent = "";
    }
    if (feedUrl) {
      await loadConversationsFeed(desiredThreadId, desiredChannel, preferredSlug, providedList);
    } else if (activeThreadId) {
      if (humanCompanyWrap) humanCompanyWrap.hidden = true;
      if (humanCompanySel) humanCompanySel.disabled = true;
    } else {
      if (humanCompanySel) humanCompanySel.disabled = false;
      const fixedSlug = preferredSlug || (humanTrigger && humanTrigger.getAttribute("data-company-slug")) || "";
      await loadHumanCompanies(fixedSlug, providedList);
    }
    if (humanInput && !humanInput.disabled) humanInput.focus();
  };

  const closeHumanDrawer = () => {
    if (paneConversations) {
      switchAssistantTab("assistant");
    } else if (humanDrawer) {
      humanDrawer.hidden = true;
    }
    if (humanTrigger) humanTrigger.setAttribute("aria-expanded", "false");
  };

  const buildActionCard = (actionCard) => {
    const card = document.createElement("div");
    card.className = "ha-card";
    if (actionCard.lang === "ml") card.lang = "ml";

    const heading = document.createElement("strong");
    heading.className = "ha-card-title";
    heading.textContent = actionCard.title || "Confirm action";
    card.appendChild(heading);

    if (Array.isArray(actionCard.details) && actionCard.details.length) {
      const dl = document.createElement("dl");
      dl.className = "ha-card-details";
      actionCard.details.forEach((item) => {
        if (!item || !item.label) return;
        const row = document.createElement("div");
        row.className = "ha-card-row";
        const dt = document.createElement("dt");
        dt.textContent = String(item.label);
        const dd = document.createElement("dd");
        dd.textContent = String(item.value || "");
        row.appendChild(dt);
        row.appendChild(dd);
        dl.appendChild(row);
      });
      card.appendChild(dl);
    }

    const expiryNote = document.createElement("p");
    expiryNote.className = "ha-card-meta";
    const mins = Number(actionCard.expires_in_minutes || 15);
    expiryNote.textContent =
      actionCard.expiry_note || `Expires in ${mins} minutes · Only executes if you confirm.`;
    card.appendChild(expiryNote);

    const statusLine = document.createElement("p");
    statusLine.className = "ha-card-status";
    statusLine.hidden = true;

    const actionsRow = document.createElement("div");
    actionsRow.className = "ha-card-actions";
    const confirmBtn = document.createElement("button");
    confirmBtn.type = "button";
    confirmBtn.className = "ha-card-btn ha-card-confirm";
    confirmBtn.textContent = actionCard.confirm_label || "Confirm";

    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "ha-card-btn ha-card-cancel";
    cancelBtn.textContent = actionCard.cancel_label || "Cancel";

    let cardLocked = false;
    const submitAction = async (targetUrl, isConfirm) => {
      if (cardLocked || !targetUrl) return;
      cardLocked = true;
      confirmBtn.disabled = true;
      cancelBtn.disabled = true;
      statusLine.hidden = false;
      statusLine.className = "ha-card-status";
      statusLine.textContent = isConfirm ? "Confirming..." : "Cancelling...";

      try {
        const res = await fetch(targetUrl, {
          method: "POST",
          headers: {
            "X-CSRFToken": csrfToken,
            Accept: "application/json",
          },
          credentials: "same-origin",
        });
        const contentType = res.headers.get("content-type") || "";
        const isJson = contentType.includes("application/json");
        if (res.redirected || res.type === "opaqueredirect" || res.status === 401 || !isJson) {
          const authData = isJson ? await res.json().catch(() => ({})) : {};
          statusLine.className = "ha-card-status is-error";
          statusLine.textContent =
            authData.error || "Your visitor session has expired. Sign in again to continue.";
        } else {
          const data = await res.json().catch(() => null);
          const expectedStatus = isConfirm ? "confirmed" : "cancelled";
          if (!res.ok || !data || data.status !== expectedStatus) {
            statusLine.className = "ha-card-status is-error";
            statusLine.textContent =
              (data && data.error) || "Unable to complete action. Please try again.";
          } else {
            statusLine.className = isConfirm ? "ha-card-status is-success" : "ha-card-status";
            statusLine.textContent =
              data.message || (isConfirm ? "Action confirmed." : "Action cancelled.");
            const detailUrl = data.appointment && data.appointment.detail_url;
            if (isConfirm && typeof detailUrl === "string" && detailUrl.startsWith("/")) {
              const linkWrap = document.createElement("span");
              linkWrap.textContent = " ";
              const link = document.createElement("a");
              link.href = detailUrl;
              link.textContent = "View appointment";
              linkWrap.appendChild(link);
              statusLine.appendChild(linkWrap);
            }
            actionsRow.hidden = true;
          }
        }
      } catch (_err) {
        cardLocked = false;
        confirmBtn.disabled = false;
        cancelBtn.disabled = false;
        statusLine.className = "ha-card-status is-error";
        statusLine.textContent = "Connection error while processing confirmation.";
      }
      log.scrollTop = log.scrollHeight;
    };

    confirmBtn.addEventListener("click", () => submitAction(actionCard.confirm_url, true));
    cancelBtn.addEventListener("click", () => submitAction(actionCard.cancel_url, false));

    actionsRow.appendChild(confirmBtn);
    actionsRow.appendChild(cancelBtn);
    card.appendChild(actionsRow);
    card.appendChild(statusLine);
    return card;
  };

  const buildCompanyChoices = (choices) => {
    const wrap = document.createElement("div");
    wrap.className = "ha-company-list";
    choices.forEach((comp) => {
      if (!comp || !comp.name || !comp.prompt) return;
      if (comp.lang === "ml") wrap.lang = "ml";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ha-company-card";
      btn.setAttribute("aria-pressed", "false");

      const title = document.createElement("strong");
      title.className = "ha-company-name";
      title.textContent = String(comp.name);
      btn.appendChild(title);

      if (comp.location) {
        const loc = document.createElement("span");
        loc.className = "ha-company-meta";
        loc.textContent = String(comp.location);
        btn.appendChild(loc);
      }

      if (Array.isArray(comp.departments) && comp.departments.length) {
        const depts = document.createElement("span");
        depts.className = "ha-company-depts";
        depts.textContent = comp.departments.slice(0, 4).join(" · ");
        btn.appendChild(depts);
      }

      btn.addEventListener("click", () => {
        wrap.querySelectorAll(".ha-company-card").forEach((el) => {
          el.classList.remove("is-selected");
          el.setAttribute("aria-pressed", "false");
        });
        btn.classList.add("is-selected");
        btn.setAttribute("aria-pressed", "true");
        sendMessage(String(comp.prompt));
      });
      wrap.appendChild(btn);
    });
    return wrap;
  };

  const buildSlotPicker = (picker) => {
    const box = document.createElement("div");
    box.className = "ha-slots-card";
    if (picker.lang === "ml") box.lang = "ml";

    const head = document.createElement("div");
    head.className = "ha-slots-head";
    const title = document.createElement("strong");
    title.className = "ha-slots-title";
    title.textContent = `${picker.company_name || ""} · ${picker.department_name || ""}`;
    head.appendChild(title);

    const dateLine = document.createElement("span");
    dateLine.className = "ha-slots-date";
    const dLbl = picker.date_label || "Date";
    const tz = picker.timezone ? ` (${picker.timezone})` : "";
    dateLine.textContent = `${dLbl}: ${picker.date || ""}${tz}`;
    head.appendChild(dateLine);
    box.appendChild(head);

    const appendGroup = (groupLabel, items) => {
      if (!Array.isArray(items) || !items.length) return;
      const grp = document.createElement("div");
      grp.className = "ha-slots-group";

      const grpLbl = document.createElement("span");
      grpLbl.className = "ha-slots-group-lbl";
      grpLbl.textContent = groupLabel;
      grp.appendChild(grpLbl);

      const grid = document.createElement("div");
      grid.className = "ha-slots-grid";
      items.forEach((slot) => {
        if (!slot || !slot.value) return;
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "ha-slot-btn";
        btn.setAttribute("data-ha-slot", String(slot.value));
        btn.setAttribute("aria-pressed", "false");

        const timeSpan = document.createElement("strong");
        timeSpan.className = "ha-slot-time";
        timeSpan.textContent = String(slot.label || slot.value);
        btn.appendChild(timeSpan);

        btn.addEventListener("click", () => {
          box.querySelectorAll(".ha-slot-btn").forEach((el) => {
            el.classList.remove("is-selected");
            el.setAttribute("aria-pressed", "false");
          });
          btn.classList.add("is-selected");
          btn.setAttribute("aria-pressed", "true");
          sendMessage(String(slot.value));
        });
        grid.appendChild(btn);
      });
      grp.appendChild(grid);
      box.appendChild(grp);
    };

    appendGroup(picker.morning_label || "Morning", picker.morning || []);
    appendGroup(picker.afternoon_label || "Afternoon", picker.afternoon || []);
    return box;
  };

  const createLoadingBubble = () => {
    const msg = document.createElement("div");
    msg.className = "ha-m a ha-loading";
    msg.setAttribute("aria-label", "Assistant is thinking");
    const dots = document.createElement("span");
    dots.className = "ha-dots";
    dots.setAttribute("aria-hidden", "true");
    for (let i = 0; i < 3; i += 1) {
      dots.appendChild(document.createElement("i"));
    }
    msg.appendChild(dots);
    return msg;
  };

  const appendMessage = (
    kindClass,
    text,
    sources,
    actionCard,
    navLinks,
    responseLang,
    companyChoices,
    slotPicker,
    humanHandover,
  ) => {
    const msg = document.createElement("div");
    msg.className = `ha-m ${kindClass}`;
    if (kindClass === "r") {
      msg.setAttribute("role", "alert");
    }
    if (responseLang === "ml" || responseLang === "en") {
      msg.lang = responseLang;
    }
    const displayBody =
      slotPicker && typeof slotPicker.intro === "string" && slotPicker.intro
        ? slotPicker.intro
        : text;
    if (kindClass === "r") {
      const shield = document.createElement("span");
      shield.className = "ha-refusal-tag";
      shield.textContent = "Notice";
      msg.appendChild(shield);
      msg.appendChild(document.createTextNode(displayBody));
    } else {
      msg.textContent = displayBody;
    }

    if (Array.isArray(sources) && sources.length) {
      const srcWrap = document.createElement("div");
      srcWrap.className = "ha-src";
      sources.forEach((src) => {
        if (!src || !src.title) return;
        const badge = document.createElement("span");
        badge.className = "ha-src-title";
        badge.textContent = `Source: ${src.title}`;
        srcWrap.appendChild(badge);
        if (src.visibility) {
          const visBadge = document.createElement("span");
          visBadge.className = "ha-src-vis";
          visBadge.textContent = String(src.visibility);
          srcWrap.appendChild(visBadge);
        }
      });
      if (srcWrap.children.length) msg.appendChild(srcWrap);
    }

    if (Array.isArray(navLinks) && navLinks.length) {
      const navWrap = document.createElement("div");
      navWrap.className = "ha-nav";
      navLinks.forEach((item) => {
        if (!item || typeof item.label !== "string") return;
        const variantClass = item.variant === "primary" ? "is-primary" : "is-secondary";
        if (item.action === "open_conversations") {
          const actBtn = document.createElement("button");
          actBtn.type = "button";
          actBtn.className = `ha-nav-btn ${variantClass}`;
          actBtn.textContent = item.label;
          actBtn.addEventListener("click", () => {
            openHumanDrawer(item.company_slug || "", null, "", item.channel || "");
          });
          navWrap.appendChild(actBtn);
          return;
        }
        if (
          typeof item.url !== "string" ||
          !item.url.startsWith("/") ||
          item.url.startsWith("//")
        ) {
          return;
        }
        const link = document.createElement("a");
        link.className = `ha-nav-btn ${variantClass}`;
        link.href = item.url;
        link.textContent = item.label;
        navWrap.appendChild(link);
      });
      if (navWrap.children.length) msg.appendChild(navWrap);
    }

    if (Array.isArray(companyChoices) && companyChoices.length) {
      msg.appendChild(buildCompanyChoices(companyChoices));
    }

    if (slotPicker && (Array.isArray(slotPicker.morning) || Array.isArray(slotPicker.afternoon))) {
      msg.appendChild(buildSlotPicker(slotPicker));
    }

    if (actionCard && actionCard.confirm_url && actionCard.cancel_url) {
      msg.appendChild(buildActionCard(actionCard));
    }

    if (humanHandover && humanDrawer) {
      const hwBtn = document.createElement("button");
      hwBtn.type = "button";
      hwBtn.className = "ha-nav-btn is-primary";
      hwBtn.textContent = humanHandover.company_name
        ? `Contact ${humanHandover.company_name} Receptionist`
        : "Contact Receptionist / Get Human Help";
      hwBtn.addEventListener("click", () => {
        openHumanDrawer(humanHandover.company_slug || "", humanHandover.companies || []);
      });
      const hwWrap = document.createElement("div");
      hwWrap.className = "ha-nav";
      hwWrap.appendChild(hwBtn);
      msg.appendChild(hwWrap);
      if (humanHandover.auto_open) {
        setTimeout(() => {
          openHumanDrawer(humanHandover.company_slug || "", humanHandover.companies || []);
        }, 120);
      }
    }

    log.appendChild(msg);
    log.scrollTop = log.scrollHeight;
  };

  const setOpen = (isOpen) => {
    panel.hidden = !isOpen;
    panel.classList.toggle("is-open", isOpen);
    document.body.classList.toggle("ha-open", isOpen);
    fab.setAttribute("aria-expanded", String(isOpen));
    if (isOpen) {
      input.focus();
    } else {
      fab.focus();
    }
  };

  const sendMessage = async (rawText) => {
    const text = (rawText || "").trim();
    if (!text || busy || !endpoint) return;
    busy = true;
    input.value = "";
    input.disabled = true;
    if (sendBtn) sendBtn.disabled = true;
    if (resetBtn) resetBtn.disabled = true;
    log.setAttribute("aria-busy", "true");
    appendMessage("u", text);
    const loadingBubble = createLoadingBubble();
    log.appendChild(loadingBubble);
    log.scrollTop = log.scrollHeight;

    const payload = { message: text, language: selectedLang };
    if (persisted && conversationToken) {
      payload.conversation_token = conversationToken;
    }

    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken,
          Accept: "application/json",
        },
        credentials: "same-origin",
        body: JSON.stringify(payload),
      });
      loadingBubble.remove();
      const contentType = res.headers.get("content-type") || "";
      const isJson = contentType.includes("application/json");
      if (res.redirected || res.type === "opaqueredirect" || res.status === 401 || !isJson) {
        const authData = isJson ? await res.json().catch(() => ({})) : {};
        appendMessage(
          "r",
          authData.error || "Your session has expired. Please sign in again and retry.",
        );
      } else {
        const data = await res.json().catch(() => null);
        if (!res.ok || !data || typeof data.reply !== "string") {
          appendMessage("r", (data && data.error) || "Unable to process message right now.");
        } else {
          if (persisted && data.conversation_token) {
            conversationToken = data.conversation_token;
          }
          const kind = data.role === "refusal" ? "r" : "a";
          appendMessage(
            kind,
            data.reply,
            data.sources || [],
            data.action_card || null,
            data.nav_links || [],
            data.response_language || "",
            data.company_choices || [],
            data.slot_picker || null,
            data.human_handover || null,
          );
        }
      }
    } catch (_err) {
      loadingBubble.remove();
      appendMessage("r", "Connection error while contacting the assistant.");
    } finally {
      busy = false;
      log.setAttribute("aria-busy", "false");
      input.disabled = false;
      if (sendBtn) sendBtn.disabled = false;
      if (resetBtn) resetBtn.disabled = false;
      input.focus();
    }
  };

  if (resetBtn) {
    resetBtn.addEventListener("click", () => {
      if (busy) return;
      conversationToken = "";
      log.replaceChildren();
      if (initialGreeting) {
        appendMessage("a", initialGreeting);
      }
      input.focus();
    });
  }

  fab.addEventListener("click", () => {
    const opening = panel.hidden;
    setOpen(opening);
    if (opening && feedUrl && fab.classList.contains("has-unread")) {
      switchAssistantTab("conversations");
      loadConversationsFeed();
    }
  });

  if (feedUrl && window.location.search) {
    const qs = new URLSearchParams(window.location.search);
    if (qs.get("open_conversations") === "1") {
      const qThread = qs.get("thread") || "";
      const qChan = qs.get("channel") || "";
      const qComp = qs.get("company") || "";
      openHumanDrawer(qComp, null, qThread, qChan);
      qs.delete("open_conversations");
      qs.delete("thread");
      qs.delete("channel");
      qs.delete("company");
      const cleanQs = qs.toString();
      const nextUrl = window.location.pathname + (cleanQs ? `?${cleanQs}` : "") + window.location.hash;
      if (window.history && typeof window.history.replaceState === "function") {
        window.history.replaceState({}, "", nextUrl);
      }
    }
  }

  document.querySelectorAll("[data-open-assistant]").forEach((trigger) => {
    trigger.addEventListener("click", (event) => {
      event.preventDefault();
      setOpen(true);
    });
  });

  if (closeBtn) {
    closeBtn.addEventListener("click", () => setOpen(false));
  }

  if (accBtn && accBox) {
    accBtn.addEventListener("click", () => {
      const nextHidden = !accBox.hidden;
      accBox.hidden = nextHidden;
      accBtn.setAttribute("aria-expanded", String(!nextHidden));
    });
  }

  if (langBar) {
    langBar.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-ha-lang]");
      if (!btn) return;
      const nextLang = btn.getAttribute("data-ha-lang") || "auto";
      selectedLang = nextLang;
      panel.setAttribute("data-lang", nextLang);
      langBar.querySelectorAll("[data-ha-lang]").forEach((el) => {
        const active = el === btn;
        el.classList.toggle("is-active", active);
        el.setAttribute("aria-pressed", String(active));
      });
    });
  }

  if (chips) {
    chips.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-ha-prompt]");
      if (!btn) return;
      sendMessage(btn.getAttribute("data-ha-prompt") || "");
    });
  }

  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      sendMessage(input.value);
    }
  });

  if (sendBtn) {
    sendBtn.addEventListener("click", () => {
      sendMessage(input.value);
    });
  }

  document.querySelectorAll("[data-ha-human-open]").forEach((trigger) => {
    trigger.addEventListener("click", () => {
      const ch = trigger.getAttribute("data-ha-channel") || "";
      const slug = trigger.getAttribute("data-company-slug") || "";
      if (viewerRole === "visitor") {
        setOpen(true);
        switchAssistantTab("assistant");
        sendMessage("Contact receptionist");
        return;
      }
      openHumanDrawer(slug, null, "", ch);
    });
  });

  document.querySelectorAll("[data-ha-new-channel]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const ch = btn.getAttribute("data-ha-new-channel") || "";
      activeThreadId = "";
      activeThreadObj = null;
      await openHumanDrawer("", null, "__new__", ch);
      await startNewComposeMode(ch, "", null);
      if (humanInput && !humanInput.disabled) humanInput.focus();
    });
  });

  document.querySelectorAll("[data-continue-thread]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tid = btn.getAttribute("data-continue-thread") || "";
      const ch = btn.getAttribute("data-continue-channel") || "";
      openHumanDrawer("", null, tid, ch);
    });
  });

  if (humanCompanySel && humanCompanySel.tagName === "SELECT") {
    humanCompanySel.addEventListener("change", () => {
      const opt =
        humanCompanySel.selectedIndex >= 0
          ? humanCompanySel.options[humanCompanySel.selectedIndex]
          : null;
      composePreferredSlug = (opt && opt.getAttribute("data-slug")) || "";
      if (humanTitle && composeMode) {
        const chans = (feedData && feedData.channels) || [];
        const chanMeta = chans.find((c) => c.key === activeChannel) || chans[0] || null;
        const baseTitle = chanMeta ? `New message · ${chanMeta.label}` : "New conversation";
        const compLabel = opt && opt.value ? opt.textContent || "" : "";
        humanTitle.textContent = compLabel ? `${baseTitle} · ${compLabel}` : baseTitle;
      }
    });
  }
  if (tabAssistant) {
    tabAssistant.addEventListener("click", () => switchAssistantTab("assistant"));
  }
  if (tabConversations) {
    tabConversations.addEventListener("click", async () => {
      switchAssistantTab("conversations");
      if (composeMode && !activeThreadId) {
        await loadConversationsFeed("__new__", composeChannel || activeChannel, composePreferredSlug, composeProvidedList);
      } else {
        await loadConversationsFeed();
      }
    });
  }
  if (convNewBtn) {
    convNewBtn.addEventListener("click", () => {
      composePreferredSlug = "";
      composeProvidedList = null;
      startNewComposeMode(activeChannel, "", null);
      if (humanInput) humanInput.focus();
    });
  }
  if (humanClose) {
    humanClose.addEventListener("click", closeHumanDrawer);
  }
  if (humanCloseThreadBtn) {
    humanCloseThreadBtn.addEventListener("click", async () => {
      if (!activeThreadObj || !activeThreadObj.close_url || humanBusy) return;
      humanBusy = true;
      try {
        const res = await fetch(activeThreadObj.close_url, {
          method: "POST",
          headers: { "X-CSRFToken": csrfToken, Accept: "application/json" },
          credentials: "same-origin",
        });
        const data = await res.json().catch(() => null);
        if (res.ok && data && data.thread) {
          renderHumanThread(data.thread);
          await loadConversationsFeed(data.thread.id, activeChannel);
        }
      } finally {
        humanBusy = false;
      }
    });
  }
  if (humanSend && humanInput) {
    const submitHumanMsg = async () => {
      const bodyText = (humanInput.value || "").trim();
      if (!bodyText || humanBusy) return;
      humanBusy = true;
      humanSend.disabled = true;
      if (humanErr) humanErr.hidden = true;
      try {
        const isReply = Boolean(activeThreadId);
        const chans = (feedData && feedData.channels) || [];
        const chanMeta = chans.find((c) => c.key === activeChannel) || chans[0] || null;
        const targetUrl = isReply
          ? ((activeThreadObj && activeThreadObj.reply_url) || `/visitor/messages/${activeThreadId}/reply`)
          : ((chanMeta && chanMeta.start_url) || (humanTrigger && humanTrigger.getAttribute("data-start-url")) || "/visitor/messages/start");
        const selectedOpt =
          humanCompanySel && humanCompanySel.tagName === "SELECT" && humanCompanySel.selectedIndex >= 0
            ? humanCompanySel.options[humanCompanySel.selectedIndex]
            : null;
        const companyIdVal =
          (humanCompanySel && humanCompanySel.value) ||
          (humanTrigger && humanTrigger.getAttribute("data-company-id")) ||
          "";
        const slugVal =
          (selectedOpt && selectedOpt.getAttribute("data-slug")) ||
          (humanCompanySel && humanCompanySel.getAttribute("data-slug")) ||
          (humanTrigger && humanTrigger.getAttribute("data-company-slug")) ||
          (!selectedOpt && companyIdVal && !companyIdVal.includes("-") ? companyIdVal : "");
        if (
          !isReply &&
          viewerRole === "visitor" &&
          humanCompanySel &&
          !humanCompanySel.disabled &&
          humanCompanyWrap &&
          !humanCompanyWrap.hidden &&
          !companyIdVal &&
          !slugVal
        ) {
          if (humanErr) {
            humanErr.textContent = "Please choose a company before sending your message.";
            humanErr.hidden = false;
          }
          humanCompanySel.focus();
          return;
        }
        const payload = isReply
          ? { message: bodyText }
          : {
              company_id: companyIdVal.includes("-") ? companyIdVal : "",
              company_slug: slugVal,
              channel_type: activeChannel,
              message: bodyText,
            };
        const res = await fetch(targetUrl, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrfToken,
            Accept: "application/json",
          },
          credentials: "same-origin",
          body: JSON.stringify(payload),
        });
        const contentType = res.headers.get("content-type") || "";
        const isJson = contentType.includes("application/json");
        const data = isJson ? await res.json().catch(() => null) : null;
        if (res.redirected || res.type === "opaqueredirect" || res.status === 401) {
          if (humanErr) {
            humanErr.textContent =
              (data && typeof data.error === "string" && data.error) ||
              "Your session has expired. Please sign in again and retry.";
            humanErr.hidden = false;
          }
        } else if (!isJson) {
          if (humanErr) {
            humanErr.textContent =
              res.status === 400
                ? "Your security session expired. Refresh the page and try again."
                : "Unexpected server response while sending message. Refresh and retry.";
            humanErr.hidden = false;
          }
        } else if (!res.ok || !data || !data.thread) {
          if (humanErr) {
            const errMsg =
              (data && typeof data.error === "string" && data.error) ||
              (data && data.error && typeof data.error.message === "string" && data.error.message) ||
              `Unable to send message (HTTP ${res.status}).`;
            humanErr.textContent = errMsg;
            humanErr.hidden = false;
          }
        } else {
          humanInput.value = "";
          renderHumanThread(data.thread);
          await loadConversationsFeed(data.thread.id, activeChannel);
        }
      } catch (_err) {
        if (humanErr) {
          humanErr.textContent = "Connection error while sending message.";
          humanErr.hidden = false;
        }
      } finally {
        humanBusy = false;
        humanSend.disabled = false;
      }
    };
    humanSend.addEventListener("click", submitHumanMsg);
    humanInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        submitHumanMsg();
      }
    });
  }
  if (unreadUrl) {
    refreshUnread();
    window.setInterval(refreshUnread, 15000);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) refreshUnread();
    });
  }
  if (feedUrl) {
    window.setInterval(() => {
      if (document.visibilityState === "visible") {
        if (composeMode && !activeThreadId) {
          if (humanInput && (humanInput === document.activeElement || (humanInput.value || "").trim())) {
            return;
          }
          loadConversationsFeed("__new__", composeChannel || activeChannel, composePreferredSlug, composeProvidedList);
          return;
        }
        loadConversationsFeed(activeThreadId, activeChannel);
      }
    }, 30000);
  }

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !panel.hidden) {
      setOpen(false);
    }
  });
});
