import copy
import io
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from apps.interstitial.engine import camo_digest, paths, web_source
from apps.interstitial.engine import schema_test_support as support
from apps.interstitial.engine.extract_findings import (
    build_article_text,
    conversion_path,
    document_title,
    relevel_headings,
    resolve_sections,
    section_depths,
    section_overview,
    split_sections,
    title_index,
)
from apps.interstitial.engine.web_grounding import VERSION as GROUNDING_VERSION
from apps.interstitial.engine.web_pipeline import (
    CONVERSIONS,
    DEFAULT_CONVERSION,
    Pipeline,
    Vocabulary,
    backfill_rosetta,
    conversion_cache,
    rosetta_labels,
)
from tests.interstitial import warp_fixtures
from tests.interstitial.harness import ROOT, create_app

TSV_HEADER = chr(9).join(('id', 'label', 'definition', 'status', 'synonyms')) + chr(10)


def fake_section(index, heading, section, role, words=40, include=None, depth=1):
    return dict(index=index, heading=heading, section=section, inherited=False, role=role,
                characters=words * 6, words=words, depth=depth,
                include=role in ('title', 'body') if include is None else include)


FAKE_SOURCE = {
    'version': 'camo-source-document/1',
    'record': {'doi': '10.1111/test.0001', 'document_id': '10.1111/test.0001',
               'title': 'A test paper', 'authors': ['A. Tester'], 'year': 2005,
               'journal': 'Journal of Tests', 'study_country': 'Canada',
               'study_design': 'randomized_experiment', 'is_sampling_effort_reported': True},
    'provenance': {'doi': {'source': 'crossref', 'status': 'agreed'},
                   'title': {'source': 'crossref', 'status': 'corrected',
                             'article_said': 'A tset paper'},
                   'authors': {'source': 'crossref'}, 'year': {'source': 'crossref'},
                   'journal': {'source': 'crossref'},
                   'study_country': {'source': 'article'},
                   'study_design': {'source': 'article'},
                   'is_sampling_effort_reported': {'source': 'article'}},
    'article': {'doi': '10.1111/test.0001', 'title': 'A tset paper'},
    'crossref': {'matched_on': 'doi', 'record': {}, 'retrievals': []},
    'warnings': [],
}

FAKE_SECTIONS = [
    fake_section(0, 'A test paper', None, 'title', words=3),
    fake_section(1, 'Abstract', 'abstract', 'body'),
    fake_section(2, 'Methods', 'methods', 'body'),
    fake_section(3, 'Study Site', 'methods', 'body', depth=2),
    fake_section(4, 'Results', 'results', 'body'),
    fake_section(5, 'Discussion', 'discussion', 'body'),
    fake_section(6, 'Acknowledgments', None, 'back_matter'),
    fake_section(7, 'LITERATURE CITED', None, 'references'),
]


def no_caller(profile, step):
    """No model caller at all.

    `FakePipeline` implements extraction itself, so these tests never wire a
    model - and the corpus stages that run after extraction must not quietly
    reach for the real one and wait out its network timeout. A stage that finds
    no caller says so in its line, which is what this exercises.
    """
    return None


class FakePipeline:
    def __init__(self):
        self.calls = []
        self.includes = []
        self.conversions = []
        self.extract_conversions = []
        self.snapshots = []
        self.converted = 0
        self.rechecks = []
        self.fail = set()
        self.changed = set()
        self.status = 'complete'
        self.started = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def convert(self, directory, progress, conversion=DEFAULT_CONVERSION):
        progress('Converting')
        self.converted += 1
        self.conversions.append(conversion)
        return {'citation': 'Test paper', 'converted_with': conversion,
                'sections': copy.deepcopy(FAKE_SECTIONS),
                'source_document': copy.deepcopy(FAKE_SOURCE)}

    def extract(self, directory, profile, progress, include=None, conversion='flat',
                snapshot=None):
        progress('Extracting')
        self.includes.append(include)
        self.extract_conversions.append(conversion)
        self.snapshots.append(snapshot)
        chosen = None if include is None else set(include)
        return {'citation': 'Test paper', 'source_document': copy.deepcopy(FAKE_SOURCE),
                'extraction': {'model': profile,
                    'conversion': conversion,
                    'sections_synthesized': [
                        dict(index=entry['index'], heading=entry['heading'], section=entry['section'])
                        for entry in FAKE_SECTIONS if chosen is None or entry['index'] in chosen]},
                'findings': [
            dict(finding_id=f'f{i}', sentence=f'Sentence {i}', original_sentence=f'Sentence {i}',
                 kind='causal', source_span={'section': 'results', 'text': f'Source {i}'},
                 checks={'span_status': 'exact'}, review='pending', revision=0, annotation=None)
            for i in (1, 2, 3)]}

    def prepare_annotation(self, directory, state, profile):
        def annotate(finding, previous=None):
            if previous is not None:
                self.rechecks.append(finding['finding_id'])
                if finding['finding_id'] not in self.changed:
                    return None
            self.calls.append(copy.deepcopy(finding))
            self.started.set()
            self.release.wait(5)
            if finding['finding_id'] in self.fail:
                raise RuntimeError('Simulated model failure')
            return {'fit': 'full', 'graph': {'nodes': [], 'edges': []}, 'checks': {'flags': []},
                    'rosetta': {'sentence': 'Increased woody debris causes increased soil nitrogen.',
                                'flags': [],
                                'statements': [[{'text': 'Increased woody debris', 'curie': ''},
                                                {'text': ' ', 'curie': ''},
                                                {'text': 'causes', 'curie': ''}]]},
                    'grounding': {'version': GROUNDING_VERSION, 'status': self.status}}
        return annotate


class WebTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fake = FakePipeline()
        # The fixture parser, not spaCy: these tests are about the CAMO app's own
        # job, and loading a real language model inside it costs more than the
        # five seconds `wait` allows. The real parser is tested in
        # test_corpus_parse.py.
        self.app = create_app(data_dir=Path(self.temp.name), pipeline=self.fake,
            parser_factory=warp_fixtures.FixtureParser, caller_factory=no_caller,
            camo={'version': 'test', 'revision': 'abc', 'snapshot': self.temp.name, 'vocabulary_terms': 6})
        self.client = self.app.test_client()
        page = self.client.get('/').get_data(as_text=True)
        self.headers = {'X-CSRF-Token': re.search('name="csrf-token" content="([^"]+)"', page)[1]}
        response = self.client.post('/api/documents', headers=self.headers,
            data={'pdf': (io.BytesIO(b'%PDF-1.4\nfixture'), 'paper.pdf')})
        self.assertEqual(response.status_code, 201)
        self.state = response.json
        self.url = '/api/documents/' + self.state['id']
        # Upload queues conversion, so the section list is ready before a test
        # reaches the steps that need it.
        self.wait()

    def tearDown(self):
        self.fake.release.set()
        self.app.extensions['review_executor'].shutdown(wait=True)
        self.temp.cleanup()

    def wait(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            self.state = self.client.get(self.url).json
            if not self.state['busy']:
                self.assertIsNone(self.state['error'])
                return
            time.sleep(.01)
        self.fail('Job did not finish')

    def start(self, step):
        response = self.client.post(self.url + '/' + step, headers=self.headers,
                                    json={'version': self.state['version']})
        self.assertEqual(response.status_code, 202, response.json)
        self.wait()

    def minimal_snapshot(self, name):
        snapshot = Path(self.temp.name) / name
        (snapshot / 'vocab').mkdir(parents=True)
        (snapshot / 'docs/ecoskos').mkdir(parents=True)
        (snapshot / 'causalmosaic.yaml').write_text(yaml.safe_dump(
            {'id': 'https://example.org/camo', 'name': 'test', 'version': 'test',
             'classes': {'CausalNode': {'attributes': {}}, 'CausalEdge': {'attributes': {}},
                         'CausalGraph': {'attributes': {}}}}), encoding='utf-8')
        (snapshot / 'vocab/ecoskos_terms.tsv').write_text(TSV_HEADER, encoding='utf-8')
        (snapshot / 'docs/ecoskos/ecoskos.ttl').write_text('', encoding='utf-8')
        return snapshot

    def edit(self, edits, **extra):
        response = self.client.patch(self.url, headers=self.headers,
            json={'version': self.state['version'], 'findings': edits, **extra})
        self.assertEqual(response.status_code, 200, response.json)
        self.state = response.json

    def test_review_edits_and_yaml_exclude_ignored_and_stale(self):
        self.start('extract')
        self.edit([{'finding_id': 'f1', 'sentence': 'Human edited claim', 'review': 'verified'},
                   {'finding_id': 'f2', 'review': 'ignored'}])
        self.assertEqual(self.state['findings'][0]['review'], 'pending')
        self.edit([{'finding_id': 'f1', 'review': 'verified'}])
        self.start('annotate')
        self.assertEqual([f['sentence'] for f in self.fake.calls], ['Human edited claim'])
        result = self.client.get(self.url + '/download')
        self.assertEqual(result.status_code, 200)
        exported = yaml.safe_load(result.data)
        self.assertEqual(len(exported['annotations']), 1)
        self.assertEqual(exported['annotations'][0]['original_sentence'], 'Sentence 1')
        self.assertEqual(len(exported['omitted']), 2)
        self.edit([{'finding_id': 'f1', 'sentence': 'Another edit'}])
        self.assertEqual(self.client.get(self.url + '/download').status_code, 400)
        self.edit([{'finding_id': 'f1', 'review': 'verified'}])
        self.assertEqual(self.client.get(self.url + '/download').status_code, 400)
        self.start('annotate')
        self.assertEqual(self.fake.calls[-1]['sentence'], 'Another edit')

    def test_schema_variant_carries_only_the_graphs(self):
        self.start('extract')
        self.edit([{'finding_id': 'f1', 'review': 'verified'}, {'finding_id': 'f2', 'review': 'ignored'}])
        self.start('annotate')
        result = self.client.get(self.url + '/download?variant=schema')
        self.assertEqual(result.status_code, 200)
        self.assertIn('.camo.schema.yaml', result.headers['Content-Disposition'])
        exported = yaml.safe_load(result.data)
        self.assertEqual(exported['format'], 'interstitial-camo-graphs/1')
        # rosetta is the one line saying what the graph claims; the point of the
        # schema variant is that it can be read through by hand.
        self.assertEqual(list(exported['graphs'][0]),
                         ['finding_id', 'sentence', 'rosetta', 'fit', 'graph'])
        self.assertEqual(exported['graphs'][0]['graph'], {'nodes': [], 'edges': []})
        self.assertNotIn('extraction', exported)
        self.assertLess(len(result.data), len(self.client.get(self.url + '/download').data))
        self.assertEqual(self.client.get(self.url + '/download?variant=nope').status_code, 400)

    def test_download_mints_identifiers_on_stored_graphs(self):
        self.start('extract')
        self.edit([{'finding_id': 'f1', 'review': 'verified'}])
        self.start('annotate')
        store = self.app.extensions['review_store']
        saved = store.read(self.state['id'])
        saved['findings'][0]['annotation']['result']['graph'] = {
            'graph_id': 'g1', 'nodes': [{'id': 'node_0', 'name': 'plant cover'}],
            'edges': [{'id': 'edge_0', 'subject': 'node_0', 'object': 'node_0'}]}
        store.save(saved)
        exported = yaml.safe_load(self.client.get(self.url + '/download?variant=schema').data)
        graph = exported['graphs'][0]['graph']
        self.assertRegex(graph['nodes'][0]['id'], r'^causal_mosaic:plant_cover_[0-9a-f]{4}$')
        self.assertEqual(graph['edges'][0]['subject'], graph['nodes'][0]['id'])

    def test_retry_preserves_success_and_model_changes_refit(self):
        self.start('extract')
        self.edit([{'finding_id': 'f1', 'review': 'verified'}, {'finding_id': 'f2', 'review': 'verified'}])
        self.fake.fail = {'f2'}
        self.start('annotate')
        self.fake.fail.clear()
        self.start('annotate')
        self.assertEqual([f['finding_id'] for f in self.fake.calls], ['f1', 'f2', 'f2'])
        self.start('annotate')
        self.assertEqual(len(self.fake.calls), 3)
        self.edit([], models={'annotate': 'spark-qwen36'})
        self.start('annotate')
        self.assertEqual(len(self.fake.calls), 5)

    def test_unchanged_lookups_settle_instead_of_refitting(self):
        """A needs-review result must not be refitted on every click.

        The lookups are repeated, but the stored annotation stands unless they
        answer differently, so a permanent no-match stops costing a full fit.
        """
        self.fake.status = 'needs_review'
        self.start('extract')
        self.edit([{'finding_id': 'f1', 'review': 'verified'}])
        self.start('annotate')
        self.assertEqual(len(self.fake.calls), 1)
        self.assertIn('need ontology review', self.state['message'])
        stored = self.client.get(self.url).json['findings'][0]['annotation']
        self.start('annotate')
        self.assertEqual(self.fake.rechecks, ['f1'])
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.client.get(self.url).json['findings'][0]['annotation'], stored)
        self.fake.changed.add('f1')
        self.start('annotate')
        self.assertEqual(len(self.fake.calls), 2)

    def test_failed_recheck_keeps_the_existing_annotation(self):
        self.fake.status = 'needs_review'
        self.start('extract')
        self.edit([{'finding_id': 'f1', 'review': 'verified'}])
        self.start('annotate')
        stored = self.client.get(self.url).json['findings'][0]['annotation']
        self.fake.changed.add('f1')
        self.fake.fail.add('f1')
        self.start('annotate')
        self.assertIn('failed', self.state['message'])
        self.assertEqual(self.client.get(self.url).json['findings'][0]['annotation'], stored)

    def test_real_annotate_skips_the_fit_when_grounding_is_unchanged(self):
        """The live adapter, not just the stub, must skip an unchanged recheck.

        Only the volatile parts of a grounding result differ between runs, so
        comparing whole dictionaries would refit every time.
        """
        snapshot = self.minimal_snapshot('recheck')
        state = {'camo': {'snapshot': str(snapshot)}, 'citation': 'Synthetic source'}
        finding = {'finding_id': 'f1', 'sentence': 'A finding.', 'kind': 'causal',
                   'source_span': {'text': 'A finding.', 'section': 'results'}}
        stored = {'version': GROUNDING_VERSION, 'status': 'needs_review', 'selected_terms': [],
                  'warnings': ['No active record for X'], 'concepts': [],
                  'retrievals': [{'at': 'first'}], 'extraction_call': {'output_tokens': 10}}
        calls = []

        class Caller:
            def call(self, step, system, user, schema, identifier):
                calls.append(step)
                return {'fit': 'none', 'no_fit_reason': 'Test fixture', 'camo_record': {}, 'residue': []}, {}

        repeated = {**stored, 'retrievals': [{'at': 'second'}], 'extraction_call': {'output_tokens': 99}}
        with patch('apps.interstitial.engine.web_pipeline.make_caller', return_value=Caller()),              patch('apps.interstitial.engine.web_pipeline.Grounder.ground', return_value=repeated):
            annotate = Pipeline().prepare_annotation(snapshot, state, {})
            self.assertIsNone(annotate(finding, stored))
        self.assertEqual(calls, [])
        resolved = {**stored, 'status': 'complete', 'warnings': []}
        with patch('apps.interstitial.engine.web_pipeline.make_caller', return_value=Caller()),              patch('apps.interstitial.engine.web_pipeline.Grounder.ground', return_value=resolved):
            annotate = Pipeline().prepare_annotation(snapshot, state, {})
            self.assertIsNotNone(annotate(finding, stored))
        self.assertEqual(calls, ['fit'])

    def test_busy_conflict_and_duplicate_job(self):
        self.start('extract')
        self.edit([{'finding_id': 'f1', 'review': 'verified'}])
        self.fake.release.clear()
        response = self.client.post(self.url + '/annotate', headers=self.headers,
                                    json={'version': self.state['version']})
        self.assertEqual(response.status_code, 202)
        self.assertTrue(self.fake.started.wait(2))
        self.assertEqual(self.client.patch(self.url, headers=self.headers,
            json={'version': self.state['version']}).status_code, 409)
        self.assertEqual(self.client.post(self.url + '/annotate', headers=self.headers,
            json={'version': self.state['version']}).status_code, 409)
        self.fake.release.set()
        self.wait()

    def test_legacy_annotations_are_regenerated_and_not_exported(self):
        self.start('extract')
        self.edit([{'finding_id': 'f1', 'review': 'verified'}])
        self.start('annotate')
        store = self.app.extensions['review_store']
        saved = store.read(self.state['id'])
        saved['findings'][0]['annotation']['result'].pop('grounding')
        store.save(saved)
        self.assertEqual(self.client.get(self.url + '/download').status_code, 400)
        self.start('annotate')
        self.assertEqual(len(self.fake.calls), 2)
        exported = yaml.safe_load(self.client.get(self.url + '/download').data)
        self.assertEqual(exported['annotations'][0]['grounding']['version'], GROUNDING_VERSION)

    def test_persistence_and_restart_recovery(self):
        self.start('extract')
        self.edit([{'finding_id': 'f2', 'review': 'ignored'}])
        store = self.app.extensions['review_store']
        self.state['busy'] = True
        store.save(self.state)
        other = create_app(data_dir=Path(self.temp.name), pipeline=self.fake,
                           parser_factory=warp_fixtures.FixtureParser,
                           caller_factory=no_caller)
        try:
            saved = other.test_client().get(self.url).json
            self.assertFalse(saved['busy'])
            self.assertIn('interrupted', saved['error'])
            self.assertEqual(saved['findings'][1]['review'], 'ignored')
        finally:
            other.extensions['review_executor'].shutdown()

    def test_upload_converts_and_defaults_the_section_choice(self):
        self.assertEqual(self.fake.converted, 1)
        self.assertEqual(self.state['citation'], 'Test paper')
        self.assertEqual([entry['heading'] for entry in self.state['sections'] if entry['include']],
                         ['A test paper', 'Abstract', 'Methods', 'Study Site', 'Results', 'Discussion'])
        self.assertIn('6 selected', self.state['message'])
        self.assertIn('2 heading levels', self.state['message'])
        # Converting again is refused once the sentences exist, so the list the
        # findings came from cannot drift away from them.
        self.start('extract')
        self.assertEqual(self.client.post(self.url + '/convert', headers=self.headers,
            json={'version': self.state['version']}).status_code, 409)

    def test_only_chosen_sections_are_synthesized_and_recorded(self):
        self.edit([], sections=[0, 4, 5])
        self.assertEqual([entry['include'] for entry in self.state['sections']],
                         [True, False, False, False, True, True, False, False])
        self.start('extract')
        self.assertEqual(self.fake.includes, [[0, 4, 5]])
        recorded = self.state['extraction']['sections_synthesized']
        self.assertEqual([entry['heading'] for entry in recorded],
                         ['A test paper', 'Results', 'Discussion'])
        self.edit([{'finding_id': 'f1', 'review': 'verified'}])
        self.start('annotate')
        exported = yaml.safe_load(self.client.get(self.url + '/download').data)
        self.assertEqual([entry['section'] for entry in exported['extraction']['sections_synthesized']],
                         [None, 'results', 'discussion'])

    def test_section_choice_is_refused_when_empty_unknown_or_settled(self):
        # An empty choice saves, because it is a half-finished edit, but it is
        # not a job the server will run.
        self.edit([], sections=[])
        self.assertFalse(any(entry['include'] for entry in self.state['sections']))
        self.assertEqual(self.client.post(self.url + '/extract', headers=self.headers,
            json={'version': self.state['version']}).status_code, 400)
        self.assertEqual(self.client.patch(self.url, headers=self.headers,
            json={'version': self.state['version'], 'sections': [99]}).status_code, 400)
        self.assertEqual(self.client.patch(self.url, headers=self.headers,
            json={'version': self.state['version'], 'sections': 'results'}).status_code, 400)
        self.assertEqual(self.client.patch(self.url, headers=self.headers,
            json={'version': self.state['version'], 'sections': [True]}).status_code, 400)
        self.edit([], sections=[0, 4])
        self.start('extract')
        self.assertEqual(self.client.patch(self.url, headers=self.headers,
            json={'version': self.state['version'], 'sections': [0]}).status_code, 409)

    def test_extraction_waits_for_a_converted_article(self):
        store = self.app.extensions['review_store']
        saved = store.read(self.state['id'])
        saved['sections'] = None
        store.save(saved)
        self.state = self.client.get(self.url).json
        self.assertEqual(self.client.post(self.url + '/extract', headers=self.headers,
            json={'version': self.state['version']}).status_code, 409)
        self.assertEqual(self.client.patch(self.url, headers=self.headers,
            json={'version': self.state['version'], 'sections': [0]}).status_code, 400)
        # Converting again is how a failed conversion is retried.
        self.start('convert')
        self.assertEqual(self.fake.converted, 2)
        self.start('extract')
        self.assertEqual(self.fake.includes, [[0, 1, 2, 3, 4, 5]])

    def test_conversion_choice_drives_convert_and_is_recorded(self):
        self.assertEqual(self.fake.conversions, [DEFAULT_CONVERSION])
        self.assertEqual(self.state['converted_with'], DEFAULT_CONVERSION)
        self.edit([], conversion='font')
        self.assertEqual(self.state['conversion'], 'font')
        # Changing the dropdown does not re-read the PDF on its own, so what the
        # sections came from is still the mode they were converted with.
        self.assertEqual(self.state['converted_with'], DEFAULT_CONVERSION)
        self.start('convert')
        self.assertEqual(self.fake.conversions, [DEFAULT_CONVERSION, 'font'])
        self.assertEqual(self.state['converted_with'], 'font')

    def test_extraction_uses_what_was_converted_not_the_dropdown(self):
        store = self.app.extensions['review_store']
        saved = store.read(self.state['id'])
        saved['conversion'] = 'flat'  # changed but never applied
        store.save(saved)
        self.state = self.client.get(self.url).json
        self.start('extract')
        self.assertEqual(self.fake.extract_conversions, [DEFAULT_CONVERSION])
        self.assertEqual(self.state['extraction']['conversion'], DEFAULT_CONVERSION)

    def test_conversion_is_refused_when_unknown_or_settled(self):
        self.assertEqual(self.client.patch(self.url, headers=self.headers,
            json={'version': self.state['version'], 'conversion': 'magic'}).status_code, 400)
        self.start('extract')
        self.assertEqual(self.client.patch(self.url, headers=self.headers,
            json={'version': self.state['version'], 'conversion': 'font'}).status_code, 409)

    def test_each_conversion_mode_caches_separately(self):
        directory = Path(self.temp.name) / self.state['id']
        self.assertEqual(conversion_cache(directory, 'flat').name, 'article.docling.md')
        names = {mode: conversion_cache(directory, mode).name for mode in CONVERSIONS}
        self.assertEqual(len(set(names.values())), len(CONVERSIONS), names)
        self.assertEqual(names['docling+font'], 'article.docling.docling-font.md')

    def test_the_command_line_names_its_caches_the_same_way(self):
        """`flat` must keep the path it has always used.

        The README has people copy `<paper>.docling.md` between runs to avoid
        re-converting, and existing runs are full of them.
        """
        base = Path('out') / 'Murphy2005.docling.md'
        self.assertEqual(conversion_path(base, 'flat'), base)
        names = {mode: conversion_path(base, mode).name for mode in CONVERSIONS}
        self.assertEqual(len(set(names.values())), len(CONVERSIONS), names)
        self.assertEqual(names['font'], 'Murphy2005.docling.font.md')
        self.assertEqual(names['docling+font'], 'Murphy2005.docling.docling-font.md')
        # the web paths are the same rule applied to the uploaded article
        directory = Path(self.temp.name) / self.state['id']
        self.assertEqual([conversion_cache(directory, mode).name for mode in CONVERSIONS],
                         [conversion_path(directory / 'article.docling.md', mode).name
                          for mode in CONVERSIONS])

    def test_the_round_trip_is_exported_with_the_graphs(self):
        self.start('extract')
        self.edit([{'finding_id': 'f1', 'review': 'verified'}])
        self.start('annotate')
        schema = yaml.safe_load(self.client.get(self.url + '/download?variant=schema').data)
        self.assertEqual(schema['graphs'][0]['rosetta'],
                         'Increased woody debris causes increased soil nitrogen.')
        full = yaml.safe_load(self.client.get(self.url + '/download').data)
        self.assertEqual(full['annotations'][0]['rosetta']['statements'][0][0]['text'],
                         'Increased woody debris')

    def _annotation_without_a_round_trip(self, snapshot):
        """An annotation as it was stored before the round trip existed."""
        self.start('extract')
        self.edit([{'finding_id': 'f1', 'review': 'verified'}])
        self.start('annotate')
        store = self.app.extensions['review_store']
        saved = store.read(self.state['id'])
        saved['camo']['snapshot'] = str(snapshot)
        result = saved['findings'][0]['annotation']['result']
        result.pop('rosetta')
        result['camo_record'] = {
            'nodes': [{'id': 'node_0', 'entity_term': 'ecoskos:woody_debris'},
                      {'id': 'node_1', 'entity_term': 'soil nitrogen'}],
            'edges': [{'subject': 'node_0', 'object': 'node_1', 'predicate': 'causes'}]}
        result['grounding']['selected_terms'] = [
            {'id': 'ecoskos:woody_debris', 'label': 'woody debris'}]
        store.save(saved)
        return store

    def test_an_older_annotation_gets_its_round_trip_on_read(self):
        """Rendered on read, so nothing has to be re-annotated to see it."""
        snapshot = self.minimal_snapshot('backfill')
        self._annotation_without_a_round_trip(snapshot)
        rosetta = self.client.get(self.url).json['findings'][0]['annotation']['result']['rosetta']
        self.assertIn('woody debris', rosetta['sentence'])
        self.assertIn('soil nitrogen', rosetta['sentence'])
        self.assertEqual([(s['text'], s['curie']) for st in rosetta['statements']
                          for s in st if s['curie']],
                         [('woody debris', 'ecoskos:woody_debris')])

    def test_the_backfill_reaches_the_downloads_too(self):
        snapshot = self.minimal_snapshot('backfill-download')
        self._annotation_without_a_round_trip(snapshot)
        schema = yaml.safe_load(self.client.get(self.url + '/download?variant=schema').data)
        self.assertIn('woody debris', schema['graphs'][0]['rosetta'])
        full = yaml.safe_load(self.client.get(self.url + '/download').data)
        self.assertIn('woody debris', full['annotations'][0]['rosetta']['sentence'])

    def test_the_backfill_never_writes_to_the_stored_document(self):
        """Reading must not rewrite a document a job may be part way through."""
        snapshot = self.minimal_snapshot('backfill-readonly')
        store = self._annotation_without_a_round_trip(snapshot)
        self.client.get(self.url)
        stored = store.read(self.state['id'])
        self.assertNotIn('rosetta', stored['findings'][0]['annotation']['result'])

    def test_a_document_whose_snapshot_is_gone_still_reads(self):
        self._annotation_without_a_round_trip(Path(self.temp.name) / 'not-a-snapshot')
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('rosetta', response.json['findings'][0]['annotation']['result'])

    def test_a_graph_with_no_edges_gets_no_round_trip(self):
        """Nothing to state is not the same as a rendering that failed."""
        state = {'camo': {'snapshot': str(self.minimal_snapshot('backfill-empty'))},
                 'findings': [{'annotation': {'result': {'camo_record': {'nodes': [], 'edges': []}}}}]}
        backfill_rosetta(state)
        self.assertNotIn('rosetta', state['findings'][0]['annotation']['result'])

    def test_the_source_document_reaches_the_state_and_the_downloads(self):
        self.assertEqual(self.state['source_document']['record']['doi'], '10.1111/test.0001')
        self.start('extract')
        self.edit([{'finding_id': 'f1', 'review': 'verified'}])
        self.start('annotate')
        for variant in ('', '?variant=schema'):
            exported = yaml.safe_load(self.client.get(self.url + '/download' + variant).data)
            self.assertEqual(exported['source_document']['title'], 'A test paper')
            self.assertEqual(exported['source_document']['study_design'], 'randomized_experiment')
        full = yaml.safe_load(self.client.get(self.url + '/download').data)
        self.assertEqual(full['source_document_provenance']['title']['status'], 'corrected')
        self.assertEqual(full['source_document_lookup']['crossref']['matched_on'], 'doi')

    def test_bad_upload_and_stale_review(self):
        # The Flask app's own CSRF token and localhost check went with it; in
        # Loom, Django's CSRF middleware and login guard these requests.
        self.assertEqual(self.client.post('/api/documents', headers=self.headers,
            data={'pdf': (io.BytesIO(b'not a pdf'), 'bad.pdf')}).status_code, 400)
        self.assertEqual(self.client.patch(self.url, headers=self.headers,
            json={'version': -1}).status_code, 409)
        self.assertEqual(self.client.get('/api/documents/../../web_models.yaml').status_code, 404)

    def test_vocab_reads_tsv_and_skos_and_flags_invented_ids(self):
        snapshot = Path(self.temp.name) / 'vocabulary'
        (snapshot / 'vocab').mkdir(parents=True)
        (snapshot / 'docs/ecoskos').mkdir(parents=True)
        (snapshot / 'vocab/ecoskos_terms.tsv').write_text(
            'id\tlabel\tdefinition\tstatus\tsynonyms\n'
            'ecoskos:0000001\tresource availability\tAccessible resources\tproposed\tresource supply\n', encoding='utf-8')
        (snapshot / 'docs/ecoskos/ecoskos.ttl').write_text(
            '@prefix skos: <http://www.w3.org/2004/02/skos/core#> .\n'
            '<https://w3id.org/ecoskos/0000002> a skos:Concept; skos:prefLabel "Plant cover"; skos:definition "Ground covered by plants" .', encoding='utf-8')
        vocab = Vocabulary(snapshot)
        self.assertIn('resource supply', vocab.prompt())
        self.assertIn('Plant cover', vocab.prompt())
        self.assertEqual(vocab.unknown_ids({'a': 'ecoskos:0000001', 'b': 'ecoskos:9999999'}), ['ecoskos:9999999'])

    def test_annotation_adapter_passes_reviewed_text_and_vocabulary(self):
        snapshot = Path(self.temp.name) / 'adapter'
        (snapshot / 'vocab').mkdir(parents=True)
        (snapshot / 'docs/ecoskos').mkdir(parents=True)
        schema = {'id': 'https://example.org/camo', 'name': 'test', 'version': 'test',
                  'classes': {'CausalNode': {'attributes': {}}, 'CausalEdge': {'attributes': {}},
                              'CausalGraph': {'attributes': {}}}}
        (snapshot / 'causalmosaic.yaml').write_text(yaml.safe_dump(schema), encoding='utf-8')
        (snapshot / 'vocab/ecoskos_terms.tsv').write_text(
            'id\tlabel\tdefinition\tstatus\tsynonyms\n'
            'ecoskos:0000001\tresource availability\tAccessible resources\tproposed\tresource supply\n', encoding='utf-8')
        (snapshot / 'docs/ecoskos/ecoskos.ttl').write_text('', encoding='utf-8')
        captured = {}

        class Caller:
            def call(self, step, system, user, schema, identifier):
                captured.update(system=system, user=user)
                return {'fit': 'none', 'no_fit_reason': 'Test fixture', 'camo_record': {}, 'residue': []}, {}

        grounded = {'version': GROUNDING_VERSION, 'status': 'complete', 'warnings': [], 'concepts': [],
                    'selected_terms': [{'id': 'ecoskos:0000001', 'label': 'resource availability',
                                        'synonyms': ['resource supply']}]}
        with patch('apps.interstitial.engine.web_pipeline.make_caller', return_value=Caller()), \
             patch('apps.interstitial.engine.web_pipeline.Grounder.ground', return_value=grounded):
            annotate = Pipeline().prepare_annotation(snapshot,
                {'camo': {'snapshot': str(snapshot)}, 'citation': 'Synthetic source'}, {})
            result = annotate({'finding_id': 'f1', 'sentence': 'The reviewed finding.', 'kind': 'causal',
                               'source_span': {'text': 'The original quote.', 'section': 'results'},
                               'depends_on': ['Removed condition']})
        self.assertIn('resource supply', captured['system'])
        self.assertIn('ecoskos:0000001', captured['system'])
        self.assertIn('The reviewed finding.', captured['user'])
        self.assertNotIn('Removed condition', captured['user'])
        self.assertEqual(result['sentence'], 'The reviewed finding.')

    def test_held_concepts_do_not_leak_identifiers_into_the_fit_prompt(self):
        """A refused record must not reach the fitting model.

        A held decision used to arrive complete with its target_id, and with the
        model's own reason and the retrieval warnings naming the record, so the
        fit reused the identifier and check_identifiers failed the whole
        annotation instead of letting it fall back to free text.
        """
        snapshot = self.minimal_snapshot('leak')
        captured = {}

        class Caller:
            def call(self, step, system, user, schema, identifier):
                captured.update(system=system)
                return {'fit': 'none', 'no_fit_reason': 'Test fixture', 'camo_record': {}, 'residue': []}, {}

        grounded = {'version': GROUNDING_VERSION, 'status': 'needs_review', 'selected_terms': [],
                    'warnings': ['Unresolved concept: bloodroot',
                                 'No active TS4NFDI detail record for http://purl.obolibrary.org/obo/PATO_0000063'],
                    'concepts': [{'concept': {'label': 'bloodroot', 'kind': 'taxon'},
                                  'decision': {'action': 'hold', 'target_id': 'NCBITaxon:3472', 'broader': '',
                                               'definition': '', 'synonyms': [],
                                               'reason': 'NCBITaxon:3472 is the exact scientific name match'},
                                  'problems': ['Suggested synonym not present in extracted labels']}]}
        with patch('apps.interstitial.engine.web_pipeline.make_caller', return_value=Caller()), \
             patch('apps.interstitial.engine.web_pipeline.Grounder.ground', return_value=grounded):
            annotate = Pipeline().prepare_annotation(snapshot,
                {'camo': {'snapshot': str(snapshot)}, 'citation': 'Synthetic source'}, {})
            annotate({'finding_id': 'f1', 'sentence': 'Bloodroot cover increased.', 'kind': 'causal',
                      'source_span': {'text': 'Bloodroot cover increased.', 'section': 'results'}})
        self.assertNotIn('NCBITaxon:3472', captured['system'])
        self.assertNotIn('PATO_0000063', captured['system'])
        self.assertIn('hold', captured['system'])

    def test_latest_schema_inherited_attributes_reach_prompt_and_checks(self):
        schema = {'name': 'inheritance-test', 'classes': {
            'CausalGraph': {}, 'CausalEdge': {},
            'CausalNode': {'attributes': {'applied_to': {'range': 'AppliedToEntity'}}},
            'EntityReference': {'attributes': {'entity_term': {'range': 'string', 'required': True}}},
            'AppliedToEntity': {'is_a': 'EntityReference', 'attributes': {'role': {'range': 'string'}}}}}
        path = Path(self.temp.name) / 'inherited.yaml'
        path.write_text(yaml.safe_dump(schema), encoding='utf-8')
        digest = camo_digest.build_digest(path)
        self.assertIn('entity_term: string [required, free text]', digest)
        camo = support.CamoSchema(path)
        self.assertTrue(camo.slot('AppliedToEntity', 'entity_term')['required'])
        observations = camo.walk({'nodes': [{'applied_to': {'entity_term': 'plant'}}]})
        self.assertFalse([p for o in observations for p in o.problems])


