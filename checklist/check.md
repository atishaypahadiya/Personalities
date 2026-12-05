Check whether a piece of work contains each item of a checklist. Don't judge
the work or the checklist: only say, for each item, whether the work covers it.

<work>
{work}
</work>

<checklist>
{items}
</checklist>

For each item, by its number:
- "present": true when the work covers the item anywhere, even briefly or in
  other words; false when it doesn't.
- "quote": when present, the sentence or line that covers it, copied exactly
  from the work; when absent, an empty string.
