'use strict';
const $ = id => document.getElementById(id);
let config, state, saveTimer, pollTimer, dirty = false, editGeneration = 0;
let operations = Promise.resolve();
let activeStage = null;
let sentenceFilter = 'all';
let sentenceCompactMode = null; // null = auto (compact when pending === 0), true/false = manual override
let stage5CardMode = false;
let graphPayload = null;
let helpSerial = 0;
const STAGES = ['setup', 'study', 'sections', 'sentences', 'graph', 'export'];
const token = document.querySelector('meta[name="csrf-token"]').content;
// Loom serves this page per assignment: its API is the stand-alone tool's,
// under the assignment's own prefix, and the paper is already chosen.
const base = document.body.dataset.api;
const assignedPaper = document.body.dataset.paper;
const editable = document.body.dataset.editable !== 'false';
const locked = () => !editable || !!state?.busy;

function clearError() { $('error').hidden = true; $('error').textContent = ''; }
function showError(error) { $('error').textContent = error.message || String(error); $('error').hidden = false; }
function showNotice(text) {
  const el = $('status-notice');
  if (!el) return;
  el.textContent = text || '';
  el.hidden = !text;
}
function action(fn, freeze = true) {
  operations = operations.catch(() => {}).then(async () => {
    if (freeze) { $('document').inert = true; $('setup').inert = true; $('documents').disabled = true; }
    try { const out = await fn(); clearError(); return out; }
    finally { if (freeze) { $('document').inert = false; $('setup').inert = false; $('documents').disabled = false; } }
  }).catch(error => { showError(error); throw error; });
  operations.catch(() => {});
  return operations;
}
async function api(path, options = {}) {
  const headers = {'X-CSRFToken': token, ...options.headers};
  if (options.body && !(options.body instanceof FormData)) {
    headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(options.body);
  }
  const response = await fetch(path, {...options, headers});
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.error || response.statusText);
  }
  return response.json();
}
const endpoint = suffix => `${base}/documents/${state.id}${suffix || ''}`;
function element(tag, text, className) {
  const node = document.createElement(tag); if (text !== undefined) node.textContent = text;
  if (className) node.className = className; return node;
}
// Freshness is the server's decision (review_state.py); the page only reads it.
function current(f) { return !!f.freshness?.exportable; }

// --- semantic alignments (corpus_align.py) -------------------------------------------------
// Inspection only. The panel reads what the model proposed and the server
// checked; nothing here builds or edits an alignment.

// One text with its spans marked. Spans overlap - "increased" is both the
// predicate and the direction - so the text is cut at every boundary and each
// piece carries every alignment covering it.
function marked(text, spans) {
  const cuts = [...new Set([0, text.length, ...spans.flatMap(s => [s.start, s.end])])]
    .filter(at => at >= 0 && at <= text.length).sort((a, b) => a - b);
  const out = document.createDocumentFragment();
  for (let index = 0; index < cuts.length - 1; index++) {
    const [from, to] = [cuts[index], cuts[index + 1]];
    if (from === to) continue;
    const piece = text.slice(from, to);
    const covering = spans.filter(s => s.start <= from && s.end >= to);
    if (!covering.length) { out.append(document.createTextNode(piece)); continue; }
    const mark = element('mark', piece, `evidence-${covering[0].evidence_class} status-${covering[0].status}`);
    mark.dataset.alignments = covering.map(s => s.alignment_id).join(' ');
    mark.title = covering.map(s => `${s.role.replaceAll('_', ' ')} · ${s.status}`).join('\n');
    out.append(mark);
  }
  return out;
}

function linkHighlights(panel) {
  const touch = (id, on) => {
    for (const node of panel.querySelectorAll('[data-alignments]'))
      node.classList.toggle('linked', on && node.dataset.alignments.split(' ').includes(id));
  };
  for (const node of panel.querySelectorAll('[data-alignments]')) {
    const ids = node.dataset.alignments.split(' ');
    node.addEventListener('mouseenter', () => ids.forEach(id => touch(id, true)));
    node.addEventListener('mouseleave', () => ids.forEach(id => touch(id, false)));
  }
}

// --- judgements (warp_judge.py) -----------------------------------------------------------
// A second model's reading of the first one's work. Inspection only: accepting
// a judgement neither verifies a sentence nor applies a reworded one, and the
// page never writes a verdict of its own. `verdict` is the server's, computed
// from the severities the judge gave; `model_verdict` is the judge's own label,
// and the two are shown together when they disagree.
const VERDICT_LABEL = {accept: 'nothing to act on', revise: 'a concern to fix',
                       reject: 'a blocking problem'};

function judgementSummary(found, what) {
  if (!found) return `Judgement: none for this ${what}`;
  if (found.error) return `Judging this ${what} failed: ${found.error}`;
  const blocking = (found.concerns || []).filter(c => c.severity === 'blocking').length;
  const concerns = (found.concerns || []).filter(c => c.severity === 'concern').length;
  const unmet = (found.criteria || []).filter(c => c.met === 'no').length;
  return `Judge (${found.judge_model?.label || found.judge_model?.model || 'unnamed'}):`
    + ` ${found.verdict} - ${VERDICT_LABEL[found.verdict] || ''}`
    + ` · ${blocking} blocking, ${concerns} concern${concerns === 1 ? '' : 's'}`
    + ` · ${unmet} of ${(found.criteria || []).length} criteria unmet`
    + (found.self_judged ? ' · self-assessed' : '');
}

function renderJudgement(body, found, finding, what) {
  if (found.self_judged) body.append(element('div',
    'The judge was the model that did this work, so this is a self-assessment and weaker '
    + 'evidence than an independent one.', 'warning'));
  const disagreement = found.checks?.verdict_disagreement;
  if (disagreement) body.append(element('div',
    `The judge labelled this “${disagreement.model}” but the severities it gave read as `
    + `“${disagreement.computed}”. Both are kept; read the concerns.`, 'warning'));
  for (const problem of found.checks?.problems || []) body.append(element('div',
    `Problem with the judge's own reply: ${problem.replaceAll('_', ' ')}`, 'warning'));
  if (found.summary) body.append(element('p', found.summary));
  for (const concern of found.concerns || []) {
    const row = element('div', undefined, `judge-concern severity-${concern.severity}`);
    row.append(element('strong', concern.criterion.replaceAll('_', ' ')),
               element('span', concern.severity, 'ops'), element('span', concern.note));
    if (concern.quotation) row.append(element('blockquote',
      `“${concern.quotation}”`
      + (concern.found === false ? ' — not found in what the judge was shown' : ''),
      concern.found === false ? 'source-said' : ''));
    body.append(row);
  }
  const rows = element('div', undefined, 'judge-criteria');
  for (const entry of found.criteria || []) {
    const row = element('div', undefined, `judge-criterion met-${entry.met}`);
    row.append(element('strong', entry.criterion.replaceAll('_', ' ')),
               element('span', entry.met, 'ops'), element('span', entry.note || '', 'muted'));
    rows.append(row);
  }
  body.append(element('h4', 'Criteria'), rows);
  if (found.fit_grade && found.fit_grade !== 'agrees') body.append(element('p',
    `The judge would have graded this fit “${found.fit_grade}” rather than `
    + `“${found.fit_grade_given || 'unstated'}”.`, 'muted'));
  if (found.suggested_sentence) {
    body.append(element('h4', 'Suggested wording'));
    body.append(element('blockquote', found.suggested_sentence));
  }
  if (what !== 'sentence') return;
  const verdict = element('div', undefined, 'actions');
  for (const [decision, label] of [['accepted', 'Accept'], ['rejected', 'Set aside'],
                                   ['pending', 'Reset']]) {
    const button = element('button', label, decision === 'accepted' ? 'primary' : '');
    button.disabled = locked();
    button.addEventListener('click', () => action(async () => {
      await save();
      state = await api(endpoint(`/findings/${finding.finding_id}/judgement/review`),
        {method: 'POST', body: {version: state.version, decision}});
      render();
    }));
    verdict.append(button);
  }
  body.append(verdict);
}

function judgementPanel(found, finding, what = 'sentence') {
  const details = element('details', undefined, 'judgement');
  details.dataset.panelKey = `judge-${what}:${finding.finding_id}`;
  details.append(element('summary', judgementSummary(found, what)));
  const body = element('div');
  if (found.error) body.append(element('p', 'Judge again to retry.', 'muted'));
  else renderJudgement(body, found, finding, what);
  details.append(body);
  return details;
}

// The judgement of a fit applies only to the fragment it was made from, which
// is `record_result`'s rule: a correction leaves it in place and not applying.
function annotationJudgement(finding) {
  const envelope = finding.annotation;
  if (!envelope || envelope.format !== 'interstitial-annotation/1') return null;
  const found = envelope.judgement;
  if (!found || found.fragment_hash !== envelope.fragment_hash) return null;
  return found;
}

// The judge line above the findings: what has been judged, and what needs a look.
function renderJudgementNote() {
  const judged = state.findings.filter(f => f.judgement && !f.judgement.error);
  // The project's owner may switch the judge off: its controls go, and
  // judgements made before it was switched off still show.
  const off = config.switches?.judge === false;
  $('judgement-note').hidden = !state.findings.length || (off && !judged.length);
  for (const el of [$('judge-model'), $('judge'), ...$('judge-model').labels]) el.hidden = off;
  const totals = {reject: 0, revise: 0, blocking: 0, self: 0, problems: 0, fits: 0, fitsFlagged: 0};
  for (const finding of judged) {
    const found = finding.judgement;
    totals[found.verdict] = (totals[found.verdict] || 0) + 1;
    totals.blocking += (found.concerns || []).filter(c => c.severity === 'blocking').length;
    totals.self += found.self_judged ? 1 : 0;
    totals.problems += (found.checks?.problems || []).length;
  }
  for (const finding of state.findings) {
    const found = annotationJudgement(finding);
    if (!found || found.error) continue;
    totals.fits += 1;
    totals.fitsFlagged += found.verdict === 'accept' ? 0 : 1;
  }
  $('judgement-counts').textContent = judged.length
    ? `Judge: ${judged.length}/${state.findings.length} · ${totals.reject} reject, ${totals.revise} revise, ${totals.blocking} blocking`
      + (totals.fits ? ` · ${totals.fits} annotations (${totals.fitsFlagged} flagged)` : '')
      + (totals.problems ? ` · ${totals.problems} judge errors` : '')
      + (totals.self ? ' · self-assessed' : '') + ' '
    : 'Not judged yet. ';
}

function alignmentSummary(finding) {
  const found = finding.alignments;
  if (!found) return 'Semantic alignments: none proposed yet';
  if (found.error) return `Semantic alignments failed: ${found.error}`;
  const v = found.validation || {}, counts = v.by_status || {};
  const classes = v.by_evidence_class || {};
  return `Semantic alignments: ${v.alignments || 0} across ${Object.keys(v.by_role || {}).length}`
    + ` roles · ${counts.valid || 0} valid, ${counts.unverified || 0} to check,`
    + ` ${counts.invalid || 0} invalid · ${classes.inferred || 0} inferred`
    + ` · ${Math.round((v.coverage?.fraction || 0) * 100)}% of the sentence aligned`;
}

function alignmentPanel(finding) {
  const details = element('details', undefined, 'alignment');
  details.dataset.panelKey = `align:${finding.finding_id}`;
  details.append(element('summary', alignmentSummary(finding)));
  const body = element('div', 'Loading…', 'muted');
  details.append(body);
  let loaded = false;
  details.addEventListener('toggle', () => {
    if (!details.open || loaded) return;
    loaded = true;
    action(async () => {
      const view = await api(endpoint(`/findings/${finding.finding_id}/alignments`));
      body.replaceChildren(); body.className = '';
      renderAlignments(body, view, finding);
      linkHighlights(body);
    });
  });
  return details;
}

