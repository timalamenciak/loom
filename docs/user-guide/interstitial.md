# The interstitial sentences workflow

In this workflow a model does the first draft and you check it. A model reads
the sections of the paper you choose and writes short sentences, each stating
one finding with the quotation it comes from. You verify each sentence. A
model then fits each verified sentence to a WARP statement, and you accept each
statement once it says what the paper says.

The models only propose. Nothing is exported that you have not verified and
accepted, and a reviewer reviews your work after you submit.

Your project's owner chooses the workflow for the whole project. In **My queue**
the **Workflow** column says *Interstitial sentences*, and **Open** takes you
straight to the paper's page. The first time you open it, Loom sets up the
paper with the project's default predicate group and models, and your
assignment moves to **In progress**.

!!! note "The paper needs a PDF"
    This workflow reads the PDF. If Loom says the document has no PDF, ask a
    project admin to attach one.

## The page

The green bar stays at the top of the page as you scroll and has the path back
to **My queue** and the project, **Open PDF in window** (to view the article
PDF in a separate side-by-side window without leaving your tab), your
**Annotation time** with **Pause timer**, and **Submit for review**.
Below it, the page works down in six numbered steps. Beside the paper's name,
**Saving…** and **Saved** show that your edits are kept: Loom saves them
shortly after you stop typing, so there is no save button. When a step runs,
a message under the paper's name says what is happening. The buttons are
disabled until it finishes. You can leave the page while a step runs and come
back later.

## 1. Set predicate group

Choose the kind of finding to extract under **Predicate group**. The project's
default is chosen for you. The group decides which findings the model looks
for and the kind of WARP statement each sentence becomes (see
[Find the claims](finding-claims.md) for what each group records).