if __name__ == '__main__':
    unittest.main()


# A paper shaped like the ones this tool converts: every heading flattened to
# `##` by docling's PDF pipeline, results subsections that map to nothing of
# their own, and a table header row the layout model mislabelled as a heading.
ARTICLE = """## Concurrent Management of an Exotic Species

## Abstract

Densities of Sanguinaria canadensis suppressed Alliaria petiolata.

## Introduction

Garlic mustard invades forest edges across eastern North America.

## Methods

## Study Site

The site was a degraded woodlot of 31,916 square metres.

## Results

Initial density of S. canadensis determined the suppression of A. petiolata.

## Effects of Cover Materials on Soil Properties

Soil nitrogen rose under woody debris in every replicate block.

## Discussion

Planting intermediate densities is a good strategy for managing invasions.

## Initial Density in 1997 of S. canadensis (Ramets/m 2 )

Within each row, data followed by the same letter are not significantly different.

## Acknowledgments

I thank Keith Winterhalder and anonymous reviewers.

## LITERATURE CITED

- Anand, M., and R. E. Desrochers. 2004. Quantification of restoration success.
"""


# The same paper as a conversion that recovered heading levels gives it: the
# methods and results subsections sit a level below their parents.
NESTED = (ARTICLE
          .replace("## Study Site", "### Study Site")
          .replace("## Effects of Cover Materials on Soil Properties",
                   "### Effects of Cover Materials on Soil Properties")
          .replace("## Initial Density in 1997 of S. canadensis (Ramets/m 2 )",
                   "#### Initial Density in 1997 of S. canadensis (Ramets/m 2 )"))


