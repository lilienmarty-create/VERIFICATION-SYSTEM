# Student Identity & Verification System Requirements

## 1. Project purpose
BASEC-MARKETPLACE is a school marketplace for approved products such as provisions, foodstuffs, exercise books, textbooks and stationery. This feature ensures that a marketplace account is connected to a genuine student whose identity is checked against the school’s official records before access is granted.

This is a student identity and verification system designed for school-controlled records, optional facial verification, and multiple school tenants.

## 2. Core business rules
1. Official student records are supplied and controlled by the school.
2. Facial verification is optional and never mandatory.
3. A non-biometric alternative must always be available.
4. Students choose an active school before entering registration information; record matching and administrator access are scoped to that school.
5. The project should continue using Flask and MySQL unless inspection shows a strong reason to change.
6. The school is the trusted source of student identity information.
7. Student-entered details are never treated as proof of identity.
8. A school administrator must review mismatches, duplicates, or conflicts before approval.
9. Sensitive information must be restricted by role and school.
10. Marketplace access is controlled by backend enforcement, not only by frontend UI.

## 3. User roles
### 3.1 Student
- Creates an account using full name, index number, class/form, courses, house, and parent/guardian phone number.
- Can only access protected marketplace features after verification passes.
- May use a non-biometric route if biometric verification is not approved or is unavailable.

### 3.2 School administrator
- Imports official school records.
- Reviews verification outcomes.
- Approves, rejects, suspends, or reactivates accounts.
- Can manage classes, houses, and courses for that school.
- Should not see records from other schools.

### 3.3 Central platform administrator
- Has platform-level control only as explicitly permitted.
- Must still be restricted from directly altering school-specific records unless required and authorised.

### 3.4 Guardian
- Receives OTP verification where the school approves it.
- OTP confirms access to a phone number, not legal identity or relationship.

## 4. Student registration workflow
1. The school supplies official records through a secure CSV import or approved API.
2. A platform administrator adds each participating school and its first school administrator.
3. The student opens Create Student Account and chooses their school from the active school directory.
4. The student submits: full name, globally unique Student ID, school index number, class/form, courses/subjects, house, and parent/guardian phone number.
5. The system validates server-side inputs and looks up the student's record only within the selected school.
6. Unknown or conflicting records are flagged for that school's manual review.
7. If approved, a guardian OTP may be sent to the registered guardian number.
8. Optional face verification may be initiated only after school approval, privacy review, consents, and legal approval.
9. Only a student with the right status and required checks passes is eligible to access protected marketplace features.

## 5. Account states
| Status | Meaning | Marketplace access |
|---|---|---|
| PENDING | Registration submitted; checks incomplete | Blocked |
| VERIFIED | Required checks passed and account approved | Allowed |
| MANUAL REVIEW | Mismatch, exception, or failed check needs review | Blocked until resolved |
| REJECTED | Registration declined with reason | Blocked |
| SUSPENDED | Temporarily disabled by authorised administrator | Blocked |

Rules:
- A failed optional facial check must not automatically reject the student if an approved alternative route exists.
- Every decision must be recorded with reviewer, timestamp, and reason.

## 6. Database design
The application uses a persistent relational database through Flask-SQLAlchemy. Local trials use SQLite (`student_identity.db`); deployments can set `DATABASE_URL` to a supported production database. The tables are created from `database/models.py`, and `database/migrations.py` upgrades older databases without deleting existing rows.

### Core tables
- `schools`: school name and active/inactive status.
- `users`: login identity, password hash, role, account status, school tenant.
- `school_admins`: school administrator to school relationship.
- `official_student_records`: school-provided full name, globally unique Student ID, school index number, class, course, house, guardian phone, import source, and timestamps.
- `student_registration_details`: submitted registration fields linked to the student account and school.
- `classes`, `houses`, `courses`, `student_courses`: school-scoped catalogs and student/course association.
- `student_guardians`: guardian records linked to official student records.
- `verification_sessions`: record-match outcome, status, reason, reviewer, and timestamp.
- `otp_challenges`: hashed OTP challenge metadata (no OTP delivery configured in this prototype).
- `biometric_consents`, `face_verification_results`: consent and sandbox provider outcome metadata. Real-student face verification is not implemented or authorized.
- `marketplace_products`: products, prices, stock, and active status scoped to one school.
- `student_cart_items`: each student's selected product quantities, with one cart row per student/product.
- `admin_audit_logs`: school-scoped import, registration, and review actions.

