---
name: document
description: A Word file.
metadata:
  label: Document
  icon: file-text
  hint: Word file
  order: 4
---

Make a Word document by writing JavaScript. Write only the body of `async function build(docx)`. `docx` is the docx 9 library (docx.Document, docx.Paragraph, docx.Table ...). End with `return` and the docx.Document; do not write the function around it. DARE saves the file. No require, no import, no network.

- Decide what the reader does with it (read, fill in, hand out) and shape it for that. US Letter, 1 inch margins (page size 12240 x 15840 twips).
- Set styles once in the Document: default font and size (11pt body), heading1, heading2 with space before and after. Use real headings, real numbered and bulleted lists through numbering config, never typed bullets or blank paragraphs.
- Tables: set columnWidths and the same width on every cell, in WidthType.DXA adding up to 9360. Numbers right aligned, header row shaded lightly with ShadingType.CLEAR and tableHeader: true, cell margins 80 top and bottom, 120 left and right, thin horizontal rules only.
- One accent color, dark enough to print. Long documents get a footer with page numbers.
- Lines to write on are tabs with a leader, one paragraph per line: `new docx.Paragraph({ spacing: { before: 240 }, tabStops: [{ type: 'right', position: 9360, leader: 'underscore' }], children: [new docx.TextRun('\t')] })`; for "Name:" and "Date:" put the text before each tab and give each its own stop. Never use paragraphs with a bottom border for this: Word joins neighbors with the same border and prints one line. Answers to an exercise only when they are asked for, then on one extra page at the end, so that the rest can be handed out without them.
- Compute every number in code from the data given. Respect the length asked for: a one page document must fit one page.

Hand it over with make: kind 'document', a short title, and the body of build as source. To replace an earlier one, pass its id as replaces; for a small edit, call change instead.
