/**
 * LoomGraphWorkbench — Stage 5 interactive NetworkX article graph & sticky
 * Node/Edge Inspector sidebar.
 *
 * Plain browser module (no build step), reusing Loom's vendored vis-network
 * bundle. Everything predicate-group-specific is read dynamically from the
 * server payload (`group_slot_specs`, `edges`, `nodes`); this module never
 * names a predicate group.
 */
(function () {
  'use strict';

  let visPromise = null;
  let network = null;
  let visNodes = null;
  let visEdges = null;
  let currentPayload = null;
  let selected = null; // {kind: 'node'|'edge', id: string}
  let ctx = null;      // callbacks & config provided by review.js
  let pickerCounter = 0;

  const NODE_PALETTE = [
    { background: '#dbeafe', border: '#2563eb' },
    { background: '#dcfce7', border: '#16a34a' },
    { background: '#ede9fe', border: '#7c3aed' },
    { background: '#ccfbf1', border: '#0f766e' },
    { background: '#e0f2fe', border: '#0284c7' },
    { background: '#fce7f3', border: '#db2777' },
    { background: '#f5d0fe', border: '#c026d3' },
    { background: '#e2e8f0', border: '#475569' },
  ];

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function ensureVis() {
    if (window.vis && window.vis.Network && window.vis.DataSet) {
      return Promise.resolve(window.vis);
    }
    if (visPromise) return visPromise;
    const assets = window.LOOM_VIS_ASSETS || {};
    visPromise = new Promise((resolve, reject) => {
      if (assets.css && !document.querySelector('link[data-loom-vis]')) {
        const link = document.createElement('link');
        link.rel = 'stylesheet';
        link.href = assets.css;
        link.setAttribute('data-loom-vis', '1');
        document.head.appendChild(link);
      }
      if (!assets.js) {
        reject(new Error('vis-network asset URL missing'));
        return;
      }
      const script = document.createElement('script');
      script.src = assets.js;
      script.async = true;
      script.onload = () => {
        if (window.vis && window.vis.Network) resolve(window.vis);
        else reject(new Error('vis-network loaded but window.vis missing'));
      };
      script.onerror = () => reject(new Error('Failed to load vis-network'));
      document.head.appendChild(script);
    });
    return visPromise;
  }

  function edgeStyle(edge) {
    const st = edge.freshness_status;
    if (st === 'invalid' || edge.validation_valid === false) {
      return { color: '#dc2626', dashes: [2, 4], width: 2.2 };
    }
    if (st === 'accepted') {
      return { color: '#16a34a', dashes: false, width: 2.6 };
    }
    if (st === 'needs_review' || st === 'stale' || st === 'unvalidated') {
      return { color: '#d97706', dashes: [6, 4], width: 2.0 };
    }
    return { color: '#334155', dashes: false, width: 1.8 };
  }

  function edgeLabel(edge) {
    const pred = (edge.predicate || edge.group || '').replaceAll('_', ' ');
    const pol = edge.polarity === '+' ? ' (+)' : edge.polarity === '-' ? ' (−)' : edge.polarity === '0' ? ' (∅)' : '';
    const flag = (edge.freshness_status === 'invalid' || edge.validation_valid === false) ? ' !' : '';
    return `${pred}${pol}${flag}`;
  }

  function nodeColor(node, groups) {
    if (node.status === 'error') {
      return {
        background: '#fee2e2',
        border: '#dc2626',
        highlight: { background: '#fecaca', border: '#b91c1c' },
        hover: { background: '#fecaca', border: '#b91c1c' },
      };
    }
    if (node.has_gaps) {
      return {
        background: '#fef3c7',
        border: '#d97706',
        highlight: { background: '#fde68a', border: '#b45309' },
        hover: { background: '#fde68a', border: '#b45309' },
      };
    }
    const idx = Math.max(0, groups.indexOf(node.group));
    const c = NODE_PALETTE[idx % NODE_PALETTE.length];
    return {
      background: c.background,
      border: c.border,
      highlight: { background: c.background, border: '#0f172a' },
      hover: { background: c.background, border: c.border },
    };
  }

  function nodeDisplayLabel(node) {
    const suffix = node.status === 'error'
      ? ' [!]'
      : node.has_gaps
        ? ` [?${node.gap_count > 1 ? node.gap_count : ''}]`
        : ' [✓]';
    const base = node.label.length > 34 ? node.label.slice(0, 31) + '…' : node.label;
    return base + suffix;
  }

  function nextActionableItem(payload) {
    if (!payload) return null;
    // Priority: 1) invalid edges, 2) nodes with errors/gaps, 3) edges not yet accepted
    const badEdge = payload.edges.find(e => e.freshness_status === 'invalid' || e.validation_valid === false);
    if (badEdge) return { kind: 'edge', id: badEdge.id };
    const gapNode = payload.nodes.find(n => n.status === 'error' || n.has_gaps);
    if (gapNode) return { kind: 'node', id: gapNode.id };
    const openEdge = payload.edges.find(e => e.freshness_status !== 'accepted');
    if (openEdge) return { kind: 'edge', id: openEdge.id };
    return null;
  }

  function nextUnacceptedEdgeAfter(payload, currentEdgeId) {
    if (!payload) return null;
    const edges = payload.edges;
    const startIdx = edges.findIndex(e => e.id === currentEdgeId);
    for (let offset = 1; offset <= edges.length; offset++) {
      const candidate = edges[(startIdx + offset) % edges.length];
      if (candidate && candidate.id !== currentEdgeId && candidate.freshness_status !== 'accepted') {
        return candidate;
      }
    }
    return null;
  }

  function renderChecklist(payload) {
    const host = document.getElementById('graph-checklist');
    if (!host) return;
    host.replaceChildren();
    const s = payload.summary || {};
    const steps = el('div', undefined, 'checklist-steps');

    const errCount = (s.edges_invalid || 0) + (s.nodes_with_errors || 0);
    const errPill = el('button', `1. Fix errors (${errCount})`, `check-pill ${errCount ? 'err' : 'done'}`);
    errPill.type = 'button';
    errPill.addEventListener('click', () => setFilter('invalid'));

    const gapCount = s.nodes_with_gaps || 0;
    const gapPill = el('button', `2. Ground / flag node terms (${gapCount} node${gapCount === 1 ? '' : 's'})`, `check-pill ${gapCount ? 'warn' : 'done'}`);
    gapPill.type = 'button';
    gapPill.addEventListener('click', () => setFilter('gaps'));

    const acc = s.edges_accepted || 0;
    const total = s.edge_count || 0;
    const accPill = el('button', `3. Accept statements (${acc}/${total})`, `check-pill ${total && acc === total ? 'done' : 'warn'}`);
    accPill.type = 'button';
    accPill.addEventListener('click', () => setFilter('attention'));

    steps.append(errPill, gapPill, accPill);

    const right = el('div', undefined, 'inline-row');
    const nextItem = nextActionableItem(payload);
    if (nextItem) {
      const nextBtn = el('button', 'Next item needing review →', 'primary');
      nextBtn.type = 'button';
      nextBtn.addEventListener('click', () => selectItem(nextItem.kind, nextItem.id, true));
      right.append(nextBtn);
    } else if (total > 0) {
      right.append(el('span', 'All statements accepted — ready for Export & Submit', 'tag status-accepted'));
    }
    host.append(steps, right);
  }

  function setFilter(value) {
    const sel = document.getElementById('graph-filter-status');
    if (sel) {
      sel.value = value;
      applyFilters();
    }
  }

  function matchesFilter(kind, item, filterVal, q) {
    const textMatch = !q || JSON.stringify(item).toLowerCase().includes(q);
    if (!textMatch) return false;
    if (filterVal === 'all') return true;
    if (kind === 'node') {
      if (filterVal === 'invalid') return item.status === 'error';
      if (filterVal === 'gaps') return item.has_gaps;
      if (filterVal === 'accepted') return !item.has_gaps && item.status !== 'error';
      if (filterVal === 'attention') return item.has_gaps || item.status === 'error';
    } else {
      const bad = item.freshness_status === 'invalid' || item.validation_valid === false;
      if (filterVal === 'invalid') return bad;
      if (filterVal === 'accepted') return item.freshness_status === 'accepted';
      if (filterVal === 'gaps') return (item.freshness_reasons || []).some(r => r.startsWith('terminology:'));
      if (filterVal === 'attention') return item.freshness_status !== 'accepted';
    }
    return true;
  }

  function applyFilters() {
    if (!currentPayload || !visNodes || !visEdges) return;
    const filterVal = document.getElementById('graph-filter-status')?.value || 'all';
    const q = (document.getElementById('graph-search')?.value || '').trim().toLowerCase();

    const visibleEdgeIds = new Set();
    const edgeEndpoints = new Set();
    for (const e of currentPayload.edges) {
      if (matchesFilter('edge', e, filterVal, q)) {
        visibleEdgeIds.add(e.id);
        edgeEndpoints.add(e.from);
        edgeEndpoints.add(e.to);
      }
    }
    const visibleNodeIds = new Set();
    for (const n of currentPayload.nodes) {
      if (matchesFilter('node', n, filterVal, q) || (filterVal !== 'gaps' && edgeEndpoints.has(n.id))) {
        visibleNodeIds.add(n.id);
      }
    }
    visNodes.update(currentPayload.nodes.map(n => ({ id: n.id, hidden: !visibleNodeIds.has(n.id) })));
    visEdges.update(currentPayload.edges.map(e => ({
      id: e.id,
      hidden: !(visibleEdgeIds.has(e.id) && visibleNodeIds.has(e.from) && visibleNodeIds.has(e.to)),
    })));
    renderAccessibleList(visibleNodeIds, visibleEdgeIds);
  }

  function renderAccessibleList(visibleNodeIds, visibleEdgeIds) {
    const host = document.getElementById('graph-accessible-list');
    if (!host || !currentPayload) return;
    host.replaceChildren();
    const nodeSec = el('div');
    nodeSec.append(el('h4', `Nodes (${visibleNodeIds.size})`));
    for (const n of currentPayload.nodes) {
      if (!visibleNodeIds.has(n.id)) continue;
      const btn = el('button', undefined, 'graph-list-btn');
      btn.type = 'button';
      if (selected?.kind === 'node' && selected.id === n.id) btn.setAttribute('aria-current', 'true');
      const statusText = n.status === 'error' ? 'error' : n.has_gaps ? `${n.gap_count} gap(s)` : 'grounded';
      btn.append(el('span', `${n.label} (${n.occurrences.length} stmt${n.occurrences.length === 1 ? '' : 's'})`),
        el('span', statusText, `tag ${n.status === 'error' ? 'status-invalid' : n.has_gaps ? 'status-needs_review' : 'status-accepted'}`));
      btn.addEventListener('click', () => selectItem('node', n.id, true));
      nodeSec.append(btn);
    }
    const edgeSec = el('div');
    edgeSec.append(el('h4', `Statements (${visibleEdgeIds.size})`));
    for (const e of currentPayload.edges) {
      if (!visibleEdgeIds.has(e.id)) continue;
      const btn = el('button', undefined, 'graph-list-btn');
      btn.type = 'button';
      if (selected?.kind === 'edge' && selected.id === e.id) btn.setAttribute('aria-current', 'true');
      btn.append(el('span', `${e.finding_id.toUpperCase()}: ${e.sentence.slice(0, 90)}${e.sentence.length > 90 ? '…' : ''}`),
        el('span', e.freshness_status, `tag status-${e.freshness_status}`));
      btn.addEventListener('click', () => selectItem('edge', e.id, true));
      edgeSec.append(btn);
    }
    host.append(nodeSec, edgeSec);
  }

  // --- Shared Node Term Picker (bulk across all occurrences of merged node) --
  function buildNodeTermPicker(node, filler, summaryLabel) {
    const box = el('details', undefined, 'ipicker');
    box.append(el('summary', summaryLabel));
    const query = el('input');
    query.type = 'search';
    query.value = filler.label || filler.term_label || '';
    query.setAttribute('aria-label', `Search term for ${filler.var} of ${node.label}`);
    const results = el('ul', undefined, 'term-results');
    const status = el('div', undefined, 'term-status');
    status.setAttribute('role', 'status');
    const target = filler.target;
    const searches = [];
    let shown = [], timer, serial = 0, controller = null;

    async function choose(candidate) {
      await ctx.chooseNodeTerm({
        occurrences: node.occurrences,
        var: filler.var,
        id: candidate.id,
        label: candidate.label,
        provider: candidate.provider,
      });
    }

    async function flag(note) {
      const phrase = query.value.trim() || filler.label || node.label;
      await ctx.flagNodeGap({
        occurrences: node.occurrences,
        var: filler.var,
        phrase,
        note,
        searches,
        candidates: shown.slice(0, 5).map(c => ({ id: c.id, label: c.label, provider: c.provider, prototype: !!c.prototype })),
      });
    }

    function show(data, pending) {
      shown = data.candidates || [];
      results.replaceChildren();
      for (const candidate of shown) {
        const li = el('li', undefined, candidate.ineligible?.length ? 'term-no' : 'term-ok');
        li.append(el('strong', candidate.label || candidate.id));
        if (candidate.prototype) {
          li.append(' ', el('span', 'Prototype term', 'term-badge'));
          const more = el('div', undefined, 'term-more');
          more.id = `gpick-more-${++pickerCounter}`;
          if (candidate.definition) more.append(el('div', candidate.definition, 'term-def'));
          if (candidate.scope_note) more.append(el('div', `Use for: ${candidate.scope_note}`, 'term-def'));
          li.append(more);
          li.setAttribute('aria-describedby', more.id);
        } else {
          li.append(el('code', ` ${candidate.id}`));
          if (candidate.definition) li.append(el('div', candidate.definition, 'term-def'));
        }
        if (candidate.ineligible?.length) {
          li.append(el('div', candidate.ineligible.join('; '), 'term-why'));
        } else {
          li.tabIndex = 0;
          li.addEventListener('click', () => choose(candidate));
          li.addEventListener('keydown', ev => {
            if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); choose(candidate); }
          });
        }
        results.append(li);
      }
      results.append(el('li', pending ? 'Searching online…' : (shown.length ? '' : 'Nothing found.'), 'term-foot'));
      if (pending) return;
      const flagRow = el('li', undefined, 'term-gap');
      const btn = el('button', 'Can’t find a term, flag for ecoskos');
      btn.type = 'button';
      const more = el('details');
      more.append(el('summary', 'Optional note or draft definition for ecoskos'));
      const note = el('textarea');
      note.rows = 2;
      note.placeholder = 'Optional genus-differentia definition or note for curator…';
      note.setAttribute('aria-label', 'Optional note or draft definition for ecoskos');
      more.append(note);
      btn.addEventListener('click', () => flag(note.value));
      flagRow.append(btn, more);
      results.append(flagRow);
    }

    async function search() {
      const q = query.value.trim();
      if (controller) controller.abort();
      if (q.length < 2 || !target) {
        results.replaceChildren();
        status.textContent = '';
        return;
      }
      const mine = ++serial;
      if (!searches.includes(q)) searches.push(q);
      controller = new AbortController();
      const { signal } = controller;
      status.textContent = '';
      try {
        const offline = await ctx.lookupTerms(target, q, 0, signal);
        if (mine === serial) show(offline, true);
      } catch (err) {
        if (err.name !== 'AbortError' && mine === serial) status.textContent = err.message;
      }
      if (mine !== serial) return;
      try {
        const online = await ctx.lookupTerms(target, q, 1, signal);
        if (mine === serial) show(online, false);
      } catch (err) {
        if (err.name !== 'AbortError' && mine === serial) {
          status.textContent = 'Online search unavailable — showing local terms.';
          show({ candidates: shown }, false);
        }
      }
    }

    query.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(search, 350); });
    query.addEventListener('keydown', ev => { if (ev.key === 'Enter') { ev.preventDefault(); search(); } });
    box.addEventListener('toggle', () => { if (box.open && !results.children.length) search(); });
    box.append(query, results, status);
    return box;
  }

  // --- Inspector Sidebar Rendering -------------------------------------------
  function renderIdleInspector(host) {
    const s = currentPayload?.summary || {};
    host.replaceChildren();
    host.append(el('div', undefined, 'inspector-head'));
    host.firstChild.append(el('h3', 'Click a node or edge'));
    host.append(el('p',
      'Select any node to ground terms, flag ecoskos gaps, or record synonyms across all statements that share it. Select any directed edge to inspect the WARP statement, check its scope and readback, and accept it.',
      'muted'));
    const stats = el('div', undefined, 'inspector-section');
    stats.append(
      el('h4', 'Article Graph Overview'),
      el('p', `${s.node_count || 0} canonical nodes · ${s.edge_count || 0} WARP statements · ${s.components || 0} connected component${s.components === 1 ? '' : 's'}`),
      el('p', `ecoskos SKOS export preview: ${s.skos_candidates || 0} candidate term(s), ${s.skos_synonyms || 0} added synonym(s).`, 'muted')
    );
    host.append(stats);
  }

  function renderNodeInspector(host, node) {
    host.replaceChildren();
    const head = el('div', undefined, 'inspector-head');
    head.append(
      el('h3', node.label),
      el('span', node.status === 'error' ? 'error' : node.has_gaps ? `${node.gap_count} gap(s)` : 'grounded',
        `tag ${node.status === 'error' ? 'status-invalid' : node.has_gaps ? 'status-needs_review' : 'status-accepted'}`)
    );
    host.append(head);

    host.append(el('p',
      `${node.template ? `Template: ${node.template}` : 'No node template'} · Entity type: ${node.entity_type || 'unspecified'} · Used in ${node.occurrences.length} statement${node.occurrences.length === 1 ? '' : 's'}`,
      'muted'));

    if (node.names.length > 1) {
      host.append(el('p', `Surface forms merged here: ${node.names.join('; ')}`, 'muted'));
    }

    for (const err of node.validation_errors || []) {
      host.append(el('div', err, 'warning'));
    }

    // Template Variables & Grounding
    const fillSec = el('div', undefined, 'inspector-section');
    fillSec.append(el('h4', node.occurrences.length > 1
      ? `Template terms (updates all ${node.occurrences.length} statements)`
      : 'Template terms'));

    if (!(node.fillers || []).length) {
      fillSec.append(el('p', 'This node uses source wording only (no structured template variables).', 'muted'));
    } else {
      for (const filler of node.fillers) {
        const card = el('div', undefined, `filler-card${filler.is_gap ? ' has-gap' : ''}`);
        const fh = el('div', undefined, 'filler-card-head');
        fh.append(el('strong', filler.var),
          el('span', filler.is_gap ? 'ungrounded gap' : filler.value, `tag ${filler.is_gap ? 'status-needs_review' : 'status-accepted'}`));
        card.append(fh);

        if (filler.is_gap) {
          card.append(el('div', `Paper phrase: “${filler.label || node.label}”`, 'unresolved'));
          if (filler.gap_why) card.append(el('div', filler.gap_why, 'muted'));
        } else {
          const termLine = el('div');
          const abbr = el('abbr', filler.term_label || filler.value, 'term');
          abbr.title = [filler.value, filler.term_definition, filler.term_source].filter(Boolean).join(' — ');
          termLine.append(abbr, el('span', filler.label && filler.label.toLowerCase() !== (filler.term_label || '').toLowerCase()
            ? ` (paper says “${filler.label}”)` : '', 'muted'));
          card.append(termLine);
          if (filler.term_definition) card.append(el('div', filler.term_definition, 'term-def'));

          // Synonym capture for ecoskos SKOS export
          if (!ctx.locked()) {
            const synRow = el('div', undefined, 'synonym-row');
            const phraseDefault = filler.label || node.label;
            const alreadyRecorded = (filler.synonyms || []).some(
              s => s.synonym_label.toLowerCase() === phraseDefault.toLowerCase()
            );
            if (alreadyRecorded) {
              synRow.append(el('span', `Synonym “${phraseDefault}” saved for SKOS`, 'tag status-accepted'));
            } else {
              const synInput = el('input');
              synInput.type = 'text';
              synInput.value = phraseDefault;
              synInput.style.width = 'auto';
              synInput.style.flex = '1';
              synInput.setAttribute('aria-label', `Synonym phrase to attach to ${filler.value}`);
              const synBtn = el('button', '+ Save as SKOS synonym');
              synBtn.type = 'button';
              synBtn.addEventListener('click', () => ctx.addSynonym({
                target_curie: filler.value,
                target_label: filler.term_label || '',
                synonym_label: synInput.value.trim(),
                slot_path: filler.target || '',
                finding_id: node.occurrences[0]?.finding_id || '',
                node_handle: node.occurrences[0]?.node_handle || '',
                sentence: node.occurrences[0]?.sentence || '',
              }));
              synRow.append(synInput, synBtn);
            }
            card.append(synRow);
          }
          if ((filler.synonyms || []).length) {
            card.append(el('div',
              'SKOS altLabels recorded: ' + filler.synonyms.map(s => `“${s.synonym_label}”`).join(', '),
              'muted'));
          }
        }

        if (!ctx.locked() && filler.target) {
          card.append(buildNodeTermPicker(node, filler, filler.is_gap ? 'Find a term or flag gap' : 'Change term'));
        }
        fillSec.append(card);
      }
    }
    host.append(fillSec);

    // Connected Statements (click to jump)
    const connEdges = currentPayload.edges.filter(e => e.from === node.id || e.to === node.id);
    const connSec = el('div', undefined, 'inspector-section');
    connSec.append(el('h4', `Connected statements (${connEdges.length})`));
    for (const edge of connEdges) {
      const btn = el('button', undefined, 'graph-list-btn');
      btn.type = 'button';
      const dir = edge.from === node.id ? '→' : '←';
      btn.append(
        el('span', `${edge.finding_id.toUpperCase()} ${dir} ${(edge.predicate || '').replaceAll('_', ' ')}: ${edge.sentence.slice(0, 72)}${edge.sentence.length > 72 ? '…' : ''}`),
        el('span', edge.freshness_status, `tag status-${edge.freshness_status}`)
      );
      btn.addEventListener('click', () => selectItem('edge', edge.id, true));
      connSec.append(btn);
    }
    host.append(connSec);
  }

  function renderEdgeInspector(host, edge) {
    host.replaceChildren();
    const head = el('div', undefined, 'inspector-head');
    head.append(
      el('h3', `${edge.finding_id.toUpperCase()} · ${edge.group_label || edge.group}`),
      el('span', ctx.statusLabel(edge.freshness_status), `tag status-${edge.freshness_status}`)
    );
    host.append(head);

    // Reviewed sentence
    host.append(el('p', edge.sentence, 'readback'));

    // Triple jump bar
    const fromNode = currentPayload.nodes.find(n => n.id === edge.from);
    const toNode = currentPayload.nodes.find(n => n.id === edge.to);
    const triple = el('div', undefined, 'inspector-triple');
    const fromBtn = el('button', fromNode?.label || edge.from, 'node-jump-btn');
    fromBtn.type = 'button';
    fromBtn.addEventListener('click', () => selectItem('node', edge.from, true));
    const toBtn = el('button', toNode?.label || edge.to, 'node-jump-btn');
    toBtn.type = 'button';
    toBtn.addEventListener('click', () => selectItem('node', edge.to, true));
    triple.append(fromBtn, el('strong', edgeLabel(edge)), toBtn);
    host.append(triple);

    // Validation errors (prominent at top!)
    for (const err of edge.validation_errors || []) {
      host.append(el('div', `${err.check}: ${err.message}`, 'warning'));
    }

    // Re-anchor form when source_fidelity fails
    if (edge.source_fidelity_failed && !ctx.locked()) {
      const rebox = el('div', undefined, 'inspector-section');
      rebox.append(el('h4', 'Fix source quotation (source_fidelity error)'));
      rebox.append(el('p',
        'Paste a continuous verbatim passage from the converted article to re-anchor this statement without re-running the model.',
        'muted'));
      const area = el('textarea');
      area.rows = 3;
      area.value = edge.source_span?.text || '';
      area.setAttribute('aria-label', `Re-anchor source quotation for ${edge.finding_id}`);
      const rebtn = el('button', 'Re-anchor & revalidate', 'primary');
      rebtn.type = 'button';
      rebtn.style.marginTop = '6px';
      rebtn.addEventListener('click', () => ctx.reanchorFinding(edge.finding_id, area.value, edge.source_span?.section || ''));
      rebox.append(area, rebtn);
      host.append(rebox);
    }

    // WARP Readback
    const rbSec = el('div', undefined, 'inspector-section');
    rbSec.append(el('h4', 'WARP Readback'));
    if (!edge.scope) {
      rbSec.append(el('div', 'Scope is unset — select a scope below to derive the proposition and full readback.', 'warning'));
    }
    rbSec.append(el('p', edge.readback?.sentence || '(no readback)', 'muted'));
    if (edge.readback?.missing?.length) {
      rbSec.append(el('div', `Not rendered: ${edge.readback.missing.join(', ')}`, 'muted'));
    }
    host.append(rbSec);

    // Schema-derived editable fields (frame + prominent group slots from WarpSchema)
    const fieldsSec = el('div', undefined, 'inspector-section');
    fieldsSec.append(el('h4', 'Statement qualifiers'));
    const slotSpecs = (ctx.config?.group_slot_specs || {})[edge.group] || [];
    const enumSpecs = slotSpecs.filter(s => s.kind === 'enum' && s.choices?.length && s.name !== 'predicate');
    // Always ensure scope is editable even if config predated group_slot_specs
    if (!enumSpecs.some(s => s.name === 'scope') && (ctx.config?.scopes || []).length) {
      enumSpecs.unshift({ name: 'scope', label: 'Scope', kind: 'enum', choices: ctx.config.scopes });
    }
    for (const spec of enumSpecs) {
      const wrap = el('div', undefined, 'inspector-field');
      const fid = `insp-${edge.finding_id}-${spec.name}`;
      const lbl = el('label', spec.label);
      lbl.htmlFor = fid;
      if (spec.description) lbl.title = spec.description;
      const sel = document.createElement('select');
      sel.id = fid;
      sel.add(new Option('(unset)', ''));
      for (const ch of spec.choices) sel.add(new Option(ch.replaceAll('_', ' '), ch));
      sel.value = edge.record?.[spec.name] || '';
      sel.disabled = ctx.locked();
      sel.addEventListener('change', () => ctx.correctFinding(edge.finding_id, {
        corrections: [{ statement: edge.statement_handle, path: spec.name, value: sel.value || null }],
        note: spec.name,
      }));
      wrap.append(lbl, sel);
      fieldsSec.append(wrap);
    }
    // Display key read-only structured slots (dose, comparator, evidence lines) generically
    const rec = edge.record || {};
    if (rec.dose) {
      const doseTxt = rec.dose.verbatim || `${rec.dose.numeric_value ?? ''} ${rec.dose.unit_text || rec.dose.unit || ''}`.trim();
      if (doseTxt) fieldsSec.append(el('p', `Dose: ${doseTxt}`, 'muted'));
    }
    if ((rec.comparator || []).length) {
      const comps = rec.comparator.map(c => c.comparator_description || c.comparator_type).filter(Boolean).join('; ');
      if (comps) fieldsSec.append(el('p', `Comparator: ${comps}`, 'muted'));
    }
    for (const line of rec.hasEvidenceLines || []) {
      fieldsSec.append(el('p', `Evidence line: ${line.evidence_type || 'not_stated'} · ${line.directionOfEvidenceProvided || 'unstated'}`, 'muted'));
    }
    host.append(fieldsSec);

    // Source quotation (collapsible)
    if (edge.source_span?.text) {
      const qDet = el('details');
      qDet.append(el('summary', `Source quotation (${edge.source_span.section || 'article'})`),
        el('blockquote', `“${edge.source_span.text}”`));
      host.append(qDet);
    }

    // Judge notes (auto-open only on blocking concern)
    if (edge.judgement && !edge.judgement.error) {
      const j = edge.judgement;
      const blocking = (j.concerns || []).filter(c => c.severity === 'blocking');
      const jDet = el('details');
      if (blocking.length) jDet.open = true;
      jDet.append(el('summary', `Model judge: ${j.verdict} (${blocking.length} blocking, ${(j.concerns || []).length} total)`));
      for (const c of j.concerns || []) {
        const row = el('div', undefined, `judge-concern severity-${c.severity}`);
        row.append(el('strong', c.criterion.replaceAll('_', ' ')), el('span', c.severity, 'ops'), el('span', c.note));
        jDet.append(row);
      }
      host.append(jDet);
    }

    // Residue & Advanced JSON editor (collapsed by default)
    if ((edge.residue || []).length) {
      const rDet = el('details');
      rDet.append(el('summary', `Residue (${edge.residue.length})`),
        el('pre', edge.residue.map(r => `- ${r.text} → ${r.placed_in} (${r.label})`).join('\n')));
      host.append(rDet);
    }
    const advDet = el('details');
    advDet.append(el('summary', 'Advanced: edit structured JSON'));
    const jsonArea = el('textarea');
    jsonArea.rows = 12;
    jsonArea.value = JSON.stringify(edge.records || {}, null, 2);
    jsonArea.disabled = ctx.locked();
    jsonArea.setAttribute('aria-label', `Structured JSON record for ${edge.finding_id}`);
    const applyJson = el('button', 'Validate and save JSON');
    applyJson.type = 'button';
    applyJson.disabled = ctx.locked();
    applyJson.addEventListener('click', () => {
      let parsed;
      try { parsed = JSON.parse(jsonArea.value); }
      catch (err) { ctx.showError(new Error('Invalid JSON: ' + err.message)); return; }
      ctx.correctFinding(edge.finding_id, { records: parsed, note: 'structured edit' });
    });
    advDet.append(jsonArea, applyJson);
    host.append(advDet);

    // Sticky reviewer actions footer
    const canAccept = !ctx.locked() && ['current', 'needs_review', 'accepted'].includes(edge.freshness_status);
    const bar = el('div', undefined, 'inspector-sticky-actions');
    const accBtn = el('button', edge.freshness_status === 'accepted' ? 'Accepted ✓' : 'Accept', 'primary');
    accBtn.type = 'button';
    accBtn.disabled = !canAccept;
    accBtn.addEventListener('click', () => ctx.reviewFinding(edge.finding_id, 'accepted'));

    const accNextBtn = el('button', 'Accept & Next →');
    accNextBtn.type = 'button';
    accNextBtn.disabled = !canAccept;
    accNextBtn.addEventListener('click', async () => {
      const next = nextUnacceptedEdgeAfter(currentPayload, edge.id);
      await ctx.reviewFinding(edge.finding_id, 'accepted');
      if (next) selectItem('edge', next.id, true);
    });

    const rejBtn = el('button', 'Reject');
    rejBtn.type = 'button';
    rejBtn.disabled = ctx.locked();
    rejBtn.addEventListener('click', () => ctx.reviewFinding(edge.finding_id, 'rejected'));

    const clrBtn = el('button', 'Reset');
    clrBtn.type = 'button';
    clrBtn.disabled = ctx.locked();
    clrBtn.addEventListener('click', () => ctx.reviewFinding(edge.finding_id, 'pending'));

    bar.append(accBtn, accNextBtn, rejBtn, clrBtn);
    host.append(bar);
  }

  function renderInspector() {
    const host = document.getElementById('graph-inspector');
    if (!host) return;
    if (!currentPayload || !selected) {
      renderIdleInspector(host);
      return;
    }
    if (selected.kind === 'node') {
      const node = currentPayload.nodes.find(n => n.id === selected.id);
      if (node) { renderNodeInspector(host, node); return; }
    } else if (selected.kind === 'edge') {
      const edge = currentPayload.edges.find(e => e.id === selected.id);
      if (edge) { renderEdgeInspector(host, edge); return; }
    }
    selected = null;
    renderIdleInspector(host);
  }

  function selectItem(kind, id, focusCanvas) {
    selected = { kind, id };
    if (network) {
      try {
        if (kind === 'node') {
          network.selectNodes([id], false);
          if (focusCanvas) network.focus(id, { scale: 1.05, animation: { duration: 240 } });
        } else {
          network.selectEdges([id]);
        }
      } catch (_e) { /* item may be filtered out */ }
    }
    renderInspector();
    // Update aria-current in accessible list
    applyFilters();
  }

  function destroy() {
    if (network) {
      try { network.destroy(); } catch (_e) { /* ignore */ }
      network = null;
    }
    visNodes = null;
    visEdges = null;
  }

  let controlsWired = false;
  function wireControlsOnce() {
    if (controlsWired) return;
    controlsWired = true;
    document.getElementById('graph-filter-status')?.addEventListener('change', applyFilters);
    document.getElementById('graph-search')?.addEventListener('input', applyFilters);
    document.getElementById('graph-fit')?.addEventListener('click', () => {
      if (network) network.fit({ animation: { duration: 280 } });
    });
    const listToggle = document.getElementById('graph-list-toggle');
    listToggle?.addEventListener('click', () => {
      const listEl = document.getElementById('graph-accessible-list');
      if (!listEl) return;
      const open = listEl.hidden;
      listEl.hidden = !open;
      listToggle.setAttribute('aria-expanded', String(open));
    });
  }

  async function render(payload, callbacks) {
    currentPayload = payload;
    ctx = callbacks;
    wireControlsOnce();
    renderChecklist(payload);

    const canvasHost = document.getElementById('graph-network');
    if (!canvasHost) return;
    if (!payload.nodes.length && !payload.edges.length) {
      destroy();
      canvasHost.replaceChildren(el('div', 'No annotated statements yet. Verify sentences in Stage 4, then click “Annotate verified sentences” above.', 'graph-empty'));
      renderInspector();
      return;
    }

    await ensureVis();
    destroy();
    canvasHost.replaceChildren();

    const groups = payload.node_groups || [];
    visNodes = new window.vis.DataSet(payload.nodes.map(n => ({
      id: n.id,
      label: nodeDisplayLabel(n),
      x: n.x,
      y: n.y,
      shape: 'box',
      borderWidth: n.status === 'error' ? 2.5 : 1.6,
      shapeProperties: { borderDashes: n.has_gaps ? [5, 3] : false },
      color: nodeColor(n, groups),
      font: { color: '#0f172a', size: 13 },
      title: `${n.label}\n${n.template || n.entity_type || 'node'} · ${n.occurrences.length} statement(s)`,
    })));

    visEdges = new window.vis.DataSet(payload.edges.map(e => {
      const st = edgeStyle(e);
      return {
        id: e.id,
        from: e.from,
        to: e.to,
        label: edgeLabel(e),
        arrows: { to: { enabled: true, scaleFactor: 0.72 } },
        dashes: st.dashes,
        width: st.width,
        color: { color: st.color, highlight: '#0f172a', hover: st.color },
        font: { size: 11, align: 'middle', color: '#334155', strokeWidth: 4, strokeColor: '#ffffff' },
        title: `${e.finding_id.toUpperCase()}: ${e.sentence}`,
      };
    }));

    network = new window.vis.Network(canvasHost, { nodes: visNodes, edges: visEdges }, {
      nodes: {
        shape: 'box',
        margin: { top: 8, right: 11, bottom: 8, left: 11 },
        widthConstraint: { maximum: 220 },
      },
      edges: {
        smooth: { type: 'curvedCW', roundness: 0.16 },
        selectionWidth: 2.5,
      },
      physics: { enabled: false },
      interaction: { hover: true, tooltipDelay: 120, navigationButtons: true, keyboard: false },
    });

    network.on('selectNode', p => {
      if (p.nodes.length) selectItem('node', p.nodes[0], false);
    });
    network.on('selectEdge', p => {
      if (p.nodes.length) return;
      if (p.edges.length) selectItem('edge', p.edges[0], false);
    });
    network.on('deselectNode', p => {
      if (!p.nodes.length && !p.edges.length) { selected = null; renderInspector(); }
    });
    network.on('deselectEdge', p => {
      if (!p.nodes.length && !p.edges.length) { selected = null; renderInspector(); }
    });

    applyFilters();
    network.fit({ animation: false });
    if (selected) selectItem(selected.kind, selected.id, false);
    else renderInspector();
  }

  window.LoomGraphWorkbench = { render, destroy, selectItem };
})();