class SectionChoiceTests(unittest.TestCase):
    def setUp(self):
        self.sections = split_sections(ARTICLE)
        self.overview = section_overview(self.sections)

    def by_heading(self, heading):
        return next(entry for entry in self.overview if entry['heading'] == heading)

    def test_overview_lists_every_heading_with_its_camo_section(self):
        self.assertEqual([entry['heading'] for entry in self.overview],
                         [heading for heading, _ in self.sections])
        self.assertEqual(self.by_heading('Results')['section'], 'results')
        self.assertEqual(self.by_heading('Study Site')['section'], 'methods')
        self.assertEqual(self.by_heading('Acknowledgments')['section'], None)
        self.assertEqual(self.by_heading('Abstract')['words'], 7)

    def test_a_subsection_is_marked_as_inheriting_its_section(self):
        """The reviewer has to be told which labels position supplied."""
        subsection = self.by_heading('Effects of Cover Materials on Soil Properties')
        self.assertEqual(subsection['section'], 'results')
        self.assertTrue(subsection['inherited'])
        self.assertFalse(self.by_heading('Results')['inherited'])

    def test_back_matter_and_references_start_deselected(self):
        chosen = [entry['heading'] for entry in self.overview if entry['include']]
        self.assertNotIn('Acknowledgments', chosen)
        self.assertNotIn('LITERATURE CITED', chosen)
        self.assertIn('Concurrent Management of an Exotic Species', chosen)
        self.assertIn('Results', chosen)
        self.assertEqual([entry['role'] for entry in self.overview if not entry['include']],
                         ['back_matter', 'references'])

    def test_a_mislabelled_table_heading_is_visible_rather_than_hidden(self):
        """docling calls this table header row a section; so must the choice.

        The JSON conversion carries the same mislabel, so the only fix
        available is letting a reviewer see the phantom section and uncheck it.
        """
        phantom = self.by_heading('Initial Density in 1997 of S. canadensis (Ramets/m 2 )')
        self.assertEqual(phantom['role'], 'body')
        self.assertTrue(phantom['include'])
        self.assertEqual(phantom['section'], 'discussion')
        text = build_article_text(self.sections, True,
                                 [entry['index'] for entry in self.overview
                                  if entry['index'] != phantom['index']])
        self.assertNotIn('same letter are not significantly different', text)

    def test_chosen_sections_are_the_only_ones_rendered(self):
        include = [self.by_heading(heading)['index'] for heading in ('Results', 'Discussion')]
        text = build_article_text(self.sections, True, include)
        self.assertIn('[SECTION: results | heading: Results]', text)
        self.assertIn('Planting intermediate densities', text)
        self.assertNotIn('degraded woodlot', text)
        self.assertNotIn('Anand', text)
        self.assertNotIn('[SECTION: title]', text)

    def test_a_kept_subsection_still_inherits_a_dropped_parent(self):
        """Dropping "Results" must not turn its subsections into unmapped text."""
        subsection = self.by_heading('Effects of Cover Materials on Soil Properties')
        text = build_article_text(self.sections, True, [subsection['index']])
        self.assertIn('[SECTION: results | heading: Effects of Cover Materials on Soil '
                      'Properties | inherited]', text)

    def test_no_selection_renders_the_whole_article_as_before(self):
        self.assertEqual(build_article_text(self.sections, False),
                         build_article_text(self.sections, False, None))
        whole = build_article_text(self.sections, False)
        self.assertIn('[SECTION: title]', whole)
        self.assertIn('I thank Keith Winterhalder', whole)
        self.assertNotIn('Anand', whole)  # references were already dropped

    def test_a_reference_list_is_sent_only_when_it_is_chosen(self):
        references = self.by_heading('LITERATURE CITED')['index']
        self.assertIn('Anand', build_article_text(self.sections, True, [references]))
        self.assertNotIn('Anand', build_article_text(self.sections, False, [references]))


