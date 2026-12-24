(() => {
  // ---------- Langue : les textes s'écrivent en français, la page fournit leur traduction (data-i18n sur <html>) ----------
  let words = {};
  try { words = JSON.parse(document.documentElement.dataset.i18n || "{}"); } catch { words = {}; }
  const T = (text, values) => (words[text] || text).replace(/\{(\w+)\}/g, (all, key) => (values && key in values ? values[key] : all));

  // ---------- Confort : ombre de l'en-tête au défilement, barre de chargement entre deux pages ----------
  const top = document.querySelector(".top");
  const shade = () => top && top.classList.toggle("scrolled", window.scrollY > 8);
  window.addEventListener("scroll", shade, { passive: true }); shade();
  const loader = document.createElement("div"); loader.className = "loading-bar"; document.body.append(loader);
  const loading = (on) => document.documentElement.classList.toggle("is-loading", on);
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("a[href]");
    if (!a || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey || a.target || a.hasAttribute("download")) return;
    const url = new URL(a.href, location.href);
    if (url.origin !== location.origin || (url.pathname === location.pathname && url.search === location.search)) return;
    loading(true);
  });
  document.addEventListener("submit", (e) => { if (!e.defaultPrevented) loading(true); });
  window.addEventListener("pageshow", () => loading(false));

  // ---------- Notifications : fermeture, et disparition des simples confirmations ----------
  document.querySelectorAll(".toasts .flash").forEach((toast) => {
    const close = document.createElement("button");
    close.type = "button"; close.className = "close"; close.textContent = "✕";
    close.setAttribute("aria-label", T("Fermer le message"));
    const hide = () => { toast.classList.add("gone"); setTimeout(() => toast.remove(), 250); };
    close.addEventListener("click", hide);
    toast.append(close);
    if (toast.classList.contains("ok")) setTimeout(hide, 7000);
  });

  // ---------- Temps restant à côté d'une date ----------
  const relative = (seconds) => {
    const past = seconds < 0, s = Math.abs(seconds);
    const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
    const text = d >= 2 ? T("{d} j", { d }) : d === 1 ? T("1 j {h} h", { h }) : h >= 1 ? T("{h} h {m}", { h, m: (m < 10 ? "0" : "") + m })
      : T("{m} min", { m: Math.max(1, m) });
    return past ? T("il y a {delay}", { delay: text }) : T("dans {delay}", { delay: text });
  };
  document.querySelectorAll("time[data-ts]").forEach((el) => {
    const seconds = +el.dataset.ts - Date.now() / 1000;
    if (Math.abs(seconds) > 60 * 86400) return;
    const note = document.createElement("span");
    note.className = "rel" + (seconds > 0 && seconds < 86400 ? " soon" : "");
    note.textContent = " (" + relative(seconds) + ")";
    el.append(note);
  });

  // ---------- Formulaires ----------
  // Confirmation avant une action destructrice
  // (une fenêtre du site plutôt que celle du navigateur ; `window.confirm` reste le repli)
  const ask = (message, danger) => new Promise((resolve) => {
    if (!window.HTMLDialogElement) return resolve(window.confirm(message));
    const box = document.createElement("dialog");
    box.className = "confirm";
    const text = document.createElement("p"); text.textContent = message;
    const row = document.createElement("div"); row.className = "actions";
    const no = document.createElement("button"); no.type = "button"; no.className = "btn ghost"; no.textContent = T("Annuler");
    const yes = document.createElement("button"); yes.type = "button"; yes.className = "btn " + (danger ? "danger" : "gold"); yes.textContent = T("Confirmer");
    row.append(no, yes); box.append(text, row); document.body.append(box);
    const done = (answer) => { box.close(); box.remove(); resolve(answer); };
    no.addEventListener("click", () => done(false));
    yes.addEventListener("click", () => done(true));
    box.addEventListener("cancel", (e) => { e.preventDefault(); done(false); });
    box.addEventListener("click", (e) => { if (e.target === box) done(false); });
    box.showModal(); yes.focus();
  });
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    let agreed = false;
    form.addEventListener("submit", (e) => {
      if (agreed) { agreed = false; return; }
      e.preventDefault();
      e.stopImmediatePropagation();
      const submitter = e.submitter;
      ask(form.dataset.confirm, !!form.querySelector(".danger")).then((yes) => {
        if (!yes) return;
        agreed = true;
        if (form.requestSubmit) form.requestSubmit(submitter); else form.submit();
      });
    });
  });
  // Un seul envoi : le bouton se grise le temps que la page réponde
  document.querySelectorAll("form[method=post]").forEach((form) => {
    form.addEventListener("submit", (e) => {
      if (e.defaultPrevented) return;
      setTimeout(() => form.querySelectorAll("button").forEach((b) => { b.disabled = true; b.classList.add("busy"); }), 0);
    });
  });
  window.addEventListener("pageshow", () => {
    document.querySelectorAll("button.busy").forEach((b) => { b.disabled = false; b.classList.remove("busy"); });
  });
  // Liste qui s'enregistre dès qu'on change de valeur
  document.querySelectorAll("[data-autosubmit]").forEach((el) => {
    el.addEventListener("change", () => el.form.requestSubmit ? el.form.requestSubmit() : el.form.submit());
    el.form.querySelectorAll("[data-autosubmit-hide]").forEach((b) => { b.hidden = true; });
  });

  // Sans accents ni majuscules : « epee » trouve « Épée »
  const fold = (text) => String(text).normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

  // Liste longue : on tape quelques lettres au lieu de faire défiler
  document.querySelectorAll("select[data-combo]").forEach((select) => {
    const options = Array.from(select.options).filter((o) => o.value !== "").map((o) => ({ value: o.value, label: o.textContent.trim(), key: fold(o.textContent) }));
    const box = document.createElement("div"); box.className = "combo";
    const input = document.createElement("input");
    input.type = "text"; input.autocomplete = "off"; input.placeholder = select.dataset.combo;
    input.setAttribute("role", "combobox"); input.setAttribute("aria-autocomplete", "list"); input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-label", select.getAttribute("aria-label") || select.dataset.combo);
    if (select.id) { input.id = select.id; select.removeAttribute("id"); }
    const required = select.required; select.required = false;
    const list = document.createElement("ul"); list.setAttribute("role", "listbox"); list.hidden = true;
    select.hidden = true; select.before(box); box.append(input, list, select);
    let shown = [], active = -1;
    const check = () => input.setCustomValidity(required && !select.value ? T("Choisissez une ligne de la liste.") : "");
    const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); };
    const choose = (option) => {
      select.value = option.value; input.value = option.label; check(); close();
      select.dispatchEvent(new Event("change", { bubbles: true }));
    };
    const open = () => {
      const q = fold(input.value.trim());
      shown = options.filter((o) => o.key.includes(q)).slice(0, 40); active = shown.length ? 0 : -1;
      list.replaceChildren(...shown.map((o, i) => {
        const li = document.createElement("li"); li.setAttribute("role", "option"); li.textContent = o.label;
        if (i === active) li.className = "on";
        li.addEventListener("mousedown", (e) => { e.preventDefault(); choose(o); });
        return li;
      }));
      if (!shown.length) { const li = document.createElement("li"); li.className = "none"; li.textContent = T("Aucun résultat"); list.append(li); }
      list.hidden = false; input.setAttribute("aria-expanded", "true");
    };
    const move = (step) => {
      if (list.hidden) { open(); return; }
      if (!shown.length) return;
      active = (active + step + shown.length) % shown.length;
      Array.from(list.children).forEach((li, i) => li.classList.toggle("on", i === active));
      list.children[active].scrollIntoView({ block: "nearest" });
    };
    input.addEventListener("focus", open);
    input.addEventListener("input", () => { select.value = ""; check(); open(); });
    input.addEventListener("blur", () => { close(); if (!select.value) input.value = ""; });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { e.preventDefault(); move(1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); move(-1); }
      else if (e.key === "Escape") close();
      else if (e.key === "Enter" && !list.hidden && shown[active]) { e.preventDefault(); choose(shown[active]); }
    });
    const current = options.find((o) => o.value === select.value);
    if (current) input.value = current.label;
    check();
  });

  // Ajout d'un objet au butin : on cherche par nom sur ForeverDB, un clic remplit le formulaire
  document.querySelectorAll("[data-item-search]").forEach((input) => {
    const list = input.parentElement.querySelector("ul"), form = input.closest("form");
    let timer = null, last = "";
    const close = () => { list.hidden = true; };
    const fill = (item) => {
      form.elements.name.value = item.name; form.elements.item_id.value = item.id;
      if (item.quality !== null) form.elements.quality.value = String(item.quality);
      if (item.slot) form.elements.slot.value = item.slot;
      input.value = ""; close(); form.elements.boss.focus();
    };
    const show = (items, note) => {
      list.replaceChildren(...items.map((item) => {
        const li = document.createElement("li"); li.setAttribute("role", "option");
        li.textContent = item.name + (item.slot ? " — " + item.slot : "");
        li.className = "q" + (item.quality === null ? 1 : item.quality);
        li.addEventListener("mousedown", (e) => { e.preventDefault(); fill(item); });
        return li;
      }));
      if (!items.length) { const li = document.createElement("li"); li.className = "none"; li.textContent = note; list.append(li); }
      list.hidden = false;
    };
    input.addEventListener("input", () => {
      const q = input.value.trim();
      clearTimeout(timer);
      if (q.length < 3) { close(); return; }
      timer = setTimeout(async () => {
        last = q;
        try {
          const r = await fetch(input.dataset.itemSearch + "?q=" + encodeURIComponent(q), { credentials: "same-origin" });
          const data = await r.json();
          if (last === q) show(data.items || [], data.error || T("Aucun objet trouvé : saisissez son numéro ci-dessous."));
        } catch { show([], T("Recherche indisponible : saisissez l'objet à la main.")); }
      }, 350);
    });
    input.addEventListener("blur", close);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") e.preventDefault(); if (e.key === "Escape") close(); });
  });

  // Téléphone : la barre d'onglets défile ; l'onglet de la page en cours est amené à l'écran
  const tab = document.querySelector(".nav a.on");
  if (tab) tab.parentElement.scrollLeft = Math.max(0, tab.offsetLeft - tab.parentElement.offsetLeft - 40);

  // Roster : la réponse du joueur ne se change qu'en cochant « Forcer » ; la décision ne s'ouvre que s'il vient
  document.querySelectorAll("select[data-answer]").forEach((answer) => {
    const row = answer.closest("tr"), force = row.querySelector("[data-force]"), decision = row.querySelector("[data-decision]");
    const initial = answer.value;
    const sync = () => {
      answer.disabled = !force.checked;
      if (!force.checked) answer.value = initial;
      decision.disabled = answer.value !== "present";
    };
    force.addEventListener("change", sync);
    answer.addEventListener("change", sync);
    sync();
  });

  // Roster : compteur vivant de la composition, et classement en lot de ceux qui restent à classer
  document.querySelectorAll("[data-roster-tally]").forEach((tools) => {
    const form = tools.closest("form"), size = parseInt(tools.dataset.size, 10) || 0;
    const count = () => {
      const n = { tank: 0, heal: 0, dps: 0, bench: 0, out: 0, todo: 0 };
      form.querySelectorAll("select[data-decision]").forEach((decision) => {
        if (decision.disabled) return;
        const role = decision.closest("tr").querySelector("[data-role]").value;
        if (decision.value === "confirmed") n[role === "tank" || role === "heal" ? role : "dps"]++;
        else if (decision.value === "bench") n.bench++;
        else if (decision.value === "out") n.out++;
        else n.todo++;
      });
      n.total = n.tank + n.heal + n.dps;
      Object.keys(n).forEach((key) => { tools.querySelector(`[data-n="${key}"]`).textContent = n[key]; });
      tools.querySelector(".tally").classList.toggle("over", size > 0 && n.total > size);
    };
    form.addEventListener("change", count);
    tools.querySelectorAll("[data-bulk]").forEach((button) => button.addEventListener("click", () => {
      form.querySelectorAll("select[data-decision]").forEach((decision) => {
        if (!decision.disabled && decision.value === "signed") decision.value = button.dataset.bulk;
      });
      form.dispatchEvent(new Event("change", { bubbles: true }));
    }));
    count();
  });

  // Un bouton qui mène à un volet replié l'ouvre
  document.querySelectorAll("[data-open]").forEach((link) => link.addEventListener("click", () => {
    const target = document.getElementById(link.dataset.open);
    if (target) target.open = true;
  }));

  // Modifications non enregistrées : le bouton d'enregistrement le signale, la page prévient avant d'être quittée
  document.querySelectorAll("form[data-guard]").forEach((form) => {
    let dirty = false, sending = false;
    const mark = () => {
      if (dirty) return;
      dirty = true;
      form.querySelectorAll("button.gold, button:not([name])").forEach((b) => b.classList.add("pulse"));
    };
    form.addEventListener("input", mark);
    form.addEventListener("change", mark);
    form.addEventListener("submit", () => { sending = true; });
    window.addEventListener("beforeunload", (e) => { if (dirty && !sending) { e.preventDefault(); e.returnValue = ""; } });
  });

  // Petit formulaire replié : le curseur va dans son premier champ à l'ouverture
  document.querySelectorAll("details.mini").forEach((details) => {
    details.addEventListener("toggle", () => {
      const field = details.open && details.querySelector("input:not([type=hidden]), select:not([hidden])");
      if (field) field.focus();
    });
  });

  // Filtre de liste
  document.querySelectorAll("[data-filter]").forEach((input) => {
    input.addEventListener("input", () => {
      const q = fold(input.value.trim());
      let shown = 0;
      document.querySelectorAll("[data-search]").forEach((el) => {
        el.hidden = q !== "" && !fold(el.dataset.search).includes(q);
        if (!el.hidden) shown++;
      });
      document.querySelectorAll("[data-boss]").forEach((boss) => {
        boss.hidden = !boss.querySelector("[data-search]:not([hidden])");
        if (boss.tagName === "DETAILS") boss.open = q !== "";  // un filtre déplie les boss qui répondent
      });
      document.querySelectorAll("[data-filter-empty]").forEach((el) => { el.hidden = shown > 0; });
    });
  });

  // Copie de la chaîne Gargul
  document.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const text = document.querySelector(btn.dataset.copy).textContent.trim();
      try { await navigator.clipboard.writeText(text); btn.textContent = T("Copié ✓"); }
      catch { window.getSelection().selectAllChildren(document.querySelector(btn.dataset.copy)); }
    });
  });

  // Création d'un raid : propose la fermeture des réserves trois heures avant le début
  const start = document.querySelector("#starts_at"), lock = document.querySelector("#lock_at[data-suggest]");
  if (start && lock) {
    let touched = false;
    lock.addEventListener("input", () => { touched = true; });
    start.addEventListener("change", () => {
      if (touched || !start.value) return;
      const d = new Date(start.value);
      d.setHours(d.getHours() - 3);
      const pad = (n) => String(n).padStart(2, "0");
      lock.value = d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + "T" + pad(d.getHours()) + ":" + pad(d.getMinutes());
    });
  }

  // Plusieurs raids depuis le calendrier : un jour coché s'allume, un jour de la semaine coche tout le mois,
  // et le bouton dit combien de raids partent.
  const bulk = document.querySelector("#bulk");
  if (bulk) {
    const boxes = [...document.querySelectorAll('input[name="days"][form="bulk"]')];
    const submit = bulk.querySelector("[data-bulk-submit]");
    const refresh = () => {
      boxes.forEach((b) => b.closest(".cal-day").classList.toggle("picked", b.checked));
      const n = boxes.filter((b) => b.checked).length;
      submit.textContent = n ? T("Créer {n} raid(s)", { n }) : T("Créer les raids");
      submit.disabled = !n;
    };
    boxes.forEach((b) => b.addEventListener("change", refresh));
    document.querySelectorAll("[data-pick-dow]").forEach((head) => head.addEventListener("click", () => {
      const same = boxes.filter((b) => b.dataset.dow === head.dataset.pickDow);
      const all = same.length && same.every((b) => b.checked);
      same.forEach((b) => { b.checked = !all; });
      refresh();
    }));
    refresh();
  }

  // ---------- Choix des réserves ----------
  const picker = document.querySelector("[data-picker]");
  if (picker) {
    const max = +picker.dataset.tokens, maxSame = +picker.dataset.maxSame, locked = picker.dataset.locked === "1";
    const items = JSON.parse(picker.dataset.items);
    const initial = JSON.parse(picker.dataset.chosen);
    let chosen = initial.slice();
    const slots = picker.querySelector("[data-slots]"), inputs = picker.querySelector("[data-inputs]");
    const count = picker.querySelector("[data-count]"), dirtyNote = picker.querySelector("[data-dirty]");
    const save = picker.querySelector("[data-save]");
    const buttons = Array.from(document.querySelectorAll("[data-pick]"));
    const isDirty = () => chosen.slice().sort().join(",") !== initial.slice().sort().join(",");
    let submitting = false;

    const draw = () => {
      slots.replaceChildren(); inputs.replaceChildren();
      for (let i = 0; i < max; i++) {
        const slot = document.createElement("div");
        slot.className = "slot";
        if (chosen[i] !== undefined) {
          const it = items[chosen[i]] || { name: T("Objet {id}", { id: chosen[i] }), q: 1, bonus: 0 };
          slot.classList.add("full");
          if (draw.shown !== undefined && i >= draw.shown) slot.classList.add("pop");
          const label = document.createElement("span");
          label.className = "item q" + it.q;
          label.textContent = it.name;
          slot.append(label);
          if (it.bonus) {
            const tag = document.createElement("span");
            tag.className = "tag bonus"; tag.textContent = "+" + it.bonus;
            slot.append(tag);
          }
          if (!locked) {
            const del = document.createElement("button");
            del.type = "button"; del.textContent = "✕"; del.title = T("Retirer cette réserve");
            del.setAttribute("aria-label", T("Retirer {name}", { name: it.name }));
            del.addEventListener("click", () => { chosen.splice(i, 1); draw(); });
            slot.append(del);
          }
          const hidden = document.createElement("input");
          hidden.type = "hidden"; hidden.name = "item_ids"; hidden.value = chosen[i];
          inputs.append(hidden);
        } else {
          slot.textContent = locked ? T("Jeton {n} non utilisé", { n: i + 1 }) : T("Jeton {n} libre", { n: i + 1 });
        }
        slots.append(slot);
      }
      draw.shown = chosen.length;
      if (count) count.textContent = chosen.length + "/" + max;
      // Un bonus acquis sur un objet qu'on ne réserve pas : le dire avant l'enregistrement.
      const forgot = picker.querySelector("[data-forgotten]");
      if (forgot) {
        const names = Object.keys(items).filter((id) => items[id].bonus && items[id].ok !== false && !chosen.includes(+id))
          .map((id) => items[id].name + " (+" + items[id].bonus + ")");
        forgot.hidden = locked || !names.length;
        forgot.textContent = names.length ? T("Bonus non repris : {names}. ", { names: names.join(", ") }) + forgot.dataset.text : "";
      }
      const dirty = isDirty();
      picker.classList.toggle("dirty", dirty);
      if (dirtyNote) dirtyNote.hidden = !dirty;
      if (save) save.classList.toggle("pulse", dirty);
      // Chaque ligne de la table dit où on en est : réservé, encore possible, ou plus de jeton.
      buttons.forEach((btn) => {
        const id = +btn.dataset.pick, mine = chosen.filter((x) => x === id).length;
        const row = btn.closest(".loot-row");
        if (row) row.classList.toggle("picked", mine > 0);
        if (mine && (mine >= maxSame || chosen.length >= max)) { btn.textContent = T("✓ Retirer"); btn.disabled = false; btn.title = T("Retirer cette réserve"); }
        else if (chosen.length >= max) { btn.textContent = T("Réserver"); btn.disabled = true; btn.title = T("Tous vos jetons sont posés : retirez-en un d'abord."); }
        else { btn.textContent = mine ? T("+ Encore un jeton") : T("Réserver"); btn.disabled = false; btn.title = ""; }
      });
    };
    buttons.forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = +btn.dataset.pick, mine = chosen.filter((x) => x === id).length;
        if (mine && (mine >= maxSame || chosen.length >= max)) chosen.splice(chosen.lastIndexOf(id), 1);
        else if (chosen.length < max) chosen.push(id);
        draw();
      });
    });
    picker.querySelector("form").addEventListener("submit", () => { submitting = true; });
    window.addEventListener("beforeunload", (e) => { if (isDirty() && !submitting) { e.preventDefault(); e.returnValue = ""; } });
    draw();
  }

  // ---------- Attribution en direct : total = jet + bonus, meilleur total mis en avant ----------
  const live = document.querySelector("[data-live]");
  if (live) {
    const add = live.dataset.mode === "add";
    const rolls = Array.from(live.querySelectorAll("input.roll"));
    const tie = live.querySelector("[data-tie]");
    const update = () => {
      // Le meilleur total est mis en avant ; à égalité, personne ne l'est et un mot demande de relancer.
      let best = -1, bestRows = [];
      live.querySelectorAll("tr[data-bonus]").forEach((row) => {
        const roll = parseInt(row.querySelector("input.roll").value, 10);
        const cell = row.querySelector(".total");
        row.classList.remove("winner", "tied");
        if (Number.isNaN(roll)) { cell.textContent = "—"; return; }
        const total = roll + (add ? +row.dataset.bonus : 0);
        cell.textContent = total;
        if (total > best) { best = total; bestRows = [row]; } else if (total === best) bestRows.push(row);
      });
      live.classList.toggle("rolled", best >= 0);
      bestRows.forEach((row) => row.classList.add(bestRows.length > 1 ? "tied" : "winner"));
      if (tie) tie.hidden = bestRows.length < 2;
    };
    rolls.forEach((input, index) => {
      input.addEventListener("input", update);
      // Entrée passe au jet suivant au lieu d'attribuer tout de suite
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && rolls[index + 1]) { e.preventDefault(); rolls[index + 1].focus(); }
      });
    });
    if (rolls[0]) rolls[0].focus();
  }

  // ---------- Simulateur de bonus ----------
  const sim = document.querySelector("[data-sim]");
  if (sim) {
    const form = sim.closest("form") || document.querySelector("form[data-rules]");
    const val = (name) => form.elements[name] ? form.elements[name].value : "";
    const num = (name) => parseFloat(String(val(name)).replace(",", ".")) || 0;
    const bonus = (n) => {
      let v = 0;
      if (val("formula") === "exponential") v = num("base") * Math.pow(num("ratio"), n - 1);
      else if (val("formula") === "linear") v = num("increment") * n;
      else {
        const steps = val("steps").split(/[,;]/).map((s) => parseFloat(s)).filter((x) => !Number.isNaN(x));
        v = steps.length ? steps[Math.min(n, steps.length) - 1] : 0;
      }
      const cap = num("cap");
      if (cap > 0) v = Math.min(v, cap);
      return Math.round(v);
    };
    // Seuls les champs de la formule choisie restent visibles
    const relevant = { exponential: ["base", "ratio"], linear: ["increment"], steps: ["steps"] };
    const toggle = () => {
      Object.entries(relevant).forEach(([formula, names]) => names.forEach((name) => {
        const field = form.elements[name] && form.elements[name].closest(".field");
        if (field) field.hidden = val("formula") !== formula;
      }));
    };
    const draw = () => {
      toggle();
      const values = Array.from({ length: 8 }, (_, i) => bonus(i + 1));
      const top = Math.max(1, ...values);
      sim.replaceChildren(...values.map((v, i) => {
        const col = document.createElement("div"); col.className = "col";
        const b = document.createElement("b"); b.textContent = "+" + v;
        const bar = document.createElement("i"); bar.style.height = Math.round((v / top) * 120) + "px";
        const s = document.createElement("span"); s.textContent = i ? T("{n} raids", { n: i + 1 }) : T("1 raid");
        col.append(b, bar, s); return col;
      }));
    };
    form.addEventListener("input", draw);
    draw();
  }

  // ---------- Règles : seules les sections utiles restent visibles ----------
  // MS > OS +1 : ni jetons ni bonus. Type ponctuel (champ « tracking », ou formulaire marqué data-oneoff) : pas de bonus.
  document.querySelectorAll("form[data-rules]").forEach((form) => {
    const value = (name) => (form.elements[name] ? form.elements[name].value : "");
    const show = () => {
      const ms = value("loot_mode") === "ms_os";
      const oneoff = value("tracking") ? value("tracking") === "oneoff" : "oneoff" in form.dataset;
      form.querySelectorAll('[data-group="tokens"]').forEach((el) => { el.hidden = ms; });
      form.querySelectorAll('[data-group="plus"]').forEach((el) => { el.hidden = !ms || oneoff; });
      form.querySelectorAll('[data-group="bonus"], [data-sim-panel]').forEach((el) => { el.hidden = ms || oneoff; });
      form.querySelectorAll("[data-oneoff-note]").forEach((el) => { el.hidden = ms || !oneoff; });
    };
    form.addEventListener("change", show);
    show();
  });

  // ---------- Fiche d'un objet au survol (au doigt : premier appui la fiche, second le lien) ----------
  const sheets = new Map();
  const sheet = (id) => {
    if (!sheets.has(id)) {
      sheets.set(id, fetch("/objets/" + id + "/fiche", { credentials: "same-origin" })
        .then((r) => { if (!r.ok || r.redirected) throw new Error("HTTP " + r.status); return r.text(); })
        .catch(() => { sheets.delete(id); return ""; }));
    }
    return sheets.get(id);
  };
  const tip = document.createElement("div"); tip.className = "item-tip"; tip.id = "item-tip"; tip.hidden = true;
  tip.setAttribute("role", "tooltip"); document.body.append(tip);
  let owner = null, wait = 0, touch = false;
  const closeTip = () => {
    clearTimeout(wait);
    if (owner) owner.removeAttribute("aria-describedby");
    owner = null; tip.hidden = true;
  };
  const place = () => {
    const at = owner.getBoundingClientRect(), box = tip.getBoundingClientRect(), gap = 8;
    let y = at.bottom + gap;
    if (y + box.height > innerHeight - gap) y = at.top - box.height - gap;
    tip.style.left = Math.max(gap, Math.min(at.left, innerWidth - box.width - gap)) + "px";
    tip.style.top = Math.max(gap, Math.min(y, innerHeight - box.height - gap)) + "px";
  };
  const openTip = (el, delay) => {
    if (owner === el) return;
    closeTip(); owner = el;
    wait = setTimeout(async () => {
      const html = await sheet(el.dataset.tip);
      if (owner !== el || !html) return;
      tip.innerHTML = html; tip.hidden = false; el.setAttribute("aria-describedby", tip.id); place();
    }, delay);
  };
  const tipped = (e) => e.target.closest && e.target.closest("[data-tip]");
  document.addEventListener("pointerdown", (e) => { touch = e.pointerType === "touch"; }, true);
  document.addEventListener("pointermove", (e) => {
    if (e.pointerType === "touch") return;
    const el = tipped(e);
    if (el) openTip(el, 120); else if (owner) closeTip();
  });
  document.addEventListener("focusin", (e) => { const el = tipped(e); if (el && !touch) openTip(el, 120); });
  document.addEventListener("focusout", () => { if (!touch) closeTip(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeTip(); });
  document.addEventListener("click", (e) => {
    const el = tipped(e);
    if (touch && el && el.target === "_blank" && owner !== el) { e.preventDefault(); openTip(el, 0); } else closeTip();
  }, true);
  window.addEventListener("scroll", closeTip, { passive: true });
})();
