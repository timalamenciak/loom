/**
 * span-select.js — select text in a document's converted text, make a span.
 *
 * Attaches to the element holding the document's canonical text and shows a
 * floating button when text is selected in it. Offsets are counted over the
 * element's text nodes (TreeWalker), so the <mark>s of existing spans do not
 * shift them; they index the DocumentText the page shows.
 *
 * A created span is marked in place and announced, for the page to use:
 *   document.addEventListener('loom:span-created', e => e.detail)
 *     // {span_pk, start_char, end_char, text}
 *   'loom:span-failed' carries {status} when the server refused it.
 *
 * Usage:
 *   SpanSelector.init('canonical-text', createUrl, csrfToken, {label: '…'});
 */

const SpanSelector = {
    _container: null,
    _createUrl: null,
    _csrfToken: null,
    _tooltip: null,
    _current: null,

    init(containerId, createUrl, csrfToken, options = {}) {
        this._container = document.getElementById(containerId);
        if (!this._container) return;
        this._createUrl = createUrl;
        this._csrfToken = csrfToken;
        this._buildTooltip(options);
        document.addEventListener('mouseup', () => this._onSelectionChange());
        document.addEventListener('keyup', (e) => {
            const nav = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'];
            if (e.shiftKey && nav.includes(e.key)) this._onSelectionChange();
        });
        document.addEventListener('mousedown', (e) => {
            if (!this._tooltip.contains(e.target)) this._tooltip.style.display = 'none';
        });
    },

    _buildTooltip(options) {
        const el = document.createElement('div');
        el.id = 'span-tooltip';
        el.className = 'span-tooltip';
        Object.assign(el.style, {
            position: 'absolute', zIndex: '9999', background: '#1a1a2e', color: '#fff',
            borderRadius: '4px', padding: '4px 12px', fontSize: '13px', display: 'none',
            cursor: 'pointer', boxShadow: '0 2px 8px rgba(0,0,0,.35)', userSelect: 'none',
            whiteSpace: 'nowrap',
        });
        el.textContent = options.label || 'Use this passage';
        el.addEventListener('mousedown', (e) => {
            e.preventDefault();  // keep the selection
            this._onCreate();
        });
        document.body.appendChild(el);
        this._tooltip = el;
    },

    /** Characters of the container's text before (domNode, domOffset). */
    _charsBefore(domNode, domOffset) {
        const walker = document.createTreeWalker(this._container, NodeFilter.SHOW_TEXT);
        let count = 0;
        while (walker.nextNode()) {
            if (walker.currentNode === domNode) return count + domOffset;
            count += walker.currentNode.textContent.length;
        }
        return count;
    },

    _getSelection() {
        const sel = window.getSelection();
        if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
        const range = sel.getRangeAt(0);
        const text = range.toString();
        if (!text.trim()) return null;
        if (!(this._container.contains(range.startContainer)
              && this._container.contains(range.endContainer))) return null;
        const startChar = this._charsBefore(range.startContainer, range.startOffset);
        const endChar = this._charsBefore(range.endContainer, range.endOffset);
        if (endChar <= startChar) return null;
        return { startChar, endChar, text, range };
    },

    _onSelectionChange() {
        setTimeout(() => {  // let the browser settle the selection
            const result = this._getSelection();
            if (!result) {
                this._tooltip.style.display = 'none';
                this._current = null;
                return;
            }
            this._current = result;
            const rect = result.range.getBoundingClientRect();
            this._tooltip.style.left = `${Math.max(0, rect.left + window.scrollX)}px`;
            this._tooltip.style.top = `${rect.bottom + window.scrollY + 6}px`;
            this._tooltip.style.display = 'block';
        }, 15);
    },

    async _onCreate() {
        if (!this._current) return;
        const { startChar, endChar, text, range } = this._current;
        this._tooltip.style.display = 'none';
        this._current = null;
        let resp;
        try {
            resp = await fetch(this._createUrl, {
                method: 'POST',
                headers: {
                    'X-CSRFToken': this._csrfToken,
                    'HX-Request': 'true',
                    'X-Span-Select': 'true',
                },
                body: new URLSearchParams({ start_char: startChar, end_char: endChar }),
            });
        } catch (err) {
            document.dispatchEvent(new CustomEvent('loom:span-failed', { detail: { status: 0 } }));
            return;
        }
        if (!resp.ok) {
            document.dispatchEvent(
                new CustomEvent('loom:span-failed', { detail: { status: resp.status } }));
            return;
        }
        const data = await resp.json();
        this._markRange(range, data.span_pk);
        window.getSelection()?.removeAllRanges();
        document.dispatchEvent(new CustomEvent('loom:span-created', {
            detail: { ...data, text },
        }));
    },

    _markRange(range, spanPk) {
        const walker = document.createTreeWalker(this._container, NodeFilter.SHOW_TEXT);
        const nodes = [];
        while (walker.nextNode()) {
            if (range.intersectsNode(walker.currentNode)) nodes.push(walker.currentNode);
        }
        for (const node of nodes) {
            const start = node === range.startContainer ? range.startOffset : 0;
            const end = node === range.endContainer ? range.endOffset : node.textContent.length;
            if (end <= start) continue;
            let target = node;
            if (end < target.textContent.length) target.splitText(end);
            if (start > 0) target = target.splitText(start);
            const mark = document.createElement('mark');
            mark.className = 'span-highlight span-new';
            mark.dataset.spanPk = String(spanPk);
            mark.dataset.spanPks = String(spanPk);
            target.parentNode.insertBefore(mark, target);
            mark.appendChild(target);
        }
    },
};
