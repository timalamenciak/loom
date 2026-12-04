# Troubleshooting

## Both workflows

### The timer is not counting

It counts only while the tab is visible and you are active, and not while
paused. Select **Resume** to start it again.

## Manual WARP annotation

### The paper says "Preparing the paper's text…"

Loom converts each PDF once, in the background, before anyone can annotate
it. The page reloads by itself. If it stays there for more than a few
minutes, tell a project admin: the conversion may have failed.

### "Use this passage" does not appear

Select text in the left column (the paper's text), not in the PDF. Select at
least a few characters within the text.

### A form will not save

The problems are listed at the top of the form and beside the fields. Common
causes:

- a required field is empty;
- a value is not one the release allows (choose from the list);
- a term has no prefix: choose a lookup result, or write `TODO:label`;
- a statement has no passage: tick one under **Passages**;
- a reference names something deleted: choose it again.

Nothing is stored until a save succeeds.

### Mark complete is greyed out

The statement does not pass its check. Fix what the check lists under the
status line and select **Save and check** again.

### Term lookup finds nothing

Try a shorter or broader word, or the scientific name. Online sources need
the server to reach the internet; if they cannot be reached, only WARP's own
register is searched. Use a `TODO:label` placeholder and carry on.

### WARP's sentence leaves something out

**Not in WARP's sentence** names the fields the rendering does not use. A
statement without a **scope** is not rendered as a claim at all: set the
scope.

### WARP's checks say "out of date"

You changed something since they ran. Select **Run WARP's checks again**.

### The download is refused

**Download StatementSet** is offered only when exactly what would be written
passes WARP's checks. The page lists every reason; fix them, or download only
what is finished.

## Interstitial sentences

### "This document has no PDF"

The workflow reads the PDF. Ask a project admin to attach one.

### Convert PDF is greyed out

Choose a **Predicate group** first. After sentences have been generated, the
paper's conversion is fixed and cannot be redone.

### A step never finishes

Each step runs in the background and the page checks on it every few
seconds; a long paper can take several minutes. If the message has not
changed for a long time, reload the page. If it still says a job is running,
tell a project admin: the background worker may have stopped.

### "This document changed in another tab"

The paper was changed somewhere else, usually in a second tab. Reload the
page before editing.

### A step failed

The page shows the error. Run the step again; a model call that timed out
usually succeeds the second time. For an annotation, **Annotate verified
statements** retries the ones that failed.

### The quotation "was not found in the converted PDF"

The model's quotation does not match the paper's text exactly. Find the
passage in the PDF and check the sentence against it before verifying, or
ignore the sentence if the paper does not say it.

### Accept annotation is greyed out

Only a valid, current annotation can be accepted. Read the problems in the
panel: correct the scope or the record, or annotate again if the annotation
is stale or failed.

### A model is listed as "(no longer configured)"

A site admin removed that model. Choose another one from the list.

### The predicate group is wrong

The group is fixed once sentences are generated. Select **Start again** under
the predicate group to start the paper again from its PDF and choose another;
see [Starting again](interstitial.md#starting-again).

### Submit for review is refused

Loom lists the reasons:

- **"Generate and review sentences first."** There are no sentences yet.
- **"Sentence f3 is not verified or ignored."** Verify or ignore it.
- **"Sentence f3 has no accepted, current annotation."** Annotate it if
  needed, then accept its annotation. If it was rejected, annotate it again or
  ignore the sentence.
- **"A job is still running."** Wait for it to finish.
