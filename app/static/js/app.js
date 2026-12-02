(() => {
  // Confirmation avant une action destructrice
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (e) => { if (!window.confirm(form.dataset.confirm)) e.preventDefault(); });
  });

  // Filtre de liste
  document.querySelectorAll("[data-filter]").forEach((input) => {
    input.addEventListener("input", () => {
      const q = input.value.trim().toLowerCase();
      document.querySelectorAll("[data-search]").forEach((el) => {
        el.hidden = q !== "" && !el.dataset.search.includes(q);
      });
      document.querySelectorAll("[data-boss]").forEach((boss) => {
        boss.hidden = !boss.querySelector("[data-search]:not([hidden])");
      });
    });
  });

  // Copie de la chaîne Gargul
  document.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const text = document.querySelector(btn.dataset.copy).textContent.trim();
      try { await navigator.clipboard.writeText(text); btn.textContent = "Copié ✓"; }
      catch { window.getSelection().selectAllChildren(document.querySelector(btn.dataset.copy)); }
    });
  });

  // Choix des réserves
  const picker = document.querySelector("[data-picker]");
  if (picker) {
    const max = +picker.dataset.tokens, maxSame = +picker.dataset.maxSame;
    const items = JSON.parse(picker.dataset.items);
    let chosen = JSON.parse(picker.dataset.chosen);
    const slots = picker.querySelector("[data-slots]"), inputs = picker.querySelector("[data-inputs]");
    const draw = () => {
      slots.replaceChildren(); inputs.replaceChildren();
      for (let i = 0; i < max; i++) {
        const slot = document.createElement("div");
        slot.className = "slot";
        if (chosen[i] !== undefined) {
          const it = items[chosen[i]] || { name: "Objet " + chosen[i], q: 1, bonus: 0 };
          slot.classList.add("full");
          const label = document.createElement("span");
          label.className = "item q" + it.q;
          label.textContent = it.name;
          slot.append(label);
          if (it.bonus) {
            const tag = document.createElement("span");
            tag.className = "tag bonus"; tag.textContent = "+" + it.bonus;
            slot.append(tag);
          }
          const del = document.createElement("button");
          del.type = "button"; del.textContent = "✕"; del.title = "Retirer";
          del.addEventListener("click", () => { chosen.splice(i, 1); draw(); });
          slot.append(del);
          const hidden = document.createElement("input");
          hidden.type = "hidden"; hidden.name = "item_ids"; hidden.value = chosen[i];
          inputs.append(hidden);
        } else {
          slot.textContent = "Jeton " + (i + 1) + " libre";
        }
        slots.append(slot);
      }
    };
    document.querySelectorAll("[data-pick]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = +btn.dataset.pick;
        const same = chosen.filter((x) => x === id).length;
        if (chosen.length >= max || same >= maxSame) {
          slots.classList.remove("shake"); void slots.offsetWidth; slots.classList.add("shake");
          return;
        }
        chosen.push(id); draw();
        picker.scrollIntoView({ behavior: "smooth", block: "nearest" });
      });
    });
    draw();
  }

  // Attribution en direct : total = jet + bonus, meilleur total mis en avant
  const live = document.querySelector("[data-live]");
  if (live) {
    const add = live.dataset.mode === "add";
    const update = () => {
      let best = -1, bestRow = null;
      live.querySelectorAll("tr[data-bonus]").forEach((row) => {
        const roll = parseInt(row.querySelector("input.roll").value, 10);
        const cell = row.querySelector(".total");
        row.classList.remove("winner");
        if (Number.isNaN(roll)) { cell.textContent = "—"; return; }
        const total = roll + (add ? +row.dataset.bonus : 0);
        cell.textContent = total;
        if (total > best) { best = total; bestRow = row; }
      });
      if (bestRow) bestRow.classList.add("winner");
    };
    live.querySelectorAll("input.roll").forEach((i) => i.addEventListener("input", update));
  }

  // Simulateur de bonus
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
    const draw = () => {
      const values = Array.from({ length: 8 }, (_, i) => bonus(i + 1));
      const top = Math.max(1, ...values);
      sim.replaceChildren(...values.map((v, i) => {
        const col = document.createElement("div"); col.className = "col";
        const b = document.createElement("b"); b.textContent = "+" + v;
        const bar = document.createElement("i"); bar.style.height = Math.round((v / top) * 120) + "px";
        const s = document.createElement("span"); s.textContent = (i + 1) + (i ? " raids" : " raid");
        col.append(b, bar, s); return col;
      }));
    };
    form.addEventListener("input", draw);
    draw();
  }
})();