### Important database rules
- Records use generated internal primary keys; student index numbers are not primary keys.
- Official records enforce uniqueness on `(school_id, index_number)` and globally unique Student ID.
- Each registration is checked against the selected school's official Student ID, index number, name, class, course, house, and guardian phone.
- A failed record match keeps the account in `MANUAL REVIEW` and records only which field categories need review; the reason does not copy submitted student or guardian values.
- Every school-admin verification decision requires a 10–500 character reason. Each decision is stored as a verification-history entry with reviewer, status, timestamp, and reason, and the same reason is included in the school audit log.
- Students can see their own verification history and decision reasons. An assigned school administrator can see that school's registration details and review history only.
- An assigned school administrator can browse a paginated audit log limited to that school's events.
- School administrators only import and review records belonging to their assigned school.
- School administrators may correct their school's official records only with a documented reason; changes are audited and duplicate student IDs or school index numbers remain blocked.
- Marketplace products are listed and managed within their school's tenant. Only verified students can view that school catalogue or read and modify their own cart. Cart quantities must be positive and cannot exceed current product stock.
- A cart is only a saved selection: it does not reserve stock, create an order, or process payment.
- The database seeds a clearly labeled `Demo Student` record and demo accounts
  only when `APP_ENV=development` or `APP_ENV=demo`; these are not real users.
  Production mode requires `SECRET_KEY` and does not seed demo accounts.
- Back up production data and apply schema upgrades before deployment.
- Production startup now requires `APP_ENV=production`, a `SECRET_KEY` of at
  least 32 characters, and a MySQL `DATABASE_URL`. A `mysql://` URL is
  automatically adapted to the bundled PyMySQL driver. Production cookies are
  marked Secure, HttpOnly, and SameSite=Lax; development defaults are limited
  to explicit non-production environments.
- Do not launch production with `python app.py`; the Flask development server
  is restricted to development mode. Use a WSGI server such as Gunicorn, for
  example `gunicorn --bind 0.0.0.0:$PORT app:app`, and provide production
  settings through the hosting platform's secret/environment configuration.
- Production requires `DATABASE_SSL_CA` to point to an existing AWS RDS CA
  certificate file. The app appends certificate verification and identity
  verification parameters to the MySQL connection URL.
- `.env.example` lists the production configuration names without containing
  real credentials. It is a reference only: do not run production with blank
  values, commit a populated `.env`, or store production secrets in source
  control. Configure secrets in the hosting provider's secret manager.
- Browser POST forms use CSRF tokens, logout requires POST, and public login
  pages do not display development demo credentials.
- Student, school-admin, and platform-admin login attempts are limited to five
  POST attempts per minute per client IP. Production requires shared Redis
  storage through `RATELIMIT_STORAGE_URI`; use `rediss://` when TLS is
  available.
- School-admin login and administrative actions require a corresponding
  `school_admins` assignment and a verified account status. Student review
  actions are restricted to student accounts. Platform-admin login and
  subsequent school-management requests require a verified account status.
- School administrator accounts created by the platform require at least 12
  password characters.
- HTTP responses include anti-sniffing, anti-framing, referrer-policy, and
  restrictive same-origin Content Security Policy headers. Production adds
  one-year HSTS for the current host; production hosting must still terminate
  HTTPS correctly.
- Files under `static/faces/` are not served by the application and are
  excluded from Git. Do not place real student images in the repository or
  static asset directory.
- The initial platform administrator and first school can be created with
  `flask --app app bootstrap-platform-admin`. The command prompts for
  credentials without echoing the password, requires at least 12 characters,
  refuses duplicate bootstrap accounts, and records the action in the audit
  log.
- Production app imports do not create or alter tables. Before deploying a
  production release, run `flask --app app initialize-database` once with the
  production environment configured, then run
  `flask --app app bootstrap-platform-admin` if no platform administrator
  exists. This project still has only its current hand-written schema upgrades;
  review and back up the database before every production schema change.
- A dedicated `APP_ENV=sandbox` app import also leaves its persistent schema
  unchanged. Back up the sandbox database and run
  `flask --app app initialize-database` explicitly for initial setup or schema
  upgrades. Sandbox hosting requires MySQL with CA-verified TLS and a
  `rediss://` rate-limit URI.
- A production deployment is still blocked until the account owner has an
  approved budget and the AWS app host, RDS MySQL database, Redis service, and
  RDS CA bundle are provisioned. Do not use real student data in local tests.
