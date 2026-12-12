/**
 * warp-form.js — what the WARP forms of the annotate page need in the browser.
 *
 * - Repeatable fields: a `[data-repeat]` block holds its rows and a <template>
 *   of a blank row whose input names carry `data-token` where the index goes;
 *   `[data-add-row]` adds one at `data-next`, `[data-remove-row]` removes its
 *   row. Nested repeatables keep their own token, so adding an outer row
 *   numbers only the outer index.
 * - Passages: a span made with span-select.js is offered, checked, in the
 *   open form's passage list, and is sent as `span` when a button marked
 *   `data-with-span` opens a new form.
 *
 * Plain script, no build step; works on forms HTMX swaps in later.
 */
const WarpForm = {
    lastSpan: null,
    dirty: false,

    init() {
        document.addEventListener('input', (e) => {
            if (e.target.closest?.('#form-panel form.wf-form') && !e.target.classList.contains('term-query')) {
                this.dirty = true;
            }
        });
        document.addEventListener('change', (e) => {
            if (e.target.closest?.('#form-panel form.wf-form')) {
                this.dirty = true;
            }
        });
        document.addEventListener('click', (e) => {
            const add = e.target.closest('[data-add-row]');
            if (add) {
                const block = add.closest('[data-repeat]');
                const tpl = block.querySelector(':scope > template');
                const index = Number(block.dataset.next || 0);
                block.dataset.next = String(index + 1);
                const html = tpl.innerHTML.split(block.dataset.token).join(String(index));
                block.querySelector(':scope > .wf-items').insertAdjacentHTML('beforeend', html);
                const added = block.querySelector(':scope > .wf-items').lastElementChild;
                if (window.htmx) window.htmx.process(added);
                added.querySelector('input, select, textarea')?.focus();
                this.dirty = true;
                return;
            }
            const remove = e.target.closest('[data-remove-row]');
            if (remove) {
                remove.closest('.wf-item')?.remove();
                this.dirty = true;
            }
        });

        document.addEventListener('loom:span-created', (e) => {
            const { span_pk: pk, text } = e.detail;
            this.lastSpan = pk;
            document.querySelectorAll('#form-panel .span-choices').forEach((list) => {
                list.querySelector('.span-none')?.remove();
                const label = document.createElement('label');
                label.className = 'span-choice';
                const box = document.createElement('input');
                box.type = 'checkbox';
                box.name = 'spans';
                box.value = String(pk);
                box.checked = true;
                const short = text.length > 110 ? text.slice(0, 110) + '…' : text;
                label.append(box, ` “${short}”`);
                list.append(label);
            });
        });
        document.addEventListener('loom:span-failed', () => {
            alert('That passage could not be saved. Try selecting it again.');
        });

        document.body.addEventListener('htmx:confirm', (e) => {
            if (!this.dirty) return;
            const target = e.detail.target;
            const elt = e.detail.elt;
            // Swapping #form-panel from outside the open form (or clicking its close button)
            // would discard unsaved input. Submitting or redrawing the form itself proceeds.
            if (target?.id === 'form-panel' && (!elt?.closest?.('#form-panel form.wf-form') || elt.classList.contains('wf-close'))) {
                if (!window.confirm('You have unsaved changes in this form. Discard them?')) {
                    e.preventDefault();
                }
            }
        });
        document.body.addEventListener('htmx:beforeRequest', (e) => {
            if (e.detail.elt?.matches?.('#form-panel form.wf-form')) {
                this.dirty = false;
            }
        });
        document.body.addEventListener('htmx:configRequest', (e) => {
            if (this.lastSpan && e.detail.elt?.hasAttribute?.('data-with-span')) {
                e.detail.parameters.span = this.lastSpan;
            }
        });
        document.body.addEventListener('htmx:afterSwap', (e) => {
            if (e.detail.target.id === 'form-panel') {
                this.dirty = false;
                e.detail.target.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
            }
        });
        window.addEventListener('beforeunload', (e) => {
            if (this.dirty) {
                e.preventDefault();
                e.returnValue = '';
            }
        });
    },
};
