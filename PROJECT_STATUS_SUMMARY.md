# Project Status — Student Identity Verification System

**Updated:** 13 December 2026

## Where the project is now

The **free online demonstration is live** at [https://student-identity-demo.onrender.com](https://student-identity-demo.onrender.com). The project source is on GitHub and deployed from the repository's Render Blueprint.

We checked that the public homepage loads, the health check returns `{"status":"ok"}`, and a synthetic registration with no matching school record appears in the school administrator's list as **MANUAL REVIEW**.

The local automated workflow test passes: a fictional student starts in **MANUAL REVIEW** and is blocked from the marketplace; an admin approves with a reason; the student's status changes to **VERIFIED**; only then does the marketplace route allow access. The Africa's Talking integration has a sandbox-only OTP path for explicit development/test use: it sends only to a matched school-record guardian contact, stores only a keyed hash, enforces expiry/attempt/resend limits, and never approves the student. Provider tests are mocked; no SMS was sent.

**In simple terms:** the project has reached the public-demo stage and can be shown online. It is **not yet ready for real student use**. Real-school approval, privacy/legal review, dependable production hosting, data protection procedures, and formal school testing have not been completed.

**How close?** The free demonstration milestone is complete. There is no honest single percentage for real-life readiness: the remaining work includes school decisions and operational safeguards, not just code.

## What this project does

The app compares a student's registration details with official records supplied by their selected school. A match puts the account in **Pending**; it does not automatically approve the student. Missing or conflicting information goes to **Manual Review**. A school administrator assigned to that school makes and records the final decision. Only **Verified** student accounts can use protected marketplace features.

The marketplace is included only to demonstrate the verification access gate. It currently supports product browsing and a cart, not orders or payments.

## Completed and checked

- School-based accounts, official student records, and tenant separation.
- Student registration, field checks, duplicate prevention, and official-record matching.
- Manual-review status for missing or conflicting records.
- School-admin CSV import, record correction, search, filters, and pagination.
- Reason-required approve/reject/suspend/reactivate decisions, history, and audit log.
- Student status/history pages and a session-based JSON API protected with CSRF.
- Backend checks that prevent unverified students from accessing protected marketplace features.
- Synthetic-data warning and Render Free Blueprint; public service is live at [student-identity-demo.onrender.com](https://student-identity-demo.onrender.com).
- Public homepage and `/healthz` checked successfully. Synthetic student registration and appearance of a **MANUAL REVIEW** case in the school admin list were observed.
- Smile ID synthetic sandbox workflow with exact-ID allowlist, image validation, consent metadata, signed callback checks, and a student face-page upload throttled to three attempts per hour. A separate hardened `APP_ENV=sandbox` host configuration is implemented; no hosted sandbox is deployed or configured.

**Validation (13 December 2026):** all 73 automated tests passed, including synthetic face submission/callbacks, exact-ID allowlisting, explicit sandbox schema setup, TLS Redis configuration, shared browser/API upload throttling, OTP lifecycle/safety, and existing verification workflows. Tests ran with the system Python 3.9 environment; provider calls and signatures were mocked. No real student testing, live SMS, or live Smile ID request has been done.

## Current face-sandbox position

- **Code preparation:** complete locally for a dedicated synthetic-only sandbox environment. The environment requires TLS-verified MySQL, TLS-enabled Redis, secure cookies, a strong secret key, explicit Smile ID sandbox credentials, an exact synthetic test-student allowlist, and HTTPS callback/privacy-notice URLs. Database creation and upgrades are explicit operations, not automatic at app startup. Browser and API uploads share a three-per-hour limit.
- **Next hosting target:** AWS was selected for the isolated sandbox setup. No AWS resources have been created, configured, or paid for; no deployment or public callback exists yet.
- **Still required:** obtain Smile ID sandbox credentials and provider-approved fictitious test identities/images directly from Smile ID; provision and secure the AWS host, database, TLS-enabled Redis, and public HTTPS URLs; then configure all secrets privately and validate the setup before a provider test.
- **Safety boundary:** do not use the public Render demo for face uploads. No live Smile ID request or real-student image has been used. Real-student biometric verification remains out of scope until separate school, privacy/legal, guardian/minor-consent, security, and retention approval, plus production credentials and a reviewed workflow.

## Next demo checks

- Complete one controlled public synthetic test of the school admin's decision, confirm the student's updated status, and check protected-feature access remains blocked until approved. The matching local automated workflow already passes.
- Use only fictional names, IDs, index numbers, phone numbers, and records. The public demo may expose or reset demo information.

## Still to do before real-school use

- Obtain school leadership approval and complete the applicable privacy/legal review, including rules for minors, guardian consent, staff access, retention/deletion, and incident response.
- Configure and pay for reliable production hosting, database, shared rate limiting, backups, TLS, and monitoring.
- Migrate and validate production data with backups and an approved operational owner.
- Train authorized school staff and obtain formal acceptance before onboarding students.
- Decide with the school whether guardian SMS OTP or optional biometric checks are needed. OTP is not available in the public demo or production; do not enable it for real users until school/privacy approval and operational controls are in place.

The free demo may sleep and its temporary SQLite data may reset. Do not enter real students' names, IDs, contacts, images, or records.

## Features intentionally inactive

- **Guardian OTP:** The Africa's Talking client is pinned to the sandbox API. OTP is disabled by default, requires explicit opt-in plus sandbox credentials and a separate 32-character hash secret, and is restricted to development/test. Demo and production return `503`; no SMS has been sent.
- **Face verification:** The sandbox submission flow exists, but is not deployed. It is not available in the public demo or production. A separate `APP_ENV=sandbox` host requires strong secrets, TLS-verified MySQL, shared Redis rate limits, sandbox credentials, HTTPS callback/privacy URLs, a consent version, and an exact synthetic-ID allowlist. Only Smile ID-approved fictitious identities/images may be used. No provider request has been made. Real-student use is not in scope and would require separate school/privacy/legal/consent/retention/operational approvals and production credentials.
- **Orders and payments:** The cart does not place orders, reserve stock, or process payment.

## Where to find the fuller plan

See [VERIFICATION_SYSTEM_BLUEPRINT.md](./VERIFICATION_SYSTEM_BLUEPRINT.md) for the architecture diagram, matching algorithm, user flows, colored completion checklist, and release plan. See [SYSTEM_REQUIREMENTS.md](./SYSTEM_REQUIREMENTS.md) for detailed behavior and setup notes.