class SourceDocumentTests(unittest.TestCase):
    """Reading a paper's own bibliographic and study metadata."""

    ARTICLE = (
        "## A Study of Bloodroot" + chr(10) * 2 +
        "S. D. Murphy. Published online 10.1111/j.1526-100X.2005.00075.x" + chr(10) * 2 +
        "## Methods" + chr(10) * 2 +
        "Forty plots. doi:10.1111/j.1526-100X.2005.00075.x in the page footer." + chr(10) * 2 +
        "## LITERATURE CITED" + chr(10) * 2 +
        "- Someone. 2001. A cited paper. 10.9999/cited.one" + chr(10) +
        "- Another. 2002. Another. 10.9999/cited.two" + chr(10))

    WORK = {"DOI": "10.1111/j.1526-100X.2005.00075.x",
            "title": ["Concurrent Management of an  Exotic Species"],
            "container-title": ["Restoration Ecology"],
            "author": [{"given": "Stephen D.", "family": "Murphy"}],
            "issued": {"date-parts": [[2005, 12]]}}

    def sections(self):
        return split_sections(self.ARTICLE)

    def test_the_doi_is_the_one_the_article_repeats(self):
        """A reference list is full of other papers' DOIs."""
        self.assertEqual(web_source.find_doi(self.ARTICLE, self.sections()),
                         '10.1111/j.1526-100X.2005.00075.x')

    def test_a_cited_doi_is_not_taken_for_the_articles_own(self):
        self.assertNotIn('cited', web_source.find_doi(self.ARTICLE, self.sections()) or '')
        # with the reference list excluded there is nothing else to find
        body = web_source.article_body(self.ARTICLE, self.sections())
        self.assertNotIn('cited.one', body)

    def test_no_doi_at_all_is_reported_rather_than_guessed(self):
        plain = "## A paper" + chr(10) * 2 + "No identifier here." + chr(10)
        self.assertIsNone(web_source.find_doi(plain, split_sections(plain)))

    def test_the_title_falls_back_past_front_matter(self):
        """document_title is strict; a Crossref search needs something."""
        leading = "<!-- image -->" + chr(10) * 2 + self.ARTICLE
        sections = split_sections(leading)
        self.assertEqual(sections[0][0], 'Front matter')
        self.assertIsNone(document_title(sections))
        self.assertEqual(web_source.printed_title(sections), 'A Study of Bloodroot')

    def test_crossref_is_mapped_onto_the_camo_slots(self):
        record = web_source.from_crossref(self.WORK)
        self.assertEqual(record, {
            'doi': '10.1111/j.1526-100x.2005.00075.x',
            'title': 'Concurrent Management of an Exotic Species',  # whitespace collapsed
            'authors': ['Stephen D. Murphy'], 'year': 2005,
            'journal': 'Restoration Ecology'})

    def test_crossref_wins_but_the_article_is_kept_beside_it(self):
        article = {'doi': '10.1111/j.1526-100X.2005.00075.x', 'title': 'A Study of Bloodroot',
                   'study_country': 'Canada'}
        record, provenance, _ = web_source.reconcile(
            article, web_source.from_crossref(self.WORK), 'doi')
        self.assertEqual(record['title'], 'Concurrent Management of an Exotic Species')
        self.assertEqual(provenance['title'],
                         {'source': 'crossref', 'status': 'corrected',
                          'article_said': 'A Study of Bloodroot'})
        self.assertEqual(provenance['doi']['status'], 'agreed')
        self.assertEqual(provenance['authors'], {'source': 'crossref'})
        # a study field has nowhere else to come from, so it is left alone
        self.assertEqual(record['study_country'], 'Canada')
        self.assertEqual(provenance['study_country'], {'source': 'article'})
        self.assertEqual(record['document_id'], record['doi'])

    def test_titles_agree_on_their_words_not_their_punctuation(self):
        self.assertTrue(web_source.agrees('title', 'Woody debris, and soil',
                                          'Woody Debris and Soil'))
        self.assertFalse(web_source.agrees('title', 'Woody debris and soil',
                                           'Fire regimes of the boreal forest'))
        self.assertTrue(web_source.agrees('authors', ['S. Murphy'], ['Stephen D. Murphy']))
        self.assertTrue(web_source.agrees('doi', '10.1/A.', '10.1/a'))

    def test_a_study_design_outside_the_enum_is_dropped(self):
        kept = web_source.study_fields(
            {'study_design': 'randomized_experiment', 'study_country': 'Canada',
             'is_sampling_effort_reported': True, 'sample_size_value': 40},
            {'randomized_experiment'})
        self.assertEqual(sorted(kept), ['is_sampling_effort_reported', 'sample_size_value',
                                        'study_country', 'study_design'])
        dropped = web_source.study_fields(
            {'study_design': 'vibes', 'is_sampling_effort_reported': 'maybe'},
            {'randomized_experiment'})
        self.assertEqual(dropped, {})

    def test_a_reported_absence_of_sampling_effort_survives(self):
        """False is informative; it must not be dropped as an empty value."""
        kept = web_source.study_fields({'is_sampling_effort_reported': False}, set())
        self.assertEqual(kept, {'is_sampling_effort_reported': False})

    def test_the_citation_line_reads_as_a_citation(self):
        self.assertEqual(
            web_source.citation({'authors': ['Stephen D. Murphy'], 'year': 2005,
                                 'title': 'A Study', 'journal': 'Restoration Ecology'}),
            'Stephen D. Murphy. (2005). A Study. Restoration Ecology')
        self.assertIn('et al.', web_source.citation(
            {'authors': ['A One', 'B Two'], 'title': 'A Study'}))
        self.assertIsNone(web_source.citation({}))

    def test_a_doi_resolving_to_another_title_is_called_out(self):
        """A DOI picked out of the body may be one the article cites."""
        other = dict(self.WORK, title=['Fire regimes of the boreal forest'])
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(web_source, 'Crossref', _FakeCrossref(other)):
                out = web_source.bibliographic(directory, self.ARTICLE, self.sections())
        self.assertTrue(any('different title' in warning for warning in out['warnings']))

    def test_crossref_being_unreachable_is_a_warning_not_a_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(web_source, 'Crossref', _FakeCrossref(None, fail=True)):
                out = web_source.bibliographic(directory, self.ARTICLE, self.sections())
        self.assertEqual(out['record']['doi'], '10.1111/j.1526-100X.2005.00075.x')
        self.assertEqual(out['provenance']['doi'], {'source': 'article'})
        self.assertTrue(any('failed' in warning for warning in out['warnings']))

    def test_the_study_pass_is_sent_the_front_matter_and_methods_only(self):
        sections = self.sections()
        text = web_source.study_text(sections, section_depths(self.ARTICLE))
        self.assertIn('A Study of Bloodroot', text)
        self.assertIn('Forty plots', text)
        self.assertNotIn('cited.one', text)


