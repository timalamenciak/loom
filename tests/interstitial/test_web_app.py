import copy
import io
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.interstitial.engine import source_lookup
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
from apps.interstitial.engine.pipeline import (
    CONVERSIONS,
    DEFAULT_CONVERSION,
    conversion_cache,
)
from tests.interstitial import warp_fixtures
from tests.interstitial.harness import ROOT, create_app


def fake_section(index, heading, section, role, words=40, include=None, depth=1):
    return dict(index=index, heading=heading, section=section, inherited=False, role=role,
                characters=words * 6, words=words, depth=depth,
                include=role in ('title', 'body') if include is None else include)


FAKE_SOURCE = {
    'version': source_lookup.VERSION,
    'record': {'doi': '10.1111/test.0001', 'document_id': '10.1111/test.0001',
               'title': 'A test paper', 'authors': ['A. Tester'], 'year': 2005,
               'journal': 'Journal of Tests'},
    'provenance': {'doi': {'source': 'crossref', 'status': 'agreed'},
                   'title': {'source': 'crossref', 'status': 'corrected',
                             'article_said': 'A tset paper'},
                   'authors': {'source': 'crossref'}, 'year': {'source': 'crossref'},
                   'journal': {'source': 'crossref'}},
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


class FakePipeline(warp_fixtures.FakeWebPipeline):
    """The fixture WARP pipeline, recording what each job was asked to do."""

    def __init__(self):
        super().__init__()
        self.includes = []
        self.conversions = []
        self.extract_conversions = []
        self.converted = 0

    def convert(self, directory, progress, conversion=DEFAULT_CONVERSION):
        result = super().convert(directory, progress, conversion)
        self.converted += 1
        self.conversions.append(conversion)
        return {**result, 'citation': 'Test paper', 'sections': copy.deepcopy(FAKE_SECTIONS),
                'source_document': copy.deepcopy(FAKE_SOURCE)}

    def extract_warp(self, directory, profile, progress, include=None, conversion='flat', **kwargs):
        self.includes.append(include)
        self.extract_conversions.append(conversion)
        result = super().extract_warp(directory, profile, progress, include, conversion, **kwargs)
        chosen = None if include is None else set(include)
        result['extraction']['sections_synthesized'] = [
            dict(index=entry['index'], heading=entry['heading'], section=entry['section'])
            for entry in FAKE_SECTIONS if chosen is None or entry['index'] in chosen]
        return result


class WebTests(unittest.TestCase):
    """Section choice and conversion, through the review service, on a WARP paper."""

    @classmethod
    def setUpClass(cls):
        from apps.interstitial.engine import warp_pipeline
        from apps.warp.core import warp_snapshot
        try:
            cls.warp = warp_pipeline.WarpPipeline(warp_snapshot.load())
        except warp_snapshot.SnapshotError as exc:
            raise unittest.SkipTest(f'WARP snapshot unavailable ({exc}); '
                                    'run `python manage.py warp acquire`')

    def make_app(self):
        # The fixture parser, not spaCy: loading a real language model inside
        # the job costs more than the five seconds `wait` allows. The real
        # parser is tested in test_corpus_parse.py.
        return create_app(data_dir=Path(self.temp.name), pipeline=self.fake, warp=self.warp,
                          parser_factory=warp_fixtures.FixtureParser, caller_factory=no_caller)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.fake = FakePipeline()
        self.app = self.make_app()
        self.client = self.app.test_client()
        page = self.client.get('/').get_data(as_text=True)
        self.headers = {'X-CSRF-Token': re.search('name="csrf-token" content="([^"]+)"', page)[1]}
        response = self.client.post('/api/documents', headers=self.headers,
            data={'pdf': (io.BytesIO(b'%PDF-1.4\nfixture'), 'paper.pdf')})
        self.assertEqual(response.status_code, 201)
        self.state = response.json
        self.url = '/api/documents/' + self.state['id']
        # A WARP paper is converted once its predicate group is chosen, so the
        # section list is ready before a test reaches the steps that need it.
        self.wait()
        self.edit([], predicate_group='causal')
        self.start('convert')

    def tearDown(self):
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

    def edit(self, edits, **extra):
        response = self.client.patch(self.url, headers=self.headers,
            json={'version': self.state['version'], 'findings': edits, **extra})
        self.assertEqual(response.status_code, 200, response.json)
        self.state = response.json

    def test_persistence_and_restart_recovery(self):
        self.start('extract')
        self.edit([{'finding_id': 'f2', 'review': 'ignored'}])
        store = self.app.extensions['review_store']
        self.state['busy'] = True
        store.save(self.state)
        other = self.make_app()
        try:
            saved = other.test_client().get(self.url).json
            self.assertFalse(saved['busy'])
            self.assertIn('interrupted', saved['error'])
            self.assertEqual(saved['findings'][1]['review'], 'ignored')
        finally:
            other.extensions['review_executor'].shutdown()

    def test_upload_converts_and_defaults_the_section_choice(self):
        self.assertEqual(self.fake.converted, 1)
        self.assertEqual(self.state['citation'], source_lookup.citation(FAKE_SOURCE['record']))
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
        self.assertEqual([entry['section'] for entry in recorded], [None, 'results', 'discussion'])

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

    def test_bad_upload_and_stale_review(self):
        # The Flask app's own CSRF token and localhost check went with it; in
        # Loom, Django's CSRF middleware and login guard these requests.
        self.assertEqual(self.client.post('/api/documents', headers=self.headers,
            data={'pdf': (io.BytesIO(b'not a pdf'), 'bad.pdf')}).status_code, 400)
        self.assertEqual(self.client.patch(self.url, headers=self.headers,
            json={'version': -1}).status_code, 409)
        self.assertEqual(self.client.get('/api/documents/../../web_models.yaml').status_code, 404)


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

    def test_overview_lists_every_heading_with_its_section(self):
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
    """Reading a paper's own bibliographic metadata."""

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
        self.assertEqual(source_lookup.find_doi(self.ARTICLE, self.sections()),
                         '10.1111/j.1526-100X.2005.00075.x')

    def test_a_cited_doi_is_not_taken_for_the_articles_own(self):
        self.assertNotIn('cited', source_lookup.find_doi(self.ARTICLE, self.sections()) or '')
        # with the reference list excluded there is nothing else to find
        body = source_lookup.article_body(self.ARTICLE, self.sections())
        self.assertNotIn('cited.one', body)

    def test_no_doi_at_all_is_reported_rather_than_guessed(self):
        plain = "## A paper" + chr(10) * 2 + "No identifier here." + chr(10)
        self.assertIsNone(source_lookup.find_doi(plain, split_sections(plain)))

    def test_the_title_falls_back_past_front_matter(self):
        """document_title is strict; a Crossref search needs something."""
        leading = "<!-- image -->" + chr(10) * 2 + self.ARTICLE
        sections = split_sections(leading)
        self.assertEqual(sections[0][0], 'Front matter')
        self.assertIsNone(document_title(sections))
        self.assertEqual(source_lookup.printed_title(sections), 'A Study of Bloodroot')

    def test_crossref_is_mapped_onto_the_source_record(self):
        record = source_lookup.from_crossref(self.WORK)
        self.assertEqual(record, {
            'doi': '10.1111/j.1526-100x.2005.00075.x',
            'title': 'Concurrent Management of an Exotic Species',  # whitespace collapsed
            'authors': ['Stephen D. Murphy'], 'year': 2005,
            'journal': 'Restoration Ecology'})

    def test_crossref_wins_but_the_article_is_kept_beside_it(self):
        article = {'doi': '10.1111/j.1526-100X.2005.00075.x', 'title': 'A Study of Bloodroot',
                   'study_country': 'Canada'}
        record, provenance, _ = source_lookup.reconcile(
            article, source_lookup.from_crossref(self.WORK), 'doi')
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
        self.assertTrue(source_lookup.agrees('title', 'Woody debris, and soil',
                                          'Woody Debris and Soil'))
        self.assertFalse(source_lookup.agrees('title', 'Woody debris and soil',
                                           'Fire regimes of the boreal forest'))
        self.assertTrue(source_lookup.agrees('authors', ['S. Murphy'], ['Stephen D. Murphy']))
        self.assertTrue(source_lookup.agrees('doi', '10.1/A.', '10.1/a'))

    def test_the_citation_line_reads_as_a_citation(self):
        self.assertEqual(
            source_lookup.citation({'authors': ['Stephen D. Murphy'], 'year': 2005,
                                 'title': 'A Study', 'journal': 'Restoration Ecology'}),
            'Stephen D. Murphy. (2005). A Study. Restoration Ecology')
        self.assertIn('et al.', source_lookup.citation(
            {'authors': ['A One', 'B Two'], 'title': 'A Study'}))
        self.assertIsNone(source_lookup.citation({}))

    def test_a_doi_resolving_to_another_title_is_called_out(self):
        """A DOI picked out of the body may be one the article cites."""
        other = dict(self.WORK, title=['Fire regimes of the boreal forest'])
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(source_lookup, 'Crossref', _FakeCrossref(other)):
                out = source_lookup.bibliographic(directory, self.ARTICLE, self.sections())
        self.assertTrue(any('different title' in warning for warning in out['warnings']))

    def test_crossref_being_unreachable_is_a_warning_not_a_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(source_lookup, 'Crossref', _FakeCrossref(None, fail=True)):
                out = source_lookup.bibliographic(directory, self.ARTICLE, self.sections())
        self.assertEqual(out['record']['doi'], '10.1111/j.1526-100X.2005.00075.x')
        self.assertEqual(out['provenance']['doi'], {'source': 'article'})
        self.assertTrue(any('failed' in warning for warning in out['warnings']))


def _FakeCrossref(work, fail=False):
    """A Crossref client that answers from memory, so the tests make no requests."""

    class Fake:
        def __init__(self, directory):
            self.http = type('Log', (), {'log': []})()

        def by_doi(self, doi):
            if fail:
                raise source_lookup.LookupError('offline')
            return work

        def by_title(self, title, year=None):
            if fail:
                raise source_lookup.LookupError('offline')
            return (work, 1.0) if work else (None, 0.0)

    return Fake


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
        # The `interstitial` extra: the worker's image has them, CI does not.
        from importlib.util import find_spec
        for module in ('docling_core', 'fitz'):
            if find_spec(module) is None:
                self.skipTest(f'{module} is not installed (pip install -e ".[interstitial]")')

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
