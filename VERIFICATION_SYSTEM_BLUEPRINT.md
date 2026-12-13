# Student Identity Verification System
## Vision, algorithm, architecture, and project blueprint

**Project:** BASEC Student Identity & Verification System
**Purpose of this document:** Explain what the system is intended to do, how a verification decision is made, how its parts fit together, and what remains before each release stage.
**Status updated:** 13 December 2026, after the isolated sandbox configuration and full test suite were checked.

## Status key

- 🟢 **Done and checked** — implemented in the current project and covered by tests or direct checks.
- 🔵 **In progress / partly built** — some supporting code or setup exists, but the complete user-facing feature or release step is not finished.
- 🔴 **Not done / blocked** — not implemented, or cannot safely proceed without a provider, school decision, credentials, or deployment access.

These marks describe the project's current state. A green software task does not mean that a school has approved real student use.

## 1. Vision in plain language

The school—not the student's registration form—is the trusted source for student identity information. A student chooses their school and enters their details. The system compares those details with the official record that school supplied. A match is a useful check, but it does **not** by itself prove identity or approve an account. A school administrator makes the final decision.

Until the school approves the account, protected marketplace access stays blocked. If the record is missing or details conflict, the account goes to manual review instead of being silently approved or rejected.

Face checking is optional. It must never be the only way to verify a student. The school must always be able to use its manual, non-biometric process. The current public-demo plan uses synthetic data only and must not collect real student or guardian information.

### The project's goals

1. Help a participating school check student-submitted details against school-controlled records.
2. Give the school's authorized staff a clear, auditable way to resolve exceptions.
3. Keep each school's accounts and records separate from other schools.
4. Ensure only an account with an approved status can use protected features.
5. Demonstrate the workflow online using fictional data before asking the school to support a real deployment.

### What this system is not

- It is not a national identity authority or proof of a person's legal identity.
- A record match is not automatic approval.
- An OTP proves access to a phone at that moment; it does not prove a guardian relationship.
- A face match is not active in the public demo or production and must not be presented as an operating feature.
- The marketplace cart is not an order, purchase, payment, or stock reservation.
- The free demo is not a reliable or approved service for real students.

## 2. System architecture

```mermaid
flowchart TD
    Student[Student browser] --> Web[Flask web pages]
    Admin[School administrator browser] --> Web
    Platform[Platform administrator browser] --> Web
    Student --> API[Flask JSON API]
    Admin --> API

    Web --> Auth[Session authentication, CSRF, rate limits]
    API --> Auth
    Auth --> Rules[Role and school-scope checks]
    Rules --> Workflow[Registration and verification workflow]
    Workflow --> DB[(SQLAlchemy relational database)]
    Workflow --> Audit[Verification history and audit events]
    Audit --> DB
    Rules --> Gate[Verified-status access gate]
    Gate --> Marketplace[Protected school marketplace features]

    Workflow -. optional, explicitly gated .-> Face[Smile ID sandbox submission]
    Face -. signed HTTPS callback .-> Hook[Sandbox webhook receiver]
    Workflow -. sandbox opt-in only .-> OTP[Guardian SMS OTP sandbox client]

    Demo[Render free demo blueprint] --> Web
    Demo --> DemoDB[(Synthetic SQLite in temporary storage)]
```

### Main building blocks

| Part | Responsibility | Current implementation |
|---|---|---|
| Browser pages | Student registration/status, school review, school setup | Flask templates and forms |
| JSON API | Browser-compatible endpoints for registration, profile, review, and CSV import | Flask routes; session cookie and CSRF protection |
| Authentication and security | Sign-in, password hashing, CSRF, login limits, secure production cookies, security headers | Implemented; demo and production have different configuration |
| Verification workflow | Validate input, find the school's record, record match result and review decision | Implemented |
| Relational data | Schools, users, official records, review history, audit logs, optional provider metadata, and marketplace records | SQLAlchemy models; SQLite for demo/local work; production expects MySQL |
| School review | Let an assigned school admin review only that school's students and document decisions | Implemented |
| Marketplace gate | Block non-verified users from protected student marketplace routes | Implemented and tested |
| Face provider | Allowlisted synthetic sandbox submission, consent metadata, signed callback checks, and provider-job correlation | Locally implemented and tested; externally disabled until a separately hosted hardened sandbox environment is configured |
| Guardian OTP | Send and verify a code only against an approved guardian contact | Africa's Talking sandbox path is implemented for explicit development/test opt-in only; demo/production remain hard-disabled |
| Free proof demo | Deploy synthetic app for a headmaster to inspect | Live on Render at https://student-identity-demo.onrender.com; homepage and `/healthz` checked |

