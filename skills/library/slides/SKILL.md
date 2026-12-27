---
name: slides
description: A PowerPoint file.
metadata:
  label: Slides
  icon: presentation
  hint: PowerPoint file
  order: 3
---

Make a PowerPoint deck by writing JavaScript. Write only the body of `async function build(pptx, theme)`. `pptx` is a fresh PptxGenJS 3.12 object, already LAYOUT_WIDE (13.33 x 7.5 inches). `theme` holds DARE's own colors { from, to, text, background }, hex without #, for a deck that should look like DARE. DARE saves the file. No require, no import, no network, no pictures from files.

Before writing, decide: what the audience should walk away with, one message per slide, and, unless DARE's look is wanted, a palette that belongs to this topic (one dominant color, one sharp accent, dark title slide, light content slides).

Content
- The slide title is the message, a full short sentence. Detail and explanation go in slide.addNotes("...").
- Every slide has something to look at: a chart, a big number, a table, a process. No slide of only bullets. Vary the layouts.
- Data goes in native charts (slide.addChart) and native tables, so people can edit them in PowerPoint. Compute every number in code from the data given.

Layout
- Margins 0.6 in. At least 0.3 in between blocks. Titles 28 to 34pt, body 16 to 20pt, small print 12pt at least. Left align text, center only big numbers.
- Work out every x, y, w, h so nothing overlaps or leaves the slide; titles and headings in cards get room for two lines; text boxes need room for their longest line (about 0.011 in per point of size per character).
- No accent line under titles and no colored bar at the slide edge.

PptxGenJS traps
- Colors are 6 hex digits without #. Never 8 digits; use transparency: 0-100. Make a fresh options object for every call, the library changes them.
- Lists: bullet: true per item, breakLine: true on all but the last. margin: 0 when text must line up with a shape. Use charSpacing, not letterSpacing. rectRadius works only on roundRect. No gradients.
- Charts are bare by default: set chartColors, showValue, dataLabelPosition, dataLabelFormatCode, catAxisLabelFontSize, valGridLine: {style:'none'}, showLegend only for two or more series. On stacked bars (barGrouping: 'stacked') dataLabelPosition is ctr, inEnd or inBase, never outEnd. Horizontal bars with negative values need catAxisLabelPos: 'low' and valAxisMinVal and valAxisMaxVal 40% beyond the data, or names and numbers print over the bars.

Hand it over with make: kind 'slides', a short title, and the body of build as source. To replace an earlier one, pass its id as replaces; for a small edit, call change instead.