- For a headmaster demonstration without a budget, `render.yaml` prepares an
  optional Render Free web service. It runs with `APP_ENV=demo`, a Render-
  generated secret key and three generated demo passwords, HTTPS-only cookies,
  in-memory rate limiting, and a synthetic SQLite database under `/tmp`. Demo
  startup creates only the clearly labeled synthetic demo school/accounts; do
  not import real records. The demo banner warns visitors not to enter student
  or guardian data. Share demo passwords with the headmaster privately, not in
  public presentation materials.
- The free demo is not production hosting: the free service may sleep when
  idle, has resource/usage limits, and its filesystem is ephemeral. Demo
  changes can disappear after a restart or redeploy. Rate limits are in
  process and are not shared across instances. Do not depend on it for durable
  records, private access, or real students. See the [Render free plan
  limits](https://render.com/docs/free) and [ephemeral filesystem
  documentation](https://render.com/docs/disks).
- To publish the demo, connect this project to a GitHub repository in Render,
  select the included Blueprint (`render.yaml`), and deploy the free service.
  This workspace has no configured Git remote or Render account access, so it
  cannot publish the repository or create the hosted service on the owner's
  behalf. After Blueprint deployment, copy the public URL and retrieve the
  generated demo login passwords from the Render service's environment
  settings. The URL should be shared only as a synthetic-data demonstration.

## 7. Verification requirements
### 7.1 Official record matching
- Records are validated against school-supplied official data.
- Duplicate and conflicting records are flagged.
- The system must not approve a registration solely because the form was completed.
- Imported records must log who imported them and when.

### 7.2 Guardian OTP
- OTP is sent only to a guardian number already approved by the school.
- Codes expire and must include attempt limits.
- OTP confirms access to the phone number only.
- The full guardian number must not be exposed to unauthorized users.
- Reused plain-text OTPs must never be stored.
- The Africa's Talking client is hard-coded to its sandbox endpoint and uses only its `sandbox` username.
- OTP delivery is disabled by default and can be explicitly enabled only in `development` or `test`; `demo` and `production` always fail closed, even when credentials and the opt-in flag are set.
- A request requires a matched school record and sends only to that record's guardian phone. OTP challenges are HMAC-hashed with a dedicated `OTP_HASH_SECRET`, expire after five minutes, allow at most five attempts, and have a one-minute resend cooldown.
- OTP confirmation proves phone access only and does not change the student's school verification status. Provider tests use mocks; no live SMS has been sent.

### 7.3 Optional facial verification
- To be enabled only after school approval, privacy review, legal review, and consent.
- Alternate non-biometric verification must be available.
- Prefer not to store raw face images or templates.
- Keep only minimal provider reference, outcome, and audit metadata.
- Do not build an unreviewed face-recognition database.
- The public demo has no biometric provider configured and must not claim to perform face matching or liveness detection. Students remain pending until the school completes its review.
- The selected initial provider for sandbox evaluation is Smile ID SmartSelfie Compare. Its documented flow is an asynchronous REST API, not a hosted web session.
- The sandbox client in `verification/smile_id.py` obtains a short-lived token, submits selfie/reference images and requires 6-8 liveness frames for this app's active-liveness test path (Smile ID's API describes those frames as optional), and validates Smile ID's HMAC-SHA256 callback signature. The application does not retain image bytes in database records; web-server request handling may transiently buffer uploads.
- The Smile ID client is sandbox-only and requires `SMILE_ID_PARTNER_ID`, `SMILE_ID_API_KEY`, and an explicit `SMILE_ID_ENVIRONMENT=sandbox`; it rejects missing/non-sandbox environment settings and non-sandbox API hosts. Never put credentials in source control or use production credentials with this prototype.
- Smile ID webhook signatures are checked with constant-time HMAC comparison and timestamps older than five minutes, future-dated, or malformed are rejected. A callback route correlates only known sandbox job IDs; it records receipt state but does not approve or change student status.
- The face submission route is available only in explicit `development`/`test` mode or the separately hardened `sandbox` environment, with an exact configured synthetic test-ID allowlist. It requires a matched school record, a checkbox confirmation, JPEGs, and HTTPS notice/callback configuration. The public demo and production stay disabled.
- `APP_ENV=sandbox` requires a separate host, MySQL with CA-verified TLS, shared Redis rate-limit storage, a strong secret key, Smile ID sandbox credentials, an exact synthetic-ID allowlist, consent version, and HTTPS notice/callback URLs. It uses secure cookies, does not seed demo data, and throttles the browser submission route. Configure credentials only in that host's private secret store and use only provider-approved fictitious test fixtures. The public demo must never host this flow.
- Before any remote sandbox test, use a separate database and host, keep credentials private, obtain provider-approved fictitious test fixtures, and configure a controlled HTTPS callback. School approval alone is not permission to collect biometrics. Real-student use is not in scope and requires separate legal/privacy/security review, consent design, production architecture, and production credentials; never enable it by simply setting a flag.
- SMS OTP is available only in explicitly opted-in `development`/`test` with sandbox configuration; it is unavailable in the public demo and production. Tests mock provider HTTP; no live sandbox request has been made.
- Only Smile ID's fictitious sandbox test identities may be used for vendor testing. Real student data and images must not be sent until school/legal approval, minor/guardian requirements, reference-image authorization, retention and residency, and a safe consent flow have been confirmed.