### Main data objects

- **School:** tenant boundary and active/inactive directory entry.
- **User:** login identity, role, school, and account status.
- **SchoolAdmin:** assignment that authorizes a school admin for a specific school.
- **OfficialStudentRecord:** school-controlled record used for matching.
- **StudentRegistrationDetails:** information submitted during registration.
- **VerificationSession:** record-match outcome, status, reason, reviewer, and time.
- **AdminAuditLog:** trace of sensitive administrative actions.
- **OTPChallenge / BiometricConsent / FaceVerificationResult:** supporting structures exist, but real OTP delivery and face processing are not active.

## 3. Verification algorithm

The algorithm is deliberately conservative: matching a record can put an account into the pending queue, but only a school administrator can approve it.

### Student registration and matching

1. **Choose a school.** Accept only an active school.
2. **Validate fields.** Require the registration fields, enforce field-size limits, and check password length.
3. **Normalize identifiers.** Trim Student ID and index number and convert them to uppercase so letter case does not create duplicate identifiers.
4. **Check duplicates.** Reject a Student ID already used on the platform or an index number already used at that school. The database also enforces uniqueness to protect against concurrent requests.
5. **Find the official record.** Search by the submitted index number **inside the selected school only**.
6. **Compare fields.** Compare Student ID, full name, class/form, course, and house without case sensitivity; compare guardian phone exactly after trimming. Do not copy submitted values into the mismatch reason.
7. **Choose initial status.**
   - If no official record exists or any compared field differs: set **MANUAL REVIEW** and record which field categories need checking.
   - If all fields match: set **PENDING**. A match does not itself approve the student.
8. **Record the event.** Save the registration details, verification session, and audit event.
9. **Wait for the school's decision.** Only an authorized administrator assigned to the student's school can change the student's status, and every decision needs a 10–500 character reason.
10. **Enforce access.** Allow protected marketplace routes only when the student's status is **VERIFIED**.

### Pseudocode

```text
register(input):
    school = active_school(input.school_id)
    validate_required_fields_and_lengths(input)
    student_id = uppercase(trim(input.student_id))
    index_number = uppercase(trim(input.index_number))

    if student_id already belongs to any account:
        reject duplicate
    if index_number already belongs to an account in this school:
        reject duplicate

    record = official_record(school, index_number)
    if record does not exist:
        status = MANUAL_REVIEW
        reason = "No official record found"
    else:
        mismatch_categories = compare_identity_categories(record, input)
        if mismatch_categories is not empty:
            status = MANUAL_REVIEW
            reason = categories_only(mismatch_categories)
        else:
            status = PENDING
            reason = "Matched official school records"

    save account, registration, verification history, and audit event
    keep marketplace access blocked
```

### Administrator decision algorithm

1. Confirm the requester is a verified school administrator with a matching school assignment.
2. Find the target account by internal user ID, selected school ID, and student role.
3. Accept only approve, reject, manual-review, suspend, or reactivate actions.
4. Require a reason between 10 and 500 characters.
5. Save the new status, a verification-history row, and an audit event.
6. The status gate immediately reflects the new status on protected student routes.

## 4. Account-state meaning

| State | Simple meaning | Protected marketplace access |
|---|---|---|
| `PENDING` | The record matched, but a school decision is still needed. | Blocked |
| `MANUAL REVIEW` | A record is missing or details need a person to check them. | Blocked |
| `VERIFIED` | An authorized school administrator approved the account. | Allowed |
| `REJECTED` | The school declined the account and recorded a reason. | Blocked |
| `SUSPENDED` | Access has been temporarily disabled by an authorized administrator. | Blocked |

## 5. End-to-end user journeys

### Student

1. Open the registration page and select an active school.
2. Submit Student ID, index number, name, class/form, course, house, guardian phone, and password.
3. See a pending or manual-review status based on the official-record comparison.
4. View their own status and review reasons.
5. Use protected marketplace features only after the school changes the status to verified.

### School administrator

1. Sign in with an account assigned to their school.
2. Add official records manually or import a validated CSV.
3. Search and filter students within that school.
4. Review the match result and permitted details.
5. Approve, reject, suspend, reactivate, or return a student to manual review with a reason.
6. Review the school's audit log.

### Platform administrator

1. A bootstrap command creates the first platform administrator and first school.
2. The platform administrator may create a participating school and its first school administrator.
3. School record review remains the responsibility of that school's authorized staff.

## 6. API outline

The API uses the browser's session cookie. It does not use bearer tokens. POST requests require a valid CSRF token.

