'use strict';
const $ = id => document.getElementById(id);
let config, state, saveTimer, pollTimer, dirty = false, editGeneration = 0;
let operations = Promise.resolve();
const token = document.querySelector('meta[name="csrf-token"]').content;
// Loom serves this page per assignment: its API is the stand-alone tool's,
// under the assignment's own prefix, and the paper is already chosen.
const base = document.body.dataset.api;
const assignedPaper = document.body.dataset.paper;

function showError(error) { $('error').textContent = error.message || String(error); $('error').hidden = false; }
function action(fn, freeze = true) {
  operations = operations.catch(() => {}).then(async () => {
    if (freeze) { $('document').inert = true; $('setup').inert = true; $('documents').disabled = true; }
    try { return await fn(); }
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
    body.append(element('h4', 'A rewording the judge offered'));
    body.append(element('blockquote', found.suggested_sentence));
    body.append(element('p', 'A suggestion only. Nothing applies it: edit the sentence above '
      + 'yourself if you want it.', 'muted'));
  }
  if (what !== 'sentence') return;
  const verdict = element('div', undefined, 'actions');
  for (const [decision, label] of [['accepted', 'Accept judgement'], ['rejected', 'Set aside'],
                                   ['pending', 'Reset']]) {
    const button = element('button', label, decision === 'accepted' ? 'primary' : '');
    button.addEventListener('click', () => action(async () => {
      await save();
      state = await api(endpoint(`/findings/${finding.finding_id}/judgement/review`),
        {method: 'POST', body: {version: state.version, decision}});
      render();
    }));
    verdict.append(button);
  }
  body.append(element('p', 'Accepting records that you have read it. It does not verify the '
    + 'sentence or change its wording.', 'muted'), verdict);
}

function judgementPanel(found, finding, what = 'sentence') {
  const details = element('details', undefined, 'judgement');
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
    ? `Judged by a second model: ${judged.length} of ${state.findings.length} sentences`
      + ` · ${totals.reject} rejected, ${totals.revise} to revise,`
      + ` ${totals.blocking} blocking concern(s)`
      + (totals.fits ? ` · ${totals.fits} annotation(s) judged, ${totals.fitsFlagged} flagged` : '')
      + (totals.problems ? ` · ${totals.problems} problem(s) with the judge's own replies` : '')
      + (totals.self ? ' · self-assessed' : '')
      + '. A verdict is advice; nothing acts on it. '
    : 'No second model has judged these sentences yet. ';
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
    button.addEventListener('click', () => action(async () => {
      await save();
      state = await api(endpoint(`/findings/${finding.finding_id}/alignments/review`),
        {method: 'POST', body: {version: state.version, decision}});
      render();
    }));
    verdict.append(button);
  }
  body.append(element('p', 'The operations above are what the model says it did, checked against both texts. Accepting is optional.', 'muted'), verdict);
}
function markDirty() {
  dirty = true; editGeneration++; $('saved').textContent = 'Saving…'; $('saved').className = 'muted dirty';
  clearTimeout(saveTimer); saveTimer = setTimeout(() => action(save, false), 600);
}
async function save() {
  clearTimeout(saveTimer);
  if (!state || state.busy || !dirty) return;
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
  if (isWarp() && !groupLocked() && $('predicate-group').value)
    body.predicate_group = $('predicate-group').value;
  if (!state.extraction && Object.hasOwn(config.conversions, $('conversion').value))
    body.conversion = $('conversion').value;
  // The server refuses a section change once sentences exist, so a saved edit
  // to an extracted paper must not carry one.
  if (state.sections && !state.extraction) body.sections = chosenSections().map(entry => entry.index);
  state = await api(endpoint(), {method: 'PATCH', body});
  dirty = generation !== editGeneration;
  $('saved').textContent = dirty ? 'Saving…' : 'Saved locally';
  $('saved').className = dirty ? 'muted dirty' : 'muted';
  if (dirty) await save();
  updateControls();
}
function updateControls() {
  if (!state) return;
  const verified = state.findings.filter(f => f.review === 'verified').length;
  const ignored = state.findings.filter(f => f.review === 'ignored').length;
  $('counts').textContent = `${verified} verified · ${ignored} ignored · ${state.findings.length - verified - ignored} pending`;
  // No section list means conversion has not finished or has failed; an empty
  // choice means the server would refuse the job anyway.
  const ready = !!state.sections && chosenSections().length > 0 &&
    (!isWarp() || !!$('predicate-group').value);
  $('predicate-group').disabled = state.busy || groupLocked();
  $('convert').disabled = state.busy || !!state.extraction || (isWarp() && !$('predicate-group').value);
  $('extract').disabled = state.busy || !!state.extraction || !ready;
  $('extract-model').disabled = state.busy || !!state.extraction;
  $('annotate').disabled = state.busy || !verified;
  $('annotate-model').disabled = state.busy;
  for (const id of ['download', 'download-schema'])
    $(id).disabled = state.busy || !state.findings.some(current);
  // The corpus is the prose, the sentences and the coverage, so it is ready as
  // soon as the PDF has been converted: it does not wait for an annotation.
  $('download-corpus').disabled = state.busy || !(state.corpus && state.corpus.document);
  $('align').disabled = state.busy || !state.findings.length || !(state.corpus && state.corpus.document);
  // Judging reads the sentences and whatever annotations exist; it needs no
  // converted text and no verified sentence, but it does need a judge.
  $('judge-model').disabled = state.busy;
  $('judge').disabled = state.busy || !state.findings.length
    || $('judge-model').value === config.judge?.off;
  if (isWarp()) {
    // The review bundle is always available; the StatementSet needs accepted annotations.
    $('download').disabled = state.busy || !state.findings.some(f => f.annotation);
    $('assemble').disabled = state.busy || !state.findings.some(f => f.annotation);
  }
  $('activity').hidden = !state.busy; $('message').textContent = state.message;
  $('empty').hidden = state.findings.length > 0;
  for (const el of document.querySelectorAll('.finding button, .finding textarea')) el.disabled = state.busy;
}
// The SourceDocument slots, in reading order, with the label to show. Study
// fields come after the bibliographic ones because only the article can answer
// them, so they are the ones a reviewer has to judge rather than check.
const SOURCE_FIELDS = [
  ['title', 'Title'], ['authors', 'Authors'], ['year', 'Year'], ['journal', 'Journal'],
  ['doi', 'DOI'], ['pmid', 'PubMed ID'], ['document_id', 'Document ID'],
  ['study_design', 'Study design'],
  ['study_country', 'Country'], ['study_state_or_province', 'Region'],
  ['study_coordinates', 'Coordinates'],
  ['study_period_start', 'Data collection from'], ['study_period_end', 'to'],
  ['study_duration_months', 'Duration (months)'], ['study_temporal_note', 'Temporal note'],
  ['sample_size_value', 'Sample size'], ['sample_size_unit', 'Sample size unit'],
  ['sampling_effort_protocol', 'Sampling effort protocol'],
  ['is_sampling_effort_reported', 'Sampling effort reported'],
];
function sourceValue(key, value) {
  if (key === 'study_coordinates')
    return value.map(point => point.latitude !== undefined && point.longitude !== undefined
      ? `${point.latitude}, ${point.longitude}` + (point.elevation_m ? ` (${point.elevation_m} m)` : '')
      : [point.bbox_north, point.bbox_south, point.bbox_east, point.bbox_west].join(' / ')).join(' · ');
  if (typeof value === 'boolean') return value ? 'yes' : 'no';
  return Array.isArray(value) ? value.join(', ') : String(value);
}
function renderSource() {
  const source = state.source_document;
  const panel = $('source');
  panel.hidden = !source || !Object.keys(source.record || {}).length;
  $('source-fields').replaceChildren();
  $('source-warnings').replaceChildren();
  if (panel.hidden) return;
  const matched = source.crossref?.matched_on;
  $('source-match').textContent = matched
    ? `Matched in Crossref by ${matched}`
    : 'No Crossref match — every field below is the article\u2019s own';
  for (const [key, label] of SOURCE_FIELDS) {
    const value = source.record[key];
    if (value === undefined || value === null || value === '' ||
        (Array.isArray(value) && !value.length)) continue;
    const where = source.provenance?.[key] || {};
    const term = element('dt', label);
    const definition = element('dd', undefined, 'source-value');
    definition.append(element('span', sourceValue(key, value)));
    // Say where every value came from: a reviewer correcting the record needs
    // to know whether they are overruling the article or a published record.
    const tag = element('span', where.source === 'crossref'
      ? (where.status === 'corrected' ? 'Crossref (differs)' : 'Crossref') : 'from the article',
      `source-tag ${where.source === 'crossref' ? 'crossref' : 'article'}` +
      (where.status === 'corrected' ? ' differs' : ''));
    if (where.status === 'corrected')
      tag.title = 'The article reads: ' + sourceValue(key, where.article_said);
    definition.append(tag);
    if (where.status === 'corrected')
      definition.append(element('span', 'the article reads \u201c' +
        sourceValue(key, where.article_said) + '\u201d', 'source-said'));
    $('source-fields').append(term, definition);
  }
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
  const frozen = !!state.extraction;
  $('conversion').value = state.conversion || config.default_conversion;
  $('conversion').disabled = state.busy || frozen;
  $('convert').disabled = state.busy || frozen || (isWarp() && !$('predicate-group').value);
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
  const levels = new Set(state.sections.map(entry => entry.depth || 1)).size;
  const stale = !frozen && state.converted_with && state.conversion !== state.converted_with;
  $('section-note').textContent = frozen
    ? `The sentences below were generated from the sections checked here, converted with ${state.converted_with || 'flat'}. Upload the PDF again to synthesize a different selection.`
    : stale
      ? `These sections came from ${state.converted_with}. Click Convert again to apply ${state.conversion}.`
      : levels > 1
        ? 'Only the checked sections are sent to the sentence generation model. Subsections are indented under the section they belong to, and each label is the CAMO section that heading maps to.'
        : 'Only the checked sections are sent to the sentence generation model. This conversion put every heading on one level, so "inherited" means position supplied the label rather than the heading itself.';
  updateSectionCounts();
}

