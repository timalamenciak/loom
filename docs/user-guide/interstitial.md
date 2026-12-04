# Interstitial sentences

Some assignments use the **interstitial sentences** workflow: a model reads the
sections of the paper you choose and writes short sentences, each stating one
finding with the quotation it comes from; you verify each sentence; a model
fits each verified sentence to a WARP statement; and you accept each
statement. The models only propose: nothing is exported that you have not
accepted, and a reviewer reviews your work at submission.

Your project admin chooses the workflow for each assignment. **Open** in **My
queue** takes you straight to the paper's page.

## The steps

1. **Paper and predicate group.** The project's default group is chosen; you
   can choose another before sentences are generated. The group is fixed once
   generation starts.
2. **Convert PDF.** Loom converts the paper (most papers are converted on
   upload). Check the **Source document** box and the **Heading levels**:
   sections are chosen by heading, so fix a heading docling misread before
   going on.
3. **Generate sentences.** Tick the sections to read, choose the **Sentence
   generation model**, and select **Generate sentences**.
4. **Verify.** For each sentence, read it against its quotation and the
   paper. Edit the wording if needed, then **Verify** it, or **Ignore** a
   sentence that does not state a finding of the group. If the project uses a
   judge model, its judgement is shown beside each sentence.
5. **Annotate verified statements.** Choose the **WARP annotation model** and
   select **Annotate verified statements**. Each verified sentence is fitted to
   a statement of the group, its terms grounded, and the statement checked and
   rendered back into words by WARP. Read the rendering against your sentence,
   correct the scope or the record if needed, and **Accept annotation** when
   it says what the paper says.
6. **Submit for review.** **Download WARP statement set** gives the accepted
   statements; **Download review bundle** also includes drafts and review
   details.

Your time on this page is counted the same way as in the manual workflow:
only while the tab is visible and you are active. **Pause timer** stops it.

The workflow's design, prompts and research tools are described in
`docs/interstitial/README.md`.
