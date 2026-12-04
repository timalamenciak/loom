/**
 * term-lookup.js — look up a term for a `.term-field` of a WARP form.
 *
 * Typing in `.term-query` asks the form's `data-terms-url` for the field's
 * `data-target` (a `Class.slot` or `template:<id>.<var>`): first WARP's own
 * register (offline, quick), then online sources. A candidate the target
 * cannot take is listed with the reason and cannot be chosen. Choosing one
 * fills `.term-value` (and a sibling `.term-label`), and records the choice
 * on the annotation (`data-select-url`) so the check accepts it. Typing an
 * identifier, or a `TODO:` placeholder, into `.term-value` always works.
 */
(() => {
    const DELAY = 350;
    let timer = null;
    let serial = 0;

    function csrf() {
        return document.querySelector('[name=csrfmiddlewaretoken]')?.value || '';
    }

    function show(field, data, pending) {
        const list = field.querySelector('.term-results');
        list.hidden = false;
        list.innerHTML = '';
        for (const c of data.candidates || []) {
            const li = document.createElement('li');
            const usable = !(c.ineligible && c.ineligible.length);
            li.className = usable ? 'term-ok' : 'term-no';
            const head = document.createElement('strong');
            head.textContent = c.label || c.id;
            const id = document.createElement('code');
            id.textContent = ` ${c.id}`;
            li.append(head, id);
            if (c.definition) {
                const d = document.createElement('div');
                d.className = 'term-def';
                d.textContent = c.definition;
                li.append(d);
            }
            if (!usable) {
                const why = document.createElement('div');
                why.className = 'term-why';
                why.textContent = c.ineligible.join('; ');
                li.append(why);
            } else {
                li.tabIndex = 0;
                li.addEventListener('click', () => choose(field, c, data.target));
                li.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); choose(field, c, data.target); } });
            }
            list.append(li);
        }
        const foot = document.createElement('li');
        foot.className = 'term-foot';
        foot.textContent = pending ? 'Searching online…'
            : (data.candidates?.length ? '' : 'Nothing found. ') +
              (data.errors?.length ? `Online lookup: ${data.errors[0]}. ` : '') +
              'You can type an identifier, or TODO:label to fill in later.';
        list.append(foot);
    }

    async function lookup(field, q) {
        const form = field.closest('.wf-form');
        const mine = ++serial;
        const base = `${form.dataset.termsUrl}?target=${encodeURIComponent(field.dataset.target)}&q=${encodeURIComponent(q)}`;
        let offline = { candidates: [] };
        try {
            offline = await (await fetch(`${base}&online=0`)).json();
        } catch { /* keep going online */ }
        if (mine !== serial) return;
        show(field, offline, true);
        try {
            const online = await (await fetch(`${base}&online=1`)).json();
            if (mine === serial) show(field, online, false);
        } catch {
            if (mine === serial) show(field, { ...offline, errors: ['unreachable'] }, false);
        }
    }

    function choose(field, c, target) {
        field.querySelector('.term-value').value = c.id;
        const label = field.parentElement.querySelector('.term-label');
        if (label) label.value = c.label || '';
        field.querySelector('.term-results').hidden = true;
        field.querySelector('.term-query').value = c.label || '';
        const form = field.closest('.wf-form');
        fetch(form.dataset.selectUrl, {
            method: 'POST',
            headers: { 'X-CSRFToken': csrf() },
            body: new URLSearchParams({ id: c.id, label: c.label || '', source: c.provider || '', target: target?.path || field.dataset.target }),
        });
    }

    document.addEventListener('input', (e) => {
        const q = e.target.closest('.term-query');
        if (!q) return;
        const field = q.closest('.term-field');
        clearTimeout(timer);
        if (q.value.trim().length < 2) {
            field.querySelector('.term-results').hidden = true;
            return;
        }
        timer = setTimeout(() => lookup(field, q.value.trim()), DELAY);
    });
    document.addEventListener('keydown', (e) => {
        // Enter in the lookup box searches; it must not submit the form.
        if (e.key === 'Enter' && e.target.closest('.term-query')) e.preventDefault();
    });
})();