// The round trip: the fitted graph said back in CAMO's own words, to be read
// against the sentence that was verified. A term renders as its label with the
// identifier behind it, so the grounding can be checked without leaving the row.
function termsByIdentifier(result) {
  const terms = new Map();
  for (const term of result.grounding?.selected_terms || [])
    for (const key of [term.id, term.iri]) if (key) terms.set(key, term);
  return terms;
}
function rosettaView(result) {
  const box = element('div', undefined, 'rosetta');
  box.append(element('h3', 'CAMO reads this back as'));
  const rosetta = result.rosetta;
  if (!rosetta) {
    // The server renders this on read, so an older annotation gets one too.
    // Missing means there was nothing to state, or its CAMO snapshot is gone.
    box.append(element('p', 'No round trip: this graph has no edges to state, or its CAMO snapshot is missing.', 'muted'));
    return box;
  }
  const terms = termsByIdentifier(result);
  for (const statement of rosetta.statements) {
    const line = element('p', undefined, 'rosetta-statement');
    for (const segment of statement) {
      if (!segment.curie) { line.append(document.createTextNode(segment.text)); continue; }
      const term = terms.get(segment.curie);
      const mark = element('abbr', segment.text, 'term');
      // title, not a custom tooltip: it reads out to a screen reader and
      // survives selecting and copying the sentence.
      mark.title = [segment.curie, term?.label, term?.definition]
        .filter((part, index) => part && (index !== 1 || part !== segment.text))
        .join(' — ');
      line.append(mark);
    }
    box.append(line);
  }
  if (!rosetta.statements.length)
    box.append(element('p', 'Nothing in this graph could be stated as a Rosetta sentence.', 'muted'));
  if (rosetta.flags.length)
    box.append(element('div', 'Rendered with gaps: ' + rosetta.flags.join(', ') +
      '. A CAMO record holds more than a Rosetta statement can say, so some of this is expected loss rather than a fault in the fit.', 'warning'));
  return box;
}

