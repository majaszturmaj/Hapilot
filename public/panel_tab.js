// A permanent tab for the right-hand panel "📎 Źródła i pliki" (src/ui_panel.py).
// Chainlit's sidebar has no "reopen" control: its ← button drops the panel. This tab stays on the
// screen once an answer has sources or files. Closed panel: the tab sits on the right edge and
// reopens the panel on the answer viewed last. Open panel: the tab sits on the panel's left edge
// and minimises it. Loaded through custom_js in .chainlit/config.toml.
(function () {
  const LABEL = "📎 Źródła i pliki";
  const TITLE_ID = "side-view-title";

  // one "📎 Źródła i pliki" button under every answer with a panel turn, in order: button i = turn id i + 1
  const turnButtons = () =>
    [...document.querySelectorAll("button")].filter((b) => b.textContent.trim() === LABEL && !b.closest("#hapilot-panel-tab"));
  const panelTitle = () => {
    const el = document.getElementById(TITLE_ID);
    return el && el.textContent.includes(LABEL) && el.offsetParent !== null ? el : null;
  };

  const tab = document.createElement("button");
  tab.id = "hapilot-panel-tab";
  tab.type = "button";
  Object.assign(tab.style, {
    position: "fixed", top: "50%", right: "0", transform: "translateY(-50%)", zIndex: "40",
    writingMode: "vertical-rl", padding: "14px 7px", fontSize: "13px", fontWeight: "600", cursor: "pointer",
    border: "1px solid hsl(var(--border))", borderRight: "none", borderRadius: "8px 0 0 8px",
    background: "hsl(var(--primary))", color: "hsl(var(--primary-foreground))",
    boxShadow: "0 2px 8px rgba(0,0,0,.25)", display: "none",
  });

  function update() {
    const buttons = turnButtons();
    const title = panelTitle();
    tab.style.display = buttons.length || title ? "block" : "none";
    if (title) {
      const panel = title.closest("aside") || title.parentElement;
      tab.style.right = `${Math.max(0, window.innerWidth - panel.getBoundingClientRect().left)}px`;
      tab.textContent = "Zwiń ▸";
      tab.title = "Zwiń panel źródeł i plików";
    } else {
      tab.style.right = "0";
      tab.textContent = "◂ " + LABEL;
      tab.title = "Pokaż źródła i pliki";
    }
  }

  tab.addEventListener("click", () => {
    const title = panelTitle();
    if (title) {
      const close = title.querySelector("button");
      if (close) close.click();
    } else {
      const buttons = turnButtons();
      const wanted = Number(window.hapilotPanelTurn || 0);
      const button = (wanted && buttons[wanted - 1]) || buttons[buttons.length - 1];
      if (button) button.click();
    }
    setTimeout(update, 50);
  });

  function start() {
    document.body.appendChild(tab);
    let pending = false;
    new MutationObserver(() => {
      if (!pending) {
        pending = true;
        requestAnimationFrame(() => { pending = false; update(); });
      }
    }).observe(document.body, { childList: true, subtree: true });
    window.addEventListener("resize", update);
    update();
  }

  if (document.body) start();
  else document.addEventListener("DOMContentLoaded", start);
})();

// Link to the agent panel (/hapilot/admin, src/ui_admin.py) for logged-in users: placed in Chainlit's
// #header, before the "O Hapilocie" button (#readme-button); administrators see it labelled as such.
(function () {
  let canOpen = null;
  const link = document.createElement("a");
  link.id = "hapilot-admin-link";
  link.href = "/hapilot/admin";
  link.textContent = "🕸️ Panel agenta";
  Object.assign(link.style, {
    fontSize: "13px", fontWeight: "600", padding: "6px 12px", borderRadius: "9px", textDecoration: "none",
    border: "1px solid hsl(var(--border))", color: "hsl(var(--foreground))", marginRight: "6px", whiteSpace: "nowrap",
  });

  const signature = link.cloneNode();
  signature.id = "hapilot-signature-link";
  signature.href = "/hapilot/admin#signature";
  signature.textContent = "✍️ Mój podpis";
  signature.title = "Skan Twojego podpisu do dokumentów PDF";

  function place() {
    if (!canOpen || document.getElementById("hapilot-admin-link")) return;
    const about = document.getElementById("readme-button");  // Chainlit's "O Hapilocie" button in #header
    if (about && about.parentElement) {
      about.parentElement.insertBefore(signature, about);
      about.parentElement.insertBefore(link, signature);
    }
  }

  let checking = false;
  async function check() {
    if (checking) return;
    checking = true;
    try {
      const res = await fetch("/hapilot/admin/api/me", { credentials: "same-origin" });
      const me = res.ok ? await res.json() : null;
      canOpen = Boolean(me);  // any logged-in user may open the panel
      if (me) link.textContent = me.admin ? "⚙️ Panel agenta (administrator)" : "🕸️ Panel agenta";
    } catch (e) { canOpen = false; }
    checking = false;
    if (!canOpen) for (const id of ["hapilot-admin-link", "hapilot-signature-link"]) { const old = document.getElementById(id); if (old) old.remove(); }
    place();
  }

  // Chainlit logs in without reloading the page: a page first loaded at /login was told "not logged in", so the
  // check runs again whenever the header is drawn anew (after the login, or when Chainlit re-renders it).
  let header = null;
  function watch() {
    const about = document.getElementById("readme-button");
    if (about && about !== header) {
      header = about;
      if (!canOpen) { check(); return; }
    }
    if (canOpen) place();
  }

  function start() {
    check();
    new MutationObserver(watch).observe(document.body, { childList: true, subtree: true });
    window.addEventListener("focus", check);
  }

  if (document.body) start();
  else document.addEventListener("DOMContentLoaded", start);
})();

// A deleted chat leaves the screen (src/ui_history.py LEAVE_MESSAGE). Deleting the open chat, Chainlit 2.9.6 clears
// the screen, but while the delete request is on its way the page /thread/<id> opens the chat again; the server then
// tells every tab still showing the chat, and the tab opens a clean new chat. Chainlit hands such a message on with
// window.parent.postMessage, which is this window when Hapilot is not in a frame.
(function () {
  window.addEventListener("message", (event) => {
    if (event.source !== window || event.origin !== window.location.origin) return;
    if (event.data && event.data.hapilot === "chat_deleted") window.location.replace("/");
  });
})();
