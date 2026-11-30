# Design: invoice emails through a queue

## Summary

Move the nightly invoice-email job from cron to a job queue, so one failed email no longer stops the rest. No downtime: the old job keeps running until the new path has sent a full night's invoices correctly.

## Problem

Every night at 2am a cron job sends about 8,000 invoice emails in one loop. If the mail provider times out, the loop stops and the remaining customers get nothing. That happened 6 times in the last 90 days (incident log, INC-212 to INC-241).

## Proposal

- The cron job only enqueues one job per invoice.
- Workers send each email, retrying three times with backoff.
- A job that fails three times goes to a dead-letter list, and the on-call engineer gets one summary at 7am.

We'll use Redis with RQ, which we already run for exports. Kafka would also work, but we don't run it and don't need ordering here.

## Rollout

1. Week 1: run the new path in shadow mode, writing what it would send to a log.
2. Week 2: send through the queue for 10% of customers, compare with the old job.
3. Week 3: all customers; switch cron off.

## Rollback

Turn the feature flag off. The old cron job is untouched until week 4.

## Open questions

- Should the 7am summary also go to support?
