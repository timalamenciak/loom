import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from apps.interstitial.engine.vocab_sources import LookupError
from apps.interstitial.engine.web_grounding import (
    VERSION,
    Grounder,
    check_identifiers,
    patterned_slots,
)

CONCEPT = dict(label='canopy cover', definition='Area covered by plants', synonyms=[],
               kind='quality', slot='measured_attribute', parent_query='area', evidence_text='canopy cover')
TERM = dict(id='PATO:1', iri='http://purl.obolibrary.org/obo/PATO_1', label='canopy cover',
            definition='Area covered by plants', synonyms=[], obsolete=False, provider='ts4nfdi')
SEARCH = dict(candidates=[TERM], errors=[], searched=[{'provider': 'ts4nfdi'}])


class Caller:
    def __init__(self, concept=None, target='PATO:1', duplicate=False, synonyms=None):
        self.calls = []
        self.concept = concept or CONCEPT
        self.target = target
        self.duplicate = duplicate
        self.synonyms = synonyms or []

    def call(self, step, system, user, schema, label):
        self.calls.append((step, system, json.loads(user)))
        if step == 'vocab_concepts':
            return {'concepts': [self.concept]}, {'output_tokens': 10}
        decision = dict(action='match', target_id=self.target, broader='', definition='Area covered by plants',
                        synonyms=self.synonyms, reason='Definition matches')
        row = {'item_id': '0', 'decision': decision}
        return {'decisions': [row, row] if self.duplicate else [row]}, {'output_tokens': 10}


class GroundingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def grounder(self, caller, classes=None):
        raw = {'prefixes': {'PATO': 'http://purl.obolibrary.org/obo/PATO_'}}
        if classes is not None:
            raw['classes'] = classes
        return Grounder(self.directory, caller, {'model': 'test'},
            SimpleNamespace(raw=raw), SimpleNamespace(terms={}), 'schema digest')

    def test_retrieved_terms_reconciliation_and_model_cache(self):
        caller = Caller()
        grounder = self.grounder(caller)
        with patch.object(grounder.gateway, 'search', return_value=SEARCH):
            result = grounder.ground({'finding_id': 'f1', 'sentence': 'Treatment increased canopy cover.'})
            again = grounder.ground({'finding_id': 'f1', 'sentence': 'Treatment increased canopy cover.'})
        self.assertEqual(result['version'], VERSION)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['selected_terms'], [TERM])
        self.assertEqual(len(caller.calls), 2)
        self.assertEqual(again, result)
        self.assertEqual(caller.calls[1][2]['items'][0]['search'], SEARCH)

    def test_invented_reconciliation_id_is_held(self):
        grounder = self.grounder(Caller(target='PATO:invented'))
        with patch.object(grounder.gateway, 'search', return_value=SEARCH):
            result = grounder.ground({'finding_id': 'f1', 'sentence': 'canopy cover'})
        self.assertEqual(result['selected_terms'], [])
        self.assertEqual(result['status'], 'needs_review')

    def test_removed_concepts_are_not_queried(self):
        grounder = self.grounder(Caller())
        with patch.object(grounder.gateway, 'search') as search:
            result = grounder.ground({'finding_id': 'f1', 'sentence': 'The reviewer removed the claim.'})
        search.assert_not_called()
        self.assertEqual(result['selected_terms'], [])

    def test_duplicate_reconciliation_items_rejected(self):
        grounder = self.grounder(Caller(duplicate=True))
        with patch.object(grounder.gateway, 'search', return_value=SEARCH):
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                grounder.ground({'finding_id': 'f1', 'sentence': 'canopy cover'})

    def test_partial_lookup_never_becomes_complete(self):
        grounder = self.grounder(Caller())
        partial = {**SEARCH, 'errors': ['Backend timed out']}
        with patch.object(grounder.gateway, 'search', return_value=partial):
            result = grounder.ground({'finding_id': 'f1', 'sentence': 'canopy cover'})
        self.assertEqual(result['status'], 'needs_review')
        self.assertIn('Backend timed out', result['warnings'])

    def test_missing_definition_and_obsolete_terms_are_held(self):
        for change in ({'definition': ''}, {'obsolete': True}):
            with self.subTest(change=change):
                grounder = self.grounder(Caller())
                search = {**SEARCH, 'candidates': [{**TERM, **change}]}
                with patch.object(grounder.gateway, 'search', return_value=search):
                    result = grounder.ground({'finding_id': 'f1', 'sentence': 'canopy cover'})
                self.assertEqual(result['selected_terms'], [])

    def test_identifier_guard_accepts_only_selected_identifiers_and_iris(self):
        grounding = {'selected_terms': [TERM]}
        record = {'nodes': [{'id': 'local:1', 'entity_term': TERM['iri'], 'measured_attribute': 'PATO:1'}]}
        self.assertFalse(check_identifiers(record, grounding))
        record['nodes'][0]['entity_term'] = 'ENVO:invented'
        self.assertEqual(len(check_identifiers(record, grounding)), 1)

    def test_gateway_parses_reified_synonyms_and_verifies_detail_iri(self):
        gateway = self.grounder(Caller()).gateway
        raw = dict(iri=TERM['iri'], label='canopy cover', descriptions=['Area covered by plants'],
                   synonyms=[{'value': 'vegetation cover'}], obsolete=False, ontology='pato', source_name='ebi')
        envelope = {'collection': [raw], 'responseConfig': {'databases': [{'statusCode': 200}]}}
        with patch.object(gateway.http, 'get', return_value=envelope) as fetch:
            result = gateway.search(CONCEPT)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(result['candidates'][0]['id'], 'PATO:1')
        self.assertIn('vegetation cover', result['candidates'][0]['synonyms'])
        self.assertIn('/artefacts/pato/resources/classes/', fetch.call_args.args[0])
        other = copy.deepcopy(envelope)
        other['collection'][0]['iri'] = 'http://example.org/wrong'
        with patch.object(gateway.http, 'get', side_effect=[envelope, other]):
            result = gateway.search(CONCEPT)
        self.assertFalse(result['candidates'])
        self.assertTrue(result['errors'])

    def test_match_may_echo_the_retrieved_records_own_synonyms(self):
        """Echoing a matched record's documented names must not force a hold.

        A match never writes synonyms into EcoSKOS, so the echo is harmless. The
        guard used to allow it only for EcoSKOS reuse, which stranded good
        external matches and left every such annotation needing review.
        """
        term = {**TERM, 'synonyms': ['vegetation cover']}
        search = {**SEARCH, 'candidates': [term]}
        grounder = self.grounder(Caller(synonyms=['vegetation cover']))
        with patch.object(grounder.gateway, 'search', return_value=search):
            result = grounder.ground({'finding_id': 'f1', 'sentence': 'Treatment increased canopy cover.'})
        self.assertEqual(result['selected_terms'], [term])
        self.assertEqual(result['status'], 'complete')

    # -- slots that only accept certain vocabularies ----------------------- #

    UNIT_CLASSES = {
        'Dose': {'attributes': {'unit': {'pattern': r'^(unit|UO):\S+$'},
                                'unit_text': {'range': 'string'}}},
        'ParameterOption': {'attributes': {'unit': {'pattern': r'^(unit|UO):\S+$'},
                                           'id': {'pattern': r'^camo_param:\S+$'}}},
        'CausalEdge': {'attributes': {'id': {'range': 'string'},
                                      'annotator': {'pattern': '^orcid:.+$'}}},
        'CausalNode': {'attributes': {'annotator': {'range': 'string'}}},
    }
    UNIT_CONCEPT = dict(label='number per square metre', definition='Areal density unit.',
                        synonyms=[], kind='other', slot='dose.unit',
                        parent_query='areal density unit', evidence_text='ramets/m2')

    def unit_search(self, identifier):
        term = dict(TERM, id=identifier, iri='http://vocab.nerc.ac.uk/collection/P06/current/UPMS/',
                    label='Number per square metre', definition='Count of items per square metre.')
        return dict(SEARCH, candidates=[term]), term

    def test_patterned_slots_skips_names_that_are_free_elsewhere(self):
        patterns = patterned_slots({'classes': self.UNIT_CLASSES})
        self.assertEqual(patterns, {'unit': [r'^(unit|UO):\S+$']})

    def test_term_the_slot_cannot_accept_is_held(self):
        """A correct concept match is still useless if the slot refuses the form.

        NERC's "Number per square metre" is exactly the right concept for
        ramets/m2, but dose.unit takes QUDT or UO only, so selecting it put an
        identifier into the record that LinkML then rejected.
        """
        search, _ = self.unit_search('http://vocab.nerc.ac.uk/collection/P06/current/UPMS/')
        grounder = self.grounder(Caller(concept=self.UNIT_CONCEPT,
                                        target=search['candidates'][0]['id']), self.UNIT_CLASSES)
        with patch.object(grounder.gateway, 'search', return_value=search):
            result = grounder.ground({'finding_id': 'f1', 'sentence': 'Densities of 7 ramets/m2 suppressed it.'})
        self.assertEqual(result['selected_terms'], [])
        self.assertEqual(result['concepts'][0]['decision']['action'], 'hold')
        self.assertIn('dose.unit accepts', '; '.join(result['concepts'][0]['problems']))

    def test_term_the_slot_accepts_still_passes(self):
        search, term = self.unit_search('UO:0000080')
        grounder = self.grounder(Caller(concept=self.UNIT_CONCEPT, target='UO:0000080'),
                                 self.UNIT_CLASSES)
        with patch.object(grounder.gateway, 'search', return_value=search):
            result = grounder.ground({'finding_id': 'f1', 'sentence': 'Densities of 7 ramets/m2 suppressed it.'})
        self.assertEqual(result['selected_terms'], [term])
        self.assertEqual(result['status'], 'complete')

    def test_an_unconstrained_slot_is_left_alone(self):
        search, term = self.unit_search('http://vocab.nerc.ac.uk/collection/P06/current/UPMS/')
        concept = dict(self.UNIT_CONCEPT, slot='measured_attribute')
        grounder = self.grounder(Caller(concept=concept, target=term['id']), self.UNIT_CLASSES)
        with patch.object(grounder.gateway, 'search', return_value=search):
            result = grounder.ground({'finding_id': 'f1', 'sentence': 'Densities of 7 ramets/m2 suppressed it.'})
        self.assertEqual(result['selected_terms'], [term])

    def test_composite_label_is_held_even_with_a_matching_record(self):
        """A composite label is held in the grounding path, not just the guard.

        This used to be covered only by accident: the shared fixture label was
        itself a composite, so three tests passed or failed for reasons that had
        nothing to do with what they were checking.
        """
        concept = {**CONCEPT, 'label': 'plant cover', 'evidence_text': 'plant cover'}
        grounder = self.grounder(Caller(concept=concept))
        with patch.object(grounder.gateway, 'search', return_value=SEARCH):
            result = grounder.ground({'finding_id': 'f1', 'sentence': 'Treatment increased plant cover.'})
        self.assertEqual(result['selected_terms'], [])
        self.assertEqual(result['concepts'][0]['decision']['action'], 'hold')
        self.assertIn('applied_to.entity_term', '; '.join(result['concepts'][0]['problems']))

    def test_match_inventing_an_unrelated_synonym_keeps_the_match_and_drops_it(self):
        """An external match's synonyms are inert, so an invented one is cleared.

        SYNONYM_ACTIONS excludes match: only new, reuse, synonym and merge write
        names into EcoSKOS. Holding the row instead was costing correct ontology
        matches, so the field is emptied and the match stands. Invention still
        holds a reuse, which test_pipeline_vocab covers.
        """
        term = {**TERM, 'synonyms': ['vegetation cover']}
        search = {**SEARCH, 'candidates': [term]}
        grounder = self.grounder(Caller(synonyms=['soil pH']))
        with patch.object(grounder.gateway, 'search', return_value=search):
            result = grounder.ground({'finding_id': 'f1', 'sentence': 'Treatment increased canopy cover.'})
        self.assertEqual(result['selected_terms'], [term])
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['concepts'][0]['decision']['synonyms'], [])

    def test_empty_gateway_payload_is_reported_as_no_records(self):
        gateway = self.grounder(Caller()).gateway
        with patch.object(gateway.http, 'get', return_value=[]):
            with self.assertRaisesRegex(LookupError, 'no records'):
                gateway.get('https://example.org/detail')

    def test_gateway_rejects_partial_or_malformed_payload(self):
        gateway = self.grounder(Caller()).gateway
        for payload in (None, {'collection': []}, {'collection': [], 'responseConfig': {
                'databases': [{'statusCode': 200}, {'statusCode': 503}]}}):
            with self.subTest(payload=payload), patch.object(gateway.http, 'get', return_value=payload):
                with self.assertRaises(LookupError):
                    gateway.get('https://example.org/search')


if __name__ == '__main__':
    unittest.main()