function isWarp() { return !!state && state.format === 'interstitial-review-state/2'; }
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
    ? `Semantic alignments: ${totals.alignments} over ${aligned.length} of ${state.findings.length} sentences`
      + ` · ${totals.unverified} to check, ${totals.invalid} invalid, ${totals.inferred} inferred`
      + ` · ${totals.problems} sentence-level problem(s). Open a sentence to see the highlights. `
    : 'Semantic alignments have not been proposed for these sentences yet. ';
}

function render() {
  $('document').hidden = false; $('filename').textContent = state.filename;
  $('predicate-group-panel').hidden = !isWarp();
  $('predicate-group').value = state.predicate_group || state.extraction?.predicate_group || '';
  $('predicate-group-note').textContent = groupLocked()
    ? ($('predicate-group').value
      ? 'Fixed for this paper. Upload the PDF again to generate sentences for another predicate group.'
      : 'This saved paper was generated before predicate-group selection. Upload the PDF again to generate sentences for a specific group.')
    : 'Choose the type of atomic sentence to extract. This choice guides generation and annotation and is fixed when generation starts.';
  $('assemble').hidden = !isWarp(); $('assembly').hidden = !isWarp();
  $('annotate-label').textContent = isWarp() ? 'WARP annotation model' : 'CAMO annotation model';
  $('download-schema').textContent = isWarp() ? 'Download WARP statement set' : 'Download schema YAML';
  $('download').textContent = isWarp() ? 'Download review bundle' : 'Download full record';
  $('download-note').textContent = (isWarp()
    ? 'Download the review bundle after annotation. Accept valid annotations to include them in the WARP statement set.'
    : 'Download the schema YAML or full record after annotation.')
    + ' The parallel corpus is ready as soon as the PDF is converted.';
  $('download-schema').title = isWarp() ? 'Accepted, valid annotations only, as one WARP StatementSet' : '';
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
  $('documents').value = state.id;
  $('camo').textContent = isWarp()
    ? `WARP ${state.schema.dependency.schema_version} · release ${state.schema.dependency.commit.slice(0, 8)} · prompts ${state.schema.dependency.prompt_version}`
    : `Legacy CAMO paper · CAMO ${state.camo.version} · revision ${state.camo.revision.slice(0, 8)}`;
  renderSource();
  renderSections();
  $('findings').replaceChildren();
  $('annotation-results').replaceChildren();
  for (const finding of state.findings) {
    const card = element('article', undefined, `finding ${finding.review}`);
    card.dataset.id = finding.finding_id; card.dataset.review = finding.review;
    const head = element('div', undefined, 'card-head');
    head.append(element('span', `${finding.finding_id.toUpperCase()} · ${finding.kind.replaceAll('_', ' ')}`), element('span', finding.review, 'tag'));
    const field = element('textarea'); field.value = finding.sentence;
    field.setAttribute('aria-label', `Sentence ${finding.finding_id}`);
    field.addEventListener('input', () => {
      card.dataset.review = 'pending'; card.className = 'finding pending'; card.querySelector('.tag').textContent = 'pending';
      const result = card.querySelector('details'); if (result) result.remove();
      markDirty();
    });
    card.append(head, field, element('blockquote', `${finding.source_span.section}: “${finding.source_span.text}”`));
    if (finding.checks.span_status !== 'exact') card.append(element('div',
      finding.checks.span_status === 'fuzzy' ? 'Source quotation is an approximate match. Check the wording.' : 'Source quotation was not found in the converted PDF. Please check the original.', 'warning'));
    const buttons = element('div', undefined, 'actions');
    for (const [decision, label] of [['verified', 'Verify'], ['ignored', 'Ignore'], ['pending', 'Reset']]) {
      const button = element('button', label, decision === 'verified' ? 'primary' : '');
      button.addEventListener('click', () => action(async () => {
        await save();
        state = await api(endpoint(), {method: 'PATCH', body: {version: state.version,
          findings: [{finding_id: finding.finding_id, review: decision}]}});
        render();
      }));
      buttons.append(button);
    }
    card.append(buttons);
    if (finding.alignments) card.append(alignmentPanel(finding));
    if (finding.judgement) card.append(judgementPanel(finding.judgement, finding, 'sentence'));
    const annotation = finding.annotation;
    if (isWarp()) {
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
      continue;
    }
    if (annotation && annotation.revision !== finding.revision) card.append(element('div', 'Previous annotation is outdated. Verify the edited sentence and annotate again.', 'warning'));
    else if (annotation?.error) card.append(element('div', `Annotation failed: ${annotation.error}`, 'warning'));
    else if (annotation?.result) {
      const result = annotation.result, details = element('details');
      if (result.grounding?.version !== config.grounding_version) card.append(element('div',
        'This annotation predates ontology grounding. Click Annotate to regenerate it with TS4NFDI.', 'warning'));
      card.append(rosettaView(result));
      details.append(element('summary', `CAMO result · ${result.fit} fit · ${annotation.model.model}`));
      const checks = result.checks;
      if (checks.linkml_valid !== true || checks.flags.length) details.append(element('div',
        `Validation: ${checks.linkml_valid === true ? 'passed' : checks.linkml_valid === false ? 'failed' : 'not completed'}. ${checks.flags.join(', ')} ${checks.linkml_messages.join(' ')}`, 'warning'));
      details.append(element('pre', JSON.stringify(result.graph, null, 2)));
      if (result.grounding) {
        details.append(element('p', `Ontology grounding: ${result.grounding.status.replaceAll('_', ' ')} · ${result.grounding.selected_terms.length} selected terms · TS4NFDI`));
        for (const term of result.grounding.selected_terms) details.append(element('p', `${term.id} — ${term.label}`, 'muted'));
        if (result.grounding.warnings.length) details.append(element('div', result.grounding.warnings.join('\n'), 'warning'));
      }
      if (result.residue?.length) details.append(element('pre', 'Information not fully represented:\n' + JSON.stringify(result.residue, null, 2)));
      card.append(details);
    }
    $('findings').append(card);
  }
  renderAssembly();
  updateControls();
  if (state.error) showError(new Error(state.error));
  clearTimeout(pollTimer);
  if (state.busy) pollTimer = setTimeout(poll, 1500);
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
function warpPanel(finding) {
  const box = element('section', undefined, 'warp');
  const freshness = finding.freshness || {};
  const envelope = finding.annotation;
  const head = element('div', undefined, 'warp-head');
  head.append(element('h3', 'WARP annotation'), statusTag(freshness));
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
    scope.value = record.scope || ''; scope.disabled = state.busy;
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
      if (definition) {
        entry.append(element('span', ` ${definition.template}: `, 'muted'));
        for (const filler of definition.fillers || []) {
          entry.append(document.createTextNode(`${filler.var}=`), termLine(rendering.terms, filler.value), document.createTextNode(' '));
        }
      } else entry.append(element('span', ' (no node definition: source wording only)', 'muted'));
      list.append(entry);
    }
    box.append(list);
  }
  const grounding = envelope.grounding || {};
  for (const item of grounding.unresolved || [])
    box.append(element('div', `Terminology: ${item.label} (${item.target}) unresolved — ${item.why}${item.lookup_complete ? '' : ' (lookup incomplete)'}${item.proposal ? `; draft local term ${item.proposal}` : ''}`, 'warning'));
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
    button.disabled = state.busy || (decision === 'accepted' && !['current', 'needs_review', 'accepted'].includes(freshness.status));
    button.addEventListener('click', () => action(() => reviewFinding(finding, decision)));
    buttons.append(button);
  }
  box.append(buttons);
  // The structured editor, for the less common fields; the server validates it.
  const editor = element('details');
  editor.append(element('summary', 'Edit the structured record'));
  const area = element('textarea'); area.value = JSON.stringify(records, null, 2); area.rows = 16; area.disabled = state.busy;
  area.setAttribute('aria-label', `Structured record of ${finding.finding_id}`);
  const apply = element('button', 'Validate and save edit'); apply.disabled = state.busy;
  apply.addEventListener('click', () => action(async () => {
    let parsed; try { parsed = JSON.parse(area.value); } catch (error) { throw new Error('Not valid JSON: ' + error.message); }
    await correctFinding(finding, {records: parsed, note: 'structured edit'});
  }));
  editor.append(area, apply);
  box.append(editor);
  const raw = element('details');
  raw.append(element('summary', `Raw drafts (${envelope.drafts?.length || 0}) and manual edits (${envelope.manual_edits?.length || 0})`));
  raw.append(element('pre', JSON.stringify({drafts: envelope.drafts, manual_edits: envelope.manual_edits}, null, 2)));
  box.append(raw);
  return box;
}
function renderAssembly() {
  const panel = $('assembly');
  if (!isWarp()) { panel.hidden = true; return; }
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
for (const step of ['convert', 'extract', 'annotate', 'assemble', 'align', 'judge']) $(step).addEventListener('click', () => action(async () => {
  await save(); $('error').hidden = true;
  state = await api(endpoint('/' + step), {method: 'POST', body: {version: state.version}}); render();
}));
for (const [id, query] of [['download', ''], ['download-schema', '?variant=schema'],
                           ['download-corpus', '?variant=corpus']])
  $(id).addEventListener('click', () => action(async () => { await save(); window.location.href = endpoint('/download' + query); }));
window.addEventListener('beforeunload', event => { if (dirty) { event.preventDefault(); event.returnValue = ''; } });
action(async () => {
  config = await api(`${base}/config`);
  for (const group of config.groups || []) $('predicate-group').add(new Option(group, group));
  for (const step of ['extract', 'annotate']) for (const [key, label] of Object.entries(config.models)) $(step + '-model').add(new Option(label, key));
  // Only the judge can be switched off, so only its list carries that option.
  $('judge-model').add(new Option('No judge', config.judge?.off ?? 'none'));
  for (const [key, label] of Object.entries(config.models)) $('judge-model').add(new Option(label, key));
  for (const [key, label] of Object.entries(config.conversions)) $('conversion').add(new Option(label, key));
  $('conversion').value = config.default_conversion;
  if (config.camo) $('camo').textContent = `CAMO ${config.camo.version} · ${config.camo.vocabulary_terms} EcoSKOS terms`;
  await refreshDocuments();
  await openDocument(assignedPaper);
});
