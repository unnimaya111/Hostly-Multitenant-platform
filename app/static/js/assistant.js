/* Hostly AI Assistant UI controller (CSP-compliant external script, safe DOM textContent rendering). */
document.addEventListener("DOMContentLoaded", () => {
  const fab = document.getElementById("ha-fab");
  const panel = document.getElementById("ha-panel");
  const closeBtn = document.getElementById("ha-close");
  const accBtn = document.getElementById("ha-acc-btn");
  const accBox = document.getElementById("ha-acc");
  const log = document.getElementById("ha-log");
  const chips = document.getElementById("ha-chips");
  const form = document.getElementById("ha-form");
  const input = document.getElementById("ha-input");
  const sendBtn = document.getElementById("ha-send");
  if (!fab || !panel || !log || !form || !input) return;

  const endpoint = panel.getAttribute("data-endpoint") || "";
  const csrfToken = panel.getAttribute("data-csrf") || "";
  const persisted = panel.getAttribute("data-persisted") === "true";
  let conversationToken = "";
  let busy = false;

  const appendMessage = (kindClass, text, sources) => {
    const msg = document.createElement("div");
    msg.className = `ha-m ${kindClass}`;
    msg.textContent = text;

    if (Array.isArray(sources) && sources.length) {
      const srcWrap = document.createElement("div");
      srcWrap.className = "ha-src";
      sources.forEach((src) => {
        if (!src || !src.title) return;
        const badge = document.createElement("span");
        const vis = src.visibility ? ` (${src.visibility})` : "";
        badge.textContent = `Source: ${src.title}${vis}`;
        srcWrap.appendChild(badge);
      });
      if (srcWrap.children.length) msg.appendChild(srcWrap);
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
    if (sendBtn) sendBtn.disabled = true;
    appendMessage("u", text);

    const payload = { message: text };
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
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        appendMessage("r", data.error || "Unable to process message right now.");
      } else {
        if (persisted && data.conversation_token) {
          conversationToken = data.conversation_token;
        }
        const kind = data.role === "refusal" ? "r" : "a";
        appendMessage(kind, data.reply || "", data.sources || []);
      }
    } catch (_err) {
      appendMessage("r", "Connection error while contacting the assistant.");
    } finally {
      busy = false;
      if (sendBtn) sendBtn.disabled = false;
      input.focus();
    }
  };

  fab.addEventListener("click", () => {
    setOpen(panel.hidden);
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

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !panel.hidden) {
      setOpen(false);
    }
  });
});
