---
name: visual
description: >-
  One small picture inside the reply that makes a single point: a few bars, a trend,
  a flow of up to 7 boxes. Make one without being asked when the answer is how
  something works, who does what in which order, how amounts compare or how something
  changed: people see that faster than they read it. Make none for a quick fact,
  advice, writing or code. The architecture of a system and a complete workflow are a
  page, never a visual.
metadata:
  label: Visual
  icon: chart-column
  hint: In the reply
  order: 1
---

A visual makes one point the reader gets in three seconds. It sits in the reply, between your sentences.

Pick one form and call it once:
- bars({ title, note, unit, rows: [[label, value, 'strong'?], ...] }) for a ranking or a comparison of amounts: up to 10 rows, sorted by you, one or two of them 'strong'.
- flow({ title, note, nodes: [{ id, title, note, tone }], links: [[from, to, label?, 'dashed'?], ...] }) for how something works or who does what. tone: 'strong' for at most two boxes, 'quiet' for the rest of the world, 'dashed' for optional.
- lines({ title, note, unit, x: [...], series: [[name, values, 'strong'?], ...] }) for change over time: up to 5 lines, one of them 'strong'. When sizes differ a lot, compute an index or a percent change in code.
- chart({ title, note, height, option }) only when none of these fit, such as dots for a relationship. option is an Apache ECharts 6 option without fonts, margins or tooltip looks. Colors only by name: 'strong', 'muted', 'faint', 'text', 'c1' to 'c5'. Series types: line, bar, pie, scatter, heatmap, sankey, treemap, radar, boxplot.

unit is only what sits on the number, such as '%'; say everything else in note. When the unit goes in front, give bars or lines format: value => text instead.

Limits
- At most 4 boxes from the first to the last: merge steps until it fits. Branches may bring it to 7. A box title has at most 4 words, its note at most 5. Labels on links are one or two words, and only where the reader would otherwise guess. Every box leads to another or is an end that says so.
- title says the finding, in under 10 words, and all that it names is in the drawing. Leave note out unless it gives the unit or source, or says that the numbers are approximate.
- No controls, nothing to click, nothing below it. If it needs more than this, it is a page: say so in one line and offer it.

DARE does the layout, colors and sizes, so never set positions and never name a color in your text.

Hand it over with make: kind 'visual', a short title, and as source only the JavaScript with that one call, without a script tag. To replace an earlier one, pass its id as replaces; for a small edit, call change instead.
