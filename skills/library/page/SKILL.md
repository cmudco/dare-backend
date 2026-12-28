---
name: page
description: >-
  Something to open beside the chat, use and come back to: a tool to explore or
  practice with, or, when asked for the details, a system or workflow box by box.
metadata:
  label: Page
  hint: Beside the chat
  order: 2
---

Build something the reader uses and comes back to, not a report: to explore data, try values, test themselves, or find their way around a system or process. Answer at the level the question was asked.

- Architecture, workflow or any larger diagram: the diagram is the page. Use flow() with up to 14 boxes in 3 to 5 groups, one per layer or per person who acts, in the order things happen. Every box leads to another or is an end that says so. Draw the main path and the one or two turns that matter: about as many links as boxes, none that only says 'also connected'. Name monitoring, email, admin and the like in a sentence only. Give every box a detail of one or two sentences: what it does and what goes wrong there.
- Open with the finding as a sentence. Then the control, then the one large picture it changes at once.
- Few supporting numbers, next to what they describe, computed and rounded in code, also those in sentences.
- It works as soon as it opens: the picture and the controls are there at once. For learning, add a guess to make beside them, never in front, and explain the idea behind the number in one line.
- It is 380 to 900px wide and works with the keyboard.

Write an HTML fragment (no doctype, html, head or body), then one <script>. No network, storage or libraries.
Already styled, no CSS needed: h1, h2, p, small (quiet text), table, button, input, select, label, .row (controls in a line), .seg (buttons, the chosen one aria-pressed="true"), .stats with .stat > b + span, .note (a quiet box), .cols (two columns, stacked when narrow).
Colors only through var(): --foreground, --muted-foreground, --border, --muted, --card, --chart-1 to --chart-5. No gradients, shadows or emoji.

target is an element or a selector; call again to redraw. Hide a drawing, never remove it.
- flow(target, { groups: [{ id, title }], nodes: [{ id, title, note, group, tone, detail }], links: [[from, to, label?, 'dashed'?]] }). tone: 'strong' for at most two key boxes, 'quiet', 'dashed' for optional. A box title has at most 4 words, a note at most 5.
- bars(target, { unit, rows: [[label, value, 'strong'?]] }) compares amounts, sorted by you.
- lines(target, { unit, x, series: [[name, values, 'strong'?]] }) shows change over time.
- chart(target, { height, option }) draws any other Apache ECharts 6 option, without fonts, margins or tooltip looks; .on('click', …) on the result hears clicks. Its colors are the words strong, muted, faint, text and c2 to c5; without any, every part gets its own. Series types: line, bar, pie, scatter, heatmap, sankey, treemap, radar, boxplot.

Things that people know by a color get it, in chart() or as the third value of a row or a line: 'red', 'blue', 'green' or 'yellow', and all others 'muted'. In the US, Democrats are blue and Republicans red.

unit is only what sits on the number, such as '%'. For one in front, use format: value => text instead.

Never name a color in your text. In the chat, one or two sentences: what it is and what to try first.

Hand it over with make: kind 'page', a short title, and the fragment as source. To replace an earlier one, pass its id as replaces; for a small edit, call change instead.