function renderAlignments(body, view, finding) {
  const validation = view.validation || {};
  if (view.status?.status && view.status.status !== 'valid')
    body.append(element('div', `These alignments are ${view.status.status}`
      + (view.status.reasons?.length ? `: ${view.status.reasons.join('; ')}` : '.'), 'warning'));
  for (const check of validation.checks || []) if (check.severity === 'problem')
    body.append(element('div', `${check.check.replaceAll('_', ' ')}: ${check.message}`, 'warning'));
  const sentence = element('p', undefined, 'aligned-sentence');
  sentence.append(marked(view.sentence, view.sentence_spans));
  body.append(element('h4', 'Interstitial sentence'), sentence);
  body.append(element('h4', 'Source passage' + (view.windows.length > 1 ? 's' : '')));
  for (const window of view.windows) {
    const block = element('blockquote', undefined, 'aligned-source');
    block.append(marked(window.text, window.spans));
    body.append(element('p', window.section || 'article', 'muted'), block);
  }
  const rows = element('div', undefined, 'alignment-rows');
  for (const found of view.alignments) {
    const row = element('div', undefined, `alignment-row evidence-${found.evidence_class} status-${found.status}`);
    row.dataset.alignments = found.alignment_id;
    row.append(element('strong', found.role.replaceAll('_', ' ')),
               element('span', found.operations.join(' + '), 'ops'),
               element('span', `${found.evidence_class} · ${found.status}`, 'muted'));
    if (found.implicit) row.append(element('span', `implicit: ${found.implicit_reason || 'no source span'}`, 'muted'));
    if (found.note) row.append(element('span', found.note, 'muted'));
    if (found.problems?.length) row.append(element('span', found.problems.join('; '), 'source-said'));
    rows.append(row);
  }
  body.append(element('h4', 'Roles'), rows);
  const unaligned = validation.coverage?.unaligned || [];
  if (unaligned.length) body.append(element('p',
    `Not accounted for by any alignment: ${unaligned.map(piece => `“${piece}”`).join(', ')}`, 'muted'));
  const verdict = element('div', undefined, 'actions');
  for (const [decision, label] of [['accepted', 'Accept alignments'], ['rejected', 'Reject'], ['pending', 'Reset']]) {
    const button = element('button', label, decision === 'accepted' ? 'primary' : '');
    button.disabled = locked();
    button.addEventListener('click', () => action(async () => {
      await save();
      state = await api(endpoint(`/findings/${finding.finding_id}/alignments/review`),
        {method: 'POST', body: {version: state.version, decision}});
      render();
    }));
    verdict.append(button);
  }
  body.append(verdict);
}
function markDirty() {
  if (!editable) return;
  dirty = true; editGeneration++; $('saved').textContent = 'Saving…'; $('saved').className = 'muted dirty';
  clearTimeout(saveTimer); saveTimer = setTimeout(() => action(save, false), 600);
}
async function save() {
  clearTimeout(saveTimer);
  if (!editable || !state || state.busy || !dirty) return;
  const generation = editGeneration;
  const findings = [...document.querySelectorAll('.finding')].map(card => ({
    finding_id: card.dataset.id, sentence: card.querySelector('textarea').value, review: card.dataset.review
  }));
  const models = Object.fromEntries(['extract', 'annotate', 'judge']
    .map(step => [step, $(step + '-model').value])
    // The judge may be switched off, which is not a model key; the other two
    // may not, so an unconfigured value for them is dropped rather than sent.
    .filter(([step, key]) => Object.hasOwn(config.models, key)
                             || (step === 'judge' && key === config.judge?.off)));
  const body = {version: state.version, findings, models};
  if (!groupLocked() && $('predicate-group').value)
    body.predicate_group = $('predicate-group').value;
  if (!state.extraction && Object.hasOwn(config.conversions, $('conversion').value))
    body.conversion = $('conversion').value;
  // The server refuses a section change once sentences exist, so a saved edit
  // to an extracted paper must not carry one.
  if (state.sections && !state.extraction) body.sections = chosenSections().map(entry => entry.index);
  try {
    state = await api(endpoint(), {method: 'PATCH', body});
  } catch (error) {
    $('saved').textContent = 'Save failed — unsaved changes';
    $('saved').className = 'muted dirty';
    throw error;
  }
  dirty = generation !== editGeneration;
  $('saved').textContent = dirty ? 'Saving…' : 'Saved';
  $('saved').className = dirty ? 'muted dirty' : 'muted';
  if (dirty) await save();
  updateControls();
}
function isPass1Only() {
  return config?.annotation_pass === 'pass1_study';
}
function updateControls() {
  if (!state) return;
  const isLocked = locked();
  const pass1 = isPass1Only();
  const hasModels = Object.keys(config?.models || {}).length > 0;
  if ($('setup')) $('setup').hidden = pass1;
  if ($('statements-workflow')) $('statements-workflow').hidden = pass1;
  const verified = state.findings.filter(f => f.review === 'verified').length;
  const ignored = state.findings.filter(f => f.review === 'ignored').length;
  const active = state.findings.filter(f => f.review !== 'ignored' && !f.split_into?.length);
  const readyToSubmit = active.filter(f => f.review === 'verified' && current(f)).length;
  const studies = state.design?.studies || [];
  const verifiedStudies = studies.filter(s => s.review === 'verified').length;
  for (const el of document.querySelectorAll('[data-pass2-only]')) el.hidden = pass1;
  for (const el of document.querySelectorAll('[data-pass1-only]')) el.hidden = !pass1;
  if ($('design-reminder-sections')) $('design-reminder-sections').hidden = pass1 || state.design?.review === 'verified';
  if ($('design-reminder-graph')) $('design-reminder-graph').hidden = pass1 || state.design?.review === 'verified';
  updateStageBadges(verified, ignored, active.length, readyToSubmit, studies.length, verifiedStudies);
  $('counts').textContent = `${verified} verified · ${ignored} ignored · ${state.findings.length - verified - ignored} pending`;
  if ($('submit-readiness')) {
    if (pass1) {
      $('submit-readiness').textContent = !studies.length
        ? ''
        : (verifiedStudies === studies.length
          ? `Ready (${verifiedStudies}/${studies.length} studies)`
          : `${verifiedStudies}/${studies.length} studies verified`);
    } else {
      $('submit-readiness').textContent = !state.findings.length
        ? ''
        : (readyToSubmit === active.length && active.length > 0
          ? `Ready (${readyToSubmit}/${active.length})`
          : `${readyToSubmit}/${active.length} accepted`);
    }
  }
  if ($('submit-btn')) $('submit-btn').disabled = state.busy;
  const ready = !!state.sections && chosenSections().length > 0 &&
    !!$('predicate-group').value && hasModels;
  $('predicate-group').disabled = isLocked || groupLocked();
  if ($('restart')) $('restart').querySelector('button').disabled = isLocked;
  $('convert').disabled = isLocked || !!state.extraction || (!pass1 && !$('predicate-group').value);
  $('extract').disabled = isLocked || !!state.extraction || !ready;
  $('extract-model').disabled = isLocked || !!state.extraction || !hasModels;
  $('annotate').disabled = isLocked || !verified || !hasModels;
  $('annotate-model').disabled = isLocked || !hasModels;
  const hasAnyWork = state.findings.some(f => f.annotation) || studies.length > 0;
  const hasExportable = state.findings.some(current) || verifiedStudies > 0;
  const hasAnnotations = state.findings.some(f => f.annotation);
  $('download').disabled = state.busy || !hasAnyWork;
  $('download-schema').disabled = state.busy || !hasExportable;
  $('download-corpus').disabled = state.busy || !(state.corpus && state.corpus.document);
  if ($('download-graph-json')) $('download-graph-json').disabled = state.busy || !hasAnnotations;
  if ($('download-graphml')) $('download-graphml').disabled = state.busy || !hasAnnotations;
  if ($('download-skos')) $('download-skos').disabled = state.busy || !hasAnyWork;
  $('align').disabled = isLocked || !state.findings.length || !(state.corpus && state.corpus.document);
  $('judge-model').disabled = isLocked;
  $('judge').disabled = isLocked || !state.findings.length
    || $('judge-model').value === config.judge?.off;
  $('assemble').disabled = isLocked || !hasAnyWork;
  $('activity').hidden = !state.busy; $('message').textContent = state.message;
  placeProgress();
  $('empty').hidden = state.findings.length > 0;
  for (const el of document.querySelectorAll('.finding button, .finding textarea')) el.disabled = isLocked;
  const design = state.design && !state.design.error;
  $('design').disabled = isLocked || !(state.corpus && state.corpus.document) || !hasModels;
  for (const id of ['design-save', 'design-verify', 'design-reset']) $(id).disabled = isLocked || !design;
  $('design-verify').hidden = !design || state.design.review === 'verified';
  $('design-reset').hidden = !design || state.design.review !== 'verified';
  for (const el of document.querySelectorAll('#design-body textarea, #design-body input, #design-body select')) el.disabled = isLocked;
}
// Source document bibliographic fields (EcoDocument). Study-level fields
// live in the Study design panel (EcoStudy).
const SOURCE_FIELDS = [
  ['doi', 'DOI', 'doi'],
  ['title', 'Title', 'text'],
  ['authors', 'Authors (one per line)', 'authors'],
  ['year', 'Year', 'number'],
  ['journal', 'Journal', 'text'],
  ['pmid', 'PubMed ID', 'text'],
];
const SOURCE_ORIGIN_LABEL = {
  ris: 'RIS',
  crossref: 'Crossref',
  human: 'Edited',
  document: 'Document',
  article: 'From PDF',
};
function sourceFieldInputValue(key, value) {
  if (value === undefined || value === null) return '';
  if (key === 'authors' && Array.isArray(value)) return value.join('\n');
  return String(value);
}
function sourceFormPayload() {
  const payload = {version: state.version};
  for (const [key] of SOURCE_FIELDS) {
    const input = $(`src-${key}`);
    if (!input) continue;
    const raw = input.value;
    if (key === 'authors') {
      payload.authors = raw.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    } else if (key === 'year') {
      payload.year = raw.trim() ? Number(raw.trim()) : null;
    } else {
      payload[key] = raw.trim() || null;
    }
  }
  return payload;
}
function renderSource() {
  const source = state.source_document || {record: {}, provenance: {}, warnings: []};
  const record = source.record || {};
  const panel = $('source');
  panel.hidden = false;
  $('source-fields').replaceChildren();
  $('source-warnings').replaceChildren();
  const verified = source.review === 'verified';
  const statusEl = $('source-status');
  if (statusEl) {
    const hasAny = Object.keys(record).length > 0;
    statusEl.hidden = !hasAny;
    statusEl.textContent = verified ? 'verified' : 'unverified';
    statusEl.className = `tag ${verified ? 'status-accepted' : ''}`;
  }
  const matched = source.crossref?.matched_on;
  const fromRis = Object.values(source.provenance || {}).some(p => p?.source === 'ris');
  $('source-match').textContent = fromRis
    ? 'Inherited from RIS'
    : matched
      ? `Crossref (${matched})`
      : '';
  const grid = element('div', undefined, 'source-grid');
  for (const [key, label, kind] of SOURCE_FIELDS) {
    const value = record[key];
    const where = source.provenance?.[key] || {};
    const wrap = element('div', undefined, `source-field${key === 'title' || key === 'authors' || key === 'doi' ? ' wide' : ''}`);
    const head = element('div', undefined, 'source-field-head');
    const lbl = element('label', label); lbl.htmlFor = `src-${key}`;
    head.append(lbl);
    if (where.source) {
      const origin = where.source;
      const tagText = origin === 'crossref' && where.status === 'corrected'
        ? 'Crossref (differs)'
        : (SOURCE_ORIGIN_LABEL[origin] || origin);
      const tag = element('span', tagText, `source-tag ${origin}${where.status === 'corrected' ? ' differs' : ''}`);
      if (where.status === 'corrected' && where.article_said)
        tag.title = 'PDF reads: ' + (Array.isArray(where.article_said) ? where.article_said.join(', ') : String(where.article_said));
      head.append(tag);
    }
    wrap.append(head);
    let input;
    if (kind === 'authors') {
      input = element('textarea');
      input.rows = Math.max(2, Math.min(6, Array.isArray(value) ? value.length : 2));
    } else {
      input = element('input');
      input.type = kind === 'number' ? 'number' : 'text';
      if (kind === 'number') { input.min = '1400'; input.max = '2100'; }
    }
    input.id = `src-${key}`;
    input.value = sourceFieldInputValue(key, value);
    input.disabled = locked();
    if (kind === 'doi') {
      input.placeholder = '10.1000/xyz123';
      const row = element('div', undefined, 'doi-row');
      const pull = element('button', 'Pull from Crossref');
      pull.type = 'button';
      pull.id = 'source-crossref';
      pull.disabled = locked();
      pull.addEventListener('click', () => action(async () => {
        const doi = input.value.trim();
        if (!doi) throw new Error('Enter a DOI first.');
        await save();
        const res = await api(endpoint('/source/crossref'), {
          method: 'POST', body: {version: state.version, doi},
        });
        state = res;
        render();
        if (res.crossref_found) showNotice(`Pulled metadata from Crossref for ${doi}.`);
        else showNotice(res.crossref_warnings?.[0] || `No Crossref match for ${doi}.`);
      }));
      row.append(input, pull);
      wrap.append(row);
    } else {
      wrap.append(input);
    }
    grid.append(wrap);
  }
  const actions = element('div', undefined, 'actions');
  const saveBtn = element('button', 'Save source');
  saveBtn.type = 'button'; saveBtn.id = 'source-save'; saveBtn.disabled = locked();
  saveBtn.addEventListener('click', () => action(async () => {
    await save();
    const res = await api(endpoint('/source'), {method: 'PATCH', body: sourceFormPayload()});
    state = res;
    render();
    showNotice(res.document_sync_skipped?.doi
      ? 'Source saved (DOI is already used by another document in this project).'
      : 'Source document saved.');
  }));
  const verifyBtn = element('button', verified ? 'Reset verification' : 'Verify source', verified ? '' : 'primary');
  verifyBtn.type = 'button'; verifyBtn.id = 'source-verify'; verifyBtn.disabled = locked() || !Object.keys(record).length;
  verifyBtn.addEventListener('click', () => action(async () => {
    await save();
    state = await api(endpoint('/source/verify'), {
      method: 'POST', body: {version: state.version, review: verified ? 'pending' : 'verified'},
    });
    render();
    showNotice(verified ? 'Source verification reset.' : 'Source document verified.');
  }));
  actions.append(saveBtn, verifyBtn);
  $('source-fields').append(grid, actions);
  for (const warning of source.warnings || [])
    $('source-warnings').append(element('div', warning, 'warning'));
}