def _FakeCrossref(work, fail=False):
    """A Crossref client that answers from memory, so the tests make no requests."""

    class Fake:
        def __init__(self, directory):
            self.http = type('Log', (), {'log': []})()

        def by_doi(self, doi):
            if fail:
                raise web_source.LookupError('offline')
            return work

        def by_title(self, title, year=None):
            if fail:
                raise web_source.LookupError('offline')
            return (work, 1.0) if work else (None, 0.0)

    return Fake


class RosettaRoundTripTests(unittest.TestCase):
    """The fitted graph said back in CAMO's own words."""

    SCHEMA = paths.default_cache_dir() / 'camo' / 'causalmosaic.yaml'
    RECORD = {
        'nodes': [
            {'id': 'n0', 'entity_term': 'ecoskos:woody_debris',
             'state_or_change_qualifier': 'increased'},
            {'id': 'n1', 'entity_term': 'ENVO:00001998',
             'measured_attribute': 'nitrogen concentration',
             'state_or_change_qualifier': 'increased'}],
        'edges': [{'subject': 'n0', 'object': 'n1', 'predicate': 'causes',
                   'context_dependence': {'geographic_scope': 'northern Alberta'}}]}
    LABELS = {'ecoskos:woody_debris': 'woody debris', 'ENVO:00001998': 'soil'}

    def setUp(self):
        if not self.SCHEMA.is_file():
            self.skipTest('no CAMO checkout; start the app once to fetch it')
        self.camo = support.CamoSchema(self.SCHEMA)

    def test_identifiers_render_as_their_labels(self):
        rendering = support.render_rosetta(self.RECORD, self.camo, self.LABELS)
        self.assertEqual(rendering.sentence,
                         'Increased woody debris causes increased soil nitrogen '
                         'concentration, in northern Alberta.')
        self.assertEqual(rendering.flags, [])

    def test_a_segment_carries_the_identifier_it_was_rendered_from(self):
        """What lets a reader check the grounding behind a word."""
        rendering = support.render_rosetta(self.RECORD, self.camo, self.LABELS)
        marked = [(segment.text, segment.curie)
                  for statement in rendering.segments for segment in statement
                  if segment.curie]
        self.assertEqual(marked, [('woody debris', 'ecoskos:woody_debris'),
                                  ('soil', 'ENVO:00001998')])

    def test_a_marked_segment_holds_only_the_terms_own_words(self):
        """No stray space or full stop inside a segment a display will mark up."""
        for labels in (self.LABELS, {'ENVO:00001998': 'soil'}):
            rendering = support.render_rosetta(self.RECORD, self.camo, labels)
            for statement in rendering.segments:
                for segment in statement:
                    if segment.curie:
                        self.assertEqual(segment.text, segment.text.strip())
                        self.assertFalse(segment.text.endswith('.'), segment.text)
                # concatenating the segments must give back the sentence
                self.assertIn(''.join(s.text for s in statement), rendering.sentence)

    def test_without_labels_an_identifier_is_dropped_and_flagged(self):
        """The command line has no lookups, so it must behave as it always did."""
        rendering = support.render_rosetta(self.RECORD, self.camo)
        self.assertNotIn('woody debris', rendering.sentence)
        self.assertIn('unresolved_curie:entity_term=ecoskos:woody_debris', rendering.flags)
        self.assertEqual([s.curie for st in rendering.segments for s in st if s.curie], [])

    def test_an_unknown_identifier_is_still_flagged_when_others_resolve(self):
        rendering = support.render_rosetta(self.RECORD, self.camo,
                                           {'ecoskos:woody_debris': 'woody debris'})
        self.assertIn('woody debris', rendering.sentence)
        self.assertIn('unresolved_curie:entity_term=ENVO:00001998', rendering.flags)

    def test_labels_come_from_this_fits_own_lookups_first(self):
        """A retrieved record outranks the local vocabulary for the same id."""

        class FakeVocab:
            terms = {'ecoskos:woody_debris': {'label': 'coarse woody debris'}}

        labels = rosetta_labels({'selected_terms': []}, FakeVocab())
        self.assertEqual(labels['ecoskos:woody_debris'], 'coarse woody debris')
        labels = rosetta_labels(
            {'selected_terms': [{'id': 'ecoskos:woody_debris', 'label': 'woody debris',
                                 'iri': 'https://w3id.org/ecoskos/woody_debris'}]}, FakeVocab())
        self.assertEqual(labels['ecoskos:woody_debris'], 'woody debris')
        # an IRI reaches the same label, because a record may carry either
        self.assertEqual(labels['https://w3id.org/ecoskos/woody_debris'], 'woody debris')