| Endpoint | Purpose | Current behavior |
|---|---|---|
| `POST /api/student/register` | Register and compare against selected school's record | Implemented |
| `POST /api/student/verify-record` | Return signed-in student's stored match result | Implemented |
| `POST /api/student/send-otp` | Start guardian OTP | Development/test only; explicit sandbox opt-in and matched school record required |
| `POST /api/student/verify-otp` | Check guardian OTP | Development/test only; hashed five-minute challenge, five-attempt limit; does not approve the student |
| `POST /api/student/face-verification` | Start synthetic face sandbox workflow | Exact-ID allowlist, sandbox credentials/opt-in, consent, HTTPS callback required; no real-student images |
| `GET /api/student/verification-status` | Return own status and bounded history | Implemented |
| `POST /api/student/login` | Sign in student | Implemented; rate-limited and CSRF-protected |
| `GET /api/student/profile` | Return own limited profile | Implemented; guardian phone excluded |
| `GET /api/admin/students` | Search/filter/paginate school students | Implemented; school-scoped |
| `POST /api/admin/import-students` | Validate and import school records from CSV | Implemented; audit logged |
| `POST /api/admin/approve-student` | Save school decision and reason | Implemented; role/school-scoped and audited |

## 7. Project delivery blueprint and status

### Current milestone