// DocumentSectionEnum keys that carry the authors' own findings, which is what
// the "Findings only" preset keeps. Context sections (abstract, methods) are a
// judgement for the reviewer rather than something a preset should make.
const FINDINGS_SECTIONS = ['results', 'discussion', 'conclusion'];
const SECTION_ROLES = {title: 'title', references: 'references', back_matter: 'back matter'};

function sectionLabel(entry) {
  if (SECTION_ROLES[entry.role]) return SECTION_ROLES[entry.role];
  if (!entry.section) return 'unmapped';
  return entry.section + (entry.inherited ? ' (inherited)' : '');
}
function chosenSections() { return (state.sections || []).filter(entry => entry.include); }
// Always by index, never by a captured object: save() replaces `state` wholesale
// with the server's reply, so a section a checkbox closed over is orphaned the
// moment anything saves, and ticking it would then change nothing.
function sectionAt(index) { return (state.sections || []).find(entry => entry.index === index); }
function updateSectionCounts() {
  if (!state.sections) { $('section-counts').textContent = ''; return; }
  const words = chosenSections().reduce((total, entry) => total + entry.words, 0);
  const all = state.sections.reduce((total, entry) => total + entry.words, 0);
  $('section-counts').textContent = `${chosenSections().length} of ${state.sections.length} sections · ${words.toLocaleString()} of ${all.toLocaleString()} words`;
}
function setSections(keep) {
  const byIndex = new Map(state.sections.map(entry => [entry.index, entry]));
  for (const entry of state.sections) entry.include = keep(entry);
  for (const box of $('section-list').querySelectorAll('input[type=checkbox]'))
    box.checked = byIndex.get(Number(box.dataset.index)).include;
  updateSectionCounts(); updateControls(); markDirty();
}
function renderSections() {
  // A paper extracted before this choice existed has no section list, and
  // nothing useful to say about one, so the panel stays out of its way.
  $('sections').hidden = !state.sections;
  $('conversion-panel').hidden = !state.sections && !!state.extraction;
  const frozen = !!state.extraction || !editable;
  $('conversion').value = state.conversion || config.default_conversion;
  $('conversion').disabled = state.busy || frozen;
  $('convert').disabled = state.busy || frozen || (!isPass1Only() && !$('predicate-group').value);
  $('convert').textContent = state.sections ? 'Convert again' : 'Convert PDF';
  for (const id of ['sections-default', 'sections-findings', 'sections-all']) {
    $(id).hidden = !state.sections;
    $(id).disabled = state.busy || frozen;
  }
  $('section-list').replaceChildren();
  if (!state.sections) {
    $('section-note').textContent = state.busy
      ? 'Converting the PDF. The section list appears when it finishes.'
      : 'This PDF has not been converted yet, so its sections are not known.';
    updateSectionCounts();
    return;
  }
  // Indent by rank among the depths actually present, not by the raw hash
  // count. docling writes a top-level heading as `##`, so absolute depths would
  // indent every row of a flat conversion and imply nesting that is not there;
  // and its hierarchy stage skips levels (in Murphy 2005 the methods sit at 3
  // and their subsections at 5, with nothing between), which would indent a
  // subsection twice over for a gap that means nothing. Capped at 4 indents.
  const ranks = [...new Set(state.sections.map(entry => entry.depth || 1))].sort((a, b) => a - b);
  for (const entry of state.sections) {
    const depth = Math.min(ranks.indexOf(entry.depth || 1) + 1, 4);
    const row = element('label', undefined, `section-row ${entry.role} depth-${depth}`);
    const box = document.createElement('input');
    box.type = 'checkbox'; box.checked = entry.include; box.disabled = state.busy || frozen;
    box.dataset.index = entry.index;
    box.addEventListener('change', () => {
      sectionAt(entry.index).include = box.checked;
      updateSectionCounts(); updateControls(); markDirty();
    });
    const text = element('span', undefined, 'section-text');
    text.append(element('span', entry.heading || '(no heading)', 'section-heading'),
      element('span', `${sectionLabel(entry)} · ${entry.words.toLocaleString()} words`, 'section-meta'));
    row.append(box, text);
    $('section-list').append(row);
  }
  const stale = !frozen && state.converted_with && state.conversion !== state.converted_with;
  $('section-note').textContent = frozen
    ? `Converted with ${state.converted_with || 'flat'}.`
    : stale
      ? `Converted with ${state.converted_with}. Click Convert again to apply ${state.conversion}.`
      : '';
  updateSectionCounts();
}

function groupLocked() {
  return !!state && (!!state.predicate_group_locked || !!state.extraction || !!state.findings.length);
}
// The alignment line above the findings: what is proposed, and what needs a look.
function renderAlignmentNote() {
  const aligned = state.findings.filter(f => f.alignments);
  $('alignment-note').hidden = !state.findings.length;
  if (!state.findings.length) return;
  const totals = {alignments: 0, unverified: 0, invalid: 0, inferred: 0, problems: 0};
  for (const finding of aligned) {
    const v = finding.alignments.validation || {};
    totals.alignments += v.alignments || 0;
    totals.unverified += v.by_status?.unverified || 0;
    totals.invalid += v.by_status?.invalid || 0;
    totals.inferred += v.by_evidence_class?.inferred || 0;
    totals.problems += (v.problems || []).length;
  }
  $('alignment-counts').textContent = aligned.length
    ? `Alignments: ${totals.alignments} across ${aligned.length}/${state.findings.length} · ${totals.unverified} to check, ${totals.invalid} invalid `
    : 'Not aligned yet. ';
}

// The prompt the sentences came from, exactly as the run recorded it
// (corpus.prompt_record). Read-only: prompts change in their versioned file.
function promptText(record) {
  // The article text is recorded by hash, not copied, so it is named here.
  return record.user_template.replace(/\{\{(\w+)\}\}/g, (whole, name) => {
    const value = record.variables?.[name];
    if (value === undefined) return whole;
    if (typeof value === 'object' && value?.elided)
      return `[${name}: ${value.characters} characters, SHA-256 ${value.sha256.slice(0, 12)}…, not shown]`;
    return String(value);
  });
}

function promptBlock(title, text) {
  const block = element('div');
  const pre = element('pre', text); pre.tabIndex = 0; pre.setAttribute('aria-label', title);
  block.append(element('h3', title), pre);
  return block;
}

function renderPrompt() {
  const extraction = state.extraction, panel = $('prompt-panel'), body = $('prompt-body');
  panel.hidden = !extraction;
  if (!extraction) return;
  const record = extraction.prompt;
  const sections = (extraction.sections_synthesized || []).map(entry => entry.heading).join('; ');
  const facts = [`Prompt ${extraction.prompt_version || 'unrecorded'}`,
                 extraction.model?.model && `model ${extraction.model.model}`,
                 extraction.predicate_group && `predicate group ${extraction.predicate_group}`,
                 extraction.characters_sent && `${extraction.characters_sent} characters sent`]
    .filter(Boolean).join(' · ');
  body.replaceChildren(element('p', facts, 'muted'));
  if (sections) body.append(element('p', `Sections sent: ${sections}`, 'muted'));
  if (!record?.system) {
    body.append(element('p', 'Only the prompt version was recorded for this run, not its text.', 'muted'));
    return;
  }
  body.append(promptBlock('System prompt (with the output schema the model was held to)', record.system),
              promptBlock('User prompt', promptText(record)),
              element('p', `SHA-256 of the prompt as sent: ${record.rendered_sha256}`, 'muted'));
}

// Signs that a sentence holds more than one statement (warp_extract.shape_flags).
function shapeWarnings(flags) {
  return flags.map(flag => {
    const [name, detail] = flag.split(/:(.*)/s);
    if (name === 'object_lists_several' || name === 'subject_lists_several')
      return `The ${name.split('_')[0]} names several things. A WARP statement has one: consider one sentence for each.`;
    if (name === 'reasoning_phrase')
      return `The sentence reports reasoning (“${detail}”). The observation and the inference may be two statements.`;
    if (name === 'triple_missing') return 'The model gave no subject–relationship–object reading for this sentence.';
    if (name === 'predicate_not_in_group') return `The model read this as “${detail}”, which is not a relationship of the selected group.`;
    if (name === 'value_list') return `The sentence lists several values (${detail}). A WARP statement holds one: consider one sentence for each value.`;
    return null;
  }).filter(Boolean);
}

function renderShape(card, finding) {
  // The reading and the checks describe the sentence the model wrote; once a
  // person rewords it they no longer apply.
  if (finding.sentence !== finding.original_sentence) return;
  const triple = finding.triple;
  if (triple?.subject) card.append(element('p',
    `Reads as: ${triple.subject} — ${String(triple.predicate || '?').replaceAll('_', ' ')} — ${triple.object}`, 'muted triple'));
  // A suggested split says the same about a list of values, with the parts.
  const flags = (finding.checks?.flags || []).filter(flag => !(finding.split_suggestion && flag.startsWith('value_list')));
  for (const text of shapeWarnings(flags)) card.append(element('div', text, 'warning'));
}

// --- splitting (review_service.split_finding) -------------------------------------------
// One sentence becomes several, each reviewed on its own. For a list of values
// the server suggests the parts (warp_extract.suggest_split); the person always
// sees, edits and confirms them, and can split any sentence by hand.
function splitControls(finding, card, buttons) {
  const suggestion = finding.split_suggestion;
  const sentenceBox = card.querySelector('textarea');
  if (suggestion) card.append(element('div',
    `The sentence lists ${suggestion.sentences.length} values (${suggestion.values.map(v => v.join(', ')).join('; ')}). `
    + 'A WARP statement holds one value. If the paper reports a result at each value, split it into one sentence per value; '
    + 'if it reports one result pooled across them, keep it and say so.', 'warning'));
  const toggle = element('button', suggestion ? `Split into ${suggestion.sentences.length}` : 'Split…');
  toggle.type = 'button';
  toggle.setAttribute('aria-expanded', 'false');
  const box = element('div', undefined, 'split-editor'); box.hidden = true;
  box.setAttribute('role', 'group'); box.setAttribute('aria-label', `Split sentence ${finding.finding_id}`);
  const parts = element('div', undefined, 'split-parts');
  const addPart = text => {
    const row = element('div', undefined, 'split-part');
    const area = element('textarea'); area.value = text; area.rows = 2;
    area.setAttribute('aria-label', `New sentence ${parts.children.length + 1}`);
    const remove = element('button', 'Remove'); remove.type = 'button';
    remove.setAttribute('aria-label', `Remove new sentence ${parts.children.length + 1}`);
    remove.addEventListener('click', () => { row.remove(); toggle.focus(); });
    row.append(area, remove); parts.append(row);
    return area;
  };
  const fill = () => {
    parts.replaceChildren();
    // A suggestion answers the saved wording; after an unsaved edit, start
    // from what is in the box instead.
    const current = sentenceBox.value;
    for (const text of (suggestion && current === finding.sentence ? suggestion.sentences : [current, current])) addPart(text);
  };
  const add = element('button', 'Add a sentence'); add.type = 'button';
  add.addEventListener('click', () => addPart(sentenceBox.value).focus());
  const confirm = element('button', 'Confirm split', 'primary'); confirm.type = 'button';
  confirm.addEventListener('click', () => action(async () => {
    const sentences = [...parts.querySelectorAll('textarea')].map(area => area.value.trim()).filter(Boolean);
    const unchanged = suggestion && JSON.stringify(sentences) === JSON.stringify(suggestion.sentences);
    await save();
    state = await api(endpoint(`/findings/${finding.finding_id}/split`), {method: 'POST',
      body: {version: state.version, sentences, ...(unchanged ? {suggested: suggestion.rule} : {})}});
    render();
  }));
  const cancel = element('button', 'Cancel'); cancel.type = 'button';
  const close = () => { box.hidden = true; toggle.setAttribute('aria-expanded', 'false'); toggle.focus(); };
  cancel.addEventListener('click', close);
  toggle.addEventListener('click', () => {
    if (!box.hidden) { close(); return; }
    fill(); box.hidden = false; toggle.setAttribute('aria-expanded', 'true');
    parts.querySelector('textarea')?.focus();
  });
  const controls = element('div', undefined, 'actions'); controls.append(add, confirm, cancel);
  box.append(parts, controls);
  buttons.append(toggle);
  return box;
}

