/**
 * annotation-actions.js
 *
 * Small local handler for the HTMX patterns used by the annotation screen.
 * This keeps Add Node/Add Edge usable even when CDN HTMX is absent, late, or
 * present but not bound to these controls.
 */

(function () {
    function csrfToken(scope) {
        const input = scope?.querySelector?.('input[name="csrfmiddlewaretoken"]')
            || document.querySelector('input[name="csrfmiddlewaretoken"]');
        if (input?.value) return input.value;

        const match = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
        return match ? decodeURIComponent(match[1]) : '';
    }

    function targetFor(el) {
        const selector = el.getAttribute('hx-target') || el.closest('[hx-target]')?.getAttribute('hx-target');
        return selector ? document.querySelector(selector) : null;
    }

    function parseHxVals(el) {
        const raw = el.getAttribute('hx-vals');
        if (!raw) return {};
        try {
            return JSON.parse(raw);
        } catch (err) {
            console.warn('Could not parse hx-vals:', err);
            return {};
        }
    }

    function initFormEnhancements() {
        window.OntologyAutocomplete?.init(window.loomOntologySearchUrl || '/ontology/search/');
        window.EnumAutocomplete?.init();
    }

    // Unsaved-changes guard. Node/edge forms save only on "Save"; mark the
    // form dirty on input so the header says so and closing it asks first.
    const EMPTY_FORM_PANEL = '<p class="empty muted" style="padding:1rem;text-align:center">Select an action above to annotate.</p>';

    function installFormGuard() {
        document.addEventListener('input', (event) => {
            const form = event.target.closest?.('#form-panel form');
            if (!form || form.dataset.dirty) return;
            form.dataset.dirty = '1';
            const indicator = form.closest('.form-panel-inner')?.querySelector('[data-save-indicator]');
            if (indicator) {
                indicator.textContent = 'Unsaved changes';
                indicator.classList.remove('muted');
                indicator.style.color = '#b45309';
            }
        });

        document.addEventListener('click', (event) => {
            const button = event.target.closest?.('[data-close-form]');
            if (!button) return;
            const panel = document.getElementById('form-panel');
            if (!panel) return;
            const dirty = panel.querySelector('form[data-dirty]');
            if (dirty && !window.confirm('Discard your unsaved changes?')) return;
            panel.innerHTML = EMPTY_FORM_PANEL;
        });
    }

    function swapHtml(target, html) {
        if (!target) return;

        const template = document.createElement('template');
        template.innerHTML = html.trim();

        template.content.querySelectorAll('[hx-swap-oob="true"]').forEach((node) => {
            if (node.id) {
                const existing = document.getElementById(node.id);
                if (existing) existing.innerHTML = node.innerHTML;
            }
            node.remove();
        });

        target.innerHTML = template.innerHTML;
        initFormEnhancements();
        target.dispatchEvent(new CustomEvent('htmx:afterSwap', { bubbles: true, detail: { target } }));
        document.dispatchEvent(new CustomEvent('htmx:afterSettle', { detail: { target } }));
    }

    async function requestHtml(method, url, options) {
        let target = options?.target ? document.querySelector(options.target) : options?.targetElement;
        const body = options?.body || null;
        const headers = {
            'HX-Request': 'true',
        };

        const token = options?.csrfToken || csrfToken(target || document);
        if (token) headers['X-CSRFToken'] = token;

        let response;
        try {
            response = await fetch(url, { method, headers, body });
        } catch (err) {
            if (target) target.innerHTML = '<p class="message message-error">Request failed. Check the server and try again.</p>';
            console.error('Annotation request failed:', err);
            return null;
        }

        const contentType = response.headers.get('content-type') || '';
        const text = await response.text();
        const retarget = response.headers.get('HX-Retarget');
        if (retarget) target = document.querySelector(retarget) || target;

        if (!response.ok) {
            if (target && contentType.includes('text/html') && text) {
                swapHtml(target, text);
                return response;
            }
            let message = 'Could not save this annotation.';
            if (contentType.includes('application/json')) {
                try {
                    const data = JSON.parse(text);
                    message = data.error || message;
                } catch {
                    // Keep the generic message.
                }
            }
            if (target) target.innerHTML = `<p class="message message-error">${escapeHtml(message)}</p>`;
            return response;
        }

        if (target && text) swapHtml(target, text);
        return response;
    }

    function fallbackAjax(method, url, options) {
        const targetSelector = typeof options?.target === 'string' ? options.target : null;
        const targetElement = options?.target instanceof Element ? options.target : null;
        return requestHtml(method, url, {
            target: targetSelector,
            targetElement,
        });
    }

    function stopHtmx(event) {
        event.preventDefault();
        event.stopPropagation();
        if (event.stopImmediatePropagation) event.stopImmediatePropagation();
    }

    function installFallback() {
        if (window.LoomAnnotationActions?.installed) return;

        window.LoomAnnotationActions = {
            ajax: fallbackAjax,
            /** Direct form-panel loader — call from onclick to bypass event delegation. */
            load: function (url, targetSel) {
                return requestHtml('GET', url, { target: targetSel });
            },
            installed: true,
        };

        document.addEventListener('click', (event) => {
            if (!event.target.closest) return;

            const getEl = event.target.closest('[hx-get]');
            if (getEl && !getEl.disabled) {
                // Skip containers triggered by 'load' (e.g. #graph-panel); those
                // are not click targets and intercepting them swallows onclick handlers
                // on child elements.
                const hxTrigger = getEl.getAttribute('hx-trigger') || '';
                const isLoadTriggered = hxTrigger.split(/[\s,]+/).includes('load');
                if (!isLoadTriggered) {
                    stopHtmx(event);
                    requestHtml('GET', getEl.getAttribute('hx-get'), {
                        targetElement: targetFor(getEl),
                    });
                    return;
                }
            }

            const postEl = event.target.closest('button[hx-post], a[hx-post]');
            if (!postEl || postEl.disabled) return;
            if (postEl.closest('form[hx-post]')) return;

            const confirmText = postEl.getAttribute('hx-confirm');
            if (confirmText && !window.confirm(confirmText)) {
                stopHtmx(event);
                return;
            }

            stopHtmx(event);
            const data = new URLSearchParams(parseHxVals(postEl));
            if (!data.has('csrfmiddlewaretoken')) {
                const token = csrfToken(document);
                if (token) data.set('csrfmiddlewaretoken', token);
            }
            requestHtml('POST', postEl.getAttribute('hx-post'), {
                targetElement: targetFor(postEl),
                body: data,
                csrfToken: data.get('csrfmiddlewaretoken') || csrfToken(document),
            });
        }, true);

        document.addEventListener('submit', (event) => {
            if (!event.target.closest) return;

            const form = event.target.closest('form[hx-post]');
            if (!form) return;

            stopHtmx(event);
            const data = new FormData(form);
            requestHtml('POST', form.getAttribute('hx-post'), {
                targetElement: targetFor(form),
                body: data,
                csrfToken: csrfToken(form),
            });
        }, true);
    }

    function escapeHtml(value) {
        return String(value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#039;');
    }

    installFormGuard();
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', installFallback);
    } else {
        installFallback();
    }
})();