## 12. Current prototype operation
- Start locally with `python3 app.py`; development uses SQLite unless `DATABASE_URL` is configured.
- The platform administrator can add schools and their first school administrator at `/platform/schools`.
- School administrators can add official records individually or import UTF-8 CSV files with the columns `full_name,student_id,index_number,form_class,course,house,guardian_phone`; a header-only CSV template is downloadable from the dashboard.
- School administrators can correct a school's existing official record from the dashboard with a required correction reason; corrections are restricted to the assigned school and written to the audit log.
- School administrators can search student accounts by name, student ID, index number, or class, filter by verification status, and page through student accounts and official records. Results remain limited to the administrator's assigned school.
- School administrators can browse a paginated, school-scoped audit log from the dashboard.
- Verified school administrators can add, edit, and change the availability of products from the dashboard. Verified students can browse their own school's active products and add, update, or remove cart items. No checkout, order, stock reservation, or payment flow is implemented.
- Registration matches Student ID, index number, name, class, course, house, and guardian phone against that selected school's official record; Student ID is globally unique.
- Student IDs are unique across the platform; school index numbers are unique within each school.
- Student IDs and school index numbers are trimmed and normalized to uppercase during record entry, import, correction, and student registration, so case variations do not create duplicate identities.
- A student account cannot be registered twice against the same school index number; database uniqueness and a migration protect this rule. If an existing production database already contains duplicates, the migration stops and requires an administrator to resolve them manually rather than deleting or merging accounts.
- CSV record imports are limited to 10,000 rows, validate headers and field lengths, skip incomplete/duplicate rows (including duplicates within the same file), reject malformed CSV before saving any records, and commit the valid batch with its audit event in one transaction.
- Registration audit events do not include student names, student IDs, index numbers, or guardian phone numbers.
- A guardian OTP delivery service is not configured. The prototype does not generate or display fake OTP codes.
- Automated facial matching and liveness detection are not activated in student registration or the public demo. The isolated sandbox submission is for provider-approved fictitious test accounts only and never approves a student. A school administrator remains responsible for manual/non-biometric review.
- School administrators must provide a reason when approving, rejecting, suspending, reactivating, or returning a student to manual review. Students can review status decisions in their verification history.
- The Smile ID API requirements are documented at [Compare API](https://docs.usesmileid.com/api-reference/products/smartselfie-compare/compare-a-selfie-to-an-image.md), [V3 token API](https://docs.usesmileid.com/api-reference/set-up/access.md), and [Webhook signatures](https://docs.usesmileid.com/developer-resources/essentials/verification-webhooks/receive-webhooks.md).
- Demo credentials are for local testing only and must be changed or removed before deployment.

## 8. Identity API routes
The browser-compatible JSON API uses the same Flask session cookie and CSRF protection as the HTML forms. Obtain a CSRF token from a page that renders `csrf_token()` and send it as `X-CSRFToken` on every POST request. Successful student registration and login establish the normal session cookie; API responses never return passwords or guardian phone numbers.

- `POST /api/student/register` accepts a JSON registration object, checks the selected active school's official record, creates a pending or manual-review account, writes verification history and an audit event, and signs the student in.
- `POST /api/student/verify-record` returns the signed-in student's stored record-match result and status.
- `POST /api/student/send-otp` and `POST /api/student/verify-otp` return `503` by default and in `demo`/`production`. In `development`/`test`, both require explicit sandbox opt-in and credentials; sending additionally requires a matched school record and targets only its official guardian phone. Verification does not approve the student.
- `POST /api/student/face-verification` remains `503` unless an exact synthetic student-ID allowlist, sandbox credentials, explicit sandbox opt-in, consent notice, and HTTPS callback are configured. The submit flow accepts only synthetic JPEGs and 6–8 liveness frames, stores no image bytes locally, and never changes student verification status. `POST /api/face/smile-id/callback` accepts only signed sandbox callbacks for known provider job IDs.
- `GET /api/student/verification-status` returns the signed-in student's bounded verification history.
- `POST /api/student/login` authenticates a student by Student ID and password, applying the normal session, CSRF, and rate-limit protections.
- `GET /api/student/profile` returns the signed-in student's non-guardian profile fields.
- `GET /api/admin/students` returns a paginated, searchable, school-scoped student list with optional status filtering; guardian details are excluded.
- `POST /api/admin/import-students` accepts a multipart `students_csv` UTF-8 CSV upload using the documented columns, validates and de-duplicates the batch, then audits the import.
- `POST /api/admin/approve-student` accepts JSON fields `user_id` (the internal user row ID), `action` (`approve`, `reject`, `manual_review`, `suspend`, or `reactivate`), and a 10–500 character `reason`. It stores verification history and an audit event within the administrator's school.

All protected API access validates role and school permissions on the backend. Unauthenticated API requests return JSON `401` responses, and CSRF failures return JSON `400` responses. Student API responses are limited to the authenticated student's own account.

## 9. Admin dashboard requirements
The admin area should include:
- Student overview: totals, verified accounts, pending registrations, and review cases.
- Search by full name, index number, or class.
- View permitted student details and verification status.
- Secure import of official student records with validation, duplicate detection, and import summary.
- Approve, reject, suspend, or reactivate accounts with permission checks.
- Manage classes, courses, and houses.
- View verification history and audit logs without exposing unnecessary biometric or guardian information.

## 10. Security and privacy requirements
- Use secure password hashing; never store plain-text passwords.
- Protect sessions and use rate limiting for login and OTP endpoints.
- Validate all inputs on the server.
- Use parameterized queries.
- Encrypt data in transit and protect sensitive stored data and backups.
- Restrict guardian and verification details to authorised roles.
- Enforce role-based and school-level access controls on every relevant operation.
- Log sensitive imports, approvals, and access events.
- Set retention and deletion rules.
- Do not expose secrets in source code.
- Do not expose passwords, OTPs, secret keys, or sensitive student records in logs or API responses.
- Ensure compliance review with Ghana’s Data Protection Act, 2012 (Act 843) and other applicable legal requirements, especially where minors are involved.

## 11. Suggested project structure
This is a suggested structure for adaptation to the real codebase.

- app.py
- auth/
  - student_auth.py
  - admin_auth.py
- student_identity/
  - registration.py
  - school_records.py
  - verification.py
  - guardian_verification.py
  - face_verification.py
- admin/
  - student_management.py
  - school_management.py
  - audit_logs.py
- database/
  - connection.py
  - models.py
  - migrations/
- templates/
  - student_register.html
  - student_login.html
  - student_profile.html
  - admin_students.html
- static/
- config.py
- requirements.txt
- .env

## 12. Development phases
1. Inspect the current project, database schema, authentication flow, admin dashboard, and dependencies.
2. Create the school-scoped database schema and migrations.
3. Build student registration and validation.
4. Add official record import and matching logic.
5. Add guardian OTP where approved.
6. Add optional facial verification only after approval and safeguards.
7. Build the admin review dashboard.
8. Connect student login to verification status.
9. Security and marketplace testing.

## 13. Acceptance tests
The system must demonstrate the following:
- A genuine school-supplied record can be matched.
- A missing or conflicting index number is not automatically approved.
- Duplicate accounts for the same school and index number are prevented.
- Guardian OTP only works against the approved stored contact, where enabled.
- Optional facial verification has a safe alternative.
- Pending, rejected, and suspended accounts cannot access protected marketplace functionality.
- An authorised school administrator can review only the appropriate students.
- One school’s administrator cannot access another school’s data.
- Sensitive actions are logged.
- Existing marketplace shopping features continue to work.

## 14. Final checklist
- School leadership has approved student-record usage.
- Authorised staff roles and responsibilities are defined.
- Backups exist before schema changes.
- Database design enforces school-level separation.
- A non-biometric route is available.
- Guardian contact and OTP processes have been approved.
- Biometric processing remains disabled until safeguards and approvals are complete.
- Pending, verified, manual review, rejected, and suspended states are tested.
- Marketplace access is enforced by backend logic.
- Privacy, security, retention, and incident-response procedures have been reviewed.

## 15. Implementation note
This document is a product specification and implementation record. Implemented behavior still requires production-database migration, deployment validation, privacy/legal approval, and real-user acceptance testing before use with live student data. Marketplace cart contents are not orders, and the system does not currently handle payment.