// --- the study design / Pass 1 EcoStudy cards (warp_design.py) --------------
const STUDY_FIELD_SPECS = [
  ['study_country', 'Country', 'text', false, false],
  ['study_state_or_province', 'State / province', 'text', false, false],
  ['printed_coordinates', 'Coordinates (as printed)', 'text', true, true],
  ['study_period_start', 'Data collection start (YYYY / YYYY-MM)', 'text', false, false],
  ['study_period_end', 'Data collection end', 'text', false, false],
  ['study_duration_months', 'Duration (months)', 'number', false, false],
  ['study_temporal_note', 'Sampling schedule / timing note (optional)', 'text', false, false],
  ['source_study_design', 'Author-named design', 'text', false, false],
  ['has_comparator', 'Control / comparator?', 'ynu', false, false],
  ['has_before_period', 'Before-treatment period?', 'ynu', true, false],
  ['randomised', 'Randomised?', 'ynu', false, false],
  ['treatments_applied', 'Treatments applied by researchers?', 'ynu', false, false],
  ['units_lost', 'Units lost / dropped?', 'ynu', true, false],
  ['inferential_statistics', 'Inferential statistics?', 'ynu', false, false],
  ['sample_size_value', 'Sample size & unit', 'sample_size_pair', true, false],
  ['is_sampling_effort_reported', 'Sampling effort reported?', 'bool', false, false],
  ['sampling_effort_protocol', 'Sampling effort protocol', 'textarea', false, true],
  ['dataset_dois', 'Dataset DOIs (comma-separated)', 'list', false, true],
];

function computeDurationMonthsJS(start, end) {
  const s = (start || '').trim(), e = (end || '').trim();
  if (!s || !e) return null;
  const ymd = /^(\d{4})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/;
  const ym = /^(\d{4})-(0[1-9]|1[0-2])$/;
  const msd = ymd.exec(s), med = ymd.exec(e);
  if (msd && med) {
    const d1 = Date.UTC(Number(msd[1]), Number(msd[2]) - 1, Number(msd[3]));
    const d2 = Date.UTC(Number(med[1]), Number(med[2]) - 1, Number(med[3]));
    if (d2 < d1) return null;
    return Math.round(((d2 - d1) / (86400000 * 30.4375)) * 10) / 10;
  }
  const msm = ym.exec(s) || msd, mem = ym.exec(e) || med;
  if (msm && mem) {
    const months = (Number(mem[1]) - Number(msm[1])) * 12 + (Number(mem[2]) - Number(msm[2])) + 1;
    return months >= 1 ? months : null;
  }
  return null;
}

function createHelpTip(fieldName, labelText) {
  const info = (config?.study_field_help || {})[fieldName];
  if (!info) return null;
  const wrap = element('span', undefined, 'help-tip-wrap');
  const tipId = `help-tip-${++helpSerial}`;
  const btn = element('button', '?', 'help-tip-btn');
  btn.type = 'button';
  btn.setAttribute('aria-label', `More context for ${labelText}`);
  btn.setAttribute('aria-expanded', 'false');
  btn.setAttribute('aria-controls', tipId);
  const pop = element('div', undefined, 'help-tip-popover');
  pop.id = tipId;
  pop.setAttribute('role', 'tooltip');
  pop.hidden = true;
  if (info.summary) pop.append(element('p', info.summary));
  if (info.schema_description && info.schema_description !== info.summary)
    pop.append(element('p', `WARP schema: ${info.schema_description}`));
  if (info.example) pop.append(element('p', `Example: ${info.example}`, 'help-tip-example'));

  let pinned = false;
  const show = () => { pop.hidden = false; btn.setAttribute('aria-expanded', 'true'); };
  const hide = () => { if (!pinned) { pop.hidden = true; btn.setAttribute('aria-expanded', 'false'); } };
  const close = () => { pinned = false; pop.hidden = true; btn.setAttribute('aria-expanded', 'false'); };
  btn.addEventListener('mouseenter', show);
  btn.addEventListener('mouseleave', hide);
  btn.addEventListener('focus', show);
  btn.addEventListener('blur', hide);
  btn.addEventListener('click', ev => {
    ev.stopPropagation();
    pinned = !pinned;
    if (pinned) show(); else close();
  });
  btn.addEventListener('keydown', ev => { if (ev.key === 'Escape') close(); });
  document.addEventListener('click', ev => { if (pinned && !wrap.contains(ev.target)) close(); });
  document.addEventListener('keydown', ev => { if (pinned && ev.key === 'Escape') close(); });
  wrap.append(btn, pop);
  return wrap;
}

function renderStudyCard(study, canRemove) {
  const card = element('div', undefined, 'study-card');
  card.dataset.studyId = study.study_id;
  const head = element('div', undefined, 'study-card-head');
  const titleWrap = element('div', undefined, 'inline-row');
  const lblInput = element('input');
  lblInput.type = 'text'; lblInput.value = study.label || study.study_id;
  lblInput.className = 'study-label-input';
  lblInput.setAttribute('aria-label', `Name for ${study.study_id}`);
  titleWrap.append(lblInput);
  const derived = study.derived || {};
  if (derived.study_design)
    titleWrap.append(element('span', `Design: ${derived.study_design.replaceAll('_', ' ')}`, 'tag derived'));
  if (derived.place)
    titleWrap.append(element('span', derived.place, 'tag derived'));
  const badge = element('span', study.review === 'verified' ? 'verified' : 'pending',
    `tag ${study.review === 'verified' ? 'status-accepted' : ''}`);
  titleWrap.append(badge);
  head.append(titleWrap);
  if (canRemove && !locked()) {
    const rm = element('button', 'Remove study'); rm.type = 'button';
    rm.addEventListener('click', () => action(() => reviewDesign({remove_study: study.study_id})));
    head.append(rm);
  }
  card.append(head);

  const grid = element('div', undefined, 'study-grid');
  const fields = study.fields || {};
  const sidSafe = study.study_id.replace(/[^a-z0-9]/gi, '');
  let startInput = null, endInput = null, durInput = null, durAutoTag = null;

  for (const [name, label, kind, closely, wide] of STUDY_FIELD_SPECS) {
    const slot = fields[name] || {};
    const wrap = element('div', undefined,
      `study-field${wide ? ' wide' : ''}${closely ? ' check-closely' : ''}`);
    const fhead = element('div', undefined, 'study-field-head');
    const fid = `st-${sidSafe}-${name}`;
    const labelGroup = element('span', undefined, 'field-label-group');
    const lbl = element('label', label); lbl.htmlFor = fid;
    labelGroup.append(lbl);
    const tip = createHelpTip(name, label);
    if (tip) labelGroup.append(tip);
    fhead.append(labelGroup);
    if (closely) fhead.append(element('span', 'Check closely', 'tag closely'));
    if (name === 'study_duration_months') {
      durAutoTag = element('span', 'Auto-calculated', 'tag auto-calc');
      durAutoTag.hidden = !slot.auto_calculated;
      fhead.append(durAutoTag);
    }
    if (!slot.reported && (slot.value === null || slot.value === undefined || slot.value === '' ||
        (Array.isArray(slot.value) && !slot.value.length)))
      fhead.append(element('span', 'not reported', 'muted'));
    wrap.append(fhead);

    if (kind === 'sample_size_pair') {
      const unitSlot = fields.sample_size_unit || {};
      const pair = element('div', undefined, 'paired-input-row');
      const valIn = element('input');
      valIn.type = 'number'; valIn.step = 'any'; valIn.id = fid;
      valIn.placeholder = 'Count (e.g. 114)';
      valIn.value = slot.value ?? '';
      valIn.dataset.fieldName = 'sample_size_value'; valIn.dataset.fieldKind = 'number';
      valIn.disabled = locked();
      valIn.setAttribute('aria-label', 'Sample size count');
      const unitIn = element('input');
      unitIn.type = 'text'; unitIn.id = `st-${sidSafe}-sample_size_unit`;
      unitIn.placeholder = 'Unit (e.g. subplots, quadrats, plots)';
      unitIn.value = unitSlot.value ?? '';
      unitIn.dataset.fieldName = 'sample_size_unit'; unitIn.dataset.fieldKind = 'text';
      unitIn.disabled = locked();
      unitIn.setAttribute('aria-label', 'Sample size unit');
      pair.append(valIn, unitIn);
      wrap.append(pair);
    } else {
      let input;
      if (kind === 'ynu') {
        input = document.createElement('select');
        for (const opt of [['', '—'], ['yes', 'yes'], ['no', 'no'], ['unclear', 'unclear']])
          input.add(new Option(opt[1], opt[0]));
        input.value = slot.value || '';
      } else if (kind === 'bool') {
        input = document.createElement('select');
        for (const opt of [['', '—'], ['true', 'yes'], ['false', 'no']])
          input.add(new Option(opt[1], opt[0]));
        input.value = slot.value === true ? 'true' : slot.value === false ? 'false' : '';
      } else if (kind === 'textarea') {
        input = element('textarea'); input.rows = 2; input.value = slot.value || '';
      } else {
        input = element('input');
        input.type = kind === 'number' ? 'number' : 'text';
        if (kind === 'number') input.step = 'any';
        input.value = kind === 'list'
          ? (Array.isArray(slot.value) ? slot.value.join(', ') : (slot.value || ''))
          : (slot.value ?? '');
      }
      input.id = fid; input.dataset.fieldName = name; input.dataset.fieldKind = kind;
      input.disabled = locked();
      wrap.append(input);
      if (name === 'study_period_start') startInput = input;
      if (name === 'study_period_end') endInput = input;
      if (name === 'study_duration_months') {
        durInput = input;
        durInput.dataset.autoCalc = slot.auto_calculated || slot.value === null || slot.value === undefined ? '1' : '0';
        durInput.addEventListener('input', () => {
          durInput.dataset.autoCalc = durInput.value.trim() ? '0' : '1';
          if (durAutoTag) durAutoTag.hidden = true;
        });
      }
    }

    if (name === 'printed_coordinates') {
      if ((derived.study_coordinates || []).length) {
        const parsed = derived.study_coordinates
          .map(c => `${c.latitude}, ${c.longitude}` + (c.elevation_m ? ` (${c.elevation_m} m)` : ''))
          .join(' · ');
        wrap.append(element('div', `Parsed WGS 84: ${parsed}`, 'muted'));
      }
      for (const w of derived.coordinate_warnings || [])
        wrap.append(element('div', w, 'warning'));
    }
    if (slot.source_span?.text) {
      wrap.append(element('blockquote',
        `${slot.source_span.section ? slot.source_span.section + ': ' : ''}“${slot.source_span.text}”`,
        'study-quote'));
      if (slot.checks?.span_status && slot.checks.span_status !== 'exact' && slot.checks.span_status !== 'none')
        wrap.append(element('div', 'Quotation match is approximate or missing — verify in PDF.', 'warning'));
    }
    grid.append(wrap);
  }

  // Live auto-calculation of duration (months) when both start and end dates are present.
  if (startInput && endInput && durInput) {
    const syncDuration = () => {
      if (durInput.dataset.autoCalc !== '1' && durInput.value.trim()) return;
      const calc = computeDurationMonthsJS(startInput.value, endInput.value);
      if (calc !== null) {
        durInput.value = String(calc);
        durInput.dataset.autoCalc = '1';
        if (durAutoTag) durAutoTag.hidden = false;
      }
    };
    startInput.addEventListener('input', syncDuration);
    endInput.addEventListener('input', syncDuration);
    syncDuration();
  }

  card.append(grid);
  return card;
}

