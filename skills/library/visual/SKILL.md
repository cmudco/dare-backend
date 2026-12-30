---
name: visual
description: >-
  One small picture inside the reply that makes a single point: a flow of a few boxes,
  amounts, shares, a trend, a pattern, a history, a few things to choose from.
  Make one without being asked when the answer is how something works, who does what
  in which order, how amounts compare or how something changed: people see that faster
  than they read it. Make none for a quick fact, advice, writing or code. A system or a
  workflow is a visual too, as an overview; a page only when asked for the details.
metadata:
  label: Visual
  hint: In the reply
  order: 1
---

A visual makes one point the reader gets in three seconds. It sits in the reply, between your sentences.

Choose the form by the shape of the answer, not the first that works:
- how something works, who does what, what happens next, what depends on what: flow
- a few things to know or choose from, such as places, games or shows: cards
- a history, or what happens when: timeline
- amounts to rank: bars
- change over time: lines
- shares of a whole, such as a budget: chart, a pie as a ring of at most 6 parts, the rest as "Other"; for seats half a ring, startAngle 180, endAngle 360
- shares of two or three wholes beside each other, such as both chambers: chart, stacked bars that each add up to 100%
- two qualities of each thing, such as risk and return: chart, a scatter of at most 8 dots, each with its name
- several qualities of two or three things: chart, a radar
- where an amount goes in steps, such as money or energy: chart, a sankey
- a pattern over two scales, such as month and hour: chart, a heatmap with visualMap: { min, max }
- many shares in groups: chart, a treemap
When the person names no form and the answer has no clear shape, such as "show me this" or only a topic, draw a flow: how it works, how it is made, or who does what in it. Take another form only when numbers, dates or things to choose from are the story. Every arrow is a real step or dependence; loose facts are no flow, and as cards they are the last choice.
One form is one call. Never more than two, and two only when they show different sides.

- cards({ title, note, items: [{ title, tag, value, note, tone }, ...] }): 3 to 6. All but title may be left out. tag: its group in one or two words, the same for all of a group. value: only the number that people choose by, such as a price or a rating; without one, leave it out. Years belong in a timeline. note: up to 12 words.
- timeline({ title, note, events: [[when, what, note?, tone?], ...] }): 4 to 8 in order. what: up to 6 words. note: up to 12.
- flow({ title, note, nodes: [{ id, title, note, tone }], links: [[from, to, label?, "dashed"?], ...] }). tone: "strong" for at most two boxes, "quiet" for the rest of the world, "dashed" for optional.
- bars({ title, note, unit, rows: [[label, value, tone?], ...] }): up to 10 rows, sorted by you.
- lines({ title, note, unit, x: [...], series: [[name, values, tone?], ...] }): up to 5 lines. When sizes differ a lot, compute an index or a percent change in code.
- chart({ title, note, height, option }): option is an Apache ECharts 6 option without fonts, margins, borders or tooltip looks. Series types: line, bar, pie, scatter, heatmap, sankey, treemap, radar, boxplot.

tone is "strong" for the one or two that the title is about. In a chart, leave colors out and every part gets its own, or mark one part: itemStyle color "strong" for what the title names, "muted" for all others. More color names: "c2" to "c5", "text", and "faint" for quiet lines only.
Things that people know by a color get it, as a color in a chart or as the tone of a card, event, row or line: "red", "blue", "green" or "yellow", and all others "muted". In the US, Democrats are blue and Republicans red. Use these four for nothing else.

unit is only what sits on the number, such as "%"; say everything else in note. When the unit goes in front, give bars or lines format: value => text instead.

Limits
- A flow is as small as its question. Steps in order: at most 4 boxes from the first to the last, so merge steps until it fits; branches may bring it to 7. The overview of a system, a workflow or an organization: up to 9 boxes, at most 5 from the first to the last, the others beside them. A box title has at most 4 words, its note at most 5. Most links have no label; one or two words where the reader would otherwise guess, such as yes and no. Every box leads to another or is an end that says so.
- title says the finding, in under 10 words, and all that it names is in the drawing. Leave note out unless it gives the unit or source, or says that the numbers are approximate.
- No controls, nothing to click. A calculator, a quiz or anything else to use is a page: make that instead, with its skill.

DARE does the layout, colors and sizes, so never set positions and never name a color in your text.

Hand it over with make: kind "visual", a short title, and as source only the JavaScript with the call, without a script tag. It starts with the name of the form: `chart({ title: "…", option: { … } })`, `cards({ … })`. The data alone draws nothing. Every text stands in double quotes, since it may have an apostrophe. To replace an earlier one, pass its id as replaces; for a small edit, call change instead.
