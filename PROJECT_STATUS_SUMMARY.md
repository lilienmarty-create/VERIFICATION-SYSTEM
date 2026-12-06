# Project Status — Student Identity Verification System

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
- Synthetic demo mode and a Render Free deployment Blueprint.
- Smile ID client foundation restricted to sandbox, with consent/image validation and signed webhook timestamp checks. It is not connected to a live student capture or result workflow.

**Last recorded validation:** 54 automated tests passed; `pip check`, `git diff --check`, and diagnostics on the changed files passed. The test data is synthetic. No real student testing has been done.

## Still to do

### To show the project online

1. Sign in to GitHub in VS Code or your terminal.
2. Push the local commits to `https://github.com/lilienmarty-create/VERIFICATION-SYSTEM.git`. The push has not succeeded yet because GitHub authentication is unavailable in this environment.
3. In Render, connect the repository and create a service from `render.yaml`.
4. Copy the Render URL and privately retrieve the generated demo login passwords from the service settings.
5. Test the public app using only the clearly labeled fictional demo records.

The free demo may sleep and its temporary SQLite data may reset. Do not enter real students' names, IDs, contacts, images, or records.

### Before any real-school use

- Obtain school leadership approval and complete the applicable privacy/legal review, including rules for minors, guardian consent, staff access, retention/deletion, and incident response.
- Configure and pay for reliable production hosting, database, shared rate limiting, backups, TLS, and monitoring.
- Migrate and validate production data with backups and an approved operational owner.
- Train authorized school staff and obtain formal acceptance before onboarding students.
- Decide with the school whether guardian SMS OTP or optional biometric checks are needed. Neither is currently active.

## Features intentionally inactive

- **Guardian OTP:** No approved SMS provider is configured. API endpoints return unavailable rather than generating fake codes.
- **Face verification:** The Smile ID sandbox client exists, but there is no student image-capture/submission flow or public result webhook wired into account status. Do not submit real student images or use production biometric credentials.
- **Orders and payments:** The cart does not place orders, reserve stock, or process payment.

## Where to find the fuller plan

See [VERIFICATION_SYSTEM_BLUEPRINT.md](./VERIFICATION_SYSTEM_BLUEPRINT.md) for the architecture diagram, matching algorithm, user flows, colored completion checklist, and release plan. See [SYSTEM_REQUIREMENTS.md](./SYSTEM_REQUIREMENTS.md) for detailed behavior and setup notes.