function renderDesign() {
  const design = state.design, body = $('design-body');
  $('design-panel').hidden = !state.sections && !design;
  body.replaceChildren();
  $('design').textContent = design ? 'Re-read methods' : 'Read methods';
  const status = $('design-status');
  status.hidden = !design || !!design.error;
  status.textContent = design?.review === 'verified' ? 'verified' : 'pending';
  status.className = `tag ${design?.review === 'verified' ? 'status-accepted' : ''}`;
  if (!design) {
    const bar = element('div', undefined, 'study-summary-bar');
    bar.append(element('span', 'No study record yet.', 'muted'));
    if (!locked()) {
      const addBtn = element('button', '+ Add study manually'); addBtn.type = 'button';
      addBtn.addEventListener('click', () => action(() => reviewDesign({add_study: true})));
      bar.append(addBtn);
    }
    body.append(bar);
    return;
  }
  if (design.error) { body.append(element('div', `Study extraction failed: ${design.error}`, 'warning')); return; }

  const studies = design.studies || [];
  const bar = element('div', undefined, 'study-summary-bar');
  const countEl = element('div', undefined, 'inline-row');
  countEl.append(
    element('strong', `${studies.length} ${studies.length === 1 ? 'study' : 'studies'} in this paper`),
    element('span', 'Confirm study count first', 'tag closely'),
  );
  bar.append(countEl);
  if (!locked()) {
    const addBtn = element('button', '+ Add study'); addBtn.type = 'button';
    addBtn.addEventListener('click', () => action(() => reviewDesign({add_study: true})));
    bar.append(addBtn);
  }
  body.append(bar);

  for (const study of studies)
    body.append(renderStudyCard(study, studies.length > 1));

  // Context summary + prose facts (for Pass 2 fits); folded when structured studies exist.
  const contextHost = studies.length ? element('details') : element('div');
  if (studies.length) {
    contextHost.dataset.panelKey = 'design:context';
    contextHost.append(element('summary', `Methods context facts (${(design.facts || []).length})`));
  }
  const label = element('label', 'Summary'); label.htmlFor = 'design-summary';
  const summary = element('textarea'); summary.id = 'design-summary'; summary.rows = 2; summary.value = design.summary || '';
  contextHost.append(label, summary);
  for (const fact of design.facts || []) {
    const row = element('div', undefined, `design-fact${fact.included ? '' : ' left-out'}`);
    row.dataset.id = fact.fact_id;
    const head = element('div', undefined, 'design-fact-head');
    const aspect = element('strong', fact.aspect.replaceAll('_', ' '));
    const use = element('label', undefined, 'inline');
    const box = element('input'); box.type = 'checkbox'; box.checked = fact.included;
    box.addEventListener('change', () => row.classList.toggle('left-out', !box.checked));
    use.append(box, document.createTextNode(' Use'));
    head.append(aspect, use);
    const text = element('textarea'); text.rows = 2; text.value = fact.text;
    text.setAttribute('aria-label', `Design fact ${fact.fact_id}: ${fact.aspect.replaceAll('_', ' ')}`);
    row.append(head, text, element('blockquote', `${fact.source_span.section}: “${fact.source_span.text}”`));
    if (fact.checks?.span_status !== 'exact') row.append(element('div',
      fact.checks?.span_status === 'fuzzy' ? 'Quotation is an approximate match.'
        : 'Quotation not found in converted PDF.', 'warning'));
    contextHost.append(row);
  }
  body.append(contextHost);
}
function designEdits() {
  const edits = {facts: [...document.querySelectorAll('.design-fact')].map(row => ({
    fact_id: row.dataset.id, text: row.querySelector('textarea').value,
    included: row.querySelector('input[type=checkbox]').checked}))};
  if ($('design-summary')) edits.summary = $('design-summary').value;
  const cards = [...document.querySelectorAll('.study-card')];
  if (cards.length) {
    edits.studies = cards.map(card => {
      const fields = {};
      for (const el of card.querySelectorAll('[data-field-name]')) {
        const name = el.dataset.fieldName;
        const kind = el.dataset.fieldKind;
        const raw = el.value.trim();
        if (kind === 'bool') fields[name] = raw === 'true' ? true : raw === 'false' ? false : null;
        else if (kind === 'number') fields[name] = raw ? Number(raw) : null;
        else if (kind === 'list') fields[name] = raw ? raw.split(/[\s,;]+/).filter(Boolean) : [];
        else fields[name] = raw || null;
      }
      return {
        study_id: card.dataset.studyId,
        label: card.querySelector('.study-label-input')?.value || card.dataset.studyId,
        fields,
      };
    });
  }
  return edits;
}
async function reviewDesign(extra) {
  await save();
  state = await api(endpoint('/design/review'), {method: 'POST',
    body: {version: state.version, ...designEdits(), ...extra}});
  render();
}

function render() {
  const openPanels = new Set([...document.querySelectorAll('details[open][data-panel-key]')]
    .map(el => el.dataset.panelKey));
  $('document').hidden = false; $('filename').textContent = state.filename;
  $('predicate-group').value = state.predicate_group || state.extraction?.predicate_group || '';
  // Starting again is a Loom form, present only while the assignment is editable.
  if ($('restart')) $('restart').hidden = !groupLocked();
  $('predicate-group-note').textContent = groupLocked()
    ? ($('predicate-group').value ? '' : 'Created before predicate-group selection. Use Start again to pick one.')
    : (config?.project_warp_commit && state.schema?.dependency?.commit && config.project_warp_commit !== state.schema.dependency.commit
      ? 'This paper is on an older WARP release than the project. Use Start again to switch.' : '');
  for (const step of ['extract', 'annotate', 'judge']) {
    const select = $(step + '-model');
    const allowed = key => Object.hasOwn(config.models, key)
                           || (step === 'judge' && key === config.judge?.off);
    for (const option of [...select.options]) if (!allowed(option.value)) option.remove();
    const chosen = state.models[step];
    if (chosen !== undefined && chosen !== null && !allowed(chosen)) {
      const option = new Option(`${chosen} (no longer configured)`, chosen);
      option.disabled = true; select.add(option);
    }
  }
  $('extract-model').value = state.models.extract; $('annotate-model').value = state.models.annotate;
  // A paper saved before judging existed has no selection, so it shows the
  // server's default - which is what the next job would actually use.
  $('judge-model').value = state.models.judge ?? config.judge?.default ?? config.judge?.off;
  renderAlignmentNote();
  renderJudgementNote();
  if ($('sentence-tools')) $('sentence-tools').hidden = !state.findings.length && !state.extraction;
  $('documents').value = state.id;
  $('schema-version').textContent =
    `WARP ${state.schema.dependency.schema_version} · ${state.schema.dependency.commit.slice(0, 8)} · prompts ${state.schema.dependency.prompt_version}`;
  renderSource();
  renderSections();
  renderPrompt();
  renderDesign();
  renderSentenceFiltersAndSummary();
  $('findings').replaceChildren();
  $('annotation-results').replaceChildren();
  const compactActive = isCompactSentenceView();
  $('findings').hidden = compactActive;
  for (const finding of state.findings) {
    const split = finding.split_into?.length;
    const card = element('article', undefined, `finding ${finding.review}${split ? ' split' : ''}`);
    card.dataset.id = finding.finding_id; card.dataset.review = finding.review;
    if (!matchesSentenceFilter(finding)) card.hidden = true;
    const head = element('div', undefined, 'card-head');
    head.append(element('span', `${finding.finding_id.toUpperCase()} · ${finding.kind.replaceAll('_', ' ')}`
                                + (finding.attribution === 'cited' ? ' · cited' : '')
                                + (finding.split_from ? ` · split from ${finding.split_from.toUpperCase()}` : '')),
                element('span', split ? 'split' : finding.review, 'tag'));
    const field = element('textarea'); field.value = finding.sentence; field.readOnly = !!split || !editable;
    field.setAttribute('aria-label', `Sentence ${finding.finding_id}`);
    field.addEventListener('input', () => {
      if (!editable) return;
      card.dataset.review = 'pending'; card.className = 'finding pending'; card.querySelector('.tag').textContent = 'pending';
      markDirty();
    });
    card.append(head, field, element('blockquote', `${finding.source_span.section}: “${finding.source_span.text}”`));
    if (finding.checks.span_status !== 'exact') card.append(element('div',
      finding.checks.span_status === 'fuzzy' ? 'Source quotation is an approximate match. Check the wording.' : 'Source quotation was not found in the converted PDF. Please check the original.', 'warning'));
    const buttons = element('div', undefined, 'actions');
    if (split) card.append(element('p', `Split into ${finding.split_into.map(id => id.toUpperCase()).join(', ')}, which are reviewed instead.`, 'muted'));
    else for (const [decision, label] of [['verified', 'Verify'], ['ignored', 'Ignore'], ['pending', 'Reset']]) {
      const button = element('button', label, decision === 'verified' ? 'primary' : '');
      button.addEventListener('click', () => action(async () => {
        await save();
        state = await api(endpoint(), {method: 'PATCH', body: {version: state.version,
          findings: [{finding_id: finding.finding_id, review: decision}]}});
        render();
      }));
      buttons.append(button);
    }
    renderShape(card, finding);
    const splitBox = split || finding.review === 'ignored' ? null : splitControls(finding, card, buttons);
    card.append(buttons);
    if (splitBox) card.append(splitBox);
    if (finding.alignments) card.append(alignmentPanel(finding));
    if (finding.judgement) card.append(judgementPanel(finding.judgement, finding, 'sentence'));
    const annotation = finding.annotation;
    $('findings').append(card);
    if (annotation) {
      const result = element('article', undefined, 'panel annotation-result');
      result.append(element('h3', finding.finding_id.toUpperCase()), element('p', finding.sentence), warpPanel(finding));
      const judged = annotationJudgement(finding);
      if (judged) result.append(judgementPanel(judged, finding, 'annotation'));
      else if (annotation.judgement) result.append(element('p',
        'This annotation was judged before it was corrected, so that judgement no longer '
        + 'applies. Judge again to get one for the annotation as it stands.', 'muted'));
      $('annotation-results').append(result);
    }
  }
  renderAssembly();
  for (const el of document.querySelectorAll('details[data-panel-key]')) {
    if (openPanels.has(el.dataset.panelKey)) el.open = true;
  }
  updateControls();
  ensureInitialStage();
  syncStage5View();
  if (state.error) showError(new Error(state.error));
  clearTimeout(pollTimer);
  if (state.busy) pollTimer = setTimeout(poll, 1500);
}