- 🟢 **Public demonstration milestone: complete.** The source is published on GitHub and the Render Free service is live at [student-identity-demo.onrender.com](https://student-identity-demo.onrender.com).
- 🟢 **Basic deployment check: complete.** The public homepage loaded with the synthetic-data warning and `/healthz` returned `{"status":"ok"}`.
- 🟢 **Registration-to-review demonstration: partially exercised successfully.** A synthetic registration reached **MANUAL REVIEW** because its index number had no matching official demo record, and the school admin could see it in the student list.
- 🟢 **Local end-to-end workflow test: complete.** Automated tests exercise a synthetic registration entering **MANUAL REVIEW**, blocked marketplace access, an administrator's reasoned approval, the student's updated **VERIFIED** status, and access becoming available only after approval.
- 🔵 **Full public workflow test: still in progress.** The public demo still needs a controlled synthetic admin decision and student-side status/access check. Do not treat local test results or public deployment as real-school acceptance.
- 🟢 **Provider safety boundaries: complete.** OTP requires explicit sandbox opt-in in development/test and remains disabled in demo/production. Face submissions are disabled unless an exact synthetic-ID allowlist and explicit Smile ID sandbox settings are supplied; demo and production remain blocked.
- 🔵 **Dedicated Smile ID sandbox hosting: not started.** AWS was selected as the next hosting target, but no AWS resources, public callback, privacy-notice URL, secrets, or deployment have been configured. This may incur hosting charges.

**How close is it?** The free online demo milestone is complete and ready to show. The project is **not ready for real student use**; production infrastructure, school approval, privacy/legal review, operational procedures, and school acceptance are still required. A single percentage would be misleading because those are independent launch requirements, not just coding tasks.

### Core verification product

- 🟢 **School-scoped account and official-record data model.**
- 🟢 **Safe schema upgrade path for existing data**, including a duplicate preflight before adding student index uniqueness.
- 🟢 **Student registration and field validation.**
- 🟢 **Official record matching** with unmatched/conflicting entries sent to manual review.
- 🟢 **Duplicate prevention** for platform Student ID and school-scoped index number.
- 🟢 **School-admin CSV import, record correction, search, filters, and pagination.**
- 🟢 **Reason-required review decisions**, verification history, and school audit log.
- 🟢 **Role and tenant checks** for school administrators and student review actions.
- 🟢 **Backend status gate** for protected marketplace features.
- 🟢 **Student-facing status and verification history.**
- 🟢 **Browser and JSON API flows**, session authentication, CSRF protection, login rate limits, secure password hashing, and security headers.
- 🟢 **Synthetic demo and free-host deployment**, with demo warning, generated service secrets/passwords, health check, and no committed database or face images. The Render service is live; homepage and health endpoint were checked on 9 December 2026.
- 🟢 **Automated regression suite:** all 73 tests passed on 13 December 2026. Coverage includes OTP lifecycle, sandbox-only face submission and signed callback handling, allowlist enforcement, hardened sandbox configuration, explicit schema setup, shared browser/API upload throttling, and migration behavior. Provider requests were mocked; no live SMS or biometric request was sent. Tests ran with system Python 3.9 and Flask-Limiter 3.11.0; the project's `.venv` is missing Flask-Limiter and its declared 3.12.0 dependency does not support Python 3.9.

### In progress / partly built

- 🔵 **Face-verification sandbox preparation:** The app has an allowlisted synthetic-account flow, uploads JPEGs to the Smile ID sandbox, stores consent metadata and provider job references, and accepts signed callbacks for known jobs. Image bytes are not retained in application records, but request handling may transiently buffer uploads. Results do not alter student status. Live provider credentials, provider-approved synthetic fixtures, a dedicated public HTTPS sandbox service/callback, and operational review are still outstanding.
- 🔵 **Public end-to-end demo acceptance:** Deployment is complete, and registration plus the manual-review queue have been observed with synthetic data. Still verify the admin decision flow, the student's resulting status, and that unverified accounts remain blocked from protected marketplace features.

### Not done or blocked

- 🔵 **Guardian SMS OTP sandbox validation.** The Africa's Talking sandbox client and OTP lifecycle are implemented and covered by mocked tests. No live sandbox SMS has been sent; privately configure sandbox credentials and a separate hash secret, then approve a synthetic sandbox destination before any outbound test. Production OTP remains disabled pending school/privacy and operational approval.
- 🔵 **Face verification sandbox workflow.** The local implementation is present but is not deployed. A separate `APP_ENV=sandbox` configuration now requires MySQL with verified TLS, TLS-enabled shared Redis rate limits, secure cookies, a strong secret, sandbox credentials, an exact synthetic-ID allowlist, and HTTPS callback/privacy URLs. Imports do not modify this persistent schema; setup/upgrades must be invoked explicitly after backup. Remaining: obtain sandbox credentials and provider-approved fictitious test fixtures; configure and fund an isolated host/database/Redis; set the secrets privately; complete school/privacy approval for the test process; then run a provider-approved sandbox check. Do not use the public demo or real student data.
- 🔴 **Real biometric verification.** Do not enable with real student data until school approval, privacy/legal review, guardian/minor consent rules, approved reference-image source, retention/residency decisions, and incident procedures exist.
- 🔴 **Production deployment.** Production MySQL, shared Redis, TLS/CA setup, backup plan, monitored hosting, and operational owner are not configured.
- 🔴 **Production data migration and school onboarding.** No production database has been migrated and no real official records have been imported.
- 🔴 **Privacy/retention and operational policies.** School leadership must approve data use, access roles, retention/deletion, breach response, and records handling.
- 🔴 **Real-user acceptance testing.** The current test suite uses synthetic/test data; the school must approve and run its own acceptance process before live use.
- 🔴 **Order, payment, and stock reservation.** These are intentionally outside the current identity-verification demonstration.

## 8. Suggested next steps

1. 🟢 Demonstrate the live app using only the labeled synthetic demo accounts/data: https://student-identity-demo.onrender.com.
2. 🟢 Keep the GitHub repository connected to the Render Blueprint; the current live deployment is synced to `main`.
3. 🔵 Finish the public end-to-end test with synthetic records: admin decision, student status update, and marketplace access gating. The equivalent local automated flow passes.
4. 🔴 Ask school leadership to approve the proposed real-world workflow, named staff roles, and the legal/privacy review before any live data is considered.
5. 🔵 Request Smile ID sandbox access, partner credentials, and their currently approved synthetic test assets directly from Smile ID. Do not send credentials or test images in chat.
6. 🔵 Provision and configure an isolated AWS sandbox service, database, TLS-enabled Redis rate-limit store, and publicly reachable HTTPS callback and privacy-notice URL. No resources have been created yet; confirm expected charges before provisioning. Do not enable the upload flow on the public Render demo.
7. 🔵 Obtain Smile ID sandbox credentials and provider-approved fictitious test identities/images directly from Smile ID. Configure credentials only in AWS's private secret store, then validate the allowlist, notice URL/version, callback URL, database persistence, and shared rate limits before any provider request.
8. 🔴 Keep all real student biometric collection disabled until school leadership/privacy/legal review, guardian/minor consent, retention, operational ownership, and production controls are formally approved.
9. 🔴 Back up, migrate, and validate a production database; train staff; and get formal school acceptance before real student use.

## 9. Demo safety and release boundary

The free demo is for explaining the workflow, not for operating a school service. Its SQLite file is in temporary storage and may be lost after a restart or redeploy. Free services can sleep or hit usage limits, and in-memory rate limiting is not shared across instances. Use fictional demonstration records only. Do not enter real student names, IDs, contacts, images, passwords, or school records.

**The demo proves that the software flow can be demonstrated. It does not prove legal approval, production reliability, biometric accuracy, guardian relationships, or readiness for real student use.**
