/* Hapilot agent panel — the "👥 Użytkownicy" tab (administrators): accounts of the chat, new passwords, admin rights;
   and "🔑 Moje hasło" in the top bar (everyone). API: /hapilot/admin/api/users…, /api/me/password
   (src/ui_admin.py → src/ui_users.py). Helpers come from admin.js. A generated password is shown once, in a dialog. */
(() => {
  "use strict";

  const A = window.HapilotAdmin;
  const { h, api, toast, confirmDialog, openModal, closeModal, fmtDate } = A;
  const $ = (sel, root = document) => root.querySelector(sel);
  const NAME = /^[a-z][a-z0-9._-]{1,31}$/;
  const state = { data: null, min: 10 };

  // ------------------------------------------------------------------ dialogs
  function passwordFields(label = "Nowe hasło") {
    const first = h("input", { type: "password", autocomplete: "new-password", minlength: state.min, maxlength: 200 });
    const second = h("input", { type: "password", autocomplete: "new-password", maxlength: 200 });
    const box = h("div", { class: "users-pw" },
      h("div", { class: "field" }, h("label", {}, label), first,
        h("div", { class: "hint" }, `Co najmniej ${state.min} znaków.`)),
      h("div", { class: "field" }, h("label", {}, "Powtórz hasło"), second));
    return { box, first, second };
  }

  // "generate" (default) or "type"; returns { node, read() → password | "" (generate) | null (invalid, toast shown) }
  function passwordChoice(label) {
    const fields = passwordFields(label);
    fields.box.hidden = true;
    const radio = (value, label, checked) => h("label", { class: "users-radio" },
      h("input", { type: "radio", name: "pw-mode", value, checked, onchange: () => { fields.box.hidden = value !== "type"; if (value === "type") fields.first.focus(); } }),
      label);
    const node = h("div", { class: "users-choice" },
      radio("generate", "Wygeneruj hasło (pokażę je raz, przekażesz je użytkownikowi)", true),
      radio("type", "Ustal hasło samodzielnie", false),
      fields.box);
    const read = () => {
      if (fields.box.hidden) return "";
      const pw = fields.first.value;
      if (pw.length < state.min) { toast(`Hasło musi mieć co najmniej ${state.min} znaków.`, "error"); return null; }
      if (pw !== fields.second.value) { toast("Hasła się różnią.", "error"); return null; }
      return pw;
    };
    return { node, read };
  }

  function dialog(title, subtitle, body, okLabel, onOk, danger = false) {
    const ok = h("button", { class: `btn ${danger ? "danger" : "primary"}`, type: "submit" }, okLabel);
    const form = h("form", { onsubmit: async (ev) => { ev.preventDefault(); ok.disabled = true; try { await onOk(); } finally { ok.disabled = false; } } },
      h("div", { class: "modal-head" }, h("div", {}, h("h3", {}, title), subtitle ? h("p", {}, subtitle) : null)),
      h("div", { class: "modal-body users-form" }, body),
      h("div", { class: "modal-foot" }, h("button", { class: "btn", type: "button", onclick: closeModal }, "Anuluj"), ok));
    openModal(form, true);
  }

  function showPassword(name, password) {
    const box = h("input", { class: "users-secret mono", type: "text", value: password, readonly: true, onfocus: (ev) => ev.target.select() });
    const copy = async () => {
      try { await navigator.clipboard.writeText(password); toast("Skopiowano hasło.", "success"); }
      catch (e) { box.focus(); box.select(); toast("Zaznaczyłem hasło — skopiuj je skrótem Ctrl+C.", ""); }
    };
    openModal(h("div", {},
      h("div", { class: "modal-head" }, h("div", {}, h("h3", {}, `🔑 Hasło dla „${name}”`),
        h("p", {}, "Przekaż je użytkownikowi bezpiecznie, najlepiej osobiście."))),
      h("div", { class: "modal-body" },
        h("div", { class: "users-secret-row" }, box, h("button", { class: "btn", type: "button", onclick: copy }, "📋 Kopiuj")),
        h("p", { class: "muted small" }, "Po zamknięciu tego okna hasła nie będzie już widać nigdzie w panelu. ",
          "Gdy się zgubi, nadaj nowe. Użytkownik może je później zmienić przyciskiem „🔑 Moje hasło” w panelu agenta.")),
      h("div", { class: "modal-foot" }, h("button", { class: "btn primary", type: "button", onclick: closeModal }, "Gotowe"))), true);
  }

  // ------------------------------------------------------------------ actions (administrators)
  function addUser() {
    const login = h("input", { type: "text", autocomplete: "off", spellcheck: "false", maxlength: 32, placeholder: "np. jan.kowalski" });
    const isAdmin = h("input", { type: "checkbox" });
    const pw = passwordChoice("Hasło");
    dialog("＋ Nowy użytkownik", "Konto działa od razu — bez restartu.",
      [h("div", { class: "field" }, h("label", {}, "Login"), login,
         h("div", { class: "hint" }, "2–32 znaki: małe litery bez polskich znaków, cyfry oraz . _ - (na początku litera).")),
       h("label", { class: "users-check" }, isAdmin, h("span", {}, h("b", {}, "Administrator"),
         h("span", { class: "muted" }, " — zarządza kontami, bazą wiedzy i wyglądem, widzi cały dziennik zmian"))),
       pw.node],
      "Utwórz konto", async () => {
        const name = login.value.trim().toLowerCase();
        if (!NAME.test(name)) { toast("Login: 2–32 znaki, małe litery bez polskich znaków, cyfry oraz . _ - (na początku litera).", "error"); return; }
        const password = pw.read();
        if (password === null) return;
        let res;
        try { res = await api("/users", { method: "POST", body: { name, admin: isAdmin.checked, password } }); }
        catch (err) { toast(err.message, "error"); return; }
        state.data = res;
        render();
        if (res.password) showPassword(res.name, res.password);
        else { closeModal(); toast(`Utworzono konto „${res.name}”.`, "success"); }
      });
  }

  function resetPassword(user) {
    const pw = passwordChoice();
    dialog(`🔑 Nowe hasło dla „${user.name}”`, "Obecne hasło przestanie działać, a otwarte okna czatu tego użytkownika zostaną zamknięte.",
      [pw.node], "Ustaw nowe hasło", async () => {
        const password = pw.read();
        if (password === null) return;
        let res;
        try { res = await api(`/users/${encodeURIComponent(user.name)}/password`, { method: "PUT", body: { password } }); }
        catch (err) { toast(err.message, "error"); return; }
        state.data = res;
        render();
        if (res.password) showPassword(res.name, res.password);
        else { closeModal(); toast(`Ustawiono nowe hasło dla „${res.name}”.`, "success"); }
      });
  }

  async function toggleAdmin(user) {
    const on = !user.admin;
    const ok = await confirmDialog(on
      ? { title: `Nadać „${user.name}” uprawnienia administratora?`, confirmLabel: "Nadaj",
          text: "Administrator zarządza kontami, bazą wiedzy, wspólnymi szablonami i wyglądem aplikacji oraz widzi cały dziennik zmian." }
      : { title: `Odebrać „${user.name}” uprawnienia administratora?`, confirmLabel: "Odbierz", danger: true,
          text: "Konto zostaje, ale bez zakładek i zmian dostępnych tylko dla administratorów." });
    if (!ok) return;
    try { state.data = await api(`/users/${encodeURIComponent(user.name)}/admin`, { method: "PUT", body: { admin: on } }); }
    catch (err) { toast(err.message, "error"); return; }
    render();
    toast(on ? `„${user.name}” jest teraz administratorem.` : `Odebrano uprawnienia administratora „${user.name}”.`, "success");
  }

  async function deleteUser(user) {
    const ok = await confirmDialog({ title: `Usunąć konto „${user.name}”?`, confirmLabel: "Usuń konto", danger: true,
      text: "Użytkownik nie zaloguje się już, a jego otwarte okna czatu zostaną zamknięte. Jego rozmowy, pliki, szablony i podpis "
        + "zostają na serwerze — nowe konto o tej samej nazwie znów je zobaczy." });
    if (!ok) return;
    try { state.data = await api(`/users/${encodeURIComponent(user.name)}`, { method: "DELETE" }); }
    catch (err) { toast(err.message, "error"); return; }
    render();
    toast(`Usunięto konto „${user.name}”.`, "success");
  }

  // ------------------------------------------------------------------ own password (everyone)
  function changeOwn() {
    const current = h("input", { type: "password", autocomplete: "current-password", maxlength: 200 });
    const fields = passwordFields();
    dialog("🔑 Zmiana hasła", "Po zmianie zaloguj się ponownie — także w innych otwartych oknach i na innych urządzeniach.",
      [h("div", { class: "field" }, h("label", {}, "Obecne hasło"), current), fields.box],
      "Zmień hasło", async () => {
        const password = fields.first.value;
        if (password.length < state.min) { toast(`Hasło musi mieć co najmniej ${state.min} znaków.`, "error"); return; }
        if (password !== fields.second.value) { toast("Hasła się różnią.", "error"); return; }
        try { await api("/me/password", { method: "PUT", body: { current: current.value, password } }); }
        catch (err) { toast(err.message, "error"); return; }
        closeModal();
        toast("Hasło zmienione. Za chwilę przejdziesz do logowania.", "success");
        setTimeout(async () => {
          try { await fetch("/logout", { method: "POST", credentials: "same-origin" }); } catch (e) { /* the cookie is refused anyway */ }
          location.href = "/login";
        }, 1800);
      });
  }

  // ------------------------------------------------------------------ table
  function when(iso, who) {
    return iso ? h("span", {}, fmtDate(iso), who ? h("span", { class: "muted" }, ` · ${who}`) : null) : h("span", { class: "muted" }, "—");
  }

  function row(u) {
    const role = u.admin
      ? h("span", { class: "role-badge admin", title: u.admin_fixed ? "Ustawione w konfiguracji serwera (HAPILOT_UI_ADMINS)" : null },
          u.admin_fixed ? "🔒 administrator" : "administrator")
      : h("span", { class: "role-badge" }, "użytkownik");
    const actions = u.you
      ? [h("span", { class: "muted small", title: "Własne hasło zmienisz przyciskiem „🔑 Moje hasło” u góry." }, "Twoje konto")]
      : u.admin_fixed
        ? [h("span", { class: "muted small", title: "Hasło zmienia właściciel („🔑 Moje hasło”) albo serwer (hapilotctl add-user)." },
             "ustawione w konfiguracji")]
        : [h("button", { class: "btn small", onclick: () => resetPassword(u) }, "🔑 Nowe hasło"),
           h("button", { class: "btn small", onclick: () => toggleAdmin(u) }, u.admin ? "Odbierz administratora" : "Nadaj administratora"),
           h("button", { class: "btn small danger-ghost", onclick: () => deleteUser(u) }, "🗑️ Usuń")];
    return h("tr", {},
      h("td", {}, h("b", {}, u.name), u.you ? h("span", { class: "chip users-you" }, "Ty") : null),
      h("td", {}, role),
      h("td", { class: "users-when" }, when(u.created, u.created_by)),
      h("td", { class: "users-when" }, when(u.password_changed, u.password_changed_by)),
      h("td", { class: "users-actions" }, actions));
  }

  function render() {
    const root = $("#users-root");
    const d = state.data;
    if (!d) { root.replaceChildren(h("p", { class: "muted" }, "Wczytuję…")); return; }
    state.min = d.min_password || state.min;
    root.replaceChildren(
      h("div", { class: "kb-head" },
        h("div", {}, h("h2", {}, "👥 Użytkownicy"),
          h("p", { class: "muted" }, "Konta, które mogą logować się do czatu. Nowe konto działa od razu. Nowe hasło albo usunięcie konta "
            + "kończy jego otwarte sesje. Administratorów oznaczonych 🔒 ustawia konfiguracja serwera (HAPILOT_UI_ADMINS).")),
        h("div", { class: "kb-head-actions" }, h("button", { class: "btn primary", onclick: addUser }, "＋ Dodaj użytkownika"))),
      h("div", { class: "kb-table-wrap users-table" },
        h("table", { class: "kb-table" },
          h("thead", {}, h("tr", {}, ["Login", "Rola", "Utworzone", "Hasło zmienione", ""].map((t) => h("th", {}, t)))),
          h("tbody", {}, d.users.map(row)))),
      h("p", { class: "muted small users-note" }, "Daty „—” mają konta założone przed wprowadzeniem tej zakładki."));
  }

  async function open() {
    try { state.data = await api("/users"); } catch (err) { toast(err.message, "error"); return; }
    render();
  }

  async function init() {
    $("#top-password").onclick = changeOwn;
    let me;
    try { me = await api("/me"); } catch (e) { return; }
    if (me.admin) $("#users-tab").hidden = false;
  }

  window.HapilotUsers = { open, changeOwn };
  init();
})();