// --- Stage sidebar navigation & Stage 4 filtering / compact summary ---------
function setBadge(id, text, cls = '') {
  const el = $(id);
  if (!el) return;
  el.textContent = text || '';
  el.className = `stage-badge${cls ? ' ' + cls : ''}`;
}
function updateStageBadges(verified, ignored, activeCount, readyToSubmit, studyCount, verifiedStudies) {
  setBadge('nav-badge-setup', state.sections ? '✓' : '', state.sections ? 'ok' : '');
  setBadge('nav-badge-study',
    studyCount ? `${verifiedStudies}/${studyCount}` : (state.source_document?.review === 'verified' ? '✓' : ''),
    studyCount && verifiedStudies === studyCount ? 'ok' : (studyCount ? 'warn' : ''));
  setBadge('nav-badge-sections',
    state.extraction ? '✓' : (state.sections ? `${chosenSections().length} sec` : ''),
    state.extraction ? 'ok' : '');
  const pending = state.findings.length - verified - ignored;
  setBadge('nav-badge-sentences',
    state.findings.length ? (pending === 0 ? `${verified} ✓` : `${pending} left`) : '',
    state.findings.length ? (pending === 0 ? 'ok' : 'warn') : '');
  const annotated = state.findings.filter(f => f.annotation);
  const invalid = annotated.filter(f => f.freshness?.status === 'invalid').length;
  setBadge('nav-badge-graph',
    annotated.length ? `${readyToSubmit}/${activeCount}` : '',
    invalid ? 'err' : (annotated.length && readyToSubmit === activeCount ? 'ok' : (annotated.length ? 'warn' : '')));
  setBadge('nav-badge-export',
    (readyToSubmit > 0 || verifiedStudies > 0) ? 'ready' : '',
    (readyToSubmit > 0 || verifiedStudies > 0) ? 'ok' : '');
}
function defaultStageForState() {
  if (isPass1Only()) return state.sections ? 'study' : 'setup';
  if (state.findings.some(f => f.annotation)) return 'graph';
  if (state.findings.length) return 'sentences';
  if (state.sections) return state.design?.review === 'verified' ? 'sections' : 'study';
  return 'setup';
}
function setStage(name, updateHash = true) {
  if (!STAGES.includes(name)) name = 'setup';
  if (isPass1Only() && ['sections', 'sentences', 'graph'].includes(name)) name = 'study';
  activeStage = name;
  for (const pane of document.querySelectorAll('[data-stage-pane]'))
    pane.hidden = pane.dataset.stagePane !== name;
  for (const btn of document.querySelectorAll('.stage-nav-item')) {
    const active = btn.dataset.stage === name;
    if (active) btn.setAttribute('aria-current', 'step');
    else btn.removeAttribute('aria-current');
  }
  $('stage-nav-list')?.classList.remove('open');
  $('stage-nav-toggle')?.setAttribute('aria-expanded', 'false');
  if (updateHash && location.hash !== `#stage-${name}`) history.replaceState(null, '', `#stage-${name}`);
  if (name === 'graph') refreshGraph();
  if (name === 'export' && state?.findings?.some(f => f.annotation) && !graphPayload) refreshGraph();
}
function ensureInitialStage() {
  if (activeStage) { setStage(activeStage, false); return; }
  const hashMatch = /^#stage-([a-z]+)$/.exec(location.hash || '');
  setStage(hashMatch && STAGES.includes(hashMatch[1]) ? hashMatch[1] : defaultStageForState(), false);
}

function isCitedFinding(f) { return f.attribution === 'cited'; }
function isInferredMechanism(f) { return !isCitedFinding(f) && f.kind === 'mechanism'; }
function isEmpiricalResult(f) { return !isCitedFinding(f) && f.kind !== 'mechanism'; }
function matchesSentenceFilter(f) {
  if (sentenceFilter === 'all') return true;
  if (sentenceFilter === 'results') return isEmpiricalResult(f);
  if (sentenceFilter === 'mechanisms') return isInferredMechanism(f);
  if (sentenceFilter === 'cited') return isCitedFinding(f);
  if (sentenceFilter === 'pending') return f.review === 'pending' && !f.split_into?.length;
  if (sentenceFilter === 'verified') return f.review === 'verified';
  if (sentenceFilter === 'ignored') return f.review === 'ignored';
  return true;
}
function isCompactSentenceView() {
  if (!state?.findings?.length) return false;
  const pending = state.findings.filter(f => f.review === 'pending' && !f.split_into?.length).length;
  const verified = state.findings.filter(f => f.review === 'verified').length;
  if (sentenceCompactMode !== null) return sentenceCompactMode;
  return pending === 0 && verified > 0;
}
function renderSentenceFiltersAndSummary() {
  const bar = $('sentence-filter-bar'), tabs = $('sentence-tabs');
  const note = $('sentence-category-note'), summary = $('verified-summary');
  if (!bar || !tabs || !summary) return;
  const all = state.findings || [];
  bar.hidden = !all.length;
  if (!all.length) {
    summary.hidden = true;
    if (note) note.hidden = true;
    return;
  }
  const counts = {
    all: all.length,
    results: all.filter(isEmpiricalResult).length,
    mechanisms: all.filter(isInferredMechanism).length,
    cited: all.filter(isCitedFinding).length,
    pending: all.filter(f => f.review === 'pending' && !f.split_into?.length).length,
    verified: all.filter(f => f.review === 'verified').length,
    ignored: all.filter(f => f.review === 'ignored').length,
  };
  tabs.replaceChildren();
  for (const [key, label] of [
    ['all', 'All'], ['results', 'Empirical results'], ['mechanisms', 'Inferred mechanisms'],
    ['cited', 'Cited'], ['pending', 'Pending'], ['verified', 'Verified'], ['ignored', 'Ignored'],
  ]) {
    if (['mechanisms', 'cited'].includes(key) && !counts[key]) continue;
    const btn = element('button', `${label} (${counts[key]})`, 'tab-btn');
    btn.type = 'button';
    btn.setAttribute('role', 'tab');
    btn.setAttribute('aria-selected', String(sentenceFilter === key));
    btn.addEventListener('click', () => {
      sentenceFilter = key;
      sentenceCompactMode = false;
      render();
    });
    tabs.append(btn);
  }
  const openCited = all.filter(f => isCitedFinding(f) && f.review !== 'ignored' && !f.split_into?.length);
  const openMech = all.filter(f => isInferredMechanism(f) && f.review !== 'ignored' && !f.split_into?.length);
  if ($('ignore-cited-btn')) {
    $('ignore-cited-btn').hidden = !openCited.length || locked();
    $('ignore-cited-btn').textContent = `Ignore all cited (${openCited.length})`;
  }
  if ($('ignore-mechanisms-btn')) {
    $('ignore-mechanisms-btn').hidden = !openMech.length || locked();
    $('ignore-mechanisms-btn').textContent = `Ignore all inferred mechanisms (${openMech.length})`;
  }
  if (note) {
    if (sentenceFilter === 'mechanisms' || openMech.length) {
      note.hidden = false;
      note.textContent = 'Inferred mechanism: an author applying findings from other literature to infer a mechanism in the current study. Review or ignore these separately from primary empirical results.';
    } else {
      note.hidden = true;
    }
  }
  const compact = isCompactSentenceView();
  if ($('sentence-view-toggle')) {
    $('sentence-view-toggle').setAttribute('aria-pressed', String(compact));
    $('sentence-view-toggle').textContent = compact ? 'Detailed cards' : 'Compact summary';
  }
  const verifiedList = all.filter(f => f.review === 'verified');
  summary.hidden = !compact;
  if (compact) {
    summary.replaceChildren();
    const hdr = element('div', undefined, 'review-heading');
    hdr.style.margin = '0 0 10px';
    hdr.append(
      element('h3', `Verified statements (${verifiedList.length})`),
      element('span', `${counts.ignored} ignored · ${counts.pending} pending`, 'muted')
    );
    summary.append(hdr);
    if (!verifiedList.length) {
      summary.append(element('p', 'No statements verified yet.', 'muted'));
    } else {
      const wrap = element('div', undefined, 'compact-table-wrap');
      const table = element('table', undefined, 'compact-table');
      const thead = document.createElement('thead');
      thead.innerHTML = '<tr><th scope="col">ID</th><th scope="col">Statement</th><th scope="col">Kind</th><th scope="col"></th></tr>';
      const tbody = document.createElement('tbody');
      for (const f of verifiedList) {
        const tr = document.createElement('tr');
        tr.append(
          element('td', f.finding_id.toUpperCase(), 'compact-id'),
          element('td', f.sentence),
          element('td', f.kind.replaceAll('_', ' '), 'muted')
        );
        const editTd = document.createElement('td');
        const editBtn = element('button', 'Edit');
        editBtn.type = 'button';
        editBtn.style.padding = '3px 9px';
        editBtn.style.fontSize = '12px';
        editBtn.addEventListener('click', () => {
          sentenceCompactMode = false;
          sentenceFilter = 'all';
          render();
          const card = [...document.querySelectorAll('.finding')].find(c => c.dataset.id === f.finding_id);
          card?.scrollIntoView({behavior: 'smooth', block: 'center'});
          card?.querySelector('textarea')?.focus();
        });
        editTd.append(editBtn);
        tr.append(editTd);
        tbody.append(tr);
      }
      table.append(thead, tbody);
      wrap.append(table);
      summary.append(wrap);
    }
  }
}

// --- Stage 5: NetworkX Article Graph Workbench wiring ----------------------
function syncStage5View() {
  if ($('graph-workbench')) $('graph-workbench').hidden = stage5CardMode;
  if ($('annotation-results')) $('annotation-results').hidden = !stage5CardMode;
  if ($('stage5-toggle-cards')) {
    $('stage5-toggle-cards').setAttribute('aria-pressed', String(stage5CardMode));
    $('stage5-toggle-cards').textContent = stage5CardMode ? 'Interactive graph view' : 'Card list view';
  }
  if (activeStage === 'graph' && !stage5CardMode) refreshGraph();
}
async function refreshGraph() {
  if (!state || !window.LoomGraphWorkbench) return;
  try {
    graphPayload = await api(endpoint('/graph'));
    const s = graphPayload.summary || {};
    if ($('skos-export-summary')) {
      $('skos-export-summary').textContent =
        `SKOS Turtle (.ttl) complying with ecoskos format: ${s.skos_candidates || 0} candidate term(s) and ${s.skos_synonyms || 0} added synonym(s) from this run.`;
    }
    if (!stage5CardMode) {
      await window.LoomGraphWorkbench.render(graphPayload, {
        config,
        locked,
        showError,
        statusLabel: st => STATUS_LABELS[st] || st,
        lookupTerms: (target, q, online, signal) =>
          api(endpoint(`/terms?target=${encodeURIComponent(target)}&q=${encodeURIComponent(q)}&online=${online}`), {signal}),
        chooseNodeTerm: body => action(async () => {
          await save();
          const res = await api(endpoint('/graph/node/term'), {method: 'POST', body});
          if (res.state) state = res.state;
          graphPayload = res.graph;
          render();
          showNotice(`Updated ${body.var} across ${res.updated} statement(s).`);
        }),
        flagNodeGap: body => action(async () => {
          await save();
          const res = await api(endpoint('/graph/node/gap'), {method: 'POST', body});
          if (res.state) state = res.state;
          graphPayload = res.graph;
          render();
          showNotice(`Flagged “${body.phrase}” for ecoskos across ${res.updated} statement(s).`);
        }),
        addSynonym: body => action(async () => {
          await save();
          const res = await api(endpoint('/graph/node/synonym'), {method: 'POST', body});
          graphPayload = res.graph;
          render();
          showNotice(res.created
            ? `Saved “${body.synonym_label}” as a SKOS synonym for ${body.target_curie}.`
            : `“${body.synonym_label}” was already saved as a synonym.`);
        }),
        reviewFinding: (findingId, decision) => action(async () => {
          await save();
          state = await api(endpoint(`/findings/${findingId}/review`),
            {method: 'POST', body: {version: state.version, decision}});
          render();
        }),
        correctFinding: (findingId, body) => action(async () => {
          await save();
          state = await api(endpoint(`/findings/${findingId}/correct`),
            {method: 'POST', body: {version: state.version, ...body}});
          render();
        }),
        reanchorFinding: (findingId, text, section) => action(async () => {
          await save();
          state = await api(endpoint(`/findings/${findingId}/reanchor`),
            {method: 'POST', body: {version: state.version, text, section}});
          render();
          showNotice(`Re-anchored quotation for ${findingId.toUpperCase()} and revalidated.`);
        }),
      });
    }
  } catch (err) {
    showError(err);
  }
}

