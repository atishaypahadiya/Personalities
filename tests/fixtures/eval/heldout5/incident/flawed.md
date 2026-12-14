# Post-mortem: checkout outage on Saturday 12 June 2027

Thimble & Tarn Yarns, 6 Weavers Yard, Kelstow
Written by Bryony Featherstonehaugh (owner) on Monday 14 June 2027, for all shop staff

## Summary

On Saturday 12 June 2027 nobody could pay on our website from 09:12 to 13:02, a total of 3 hours 50 minutes. Customers could browse and fill their baskets, but the checkout page showed a blank error screen. The cause was an automatic update to our postage calculator plugin, which clashed with our shop theme. We fixed it by rolling the plugin back to the version we had before.

No customer data was lost or exposed, and nobody was charged for an order that didn't go through.

This isn't about blame. Kit acted quickly once the first email came in, and Ravi gave up his Saturday to sort it. The problems were that nothing told us the checkout was down, and that we had no written steps for undoing an update.

## Timeline

All times are on Saturday 12 June 2027.

- **09:12** The postage calculator plugin updates itself from version 4.2 to 4.3. Automatic updates had been switched on since the site launched.
- **09:14** First failed checkout appears in the payment log.
- **09:41** A customer emails hello@thimbleandtarn.example to say the payment page is blank.
- **09:58** Kit Lomasney, on the Saturday rota, reads the email. This was 46 minutes after the outage began.
- **10:05** Kit tries a test order, confirms the checkout is broken and rings Bryony.
- **10:20** Bryony puts a notice on the home page banner and our social pages asking customers to hold off, and promising a discount code.
- **10:35** Bryony rings Ravi Dunleavy, our freelance web developer, who is away from home.
- **11:50** Ravi reaches a computer and starts looking. He first rules out the payment provider.
- **12:10** Ravi finds the error in the plugin's log.
- **12:55** Ravi rolls the plugin back to version 4.2.
- **13:02** Kit places a £3.20 test order for stitch markers. It goes through, and checkout is confirmed working. The banner comes down.
- **13:10** Kit refunds the test order.
- **13:30** Kit emails the 17 customers who had contacted us during the outage, with the code SORRY10 for 10% off.

## Impact

- **Lost orders:** no orders were completed between 09:12 and 13:02. Over the previous four Saturdays we took an average of 38 orders between 09:00 and 13:00, with an average order value of £27.50 (from the weekly sales report). That puts the lost sales at about £1,045.
- **Orders won back:** of the 17 customers who contacted us, 11 had ordered with SORRY10 by Sunday evening, totalling £318.40 after the discount.
- **Estimated shortfall:** about £726.60. It's probably about a third lower, as roughly 40% of customers who hit a checkout error come back later on their own.
- **Developer cost:** Ravi's invoice for the call-out is £120 (2.5 hours at £48 an hour, including his follow-up checks on Sunday).
- **Customers:** one customer asked us to close their account. Kit did this on Sunday 13 June 2027 and confirmed it to them by email.

## Root cause

Every plugin on the site was set to update itself as soon as a new version came out. Version 4.3 of the postage calculator changed the name of the field it reads the delivery postcode from. Our theme still used the old name, so the plugin couldn't find a postcode, failed, and took the whole checkout page down with it. Nothing in the payment system itself went wrong, and most shops using this plugin were hit the same way on Saturday.

Three things made the outage last as long as it did:

1. **We had no check on the checkout.** We only found out because a customer told us, well over an hour in.
2. **Only Ravi knew how to undo an update.** Nobody else had the steps, so we had to wait until he could get to a computer.
3. **Updates arrived at our busiest time.** Saturday morning is our biggest selling window, and the update landed in the middle of it with nobody watching.

## What we're changing

| Action | Owner | Due |
|---|---|---|
| Switch off automatic plugin updates. Updates will be installed by hand on Saturday mornings, followed by a test order. | Ravi Dunleavy | Done on Monday 14 June 2027 |
| Set up a check that runs a test basket through checkout every 5 minutes and texts whoever is on the rota if it fails. | Ravi Dunleavy | Friday 18 June 2027 |
| Write a step-by-step rollback guide at https://thimbleandtarn.example/staff/rollback so any of us can undo an update. | Ravi Dunleavy and Kit Lomasney | Wednesday 23 June 2027 |
| Keep a ready-made "checkout down" banner and a discount code in the shared drive, so the notice goes up within minutes. | Bryony Featherstonehaugh | Wednesday 23 June 2027 |

Until the automatic check is live on Friday 18 June 2027, whoever is on the rota should put a test basket through to the payment page (without paying) at opening, at midday and at 16:00.

## Next steps

We'll go through this together in the back office at 6 Weavers Yard. Bring anything from Saturday that isn't here.

Questions to Bryony on 07700 900582 or bryony@thimbleandtarn.example.
