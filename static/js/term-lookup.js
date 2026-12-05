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
 *
 * A prototype term (one EcoWeaver has defined but no ontology has yet) carries
 * a "Prototype term" badge, its definition and scope note shown on hover or
 * focus. A term that has been replaced offers its replacement ("Use … instead").
 * When nothing fits, "Can't find a term, flag it" records the phrase for a
 * curator (`data-gap-url`) and puts the flag's placeholder in the slot.
 */
(() => {
    const DELAY = 350;
    let timer = null;
    let serial = 0;
    let uid = 0;
    // What each field searched for, and the last results shown: kept with a flag.
    const searched = new WeakMap();
    const shown = new WeakMap();

    function csrf() {
        return document.querySelector('[name=csrfmiddlewaretoken]')?.value || '';
    }

    function line(className, text) {
        const div = document.createElement('div');
        div.className = className;
        div.textContent = text;
        return div;
    }

    function show(field, data, pending) {
        const list = field.querySelector('.term-results');
        list.hidden = false;
        list.innerHTML = '';
        shown.set(field, data.candidates || []);
        for (const c of data.candidates || []) {
            const li = document.createElement('li');
            const usable = !(c.ineligible && c.ineligible.length);
            li.className = usable ? 'term-ok' : 'term-no';
            if (c.instead_of) {
                li.append(line('term-instead', `Use “${c.label || c.id}” instead of “${c.instead_of.label}”`));
            }
            const head = document.createElement('strong');
            head.textContent = c.label || c.id;
            li.append(head);
            if (c.prototype) {
                const badge = document.createElement('span');
                badge.className = 'term-badge';
                badge.textContent = 'Prototype term';
                li.append(' ', badge);
                // Its definition and scope note: shown on hover or focus, and
                // read with the option by a screen reader.
                const more = document.createElement('div');
                more.className = 'term-more';
                more.id = `term-more-${++uid}`;
                if (c.definition) more.append(line('term-def', c.definition));
                if (c.scope_note) more.append(line('term-def', `Use it for: ${c.scope_note}`));
                li.append(more);
                li.setAttribute('aria-describedby', more.id);
            } else {
                const id = document.createElement('code');
                id.textContent = ` ${c.id}`;
                li.append(id);
                if (c.definition) li.append(line('term-def', c.definition));
            }
            if (!usable) {
                const why = document.createElement('div');
                why.className = 'term-why';
                why.textContent = c.ineligible.join('; ');
                li.append(why);
            } else {
                li.tabIndex = 0;
                li.addEventListener('click', () => choose(field, c, data.target));
                li.addEventListener('keydown', (e) => {
                    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); choose(field, c, data.target); }
                });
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
        if (!pending && field.closest('.wf-form')?.dataset.gapUrl) list.append(flagControl(field));
    }

    // "Can't find a term, flag it": one click; the note is optional and folded.
    function flagControl(field) {
        const li = document.createElement('li');
        li.className = 'term-gap';
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-secondary btn-sm';
        button.textContent = 'Can’t find a term, flag it';
        const details = document.createElement('details');
        const summary = document.createElement('summary');
        summary.textContent = 'Anything the reviewer should know?';
        const note = document.createElement('textarea');
        note.rows = 2;
        note.setAttribute('aria-label', 'Anything the reviewer should know? (optional)');
        details.append(summary, note);
        button.addEventListener('click', () => flag(field, note.value));
        const help = document.createElement('a');
        help.href = '/docs/finding-terms/';
        help.target = '_blank';
        help.rel = 'noopener';
        help.className = 'term-help';
        help.textContent = 'What should I do? (opens a new tab)';
        li.append(button, ' ', help, details);
        return li;
    }

    async function flag(field, note) {
        const form = field.closest('.wf-form');
        const phrase = field.querySelector('.term-query').value.trim();
        const top = (shown.get(field) || []).slice(0, 5)
            .map(c => ({ id: c.id, label: c.label, provider: c.provider, prototype: !!c.prototype }));
        const response = await fetch(form.dataset.gapUrl, {
            method: 'POST',
            headers: { 'X-CSRFToken': csrf() },
            body: new URLSearchParams({
                target: field.dataset.target, phrase, note,
                searches: JSON.stringify(searched.get(field) || []), candidates: JSON.stringify(top),
            }),
        });
        const status = field.querySelector('.term-status') || field.appendChild(Object.assign(
            document.createElement('div'), { className: 'term-status' }));
        status.setAttribute('role', 'status');
        if (!response.ok) {
            status.textContent = 'The flag was not saved; try again.';
            return;
        }
        const made = await response.json();
        field.querySelector('.term-value').value = made.placeholder;
        const label = field.parentElement.querySelector('.term-label');
        if (label) label.value = phrase;
        field.querySelector('.term-results').hidden = true;
        status.textContent = `“${phrase}” is flagged for a curator. You can keep working.`;
    }

    async function lookup(field, q) {
        const form = field.closest('.wf-form');
        const mine = ++serial;
        searched.set(field, [...new Set([...(searched.get(field) || []), q])]);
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