// --- WARP annotations -------------------------------------------------------
// Everything shown here was decided by the server (freshness, validation,
// WARP's own readback); the page lays it out and sends the reviewer's actions.
const STATUS_LABELS = {
  none: 'not annotated', failed: 'failed', stale: 'stale', unvalidated: 'not yet validated',
  invalid: 'invalid', needs_review: 'needs terminology review', current: 'draft', accepted: 'accepted',
};
function statusTag(freshness) {
  const status = freshness?.status || 'none';
  return element('span', STATUS_LABELS[status] || status, `tag status-${status}`);
}
async function reviewFinding(finding, decision) {
  await save();
  state = await api(endpoint(`/findings/${finding.finding_id}/review`),
    {method: 'POST', body: {version: state.version, decision}});
  render();
}
async function correctFinding(finding, body) {
  await save();
  state = await api(endpoint(`/findings/${finding.finding_id}/correct`),
    {method: 'POST', body: {version: state.version, ...body}});
  render();
}
function statementRecords(envelope) {
  const records = envelope?.fragment?.records || {};
  const slots = config.group_slots || {};
  return Object.entries(records).filter(([key]) => key in slots)
    .flatMap(([key, list]) => list.map(record => ({group: slots[key], record})));
}
function termLine(terms, value) {
  const term = terms?.[value];
  const node = element('abbr', term?.label ? `${term.label}` : value, 'term');
  node.title = [value, term?.definition, term?.source].filter(Boolean).join(' — ');
  return node;
}
// Handles in an annotation name the article's authors (@author-N), a cited
// work (@cited-1) or an agent the source names; show who they are.
function agentName(handle, fragment) {
  const authors = state.source_document?.record?.authors || [];
  const match = /^@author-(\d+)$/.exec(handle);
  if (match && authors[Number(match[1]) - 1]) return authors[Number(match[1]) - 1];
  if (handle === '@cited-1') return `${fragment?.cited?.source || 'a cited work'} (cited)`;
  const agent = (fragment?.records?.agents || []).find(a => a.id === handle);
  return agent?.name || handle;
}
// --- the term picker (apps/warp/terms.py, shared with the manual workflow) --------
// Finds a term for one template variable of a node. A prototype term (defined
// by EcoWeaver, not yet in an ontology) has a badge, its definition and scope
// note on hover or focus. "Can't find a term, flag it" records the phrase for
// a curator in one click, at this variable only; the note is optional.
let pickerSerial = 0;
function pickerRow(candidate, onChoose) {
  const li = element('li', undefined, candidate.ineligible?.length ? 'term-no' : 'term-ok');
  if (candidate.instead_of)
    li.append(element('div', `Use “${candidate.label || candidate.id}” instead of “${candidate.instead_of.label}”`, 'term-instead'));
  li.append(element('strong', candidate.label || candidate.id));
  if (candidate.prototype) {
    li.append(' ', element('span', 'Prototype term', 'term-badge'));
    const more = element('div', undefined, 'term-more'); more.id = `ipick-more-${++pickerSerial}`;
    if (candidate.definition) more.append(element('div', candidate.definition, 'term-def'));
    if (candidate.scope_note) more.append(element('div', `Use it for: ${candidate.scope_note}`, 'term-def'));
    li.append(more); li.setAttribute('aria-describedby', more.id);
  } else {
    li.append(element('code', ` ${candidate.id}`));
    if (candidate.definition) li.append(element('div', candidate.definition, 'term-def'));
  }
  if (candidate.ineligible?.length) { li.append(element('div', candidate.ineligible.join('; '), 'term-why')); return li; }
  li.tabIndex = 0;
  li.addEventListener('click', () => onChoose(candidate));
  li.addEventListener('keydown', event => {
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onChoose(candidate); }
  });
  return li;
}
function selectedPhrase(finding, fallback) {
  // The phrase the reviewer selected in this sentence, else the search text.
  const card = [...document.querySelectorAll('.finding')].find(c => c.dataset.id === finding.finding_id);
  const field = card?.querySelector('textarea');
  if (field && field.selectionEnd > field.selectionStart)
    return field.value.slice(field.selectionStart, field.selectionEnd).trim();
  return fallback;
}
function termPicker(finding, node, variable, template, label, summaryLabel = 'Find a term', extraClass = '') {
  const box = element('details', undefined, `ipicker${extraClass ? ' ' + extraClass : ''}`);
  box.dataset.panelKey = `picker:${finding.finding_id}:${node}:${variable}`;
  box.append(element('summary', summaryLabel));
  const query = element('input'); query.type = 'search'; query.value = label;
  query.setAttribute('aria-label', `Look up a term for ${variable} of ${node}`);
  const results = element('ul', undefined, 'term-results');
  const status = element('div', undefined, 'term-status'); status.setAttribute('role', 'status');
  const target = `template:${template}.${variable}`;
  const searches = []; let shown = [], timer, serial = 0, controller = null;
  async function choose(candidate) {
    await action(async () => {
      await save();
      state = await api(endpoint(`/findings/${finding.finding_id}/term`), {method: 'POST', body: {
        version: state.version, node, var: variable, id: candidate.id, label: candidate.label, provider: candidate.provider}});
      render();
      showNotice(`Set ${variable} of ${node} to ${candidate.label || candidate.id}.`);
    });
  }
  async function flag(note) {
    const phrase = selectedPhrase(finding, query.value.trim());
    await action(async () => {
      await save();
      const made = await api(endpoint(`/findings/${finding.finding_id}/gap`), {method: 'POST', body: {
        version: state.version, node, var: variable, phrase, note, searches,
        candidates: shown.slice(0, 5).map(c => ({id: c.id, label: c.label, provider: c.provider, prototype: !!c.prototype}))}});
      state = made.state || await api(endpoint());
      render();
      showNotice(made.message
        ? `“${phrase}” is flagged for a curator. ${made.message}`
        : `“${phrase}” is flagged for a curator. You can keep working.`);
    });
  }
  function show(data, pending) {
    shown = data.candidates || [];
    results.replaceChildren(...shown.map(c => pickerRow(c, choose)));
    const foot = element('li', pending ? 'Searching online…' : (shown.length ? '' : 'Nothing found.'), 'term-foot');
    results.append(foot);
    if (pending) return;
    const flagRow = element('li', undefined, 'term-gap');
    const button = element('button', 'Can’t find a term, flag it'); button.type = 'button';
    const more = element('details'); more.append(element('summary', 'Anything the reviewer should know?'));
    const note = element('textarea'); note.rows = 2; note.setAttribute('aria-label', 'Anything the reviewer should know? (optional)');
    more.append(note);
    button.addEventListener('click', () => flag(note.value));
    const help = element('a', 'What should I do? (opens a new tab)', 'term-help');
    help.href = '/docs/finding-terms/'; help.target = '_blank'; help.rel = 'noopener';
    flagRow.append(button, ' ', help, more); results.append(flagRow);
  }
  async function search() {
    const q = query.value.trim();
    if (controller) controller.abort();
    if (q.length < 2) {
      results.replaceChildren();
      status.textContent = '';
      return;
    }
    const mine = ++serial; if (!searches.includes(q)) searches.push(q);
    controller = new AbortController();
    const {signal} = controller;
    status.textContent = '';
    const url = online => endpoint(`/terms?target=${encodeURIComponent(target)}&q=${encodeURIComponent(q)}&online=${online}`);
    try { const offline = await api(url(0), {signal}); if (mine === serial) show(offline, true); }
    catch (error) { if (error.name !== 'AbortError' && mine === serial) status.textContent = error.message; }
    if (mine !== serial) return;
    try { const online = await api(url(1), {signal}); if (mine === serial) show(online, false); }
    catch (error) {
      if (error.name !== 'AbortError' && mine === serial) {
        status.textContent = 'Online search unavailable — showing local register only.';
        show({candidates: shown}, false);
      }
    }
  }
  query.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(search, 350); });
  query.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); search(); } });
  box.addEventListener('toggle', () => { if (box.open && !results.children.length) search(); });
  box.append(query, results, status);
  return box;
}
function warpPanel(finding) {
  const box = element('section', undefined, 'warp');
  const freshness = finding.freshness || {};
  const envelope = finding.annotation;
  const head = element('div', undefined, 'warp-head');
  head.append(element('h3', 'WARP annotation'), statusTag(freshness));
  if (JSON.stringify(envelope?.fragment?.records || {}).includes('TODO:gap-')) {
    const tag = element('span', 'partially grounded', 'tag partial');
    tag.title = 'Some terms are flagged for a curator; you can keep working';
    head.append(tag);
  }
  box.append(head);
  if (freshness.reasons?.length && freshness.status !== 'accepted')
    box.append(element('div', freshness.reasons.join(' · '), freshness.status === 'current' ? 'muted' : 'warning'));
  if (!envelope || envelope.format !== 'interstitial-annotation/1') return box;
  if (envelope.error) { box.append(element('div', `Annotation failed: ${envelope.error}. Annotate again to retry.`, 'warning')); return box; }
  for (const failure of envelope.failed_attempts || [])
    box.append(element('div', `A later retry failed (${failure.error}); this annotation was kept.`, 'muted'));
  const fragment = envelope.fragment || {};
  const routing = fragment.routing || {};
  box.append(element('p', `Routed to ${routing.groups?.join(', ') || 'no group'} (${routing.by || 'model'}): ${routing.reason || ''}`, 'muted'));
  const rendering = envelope.rendering || {};
  if (rendering.error) box.append(element('div', `WARP readback failed: ${rendering.error}`, 'warning'));
  for (const {group, record} of statementRecords(envelope)) {
    const item = element('div', undefined, 'statement');
    const readback = rendering.statements?.[record.id];
    item.append(element('div', `${record.id} · ${group} · ${record.predicate} · scope ${record.scope || 'missing'}`, 'statement-head'));
    item.append(element('p', readback?.sentence || '(no readback)', 'readback'));
    if (readback?.missing?.length) item.append(element('div', 'Not rendered: ' + readback.missing.join(', '), 'warning'));
    const authors = (record.contributions || []).map(c => agentName(c.contributor, fragment)).join(', ') || 'none recorded';
    const where = (record.reportedIn || []).map(h => h === '@source' ? (state.source_document?.record?.title || 'this article') : h).join(', ');
    item.append(element('p', `Attribution: ${authors} · reported in ${where}`, 'muted'));
    for (const line of record.hasEvidenceLines || [])
      item.append(element('p', `Evidence: ${line.evidence_type}, ${line.directionOfEvidenceProvided} (judged by the model; confirm)`, 'muted'));
    // Practical correction: scope.
    const scope = document.createElement('select');
    for (const value of ['', ...(config.scopes || [])]) scope.add(new Option(value || '(unset)', value));
    scope.value = record.scope || ''; scope.disabled = locked();
    scope.setAttribute('aria-label', `Scope of ${record.id}`);
    scope.addEventListener('change', () => action(() => correctFinding(finding, {
      corrections: [{statement: record.id, path: 'scope', value: scope.value || null}], note: 'scope'})));
    const row = element('div', undefined, 'correction'); row.append(element('span', 'Scope', 'muted'), scope);
    item.append(row);
    box.append(item);
  }
  // Nodes and their grounding.
  const records = fragment.records || {};
  const definitions = Object.fromEntries((records.node_definitions || []).map(d => [d.node, d]));
  if ((records.nodes || []).length) {
    const list = element('ul', undefined, 'nodes');
    for (const node of records.nodes) {
      const entry = element('li');
      entry.append(element('strong', `${node.id} `), document.createTextNode(node.name + ' '));
      const definition = definitions[node.id];
      const planned = (envelope.grounding?.nodes || []).find(n => n.handle === node.id);
      const template = definition?.template || planned?.template;
      const fillers = definition?.fillers || (planned?.fillers || []).map(f => ({...f, value: f.value || (f.gap ? `TODO:gap-${f.gap}` : '')}));
      if (template) {
        entry.append(element('span', ` ${template}: `, 'muted'));
        const parts = element('ul', undefined, 'fillers');
        for (const filler of fillers) {
          const part = element('li');
          part.append(document.createTextNode(`${filler.var} = `));
          const open = !filler.value || filler.value.startsWith('TODO:');
          if (open) {
            part.append(element('span', filler.label || 'not grounded', 'unresolved'));
            if (filler.value?.startsWith('TODO:gap-')) part.append(element('span', ' flagged for a curator', 'muted'));
            if (!locked()) part.append(termPicker(finding, node.id, filler.var, template, filler.label || ''));
          } else {
            part.append(termLine(rendering.terms, filler.value));
            if (!locked()) {
              const currentLabel = filler.label || rendering.terms?.[filler.value]?.label || '';
              part.append(termPicker(finding, node.id, filler.var, template, currentLabel, 'Change term', 'ipicker-change'));
            }
          }
          parts.append(part);
        }
        entry.append(parts);
        if (!definition) entry.append(element('span', ' (no node definition yet: source wording only)', 'muted'));
      } else entry.append(element('span', ' (no node definition: source wording only)', 'muted'));
      list.append(entry);
    }
    box.append(list);
  }
  const grounding = envelope.grounding || {};
  for (const item of grounding.unresolved || []) {
    if (item.gap) box.append(element('div', `Flagged for a curator: ${item.label} (${item.target}) — ${item.why}${item.lookup_complete ? '' : ' (lookup incomplete)'}`, 'muted'));
    else box.append(element('div', `Terminology: ${item.label} (${item.target}) unresolved — ${item.why}${item.lookup_complete ? '' : ' (lookup incomplete)'}`, 'warning'));
  }
  // Validation, by layer.
  const validation = envelope.validation || {};
  const problems = (validation.layers || []).flatMap(layer => layer.messages.map(m => ({...m, check: layer.check})))
    .concat((validation.identifier_problems || []).map(p => ({severity: 'error', check: 'identifiers', message: `${p.path}: ${p.value} (${p.category})`})));
  for (const problem of problems)
    box.append(element('div', `${problem.severity} · ${problem.check}: ${problem.message}`, problem.severity === 'error' ? 'warning' : 'muted'));
  for (const item of validation.not_run || []) box.append(element('div', `Not run: ${item} (not a pass)`, 'warning'));
  for (const item of validation.open_items || []) box.append(element('div', item, 'muted'));
  if (envelope.residue?.length)
    box.append(element('pre', 'Not represented in structure:\n' + envelope.residue.map(r => `- ${r.text} → ${r.placed_in} (${r.label})`).join('\n')));
  if (envelope.metrics) box.append(element('p', `Fit: ${envelope.metrics.computed_fit} (model said ${envelope.metrics.model_grade}) · structured ${envelope.metrics.counts.structured}, prose ${envelope.metrics.counts.prose}, omitted ${envelope.metrics.counts.omitted}`, 'muted'));
  // Review.
  const buttons = element('div', undefined, 'actions');
  for (const [decision, label] of [['accepted', 'Accept annotation'], ['rejected', 'Reject'], ['pending', 'Clear review']]) {
    const button = element('button', label, decision === 'accepted' ? 'primary' : '');
    button.disabled = locked() || (decision === 'accepted' && !['current', 'needs_review', 'accepted'].includes(freshness.status));
    button.addEventListener('click', () => action(() => reviewFinding(finding, decision)));
    buttons.append(button);
  }
  box.append(buttons);
  // The structured editor, for the less common fields; the server validates it.
  const editor = element('details');
  editor.dataset.panelKey = `edit:${finding.finding_id}`;
  editor.append(element('summary', 'Edit the structured record'));
  const area = element('textarea'); area.value = JSON.stringify(records, null, 2); area.rows = 16; area.disabled = locked();
  area.setAttribute('aria-label', `Structured record of ${finding.finding_id}`);
  const apply = element('button', 'Validate and save edit'); apply.disabled = locked();
  apply.addEventListener('click', () => action(async () => {
    let parsed; try { parsed = JSON.parse(area.value); } catch (error) { throw new Error('Not valid JSON: ' + error.message); }
    await correctFinding(finding, {records: parsed, note: 'structured edit'});
  }));
  editor.append(area, apply);
  box.append(editor);
  const raw = element('details');
  raw.dataset.panelKey = `raw:${finding.finding_id}`;
  raw.append(element('summary', `Raw drafts (${envelope.drafts?.length || 0}) and manual edits (${envelope.manual_edits?.length || 0})`));
  raw.append(element('pre', JSON.stringify({drafts: envelope.drafts, manual_edits: envelope.manual_edits}, null, 2)));
  box.append(raw);
  return box;
}
function renderAssembly() {
  const panel = $('assembly');
  panel.replaceChildren(element('h2', 'Paper (assembled StatementSet)'));
  const assembly = state.assembly;
  if (!assembly) { panel.append(element('p', 'Not assembled yet. Annotate, or click Rebuild paper.', 'muted')); return; }
  if (assembly.stale) panel.append(element('div', 'Out of date: an annotation was reviewed or corrected since. Click Rebuild paper.', 'warning'));
  if (assembly.error) { panel.append(element('div', `Not assembled: ${assembly.error}`, 'warning')); return; }
  const validation = assembly.validation || {};
  panel.append(element('p', `${validation.valid === true ? 'Valid' : validation.valid === false ? 'Invalid' : 'Not fully checked'} · ${validation.errors} errors · ${validation.warnings} warnings · ${(assembly.excluded || []).length} excluded · ${(assembly.ungrouped || []).length} ungrouped`, validation.valid === true ? 'muted' : 'warning'));
  for (const item of assembly.excluded || []) panel.append(element('div', `Excluded ${item.statement}: ${item.reason}`, 'muted'));
  for (const item of assembly.ungrouped || []) panel.append(element('div', `Ungrouped ${item.statement}: ${item.reason}`, 'muted'));
  for (const item of assembly.skipped || []) panel.append(element('div', `${item.finding_id} not included (${STATUS_LABELS[item.status] || item.status})`, 'muted'));
  const propositions = Object.entries(assembly.rendering?.propositions || {});
  if (propositions.length) {
    const list = element('ul', undefined, 'propositions');
    for (const [id, proposition] of propositions) list.append(element('li', `${proposition.text} (${proposition.group}; ${id})`));
    panel.append(element('h3', 'Derived propositions'), list);
  }
}