class TitlePositionTests(unittest.TestCase):
    """The title is not always the first section the split returns."""

    PLAIN = ("## A Paper About Bloodroot" + chr(10) * 2 +
             "## Abstract" + chr(10) * 2 + "Densities suppressed it." + chr(10))
    LEADING_IMAGE = "<!-- image -->" + chr(10) * 2 + PLAIN

    def test_an_image_above_the_title_does_not_hide_it(self):
        """docling 2.151 puts an image placeholder before the title.

        That gives the split a synthetic "Front matter" section in front of the
        title, and reading index 0 would find the placeholder, conclude the
        document has no title, and leave the citation as "Uploaded article".
        """
        sections = split_sections(self.LEADING_IMAGE)
        self.assertEqual([heading for heading, _ in sections],
                         ['Front matter', 'A Paper About Bloodroot', 'Abstract'])
        self.assertEqual(title_index(sections), 1)
        self.assertEqual(document_title(sections), 'A Paper About Bloodroot')
        self.assertEqual(document_title(split_sections(self.PLAIN)),
                         'A Paper About Bloodroot')

    def test_the_title_is_rendered_once_wherever_it_sits(self):
        for name, markdown in (('plain', self.PLAIN), ('leading image', self.LEADING_IMAGE)):
            with self.subTest(name):
                sections = split_sections(markdown)
                text = build_article_text(sections, False, None, section_depths(markdown))
                self.assertEqual(text.count('[SECTION: title]'), 1)
                # and not a second time as an ordinary section
                self.assertNotIn('heading: A Paper About Bloodroot', text)
                roles = [entry['role'] for entry in section_overview(sections)]
                self.assertEqual(roles.count('title'), 1)

    def test_a_title_heading_with_a_body_is_not_a_title(self):
        """Murphy 2005 runs author and affiliation under its title heading."""
        with_body = self.PLAIN.replace("## A Paper About Bloodroot" + chr(10),
                                       "## A Paper About Bloodroot" + chr(10) * 2 + "T. Murphy" + chr(10))
        self.assertIsNone(document_title(split_sections(with_body)))


