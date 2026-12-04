# Workbooks

A workbook is your annotation as an Excel file: a sheet per predicate group,
one for nodes and one per kind of supporting record, with drop-down lists for
the values WARP allows and a README sheet. Use it to review your work in a
spreadsheet, or to enter many similar statements at once.

## Download

Select **Workbook** under **Whole annotation**. Each row carries its handle
(`@s1`, `node:h1` ...) and its passages, written out as the paper's text.

## Import

1. Edit the workbook. Keep the handle of a row you change; leave the handle
   blank (or invent one, such as `new-1`) for a new row. References between
   rows use handles.
2. Select **Import workbook**, choose the file, and select **Check the
   workbook**.
3. Loom lists what importing it would do, row by row: what is added, what is
   updated, and any problem (a field the release does not allow, a passage
   not found in the paper's text, a statement already reviewed).
4. If there is no problem, select **Import** to apply it.

A workbook is imported whole or not at all. Imported statements start as
drafts: check them and mark them complete on the page as usual. Passages must
match the paper's text; copy them from it.