async function poll() {
  try {
    const id = state.id; const fresh = await api(`${base}/documents/${id}`);
    if (state.id !== id) return;
    state = fresh; render();
  } catch (error) { showError(error); pollTimer = setTimeout(poll, 3000); }
}
async function refreshDocuments() {
  const docs = await api(`${base}/documents`);
  $('documents').replaceChildren(new Option('Choose a paper…', ''));
  for (const doc of docs) $('documents').add(new Option(doc.filename, doc.id));
}
// The progress line sits under the button that started the paper's last step,
// so its progress and result show where the annotator clicked. The step is
// remembered per paper for this tab; until there is one, or while its button
// is hidden, the line stays under the paper's heading.
const progressHome = $('progress').previousElementSibling;
const stepKey = () => 'interstitial-step:' + state.id;
function placeProgress() {
  const step = sessionStorage.getItem(stepKey());
  const button = step && $(step), row = button && button.parentElement;
  const anchor = !row || row.closest('[hidden]') ? progressHome
    : row.classList.contains('panel') ? button : row;
  if (anchor.nextElementSibling !== $('progress')) anchor.after($('progress'));
}
async function openDocument(id) {
  await save(); clearTimeout(pollTimer); $('error').hidden = true;
  state = await api(`${base}/documents/${id}`); dirty = false;
  render();
}
async function upload(file) {
  if (!file) return;
  await save(); $('error').hidden = true;
  const data = new FormData(); data.append('pdf', file);
  state = await api(`${base}/documents`, {method: 'POST', body: data});
  dirty = false; localStorage.setItem('interstitial-document', state.id);
  await refreshDocuments(); render(); $('pdf').value = '';
}
$('pdf').addEventListener('change', event => action(() => upload(event.target.files[0])));
$('drop').addEventListener('dragover', event => { event.preventDefault(); $('drop').classList.add('drag'); });
$('drop').addEventListener('dragleave', () => $('drop').classList.remove('drag'));
$('drop').addEventListener('drop', event => { event.preventDefault(); $('drop').classList.remove('drag'); action(() => upload(event.dataTransfer.files[0])); });
$('documents').addEventListener('change', event => { const id = event.target.value; if (id) action(() => openDocument(id)); });
for (const id of ['extract-model', 'annotate-model']) $(id).addEventListener('change', markDirty);
$('judge-model').addEventListener('change', () => { markDirty(); updateControls(); });
$('predicate-group').addEventListener('change', () => { markDirty(); updateControls(); });
$('conversion').addEventListener('change', () => action(async () => {
  state.conversion = $('conversion').value;
  markDirty(); await save(); renderSections();
}, false));
for (const [id, keep] of [['sections-default', entry => entry.role === 'title' || entry.role === 'body'],
                          ['sections-findings', entry => entry.role === 'title' || FINDINGS_SECTIONS.includes(entry.section)],
                          ['sections-all', () => true]])
  $(id).addEventListener('click', () => action(() => { setSections(keep); return save(); }, false));
$('design-save').addEventListener('click', () => action(() => reviewDesign({})));
$('design-verify').addEventListener('click', () => action(() => reviewDesign({review: 'verified'})));
$('design-reset').addEventListener('click', () => action(() => reviewDesign({review: 'pending'})));
for (const step of ['convert', 'extract', 'design', 'annotate', 'assemble', 'align', 'judge']) $(step).addEventListener('click', () => action(async () => {
  await save(); $('error').hidden = true; sessionStorage.setItem(stepKey(), step);
  const body = {version: state.version};
  if (step === 'extract' && $('extract-include-cited')) body.include_cited = $('extract-include-cited').checked;
  state = await api(endpoint('/' + step), {method: 'POST', body}); render();
}));
for (const [id, query] of [['download', ''], ['download-corpus', '?variant=corpus'],
                           ['download-graph-json', '?variant=graph_json'],
                           ['download-graphml', '?variant=graphml'],
                           ['download-skos', '?variant=skos']])
  $(id)?.addEventListener('click', () => action(async () => { await save(); window.location.href = endpoint('/download' + query); }));
$('download-schema')?.addEventListener('click', () => action(async () => {
  await save();
  const unres = $('download-include-unresolved')?.checked ? '&unresolved=1' : '';
  window.location.href = endpoint('/download?variant=schema' + unres);
}));
// Stage sidebar navigation & Next/Prev buttons
for (const btn of document.querySelectorAll('.stage-nav-item')) {
  btn.addEventListener('click', () => setStage(btn.dataset.stage));
}
for (const btn of document.querySelectorAll('[data-goto-stage]')) {
  btn.addEventListener('click', () => setStage(btn.dataset.gotoStage));
}
$('stage-nav-toggle')?.addEventListener('click', () => {
  const list = $('stage-nav-list');
  const open = list.classList.toggle('open');
  $('stage-nav-toggle').setAttribute('aria-expanded', String(open));
});
window.addEventListener('hashchange', () => {
  const m = /^#stage-([a-z]+)$/.exec(location.hash || '');
  if (m && STAGES.includes(m[1])) setStage(m[1], false);
});
$('sentence-view-toggle')?.addEventListener('click', () => {
  sentenceCompactMode = !isCompactSentenceView();
  render();
});
$('ignore-cited-btn')?.addEventListener('click', () => action(async () => {
  await save();
  const updates = state.findings
    .filter(f => isCitedFinding(f) && f.review !== 'ignored' && !f.split_into?.length)
    .map(f => ({finding_id: f.finding_id, review: 'ignored'}));
  if (!updates.length) return;
  state = await api(endpoint(), {method: 'PATCH', body: {version: state.version, findings: updates}});
  render();
  showNotice(`Ignored ${updates.length} cited literature sentence(s).`);
}));
$('ignore-mechanisms-btn')?.addEventListener('click', () => action(async () => {
  await save();
  const updates = state.findings
    .filter(f => isInferredMechanism(f) && f.review !== 'ignored' && !f.split_into?.length)
    .map(f => ({finding_id: f.finding_id, review: 'ignored'}));
  if (!updates.length) return;
  state = await api(endpoint(), {method: 'PATCH', body: {version: state.version, findings: updates}});
  render();
  showNotice(`Ignored ${updates.length} inferred mechanism sentence(s).`);
}));
$('stage5-toggle-cards')?.addEventListener('click', () => {
  stage5CardMode = !stage5CardMode;
  syncStage5View();
});
if ($('submit-form')) {
  $('submit-form').addEventListener('submit', event => {
    if (!dirty) return;
    event.preventDefault();
    action(async () => { await save(); $('submit-form').submit(); });
  });
}
window.addEventListener('beforeunload', event => { if (dirty) { event.preventDefault(); event.returnValue = ''; } });
action(async () => {
  config = await api(`${base}/config`);
  for (const group of config.groups || []) $('predicate-group').add(new Option(group, group));
  const modelEntries = Object.entries(config.models || {});
  if (!modelEntries.length) {
    for (const step of ['extract', 'annotate']) {
      const opt = new Option('No LLM endpoints configured', '');
      opt.disabled = true; opt.selected = true;
      $(step + '-model').add(opt);
    }
  } else {
    for (const step of ['extract', 'annotate']) for (const [key, label] of modelEntries) $(step + '-model').add(new Option(label, key));
  }
  // Only the judge can be switched off, so only its list carries that option.
  $('judge-model').add(new Option('No judge', config.judge?.off ?? 'none'));
  for (const [key, label] of modelEntries) $('judge-model').add(new Option(label, key));
  for (const [key, label] of Object.entries(config.conversions)) $('conversion').add(new Option(label, key));
  $('conversion').value = config.default_conversion;
  await refreshDocuments();
  await openDocument(assignedPaper);
});