class FontPostPassTests(unittest.TestCase):
    """The font pass against a real PDF. Reads type metadata; converts nothing."""

    PAPER = ROOT / 'testpapers' / 'stover2017.pdf'

    def rank(self, headings):
        from types import SimpleNamespace

        from docling_core.types.doc.document import SectionHeaderItem
        items = [SectionHeaderItem(self_ref=f'#/texts/{i}', orig=h, text=h, level=1)
                 for i, h in enumerate(headings)]
        ranked = relevel_headings(SimpleNamespace(texts=items), self.PAPER)
        return ranked, {item.text: item.level for item in items}

    def setUp(self):
        if not self.PAPER.is_file():
            self.skipTest(f'{self.PAPER.name} is not in the checkout')

    def test_a_subsection_is_ranked_below_its_section(self):
        """Stover 2017 sets its subsection at body size, so only the face says.

        9.0pt AdvPSMER-M against 9.0pt body text and 9.5pt AdvPS-CGSB sections:
        ranking on size alone would miss it.
        """
        ranked, level = self.rank(['Abstract', 'Introduction', 'Methods',
                                   'Experimental design and treatments', 'Results',
                                   'Discussion', 'Acknowledgements', 'References'])
        self.assertEqual(ranked, 8)
        self.assertGreater(level['Experimental design and treatments'], level['Methods'])
        self.assertEqual({level[h] for h in ('Methods', 'Results', 'Discussion')}, {1})

    def test_an_unreadable_heading_is_not_promoted_above_the_rest(self):
        """A heading the PDF has no matching line for keeps docling's level 1.

        Left alone it would outrank every heading that was measured, so it takes
        the commonest level instead and reads as an ordinary section.
        """
        ranked, level = self.rank(['Methods', 'Experimental design and treatments',
                                   'Results', 'Discussion',
                                   'A heading that is nowhere in this PDF'])
        self.assertEqual(ranked, 4)
        self.assertEqual(level['A heading that is nowhere in this PDF'], level['Methods'])

    def test_one_readable_style_is_left_alone_rather_than_invented(self):
        ranked, level = self.rank(['Methods', 'Results', 'Discussion'])
        self.assertEqual(ranked, 0)
        self.assertEqual(set(level.values()), {1})


class HeadingLevelTests(unittest.TestCase):
    """What real heading depths change about resolving sections."""

    def setUp(self):
        self.sections = split_sections(NESTED)
        self.depths = section_depths(NESTED)
        self.keys = resolve_sections(self.sections, self.depths)
        self.headings = [heading for heading, _ in self.sections]

    def key(self, heading):
        return self.keys[self.headings.index(heading)]

    def test_depths_follow_the_hashes(self):
        self.assertEqual(section_depths(NESTED)[self.headings.index('Study Site')], 3)
        self.assertEqual(section_depths(ARTICLE), [2] * len(self.sections))
        self.assertEqual(len(self.depths), len(self.sections))

    def test_a_subsection_inherits_from_the_heading_that_encloses_it(self):
        self.assertEqual(self.key('Study Site'), 'methods')
        self.assertEqual(self.key('Effects of Cover Materials on Soil Properties'), 'results')
        self.assertEqual(self.key('Initial Density in 1997 of S. canadensis (Ramets/m 2 )'),
                         'discussion')

    def test_back_matter_still_inherits_nothing(self):
        self.assertIsNone(self.key('Acknowledgments'))
        self.assertIsNone(self.key('LITERATURE CITED'))

    def test_a_sibling_does_not_inherit_once_levels_are_real(self):
        """Flat markup has to guess from position; real levels must not.

        A heading at the same level as "Results" is the next section, not part
        of it, so only a genuinely deeper heading inherits.
        """
        sibling = NESTED.replace("### Effects of Cover Materials on Soil Properties",
                                 "## Effects of Cover Materials on Soil Properties")
        sections = split_sections(sibling)
        keys = resolve_sections(sections, section_depths(sibling))
        index = [h for h, _ in sections].index('Effects of Cover Materials on Soil Properties')
        self.assertIsNone(keys[index])
        # The flat reading of the same paper still carries it, as it must.
        self.assertEqual(resolve_sections(self.sections)[index], 'results')

    def test_uniform_depths_fall_back_to_the_positional_rule(self):
        """All-equal depths are no depths: they must not disable inheritance."""
        flat = split_sections(ARTICLE)
        self.assertEqual(resolve_sections(flat, section_depths(ARTICLE)),
                         resolve_sections(flat))

    def test_front_matter_does_not_shift_every_depth(self):
        """A section with no heading line of its own must still get a depth.

        docling 2.151 puts an image placeholder above the title, so the split
        gains a synthetic "Front matter" entry with no hashes to count. Counting
        hashes separately left the depths one short and silently shifted every
        section onto its neighbour's level.
        """
        leading = "<!-- image -->" + chr(10) * 2 + NESTED
        sections = split_sections(leading)
        depths = section_depths(leading)
        self.assertEqual(len(sections), len(depths))
        self.assertEqual(sections[0][0], 'Front matter')
        self.assertEqual(depths[0], min(depths))  # above everything, not below
        headings = [heading for heading, _ in sections]
        self.assertEqual(depths[headings.index('Study Site')], 3)
        self.assertEqual(resolve_sections(sections, depths)[headings.index('Study Site')],
                         'methods')

    def test_skipped_levels_still_nest(self):
        """docling's stage emits 2, 3, 5 with nothing at 4; the gap means nothing."""
        holed = (NESTED.replace("### Study Site", "##### Study Site")
                       .replace("### Effects of Cover Materials on Soil Properties",
                                "##### Effects of Cover Materials on Soil Properties"))
        sections = split_sections(holed)
        keys = resolve_sections(sections, section_depths(holed))
        headings = [heading for heading, _ in sections]
        self.assertEqual(keys[headings.index('Study Site')], 'methods')
        self.assertEqual(keys[headings.index('Effects of Cover Materials on Soil Properties')],
                         'results')

    def test_the_overview_carries_the_depth_for_indenting(self):
        overview = section_overview(self.sections, self.depths)
        depth = {entry['heading']: entry['depth'] for entry in overview}
        self.assertEqual(depth['Results'], 2)
        self.assertEqual(depth['Study Site'], 3)
        self.assertEqual(depth['Initial Density in 1997 of S. canadensis (Ramets/m 2 )'], 4)
        self.assertTrue(all(entry['depth'] == 1
                            for entry in section_overview(self.sections)))
