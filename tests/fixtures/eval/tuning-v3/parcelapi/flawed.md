# Getting started with the Fetchlane Tracking API

Fetchlane gives you one format for parcel tracking across 14 UK carriers, with faster and more accurate updates than any carrier's own tracking. You create a tracker for each parcel, and we send your server a webhook whenever its status changes.

This guide covers version 2. It takes you from a new account to a working webhook in the sandbox, then explains what changes when you go live. Version 1 will be switched off on Thursday 30 September 2027, so please build anything new on version 2.

## Before you start

You need:

- a Fetchlane account, free at https://fetchlane.example/signup
- a sandbox key, which starts with `fl_test_`, from **Settings > API keys**
- a public HTTPS address that can receive POST requests, for the webhook step

There are two environments, and each key works in only one of them.

| Environment | Base URL | Key prefix | Rate limit |
|---|---|---|---|
| Sandbox | `https://sandbox.fetchlane.example/v2` | `fl_test_` | 30 requests a minute |
| Live | `https://api.fetchlane.example/v2` | `fl_live_` | 120 requests a minute |

Keep keys on your server. Never put one in a web page or a mobile app.

## 1. Create a tracker

Set your sandbox key as an environment variable, then send the carrier code and tracking number. `reference` is optional and is yours to use, for example for an order number.

```bash
export FETCHLANE_KEY="fl_test_your_key"

curl -X POST https://sandbox.fetchlane.example/v2/trackers \
  -H "Authorization: Bearer $FETCHLANE_KEY" \
  -H "Content-Type: application/json" \
  -d '{"carrier": "quillpost", "tracking_number": "QP0000001", "reference": "order-1042"}'
```

You should get a `201 Created` response:

```json
{
  "id": "trk_8f3k2m",
  "carrier": "quillpost",
  "tracking_number": "QP0000001",
  "reference": "order-1042",
  "status": "registered",
  "expected_delivery": "2027-06-16",
  "updated_at": "2027-06-14T09:30:00Z"
}
```

Store the `id`, because you need it for every later request. Times are in UTC. `expected_delivery` is a calendar date at the delivery address, and is `null` if the carrier hasn't given one.

The full list of carrier codes is at https://docs.fetchlane/carriers.

## 2. Check its status

```bash
curl https://sandbox.fetchlane.example/v2/trackers/trk_8f3k2m \
  -H "Authorization: Bearer $FETCHLANE_KEY"
```

Replace `trk_8f3k2m` with your own tracker's `id`. The response has the same fields as before. `status` is always one of these five values:

| Status | Meaning |
|---|---|
| `registered` | The carrier has the details but not the parcel |
| `in_transit` | The parcel is moving through the network |
| `out_for_delivery` | It is on a vehicle for delivery today |
| `delivered` | The carrier has recorded delivery |
| `exception` | Something needs attention, such as a failed delivery or a wrong address |

Sandbox trackers move on one step every 30 seconds. `QP0000001` goes from `registered` to `delivered` in three minutes. `QP0000002` goes to `in_transit` and then `exception`, so you can test the unhappy path.

## 3. Receive webhooks

Add your HTTPS address under **Settings > Webhooks**. Then create a tracker for `QP0000002` and wait for the first event. We send a `tracker.updated` event for each status change:

```json
{
  "event_id": "evt_51c9xa",
  "type": "tracker.updated",
  "tracker": {"id": "trk_2d7r9q", "reference": "order-1043", "status": "in_transit"}
}
```

Reply with any 2xx code within 10 seconds, and do slow work afterwards. If you don't, we retry five times: after 1 minute, 5 minutes, 30 minutes, 2 hours and 6 hours. You can resend a failed event from the dashboard for 14 days.

The same event can occasionally arrive twice, so ignore any `event_id` you have already handled.

### Check the signature

Each request carries `Fetchlane-Timestamp` (Unix seconds) and `Fetchlane-Signature` headers. The signature is a hex HMAC-SHA256 of the timestamp, a full stop and the raw body.

```python
import hashlib
import hmac

def is_valid(raw_body: bytes, timestamp: str, signature: str, secret: str) -> bool:
    signed = timestamp.encode() + b"." + raw_body
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
```

Also reject timestamps more than five minutes old. Retries are signed again with a new timestamp, so they will still pass.

## Errors

| Code | Cause | What to do |
|---|---|---|
| 400 | A field is missing or invalid | Read `message` in the response body |
| 401 | The key is missing, or belongs to the other environment | Check the prefix and base URL |
| 404 | No tracker has that `id` | Check the `id` you stored |
| 409 | You already have a tracker for this parcel | Use the `existing_id` in the response |
| 429 | You are over the rate limit | Wait for the seconds given in `Retry-After` |

For 5xx errors, wait and retry, doubling the gap each time.

## Going live

1. Add a payment card under **Settings > Billing**.
2. Keep your existing key and change the base URL, as keys work in both environments.
3. Add your webhook address again in live mode, which has its own signing secret.

The first 200 live trackers each month are free, then each costs 2p plus VAT. A month with 1,500 trackers costs £26.00 plus VAT (1,300 × 2p). Status checks, webhooks and all sandbox use are free.

## Help

Email support@fetchlane.example, Monday to Friday, 9am to 5.30pm, with the `X-Request-Id` header from the response you're asking about. Live incidents are posted at https://status.fetchlane.example.