!!! warning "The group is fixed once sentences are generated"
    Check it before step 3. To change it after that, see
    [Starting again](#starting-again).

## 2. Convert PDF

Loom has usually converted the paper's PDF already. Choose the **Heading
levels** method, then select **Convert PDF** (or **Convert again** to try
another method). **Convert PDF** is available once a predicate group is
chosen.

| Heading levels | How it finds headings |
|---|---|
| Docling hierarchy, then font post-pass | The default: docling's hierarchy, corrected by type size and face |
| Docling heading hierarchy (bookmarks, numbering, style) | docling alone |
| Font post-pass (type size and face) | Type size and face alone |
| Flat — one level (docling default) | Every heading on one level; a section's kind comes from its position |

Sections are chosen by heading in the next step, so check the section list it
produces. If headings are missing or nested wrongly, convert again with
another method. Once sentences are generated, the method and the sections
can only change by [starting again](#starting-again).

### Source document

After conversion, **Source document** lists what Loom knows about the paper:
title, authors, year, journal, DOI, and study details the article states
(design, country, region, coordinates, period, sample size). Each value says
where it came from:

- **Crossref**: from the article's published record;
- **Crossref (differs)**: Crossref and the article disagree; the article's
  own reading is shown beside it;
- **from the article**: read from the paper itself.

The heading says whether Crossref recognised the article. Read the values
from the article: they become part of every statement's source.

## 3. Select sections and generate sentences

The section list shows each heading of the converted paper, indented under
the section it belongs to, with the kind of section it maps to (results,
discussion, methods …) and its length in words. The counts above the list
show how much you have chosen.

1. Tick the sections the model should read. Three shortcuts help:
    - **Reset to default**: the title and body, not references or back
      matter;
    - **Findings only**: the title, results, discussion and conclusions;
    - **Select all**.

    Include methods when your project records what was done or what it cost.
2. Choose the **Sentence generation model** (the project's default is
   chosen).
3. Select **Generate sentences**.

Only the ticked sections are sent to the model. Generating can take several
minutes on a long paper.

### Study design

Generating sentences also reads the paper's **methods** sections (even if
you did not tick them) and fills the **Study design** panel above the cards: a one-line
summary and a list of facts about how the study was done (the kind of study,
each treatment and its levels, the comparator, replication, timing, site,
the responses measured and the analysis), each with the passage it was read
from.

1. Check each fact against its quotation. Fix the wording in its box, or
   untick **Use this fact** for one that is wrong or not stated in the paper.
2. Select **Verify study design**. Any later change makes it pending again.

Only a verified study design is used, and it is used by every annotation of
the paper: it is where the annotation takes the kind of study for its
evidence line, and what a results sentence leaves implicit (a treatment
level's unit, the control, when the measurement was taken, the place). It
never adds a claim the sentence does not make. Verifying it, or changing it
once verified, makes existing annotations **stale**, so verify it before you
annotate. **Read the methods** reads them again (for a paper generated before
this panel existed, or after a failure); the record it replaces stays in the
paper's history.

## 4. Verify or modify sentences

Each sentence appears as a card: its number and kind of finding, its review
status, the sentence in an editable box, and below it the quotation from the
paper it came from, with the section.

For each sentence:

1. Read it against its quotation, and against the paper when in doubt. A good
   sentence makes one statement of the chosen group (one subject, one
   relationship, one object), stands on its own, keeps the authors' hedging
   ("may", "suggests"), and claims no more than the quotation does.
2. Fix the wording in the box if it needs it. Editing a verified sentence
   makes it **pending** again.
3. Select **Verify** when the sentence is right, or **Ignore** when it does
   not state a finding of the chosen group. **Reset** undoes either choice.

If the card warns that the quotation is an approximate match, or was not
found in the converted PDF, check the original before verifying.

Under the sentence, **Reads as** shows the model's reading of it as one
statement: subject, relationship, object. A card also warns when the sentence
seems to hold more than one statement: a subject or object that names several
things, or reasoning such as "indicated that" or "because", which usually
joins an observation to the inference drawn from it. These are prompts to
check, not changes. Both disappear once you edit the sentence, since they
describe the model's wording.

### Splitting a sentence

When a sentence holds several statements, split it. **Split…** on any card
opens one box per new sentence, starting from the current wording: edit each
to state one statement, add or remove boxes, then **Confirm split**. The new
sentences take the card's number plus a letter (F7A, F7B …), keep its
quotation, and are verified on their own. The original card is kept, marked
**split**, and can no longer be verified or edited.

When a sentence lists several values of a condition, for example "at densities
of 7, 9, 11, 15 and 20 ramets/m2", a card warns and its button reads
**Split into 5**, with one sentence per value already written. A WARP
statement holds one value, so split it when the paper reports a result at
each value. If the paper reports a single result pooled across the values,
keep the sentence and say so in it. Fix the wording of each part ("densities
of 7 ramets/m2" may read better as "a density of 7 ramets/m2") before you
confirm. Ranges ("between 7 and 20 ramets/m2"), figure numbers and statistics
are not treated as lists.

**Prompt used to generate these sentences**, above the cards, shows exactly
what the model was asked: the prompt version, the model, the sections sent,
the system prompt with the output format it was held to, and the user prompt.
The article text itself is not repeated; it is identified by its length and
SHA-256. The panel is read-only: prompts are versioned with Loom, and every
run records the one it used.

### Advice you may see

Two kinds of model advice can appear on a card. Both are optional, and
neither verifies, ignores or rewrites anything:

- **Semantic alignments** highlight which words of the quotation became which
  words of the sentence, and what was done to them (copied, explained,
  inferred). Use them to spot a sentence that infers more than the passage
  says. **Accept alignments** or **Reject** records your view.
- **Judgement**: if your project uses a judge model, a second model reads
  each sentence against its passage and lists its concerns, with the
  quotation each rests on. It may suggest a rewording; to use it, edit the
  sentence yourself. **Accept judgement** records that you have read it;
  **Set aside** that you disagree. A note warns when the judge was the same
  model that wrote the sentence.

Above the cards, **Propose alignments again** and **Judge again** (with the
**Judge model**, or **No judge**) rerun the advice for every sentence.

## 5. Annotate verified statements

Choose the **WARP annotation model** and select **Annotate verified
statements**. The model fits each verified sentence to a statement of the
group, looks up terms for its nodes, and WARP checks the statement and writes
it back as a plain-language sentence. Only verified sentences are annotated.
After you edit a sentence or change the model, annotating again redoes only
the annotations that are missing, failed or out of date.

Each verified sentence then has a **WARP annotation** panel with a status:

| Status | What to do |
|---|---|
| **draft** | Valid. Read it and accept it, or correct it |
| **needs terminology review** | Valid, but a term was not found; check the nodes, then accept it or correct it |
| **invalid** | WARP's checks refuse it; read the problems listed, then correct it or annotate again |
| **stale** | The sentence or the model changed since it was made; annotate again |
| **failed** | The model call failed; annotate again |
| **not annotated** / **not yet validated** | Annotate the verified sentences |
| **accepted** | Done |

In the panel, for each statement:

- the statement's group, predicate and **scope**, and WARP's sentence for it
  (the *readback*). **Read the readback against your sentence.** It is the
  best test of whether the structure says what the paper says. **Not
  rendered** names anything WARP's sentence leaves out;
- the attribution (the paper's authors, or the work they cite) and where it
  is reported;
- any evidence lines, which the model judged and you should confirm;
- the nodes, with each node template and the terms filling it (hover a term
  for its definition and source), and any term that could not be resolved;
- any problems WARP's checks found, and anything the structure could not
  hold (*Not represented in structure*).

To correct it:

- **Scope**: choose the right scope from the list. A statement without a
  scope is not rendered as a claim. The scopes are particular things in this
  study (*assertional*), some instances of a kind (*contingent*), what
  typically holds (*prototypical*), all instances (*universal*), or
  *unclear*.
- **Edit the structured record** opens the full record as JSON for anything
  else. Change it with care, then select **Validate and save edit**; Loom
  refuses an edit WARP does not allow.

Then select **Accept annotation** when it says what the paper says.
Accepting is possible only for a valid, current annotation, and correcting an
accepted one returns it to draft. **Reject** records that it is wrong;
**Clear review** undoes either choice. A verified sentence whose annotation
is not accepted blocks submission, so after rejecting, annotate it again, or
**Ignore** the sentence if WARP cannot record its finding.

### The assembled paper

**Paper (assembled StatementSet)** puts the accepted statements together as
one WARP statement set and runs WARP's checks over it: whether it is valid,
its errors and warnings, what was excluded and why, and the propositions WARP
derives. If it says it is out of date, select **Rebuild paper**.

## 6. Download results

You do not need to download anything to submit. The downloads are for
checking your work, or for when your project asks for files:

- **Download WARP statement set**: the accepted, valid statements;
- **Download review bundle**: everything, including drafts and review
  details;
- **Download parallel corpus**: the paper's text, passages and sentences, for
  research on extraction.

## Starting again

The predicate group, the heading method and the sections are fixed once
sentences are generated. To change one, select **Start again** (under the
predicate group) and confirm. Loom starts the paper again from its PDF with
the project's defaults, and you generate, verify and annotate the sentences
again.

The earlier sentences and annotations no longer count for your assignment,
but they are not deleted: they stay in the project's records, and the audit
log links the old paper to the new one. **Start again** is there only while
you can edit the paper, and not while a step is running.

## Submit for review

Select **Submit for review** in the top bar. Unlike the manual workflow,
submission is refused until the paper is finished:

- every sentence is either verified or ignored;
- every verified sentence has an **accepted** annotation that is still
  current and valid;
- no step is still running.

If something is missing, Loom says what, sentence by sentence. Once submitted,
the page is read-only until a reviewer returns it; see
[After submission](after-submission.md).

## Time on task

Your time on this page is counted as in the manual workflow: only while the
tab is visible and you are active. **Pause timer** stops it while you are
away.

For how the workflow works inside Loom, see the technical
[interstitial overview](../interstitial/README.md).
