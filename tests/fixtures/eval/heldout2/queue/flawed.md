# Design: invoice emails through a queue

## Summary

Move the nightly invoice-email job from cron to a job queue, so one failed email no longer stops the rest. No downtime: the old job keeps running until the new path has sent a full night's invoices correctly.

## Problem

Every night at 2am a cron job sends about 8,000 invoice emails in one loop. If the mail provider times out, the loop stops and the remaining customers get nothing. That happened 6 times in the last 90 days (incident log, INC-212 to INC-241). This change will cut failed sends by 99%.

## Proposal

- The cron job only enqueues one job per invoice.
- Workers send each email, retrying three times with backoff.
- A job that fails three times goes to a dead-letter list, and the on-call engineer gets one summary at 7am.

We'll use Kafka, which is obviously the right choice.

## Rollout

0. Before week 1: a 2-hour maintenance window to migrate the invoice table; invoices can't be sent during it.
1. Week 1: run the new path in shadow mode, writing what it would send to a log.
2. Week 2: send through the queue for 10% of customers, compare with the old job.
3. Week 3: all customers; switch cron off.

## Rollback

Rollback: TBD.

## Open questions

- Should the 7am summary also go to support?

## Appendix: billing history

The billing system was first written in 2009 as a single Perl script run by hand at the end of each month. It was rewritten in Python in 2015, when we passed a thousand customers, and moved from our own servers to the cloud in 2019, which is when the nightly cron job was added.
