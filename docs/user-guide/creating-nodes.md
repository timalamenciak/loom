# Make nodes

A node is a thing a statement is about: an organism, a process, a
management action, an environmental variable. Statements name nodes as their
subject or object, so make the nodes first (you can also make them while
filling a statement, then return to it).

## Make a node

1. Select the passage that names the thing and choose **Use this passage**.
2. Select **+ New node** in the **Nodes** list.
3. Under **Definition from a node template**, choose the template that fits
   (for example a population of a taxon, or a measured property of an
   environment). The template's description says what it is for.
4. Fill each of the template's terms. Type in **Look up a term…** to search:
   WARP's own register first, then online vocabularies (OLS, Wikidata, ELMO)
   when Loom can reach them. Choose a result to fill the field. Results that
   do not fit the template are shown but cannot be chosen.
5. Leave **name** blank to have it made from the template's pattern, or write
   your own.
6. Check the passage under **Passages**, and select **Save and check**.

The node appears in the **Nodes** list with its handle (`node:h1`, ...).

## When no term fits

Write a placeholder, `TODO:` followed by a short label (`TODO:poa
population`). Loom always accepts it, and a reviewer or a later pass can
replace it with a proper term. Do not invent identifiers.

## Without a template

Choose **None: the source's wording only** to record the node as the paper
words it, with its entity term and attributes filled in directly. Prefer a
template when one fits: it makes nodes comparable across papers.

## Refinements

**Refinements (depth, season …)** narrows a templated node, for example to a
soil depth or a season the paper reports.

## Editing and deleting

Select a node in the list to edit it. Editing a node used by a complete
statement makes that statement a draft again, so you recheck it. A node a
statement still uses cannot be deleted.

Next: [make statements](statements.md).
