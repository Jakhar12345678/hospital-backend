# Zivo limited checkout pilot (QA candidate, not deployed)

The candidate adds a single approved clinic/doctor plus a single reference and
short booking window. The fixed quote is ₹20 OPD + ₹1 Zivo = ₹21. The app
does not issue a ticket on an SDK callback. Only signed capture, independently
matched to the provider's payment, can finalize a ticket. Settlement and
recipient bank credit are separate checks.

Run with synthetic fixtures:
`PYTHONPATH=. python qa/verify_pilot.py` (requirements plus mongomock-motor).
The app, clinic, gateway and webhook used in this test are synthetic. Do not
point tests at real Mongo or provider credentials.

Deployment gates:
1. Check exact approved clinic/doctor IDs, recipient and OPD schedule from AWS,
   without printing payment keys or personal details. Match Razorpay Live
   receiver activation independently. Confirm the app package and signing
   compatibility before Live checkout.
2. Launch `pilot_runtime:aws_factory --factory` on an unused loopback port with
   root-controlled service settings. Configure clinic_id, doctor_id, recipient,
   reference (zp_ + 32 random hex), bearer_digest (SHA-256 of 64 random hex),
   deadline (UNIX seconds) and mode through ZIVO_PILOT_*; private credential
   delivery only. Use the existing canonical signed webhook secret in Live.
3. Verify unauthenticated access is denied and authenticated status is
   not_started. Verify a signed legacy event is passed to the old handler
   unchanged. Verify a signed candidate event cannot reach the old handler.
   Keep the two checkout routes (start/status) exact, body size capped and
   access logging off. Do not expose the general booking endpoints.
4. Before routing the existing public webhook, save and verify the exact old
   Nginx config, verify one owner per event, and test the rollback. Stage and
   review this operational change before any permitted charge. Keep the same
   Razorpay URL. Do not register a second Live webhook. Do not silently fall
   back to the old handler for a tagged pilot order. During a live rollback,
   block new orders first and keep a path for already-issued pilot webhooks
   until resolved; rolling back to the old handler while one is pending is
   not safe. Never mark a real token Paid manually as a test.
5. Only then arrange one approved real UPI payment. Record capture, the one
   Paid token and a matching ₹20 transfer, then obtain recipient settlement
   evidence separately. Never treat HTTP 200 or a pending transfer as bank
   credit. On timeout or ambiguity, check status before any action.
