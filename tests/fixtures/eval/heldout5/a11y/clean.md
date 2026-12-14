# Accessibility audit summary: heskethpryor.example

**Prepared for:** Marguerite Pryor, Hesketh & Pryor Ironmongers, Wexcombe
**Prepared by:** Tobias Quennell, Larchfield Access Consulting
**Issued:** Friday 19 March 2027

## Summary

We tested 14 pages of https://heskethpryor.example between Monday 8 March and Friday 12 March 2027, against the Web Content Accessibility Guidelines (WCAG) 2.2 at level AA.

We found 23 issues: 5 critical, 8 serious and 10 moderate. Most customers can browse the shop without trouble, but at the moment someone using only a keyboard or a screen reader cannot complete checkout. Fixing the 5 critical issues will change that, and we have booked a retest for Tuesday 4 May 2027.

## What we tested

We tested these 14 pages:

- the home page
- 3 category pages (Hand Tools, Garden, Kitchen)
- 4 product pages
- the basket
- the 3 checkout steps (address, delivery, payment)
- the Contact page
- the Delivery and Returns page

On each page we used a keyboard only, a desktop screen reader and a mobile screen reader. We zoomed to 200% and 400%, measured colour contrast and ran automated checks. Every issue below was confirmed by hand.

## Issues by severity

| Severity | What it means | Count |
|---|---|---|
| Critical | Stops someone completing a task | 5 |
| Serious | Makes a task much harder | 8 |
| Moderate | Causes confusion or extra effort | 10 |
| **Total** | | **23** |

## Critical issues

1. **Checkout step 2:** the Continue button is built from a styled block rather than a button, so it can't be reached or pressed with a keyboard.
2. **Checkout step 3:** the card payment fields have no labels. A screen reader announces each one only as "edit text".
3. **Delivery date picker:** the calendar on checkout step 2 can only be used with a mouse.
4. **Basket:** when you change a quantity, the update isn't announced and focus jumps back to the top of the page.
5. **Cookie banner:** it traps keyboard focus and can't be dismissed without a mouse. It appears on all 14 pages, so a keyboard user is stuck before they start.

## Serious issues

1. Grey price text has a contrast ratio of 3.1:1. Text this size needs at least 4.5:1.
2. Product photos on all 4 product pages have no alternative text.
3. The category filters aren't announced as checkboxes, so screen reader users can't tell whether a filter is on.
4. Checkout error messages are shown only by turning the field red.
5. The visible focus outline has been removed across the site.
6. Every page has the same title, "Hesketh & Pryor", so pages can't be told apart in browser tabs or by a screen reader.
7. The search box has placeholder text but no label.
8. At 400% zoom, product pages need horizontal scrolling and the Add to basket button is cut off.

## Moderate issues

The 10 moderate issues fall into four groups:

- headings that skip levels (4 issues)
- links whose text, such as "click here", makes no sense on its own (3 issues)
- address fields that don't support browser autofill (2 issues)
- the page language not being set (1 issue)

Each one is set out in the full report with the page, what we found and how to fix it.

## What to do next

1. Fix the 5 critical issues by Friday 16 April 2027. That leaves time for your developer to check the fixes before our retest on Tuesday 4 May 2027.
2. Fix the 8 serious issues next. Items 1, 5 and 6 are each a single change to the site template, so they should be quick.
3. Work through the moderate issues as part of normal updates.
4. Publish an accessibility statement saying what you have fixed and what is still outstanding, with a way for customers to report problems.

At the retest we will check every critical and serious issue again and send you an updated summary within five working days.

## Fees

Our quote of £1,450 covers both visits: £1,200 for this audit, invoiced with this summary, and £250 for the retest, invoiced after 4 May.

## Full report and contact

The full report, with screenshots and code examples for every issue, is at https://larchfieldaccess.example/reports/hesketh-pryor-march-2027.

If anything here is unclear, or you'd like to talk the fixes through with your developer, contact Tobias Quennell at tobias@larchfieldaccess.example or on 01632 965 207.
