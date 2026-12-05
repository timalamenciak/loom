// Curators' term search on a gap cluster: results are buttons that map the
// whole cluster to the term (a form POST, so it works like the shortlist).
(function () {
  "use strict";
  const box = document.querySelector(".gq-search");
  if (!box) return;
  const input = box.querySelector(".gq-q");
  const results = box.querySelector(".gq-results");
  const token = (document.querySelector("input[name=csrfmiddlewaretoken]") || {}).value || "";
  let timer = null;

  function button(term) {
    const form = document.createElement("form");
    form.method = "post";
    form.action = box.dataset.mapUrl;
    for (const [name, value] of [["csrfmiddlewaretoken", token], ["id", term.id],
      ["label", term.label || ""], ["provider", term.provider || ""]]) {
      const field = document.createElement("input");
      field.type = "hidden"; field.name = name; field.value = value;
      form.appendChild(field);
    }
    const go = document.createElement("button");
    go.className = "btn btn-secondary btn-sm";
    go.textContent = (term.label || term.id) + " ";
    const id = document.createElement("span");
    id.className = "muted"; id.textContent = term.prototype ? "Prototype term" : term.id;
    go.appendChild(id);
    if (term.ineligible && term.ineligible.length) {
      go.disabled = true; go.title = "Not from an ontology this slot takes";
    }
    if (term.definition) go.setAttribute("aria-description", term.definition);
    form.appendChild(go);
    return form;
  }

  async function search() {
    const q = input.value.trim();
    if (!q) { results.replaceChildren(); return; }
    const url = box.dataset.termsUrl + "?online=1&q=" + encodeURIComponent(q);
    try {
      const found = await (await fetch(url, { headers: { Accept: "application/json" } })).json();
      const items = found.candidates || [];
      results.replaceChildren(...items.map(button));
      if (!items.length) results.textContent = "No terms found.";
    } catch (err) {
      results.textContent = "The search failed; try again.";
    }
  }

  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 300); });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); search(); } });
  if (input.value) search();
})();
