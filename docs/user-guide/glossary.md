# Glossary

**Accept** (interstitial): to confirm that a model-fitted WARP statement says
what its sentence and the paper say. Only accepted statements are exported.

**Annotation**: everything one annotator records about one paper: nodes,
statements and supporting records. In the interstitial workflow, also the WARP
statement a model fits to one sentence.

**Check**: Loom's check of one statement against WARP when you save it
(required fields, allowed values, identifiers, references).

**Freshness** (interstitial): whether an annotation still matches its sentence,
model and WARP release. A stale annotation must be redone.

**Gold**: the final status a reviewer gives a statement they accept.

**Handle**: a short name for something in your annotation: `node:h1` for a
node, `@s1` for a statement.

**Judge**: an optional second model that reads each sentence against its
passage, and each annotation against its sentence, and gives advice. It never
decides anything.

**Node**: a thing a statement is about (an organism, process, action or
variable), usually defined from a node template with terms.

**Node template**: a pattern from WARP for defining a node from terms, such as
"a population of a taxon".

**Owner**: the project admin who created a project; only they change its
settings.

**Passage**: the text of the paper a statement or node comes from.

**Predicate group**: the kind of claim a statement makes (causal,
interaction, recommendation, tolerance, cost, implementation, criteria ...).

**Readback**: WARP's plain-language sentence for an interstitial annotation;
the same as a *rendering*.

**Rendering**: WARP's plain-language sentence for a statement.

**Scope**: whether a claim is about this study, a typical case or a general
rule.

**Semantic alignment**: a model's account, checked by code, of which words of a
quotation became which words of a sentence, and how.

**Sentence** (interstitial): a short, standalone statement of one finding,
written by a model from a quotation of the paper. Also called a *finding*.

**Statement**: one claim: a subject, a predicate and an object, with the
group's qualifiers and the passages it comes from.

**StatementSet**: the file Loom exports: WARP's format for a set of statements
with everything they use.

**Supporting record**: a record a statement refers to that is not a node: an
agent, site, strategy, criteria set or study result.

**`TODO:` placeholder**: `TODO:` and a label, written where no term fits yet.

**Verify** (interstitial): to confirm that a model-written sentence states a
finding of the paper correctly. Only verified sentences are annotated.

**WARP**: the schema Loom annotates with, the EcoWeaver profile of SEPIO for
ecological evidence. Each project uses one WARP release.

**WARP's checks**: WARP's own scripts run over the whole annotation, which
also write each statement's rendering.

**Workflow**: how a project's documents are annotated: *Manual WARP
annotation* or *Interstitial sentences*. One per project.
