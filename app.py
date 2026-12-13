import csv
import hashlib
import hmac
import io
import logging
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

import click
import requests
from flask import Flask, abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import LoginManager, current_user, login_required, login_user, logout_user
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFError, CSRFProtect
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from config import Config
from database.migrations import upgrade_schema
from database.models import (
    AdminAuditLog,
    BiometricConsent,
    FaceVerificationResult,
    MarketplaceProduct,
    OfficialStudentRecord,
    OTPChallenge,
    School,
    SchoolAdmin,
    StudentCartItem,
    StudentRegistrationDetails,
    User,
    VerificationSession,
    db,
)
from database.seed import seed_data
from verification.face_provider import get_face_verification_provider
from verification.smile_id import SmileIDError
from verification.sms_provider import SmsProviderError, get_sms_provider


app = Flask(__name__)
app.config.from_object(Config)
csrf = CSRFProtect(app)
limiter = Limiter(
    get_remote_address,
    app=app,
    storage_uri=app.config['RATELIMIT_STORAGE_URI'],
    default_limits=[],
)

db.init_app(app)
login_manager = LoginManager()
login_manager.login_view = 'student_login'
login_manager.init_app(app)


@login_manager.unauthorized_handler
def api_or_browser_unauthorized():
    if request.path.startswith('/api/'):
        return jsonify(error='authentication_required'), 401
    return redirect(url_for(login_manager.login_view))


OFFICIAL_RECORD_FIELD_LIMITS = {
    'full_name': 150,
    'student_id': 80,
    'index_number': 80,
    'form_class': 80,
    'course': 120,
    'house': 80,
    'guardian_phone': 40,
}
MAX_OFFICIAL_RECORD_IMPORT_ROWS = 10000
MAX_FACE_IMAGE_BYTES = 2 * 1024 * 1024
MIN_LIVENESS_IMAGES = 6
MAX_LIVENESS_IMAGES = 8
OTP_CODE_LENGTH = 6
OTP_TTL = timedelta(minutes=5)
OTP_RESEND_COOLDOWN = timedelta(minutes=1)
OTP_MAX_ATTEMPTS = 5
logger = logging.getLogger(__name__)


@app.before_request
def block_public_face_files():
    if request.path.startswith('/static/faces/'):
        abort(404)


@app.after_request
def add_security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault(
        'Content-Security-Policy',
        "default-src 'self'; base-uri 'self'; object-src 'none'; "
        "frame-ancestors 'none'; form-action 'self'",
    )
    if app.config['APP_ENV'] in {'production', 'demo', 'sandbox'}:
        response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
    return response


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


def initialize_database():
    with app.app_context():
        if app.config['APP_ENV'] in {'production', 'sandbox'}:
            return
        db.create_all()
        upgrade_schema()
        if app.config['APP_ENV'] in {'development', 'demo'}:
            seed_data()


@app.cli.command('initialize-database')
def initialize_database_command():
    """Create missing tables and apply the project's current schema upgrades."""
    db.create_all()
    upgrade_schema()
    click.echo('Database schema initialization completed.')


initialize_database()


def add_audit_log(school_id, actor_id, action, details):
    log_entry = AdminAuditLog(
        school_id=school_id,
        actor_id=actor_id,
        action=action,
        details=details,
    )
    db.session.add(log_entry)
    db.session.commit()


@app.errorhandler(CSRFError)
def handle_csrf_error(error):
    if request.path.startswith('/api/'):
        return jsonify(error='csrf_validation_failed'), 400
    return error.description, 400


def api_json_body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return None
    return body


def api_student_payload(user):
    latest = VerificationSession.query.filter_by(
        user_id=user.id,
        school_id=user.school_id,
    ).order_by(VerificationSession.created_at.desc()).first()
    return {
        'student_id': user.student_id,
        'full_name': user.full_name,
        'school_id': user.school_id,
        'status': user.status,
        'verification': {
            'record_match': latest.record_match if latest else False,
            'reason': latest.reason if latest else None,
            'reviewed_at': latest.created_at.isoformat() if latest else None,
        },
    }


def is_school_admin(user):
    if (
        not user.is_authenticated
        or user.role != 'admin'
        or user.status != 'VERIFIED'
    ):
        return False
    return SchoolAdmin.query.filter_by(
        user_id=user.id,
        school_id=user.school_id,
    ).first() is not None


def verified_student_redirect():
    if current_user.role != 'student':
        flash('Only student accounts can access this feature.', 'error')
        return redirect(url_for('admin_dashboard'))
    if current_user.status != 'VERIFIED':
        flash(
            'Your account is not yet verified. Protected marketplace access remains blocked until your school approves it.',
            'error',
        )
        return redirect(url_for('student_profile'))
    return None


def marketplace_product_form_values():
    name = request.form.get('name', '').strip()
    description = request.form.get('description', '').strip()
    raw_price = request.form.get('price', '').strip()
    raw_stock = request.form.get('stock_quantity', '').strip()
    if not name or len(name) > 120 or len(description) > 1000:
        flash(
            'Enter a product name up to 120 characters and a description up to 1,000 characters.',
            'error',
        )
        return None
    try:
        price = Decimal(raw_price)
        valid_price = (
            price.is_finite()
            and price > 0
            and price < Decimal('100000000')
            and price.quantize(Decimal('0.01')) == price
        )
    except InvalidOperation:
        price = Decimal('0')
        valid_price = False
    try:
        stock_quantity = int(raw_stock)
    except (TypeError, ValueError):
        stock_quantity = -1
    if not valid_price:
        flash('Enter a valid product price with no more than two decimal places.', 'error')
        return None
    if stock_quantity < 0 or stock_quantity > 1000000:
        flash('Stock must be a whole number between 0 and 1,000,000.', 'error')
        return None
    return name, description, price, stock_quantity


@app.cli.command('bootstrap-platform-admin')
def bootstrap_platform_admin():
    """Create the initial school and platform administrator interactively."""
    if User.query.filter_by(role='platform_admin').first():
        raise click.ClickException(
            'A platform administrator already exists; refusing to create another bootstrap account.'
        )

    school_name = click.prompt('Initial school name').strip()
    full_name = click.prompt('Platform administrator full name').strip()
    email = click.prompt('Platform administrator email').strip().lower()
    password = click.prompt(
        'Platform administrator password',
        hide_input=True,
        confirmation_prompt=True,
    )

    if not all([school_name, full_name, email]):
        raise click.ClickException('School name, administrator name, and email are required.')
    if len(password) < 12:
        raise click.ClickException('Use a platform administrator password of at least 12 characters.')
    if School.query.filter(db.func.lower(School.name) == school_name.lower()).first():
        raise click.ClickException('A school with that name already exists.')
    if User.query.filter_by(email=email).first():
        raise click.ClickException('That email address is already in use.')

    school = School(name=school_name, status='active')
    db.session.add(school)
    db.session.flush()
    identifier = uuid.uuid4().hex
    admin = User(
        username=f'platform-admin-{identifier}',
        student_id=f'PLATFORM-{identifier}',
        email=email,
        full_name=full_name,
        role='platform_admin',
        status='VERIFIED',
        school_id=school.id,
    )
    admin.set_password(password)
    db.session.add(admin)
    db.session.flush()
    db.session.add(AdminAuditLog(
        school_id=school.id,
        actor_id=admin.id,
        action='platform_admin_bootstrap',
        details='Initial school and platform administrator created through the CLI.',
    ))
    db.session.commit()
    click.echo(f'Created initial school "{school_name}" and platform administrator "{email}".')


def face_sandbox_available_for(user):
    if not _is_allowlisted_sandbox_student(user):
        return False
    try:
        return get_face_verification_provider() is not None
    except ValueError:
        logger.warning('Face sandbox configuration is invalid.')
        return False


def _is_allowlisted_sandbox_student(user):
    allowed_student_ids = app.config['FACE_SANDBOX_TEST_STUDENT_IDS']
    return user.student_id.upper() in allowed_student_ids


def _read_face_image(field_name):
    uploaded = request.files.get(field_name)
    return _read_face_image_from_upload(uploaded, field_name)


def start_sandbox_face_verification(user):
    if not _is_allowlisted_sandbox_student(user):
        return {'error': 'face_verification_disabled'}, 503
    try:
        provider = get_face_verification_provider()
    except ValueError:
        logger.warning('Face sandbox configuration is invalid.')
        return {'error': 'face_verification_disabled'}, 503
    if provider is None:
        return {'error': 'face_verification_disabled'}, 503

    latest = VerificationSession.query.filter_by(
        user_id=user.id,
        school_id=user.school_id,
    ).order_by(VerificationSession.created_at.desc()).first()
    if latest is None or not latest.record_match:
        return {'error': 'school_record_match_required'}, 403

    if request.form.get('sandbox_consent') != 'yes':
        return {'error': 'sandbox_consent_required'}, 400
    if set(request.files.keys()) != {
        'selfie_image',
        'comparison_image',
        'liveness_images',
    }:
        return {'error': 'unexpected_sandbox_upload_fields'}, 400
    liveness_uploads = request.files.getlist('liveness_images')
    if not MIN_LIVENESS_IMAGES <= len(liveness_uploads) <= MAX_LIVENESS_IMAGES:
        return {'error': 'six_to_eight_liveness_images_required'}, 400
    try:
        selfie_image = _read_face_image('selfie_image')
        comparison_image = _read_face_image('comparison_image')
        liveness_images = [
            _read_face_image_from_upload(upload, f'liveness_image_{index}')
            for index, upload in enumerate(liveness_uploads, start=1)
        ]
    except ValueError as exc:
        return {'error': 'invalid_sandbox_image', 'message': str(exc)}, 400

    reference = f'sandbox-{secrets.token_urlsafe(24)}'
    consent_version = app.config['FACE_CONSENT_VERSION']
    consent = BiometricConsent(
        user_id=user.id,
        school_id=user.school_id,
        consented=True,
        version=consent_version,
    )
    result_record = FaceVerificationResult(
        user_id=user.id,
        school_id=user.school_id,
        provider='smile_id_sandbox',
        outcome='SUBMITTING',
        reference=reference,
    )
    db.session.add_all([consent, result_record])
    db.session.commit()

    consent_data = {
        'granted': True,
        'granted_at': consent.created_at.isoformat() + 'Z',
        'notice_language': 'EN',
        'notice_privacy_policy_url': app.config['FACE_CONSENT_NOTICE_URL'],
    }
    user_details = {
        'given_names': 'Sandbox',
        'last_name': 'Test Student',
        'email': f'{reference}@example.invalid',
    }
    try:
        provider_result = provider.submit_comparison(
            selfie_image=selfie_image,
            comparison_image=comparison_image,
            comparison_image_type='PORTRAIT',
            liveness_images=liveness_images,
            consent=consent_data,
            user_details=user_details,
            callback_url=app.config['FACE_CALLBACK_URL'],
            verification_reference=reference,
        )
    except (SmileIDError, requests.RequestException, ValueError):
        result_record.outcome = 'SUBMISSION_FAILED'
        db.session.commit()
        logger.warning('Smile ID sandbox rejected a synthetic test submission.')
        return {'error': 'face_sandbox_submission_failed'}, 502

    result_record.provider_job_id = provider_result['job_id']
    result_record.outcome = 'SUBMITTED'
    db.session.commit()
    return {
        'status': 'SUBMITTED',
        'message': (
            'Synthetic sandbox submission accepted. This result does not verify '
            'or approve your school account.'
        ),
    }, 202


def _read_face_image_from_upload(uploaded, field_name):
    if uploaded is None or not uploaded.filename:
        raise ValueError(f'{field_name} is required.')
    content = uploaded.stream.read(MAX_FACE_IMAGE_BYTES + 1)
    if len(content) > MAX_FACE_IMAGE_BYTES:
        raise ValueError(f'{field_name} exceeds the 2 MB sandbox limit.')
    if (
        len(content) < 4
        or not content.startswith(b'\xff\xd8')
        or not content.endswith(b'\xff\xd9')
    ):
        raise ValueError(f'{field_name} must be a JPEG image.')
    return content


def handle_student_face_verification(user):
    sandbox_available = face_sandbox_available_for(user)
    if request.method == 'POST':
        if not sandbox_available:
            flash(
                'Face verification is not enabled. Continue with school review.',
                'warning',
            )
        else:
            result, status_code = start_sandbox_face_verification(user)
            flash(
                result.get(
                    'message',
                    'Sandbox submission could not be completed. No account status was changed.',
                ),
                'success' if status_code == 202 else 'warning',
            )
        return redirect(url_for('student_face_verification'))
    latest_face_result = FaceVerificationResult.query.filter_by(
        user_id=user.id,
        school_id=user.school_id,
        provider='smile_id_sandbox',
    ).order_by(FaceVerificationResult.created_at.desc()).first()
    return render_template(
        'face_verification.html',
        student=user,
        sandbox_available=sandbox_available,
        consent_notice_url=app.config['FACE_CONSENT_NOTICE_URL'],
        face_result=latest_face_result,
    )


@app.route('/')
def home():
    school_count = School.query.count()
    return render_template('index.html', school_count=school_count)


@app.route('/healthz')
def health_check():
    db.session.execute(select(1))
    return jsonify(status='ok')


@app.route('/student/register', methods=['GET', 'POST'])
def student_register():
    if request.method == 'POST':
        school_id = request.form.get('school_id', '').strip()
        school = School.query.filter_by(id=school_id, status='active').first()
        if school is None:
            flash('Please select an active school.', 'error')
            return render_template(
                'student_register.html',
                schools=School.query.filter_by(status='active').order_by(School.name).all(),
            )
        return redirect(url_for('student_register_school', school_id=school.id))

    return render_template(
        'student_register.html',
        schools=School.query.filter_by(status='active').order_by(School.name).all(),
    )


@app.route('/student/register/<int:school_id>', methods=['GET', 'POST'])
def student_register_school(school_id):
    school = School.query.filter_by(id=school_id, status='active').first_or_404()

    if request.method == 'POST':
        full_name = request.form.get('full_name', '').strip()
        student_id = request.form.get('student_id', '').strip().upper()
        password = request.form.get('password', '')
        index_number = request.form.get('index_number', '').strip().upper()
        form_class = request.form.get('form_class', '').strip()
        course_name = request.form.get('course', '').strip()
        house = request.form.get('house', '').strip()
        guardian_phone = request.form.get('guardian_phone', '').strip()

        missing_fields = [
            field for field, value in {
                'Full name': full_name,
                'Student ID': student_id,
                'Password': password,
                'Index number': index_number,
                'Class': form_class,
                'Course': course_name,
                'House': house,
                'Guardian phone': guardian_phone,
            }.items() if not value
        ]
        if missing_fields:
            flash(f"Please complete all fields: {', '.join(missing_fields)}", 'error')
            return render_template('student_register.html', school=school)

        oversized_fields = [
            label for label, value, limit in (
                ('Full name', full_name, OFFICIAL_RECORD_FIELD_LIMITS['full_name']),
                ('Student ID', student_id, OFFICIAL_RECORD_FIELD_LIMITS['student_id']),
                ('Index number', index_number, OFFICIAL_RECORD_FIELD_LIMITS['index_number']),
                ('Class / Form', form_class, OFFICIAL_RECORD_FIELD_LIMITS['form_class']),
                ('Course / Subject', course_name, OFFICIAL_RECORD_FIELD_LIMITS['course']),
                ('House', house, OFFICIAL_RECORD_FIELD_LIMITS['house']),
                ('Guardian phone', guardian_phone, OFFICIAL_RECORD_FIELD_LIMITS['guardian_phone']),
            )
            if len(value) > limit
        ]
        if oversized_fields:
            flash(
                f'These fields exceed their maximum length: {", ".join(oversized_fields)}.',
                'error',
            )
            return render_template('student_register.html', school=school)

        if len(password) < 8 or len(password) > 128:
            flash('Choose a password between 8 and 128 characters.', 'error')
            return render_template('student_register.html', school=school)

        if User.query.filter_by(student_id=student_id).first():
            flash('A student with that Student ID is already registered.', 'error')
            return render_template('student_register.html', school=school)

        existing_index_registration = User.query.filter_by(
            school_id=school.id,
            index_number=index_number,
        ).first()
        if existing_index_registration:
            flash(
                'An account already exists for that school index number. '
                'Contact the school administrator for help.',
                'error',
            )
            return render_template('student_register.html', school=school)

        official_record = OfficialStudentRecord.query.filter_by(
            school_id=school.id,
            index_number=index_number,
        ).first()

        mismatch_fields = []
        if official_record is None:
            mismatch_reason = (
                'No official school record was found for the submitted index number.'
            )
        else:
            comparisons = (
                ('Student ID', official_record.student_id, student_id, True),
                ('Full name', official_record.full_name, full_name, True),
                ('Class / Form', official_record.form_class, form_class, True),
                ('Course / Subject', official_record.course, course_name, True),
                ('House', official_record.house, house, True),
                ('Guardian phone', official_record.guardian_phone, guardian_phone, False),
            )
            for label, recorded_value, submitted_value, ignore_case in comparisons:
                recorded = (recorded_value or '').strip()
                submitted = submitted_value.strip()
                if ignore_case:
                    recorded = recorded.casefold()
                    submitted = submitted.casefold()
                if recorded != submitted:
                    mismatch_fields.append(label)
            mismatch_reason = (
                f"Submitted fields did not match the school record: {', '.join(mismatch_fields)}."
                if mismatch_fields
                else 'Matched official school records.'
            )
        record_match = not mismatch_fields and official_record is not None

        status = 'PENDING' if record_match else 'MANUAL REVIEW'
        user = User(
            username=student_id,
            student_id=student_id,
            index_number=index_number,
            email=None,
            full_name=full_name,
            school_id=school.id,
            role='student',
            status=status,
            face_verified=False,
        )
        user.set_password(password)
        db.session.add(user)
        db.session.flush()
        db.session.add(StudentRegistrationDetails(
            user_id=user.id,
            school_id=school.id,
            form_class=form_class,
            course=course_name,
            house=house,
            guardian_phone=guardian_phone,
        ))

        session_record = VerificationSession(
            user_id=user.id,
            school_id=school.id,
            record_match=record_match,
            status=status,
            reason=mismatch_reason,
        )
        db.session.add(session_record)
        db.session.flush()

        add_audit_log(
            school.id,
            user.id,
            'student_registration',
            f"Student registration submitted with status {status}.",
        )
        db.session.commit()

        login_user(user)
        flash('Registration received. Your school must complete verification before marketplace access is granted.', 'success')
        return redirect(url_for('student_verification_status'))

    return render_template('student_register.html', school=school)


@app.route('/student/login', methods=['GET', 'POST'])
@limiter.limit('5 per minute', methods=['POST'])
def student_login():
    if current_user.is_authenticated and current_user.role == 'student':
        return redirect(url_for('student_profile'))

    if request.method == 'POST':
        student_id = request.form.get('student_id', '').strip().upper()
        password = request.form.get('password', '')
        user = User.query.filter_by(student_id=student_id).first()

        if user and user.role == 'student' and user.check_password(password):
            login_user(user)
            if user.status != 'VERIFIED':
                flash('Your account is not yet verified. Please wait for your school to complete the verification review.', 'warning')
                return redirect(url_for('student_verification_status'))
            flash(f'Welcome back, {user.full_name}.', 'success')
            return redirect(url_for('student_profile'))

        flash('Incorrect student ID or password.', 'error')

    return render_template('student_login.html')


@app.route('/student/profile')
@login_required
def student_profile():
    if current_user.role != 'student':
        return redirect(url_for('admin_dashboard'))
    school = School.query.get(current_user.school_id)
    return render_template('student_profile.html', student=current_user, school=school)


@app.route('/student/verification-status')
@login_required
def student_verification_status():
    if current_user.role != 'student':
        return redirect(url_for('admin_dashboard'))
    verification_history = VerificationSession.query.filter_by(
        user_id=current_user.id,
        school_id=current_user.school_id,
    ).order_by(VerificationSession.created_at.desc()).all()
    reviewer_ids = {
        entry.reviewed_by for entry in verification_history if entry.reviewed_by
    }
    reviewers = {
        reviewer.id: reviewer.full_name
        for reviewer in User.query.filter(User.id.in_(reviewer_ids)).all()
    } if reviewer_ids else {}
    return render_template(
        'verification_status.html',
        student=current_user,
        session_record=verification_history[0] if verification_history else None,
        verification_history=verification_history,
        reviewers=reviewers,
        status=current_user.status,
    )


@app.route('/student/marketplace')
@login_required
def student_marketplace():
    access_redirect = verified_student_redirect()
    if access_redirect:
        return access_redirect
    products = MarketplaceProduct.query.filter_by(
        school_id=current_user.school_id,
        is_active=True,
    ).order_by(MarketplaceProduct.name).all()
    cart_count = (
        db.session.query(db.func.coalesce(db.func.sum(StudentCartItem.quantity), 0))
        .join(MarketplaceProduct, StudentCartItem.product_id == MarketplaceProduct.id)
        .filter(
            StudentCartItem.user_id == current_user.id,
            MarketplaceProduct.school_id == current_user.school_id,
        )
        .scalar()
    )
    return render_template(
        'marketplace.html',
        student=current_user,
        products=products,
        cart_count=cart_count,
    )


@app.route('/student/cart')
@login_required
def student_cart():
    access_redirect = verified_student_redirect()
    if access_redirect:
        return access_redirect
    cart_rows = (
        db.session.query(StudentCartItem, MarketplaceProduct)
        .join(MarketplaceProduct, StudentCartItem.product_id == MarketplaceProduct.id)
        .filter(
            StudentCartItem.user_id == current_user.id,
            MarketplaceProduct.school_id == current_user.school_id,
        )
        .order_by(MarketplaceProduct.name)
        .all()
    )
    cart_entries = []
    total = Decimal('0.00')
    for item, product in cart_rows:
        subtotal = product.price * item.quantity
        total += subtotal
        cart_entries.append({
            'item': item,
            'product': product,
            'subtotal': subtotal,
        })
    return render_template(
        'student_cart.html',
        cart_entries=cart_entries,
        total=total,
    )


@app.route('/student/cart/add/<int:product_id>', methods=['POST'])
@login_required
def student_cart_add(product_id):
    access_redirect = verified_student_redirect()
    if access_redirect:
        return access_redirect
    product = MarketplaceProduct.query.filter_by(
        id=product_id,
        school_id=current_user.school_id,
        is_active=True,
    ).first_or_404()
    try:
        quantity = int(request.form.get('quantity', '1'))
    except (TypeError, ValueError):
        quantity = 0
    if quantity < 1:
        flash('Enter a quantity of at least one.', 'error')
        return redirect(url_for('student_marketplace'))

    cart_item = StudentCartItem.query.filter_by(
        user_id=current_user.id,
        product_id=product.id,
    ).first()
    new_quantity = quantity + (cart_item.quantity if cart_item else 0)
    if new_quantity > product.stock_quantity:
        flash('That quantity exceeds the available stock.', 'error')
        return redirect(url_for('student_marketplace'))
    if cart_item:
        cart_item.quantity = new_quantity
    else:
        db.session.add(StudentCartItem(
            user_id=current_user.id,
            product_id=product.id,
            quantity=quantity,
        ))
    db.session.commit()
    flash(f'{product.name} added to your cart.', 'success')
    return redirect(url_for('student_marketplace'))


@app.route('/student/cart/<int:item_id>/update', methods=['POST'])
@login_required
def student_cart_update(item_id):
    access_redirect = verified_student_redirect()
    if access_redirect:
        return access_redirect
    item = (
        db.session.query(StudentCartItem)
        .join(MarketplaceProduct, StudentCartItem.product_id == MarketplaceProduct.id)
        .filter(
            StudentCartItem.id == item_id,
            StudentCartItem.user_id == current_user.id,
            MarketplaceProduct.school_id == current_user.school_id,
        )
        .first_or_404()
    )
    product = db.session.get(MarketplaceProduct, item.product_id)
    try:
        quantity = int(request.form.get('quantity', '0'))
    except (TypeError, ValueError):
        quantity = 0
    if quantity < 1 or quantity > product.stock_quantity or not product.is_active:
        flash('Choose a quantity within the available stock for an active product.', 'error')
        return redirect(url_for('student_cart'))
    item.quantity = quantity
    db.session.commit()
    flash('Cart quantity updated.', 'success')
    return redirect(url_for('student_cart'))


@app.route('/student/cart/<int:item_id>/remove', methods=['POST'])
@login_required
def student_cart_remove(item_id):
    access_redirect = verified_student_redirect()
    if access_redirect:
        return access_redirect
    item = (
        db.session.query(StudentCartItem)
        .join(MarketplaceProduct, StudentCartItem.product_id == MarketplaceProduct.id)
        .filter(
            StudentCartItem.id == item_id,
            StudentCartItem.user_id == current_user.id,
            MarketplaceProduct.school_id == current_user.school_id,
        )
        .first_or_404()
    )
    db.session.delete(item)
    db.session.commit()
    flash('Product removed from your cart.', 'success')
    return redirect(url_for('student_cart'))


@app.route('/student/face-verification', methods=['GET', 'POST'])
@login_required
@limiter.shared_limit(
    '3 per hour',
    scope='student_face_verification',
    methods=['POST'],
)
def student_face_verification():
    if current_user.role != 'student':
        return redirect(url_for('admin_dashboard'))
    return handle_student_face_verification(current_user)


@app.route('/admin/login', methods=['GET', 'POST'])
@limiter.limit('5 per minute', methods=['POST'])
def admin_login():
    if current_user.is_authenticated and current_user.role == 'admin':
        return redirect(url_for('admin_dashboard'))

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        user = User.query.filter_by(email=email).first()

        if (
            user
            and user.status == 'VERIFIED'
            and user.check_password(password)
            and is_school_admin(user)
        ):
            login_user(user)
            flash('Welcome to the school dashboard.', 'success')
            return redirect(url_for('admin_dashboard'))

        flash('Invalid administrator credentials.', 'error')

    return render_template('admin_login.html')


@app.route('/admin/dashboard')
@login_required
def admin_dashboard():
    if not is_school_admin(current_user):
        flash('Access denied. Only school administrators can use this page.', 'error')
        return redirect(url_for('student_login'))

    try:
        page = max(1, int(request.args.get('page', '1')))
    except (TypeError, ValueError):
        page = 1
    try:
        records_page = max(1, int(request.args.get('records_page', '1')))
    except (TypeError, ValueError):
        records_page = 1
    search_term = request.args.get('q', '').strip()[:100]
    status_filter = request.args.get('status', '').strip().upper()
    valid_statuses = {
        'PENDING',
        'MANUAL REVIEW',
        'VERIFIED',
        'REJECTED',
        'SUSPENDED',
    }

    school_students = User.query.filter_by(
        school_id=current_user.school_id,
        role='student',
    )
    pending_count = school_students.filter_by(status='PENDING').count()
    manual_review_count = school_students.filter_by(status='MANUAL REVIEW').count()
    verified_count = school_students.filter_by(status='VERIFIED').count()
    students_query = school_students
    if search_term:
        pattern = f'%{search_term}%'
        students_query = students_query.join(
            StudentRegistrationDetails,
            StudentRegistrationDetails.user_id == User.id,
            isouter=True,
        ).filter(db.or_(
            User.full_name.ilike(pattern),
            User.student_id.ilike(pattern),
            User.index_number.ilike(pattern),
            StudentRegistrationDetails.form_class.ilike(pattern),
        ))
    if status_filter in valid_statuses:
        students_query = students_query.filter(User.status == status_filter)
    student_pagination = students_query.order_by(
        User.created_at.desc(),
        User.id.desc(),
    ).paginate(page=page, per_page=50, error_out=False)
    students = student_pagination.items
    official_record_pagination = OfficialStudentRecord.query.filter_by(
        school_id=current_user.school_id,
    ).order_by(
        OfficialStudentRecord.full_name,
        OfficialStudentRecord.id,
    ).paginate(page=records_page, per_page=50, error_out=False)
    official_records = official_record_pagination.items
    details = {
        row.user_id: row
        for row in StudentRegistrationDetails.query.filter(
            StudentRegistrationDetails.school_id == current_user.school_id,
            StudentRegistrationDetails.user_id.in_([student.id for student in students]),
        ).all()
    }
    student_ids = [student.id for student in students]
    verification_history = {}
    reviewer_names = {}
    if student_ids:
        history_rows = VerificationSession.query.filter(
            VerificationSession.school_id == current_user.school_id,
            VerificationSession.user_id.in_(student_ids),
        ).order_by(VerificationSession.created_at.desc()).all()
        for history_row in history_rows:
            verification_history.setdefault(history_row.user_id, []).append(history_row)
        reviewer_ids = {
            entry.reviewed_by for entry in history_rows if entry.reviewed_by
        }
        if reviewer_ids:
            reviewer_names = {
                reviewer.id: reviewer.full_name
                for reviewer in User.query.filter(User.id.in_(reviewer_ids)).all()
            }
    marketplace_products = MarketplaceProduct.query.filter_by(
        school_id=current_user.school_id,
    ).order_by(MarketplaceProduct.name).all()
    return render_template(
        'admin_dashboard.html',
        students=students,
        student_pagination=student_pagination,
        official_record_pagination=official_record_pagination,
        search_term=search_term,
        status_filter=status_filter if status_filter in valid_statuses else '',
        official_records=official_records,
        verification_history=verification_history,
        reviewer_names=reviewer_names,
        marketplace_products=marketplace_products,
        registration_details=details,
        pending_count=pending_count,
        manual_review_count=manual_review_count,
        verified_count=verified_count,
    )


@app.route('/admin/audit-logs')
@login_required
def admin_audit_logs():
    if not is_school_admin(current_user):
        flash('Only verified school administrators can view audit logs.', 'error')
        return redirect(url_for('student_login'))
    try:
        page = max(1, int(request.args.get('page', '1')))
    except (TypeError, ValueError):
        page = 1
    pagination = db.paginate(
        select(AdminAuditLog)
        .where(AdminAuditLog.school_id == current_user.school_id)
        .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc()),
        page=page,
        per_page=50,
        error_out=False,
    )
    actor_ids = {entry.actor_id for entry in pagination.items}
    actor_names = {
        actor.id: actor.full_name
        for actor in User.query.filter(User.id.in_(actor_ids)).all()
    } if actor_ids else {}
    return render_template(
        'admin_audit_logs.html',
        pagination=pagination,
        actor_names=actor_names,
    )


@app.route('/admin/products', methods=['POST'])
@login_required
def admin_add_product():
    if not is_school_admin(current_user):
        flash('Only verified school administrators can manage products.', 'error')
        return redirect(url_for('student_login'))

    product_values = marketplace_product_form_values()
    if product_values is None:
        return redirect(url_for('admin_dashboard'))
    name, description, price, stock_quantity = product_values

    product = MarketplaceProduct(
        school_id=current_user.school_id,
        name=name,
        description=description,
        price=price,
        stock_quantity=stock_quantity,
    )
    db.session.add(product)
    add_audit_log(
        current_user.school_id,
        current_user.id,
        'marketplace_product_added',
        f'Added marketplace product "{name}".',
    )
    flash('Product added to your school marketplace.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/products/<int:product_id>/update', methods=['POST'])
@login_required
def admin_update_product(product_id):
    if not is_school_admin(current_user):
        flash('Only verified school administrators can manage products.', 'error')
        return redirect(url_for('student_login'))
    product = MarketplaceProduct.query.filter_by(
        id=product_id,
        school_id=current_user.school_id,
    ).first_or_404()
    product_values = marketplace_product_form_values()
    if product_values is None:
        return redirect(url_for('admin_dashboard'))
    product.name, product.description, product.price, product.stock_quantity = product_values
    add_audit_log(
        current_user.school_id,
        current_user.id,
        'marketplace_product_updated',
        f'Updated marketplace product "{product.name}".',
    )
    flash('Product details updated.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/products/<int:product_id>/availability', methods=['POST'])
@login_required
def admin_toggle_product_availability(product_id):
    if not is_school_admin(current_user):
        flash('Only verified school administrators can manage products.', 'error')
        return redirect(url_for('student_login'))
    product = MarketplaceProduct.query.filter_by(
        id=product_id,
        school_id=current_user.school_id,
    ).first_or_404()
    product.is_active = not product.is_active
    add_audit_log(
        current_user.school_id,
        current_user.id,
        'marketplace_product_availability_changed',
        f'{"Activated" if product.is_active else "Deactivated"} marketplace product "{product.name}".',
    )
    flash('Product availability updated.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/records-template')
@login_required
def admin_records_template():
    if not is_school_admin(current_user):
        flash('Only school administrators can download the records template.', 'error')
        return redirect(url_for('student_login'))

    template = io.StringIO()
    csv.writer(template).writerow([
        'full_name',
        'student_id',
        'index_number',
        'form_class',
        'course',
        'house',
        'guardian_phone',
    ])
    return send_file(
        io.BytesIO(template.getvalue().encode('utf-8')),
        mimetype='text/csv',
        as_attachment=True,
        download_name='official_student_records_template.csv',
    )


@app.route('/admin/add-student-record', methods=['POST'])
@login_required
def admin_add_student_record():
    if not is_school_admin(current_user):
        flash('Only school administrators can add official records.', 'error')
        return redirect(url_for('student_login'))

    full_name = request.form.get('full_name', '').strip()
    student_id = request.form.get('student_id', '').strip().upper()
    index_number = request.form.get('index_number', '').strip().upper()
    form_class = request.form.get('form_class', '').strip()
    course = request.form.get('course', '').strip()
    house = request.form.get('house', '').strip()
    guardian_phone = request.form.get('guardian_phone', '').strip()
    if not all([full_name, student_id, index_number, form_class, course, house, guardian_phone]):
        flash('Complete all fields to add an official student record.', 'error')
        return redirect(url_for('admin_dashboard'))
    record_values = {
        'full_name': full_name,
        'student_id': student_id,
        'index_number': index_number,
        'form_class': form_class,
        'course': course,
        'house': house,
        'guardian_phone': guardian_phone,
    }
    if any(
        len(value) > OFFICIAL_RECORD_FIELD_LIMITS[field]
        for field, value in record_values.items()
    ):
        flash('One or more official record fields exceed the permitted length.', 'error')
        return redirect(url_for('admin_dashboard'))

    existing = OfficialStudentRecord.query.filter(
        db.or_(
            db.and_(
                OfficialStudentRecord.school_id == current_user.school_id,
                OfficialStudentRecord.index_number == index_number,
            ),
            OfficialStudentRecord.student_id == student_id,
        )
    ).first()
    if existing:
        flash('That Student ID is already registered, or that index number already has a record for your school.', 'error')
        return redirect(url_for('admin_dashboard'))

    record = OfficialStudentRecord(
        school_id=current_user.school_id,
        full_name=full_name,
        student_id=student_id,
        index_number=index_number,
        form_class=form_class,
        course=course,
        house=house,
        guardian_phone=guardian_phone,
        imported_by=current_user.id,
    )
    db.session.add(record)
    db.session.flush()
    add_audit_log(
        current_user.school_id,
        current_user.id,
        'school_record_added',
        'Added an official student record.',
    )
    db.session.commit()
    flash('Official student record added. Registrations can now be checked against it.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/student-records/<int:record_id>/update', methods=['POST'])
@login_required
def admin_update_student_record(record_id):
    if not is_school_admin(current_user):
        flash('Only verified school administrators can update official records.', 'error')
        return redirect(url_for('student_login'))

    record = OfficialStudentRecord.query.filter_by(
        id=record_id,
        school_id=current_user.school_id,
    ).first_or_404()
    values = {
        'full_name': request.form.get('full_name', '').strip(),
        'student_id': request.form.get('student_id', '').strip().upper(),
        'index_number': request.form.get('index_number', '').strip().upper(),
        'form_class': request.form.get('form_class', '').strip(),
        'course': request.form.get('course', '').strip(),
        'house': request.form.get('house', '').strip(),
        'guardian_phone': request.form.get('guardian_phone', '').strip(),
    }
    if any(not value for value in values.values()):
        flash('Complete all official student record fields.', 'error')
        return redirect(url_for('admin_dashboard'))
    if any(
        len(value) > OFFICIAL_RECORD_FIELD_LIMITS[field]
        for field, value in values.items()
    ):
        flash('One or more official record fields exceed the permitted length.', 'error')
        return redirect(url_for('admin_dashboard'))

    reason = request.form.get('reason', '').strip()
    if len(reason) < 10 or len(reason) > 500:
        flash('Provide a correction reason between 10 and 500 characters.', 'error')
        return redirect(url_for('admin_dashboard'))

    duplicate = OfficialStudentRecord.query.filter(
        OfficialStudentRecord.id != record.id,
        db.or_(
            db.and_(
                OfficialStudentRecord.school_id == current_user.school_id,
                OfficialStudentRecord.index_number == values['index_number'],
            ),
            OfficialStudentRecord.student_id == values['student_id'],
        ),
    ).first()
    if duplicate:
        flash('That Student ID is already in use, or that index number already has a school record.', 'error')
        return redirect(url_for('admin_dashboard'))

    record.full_name = values['full_name']
    record.student_id = values['student_id']
    record.index_number = values['index_number']
    record.form_class = values['form_class']
    record.course = values['course']
    record.house = values['house']
    record.guardian_phone = values['guardian_phone']
    db.session.add(AdminAuditLog(
        school_id=current_user.school_id,
        actor_id=current_user.id,
        action='school_record_updated',
        details=f'Updated official student record. Reason: {reason}',
    ))
    db.session.commit()
    flash('Official student record updated and the correction was audited.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/import-students', methods=['POST'])
@login_required
def admin_import_students():
    if not is_school_admin(current_user):
        flash('Only administrators can import student records.', 'error')
        return redirect(url_for('admin_dashboard'))

    file = request.files.get('students_csv')
    if not file or not file.filename:
        flash('Please upload a CSV file with official student records.', 'error')
        return redirect(url_for('admin_dashboard'))

    try:
        file_data = file.read().decode('utf-8-sig')
    except UnicodeDecodeError:
        flash('The CSV file must use UTF-8 encoding.', 'error')
        return redirect(url_for('admin_dashboard'))
    reader = csv.DictReader(io.StringIO(file_data), strict=True)
    required_columns = {
        'full_name',
        'student_id',
        'index_number',
        'form_class',
        'course',
        'house',
        'guardian_phone',
    }
    if not reader.fieldnames:
        flash('CSV must include: full_name, student_id, index_number, form_class, course, house, guardian_phone.', 'error')
        return redirect(url_for('admin_dashboard'))
    normalized_headers = [header.strip() for header in reader.fieldnames]
    if (
        len(normalized_headers) != len(set(normalized_headers))
        or not required_columns.issubset(set(normalized_headers))
    ):
        flash('CSV must include each required column exactly once: full_name, student_id, index_number, form_class, course, house, guardian_phone.', 'error')
        return redirect(url_for('admin_dashboard'))
    reader.fieldnames = normalized_headers

    skipped = 0
    valid_records = []
    seen_student_ids = {
        value.upper()
        for value, in db.session.query(OfficialStudentRecord.student_id)
        .filter(OfficialStudentRecord.student_id.isnot(None))
        .all()
    }
    seen_index_numbers = {
        value
        for value, in db.session.query(OfficialStudentRecord.index_number)
        .filter(OfficialStudentRecord.school_id == current_user.school_id)
        .all()
    }

    try:
        for row_number, row in enumerate(reader, start=2):
            if row_number - 1 > MAX_OFFICIAL_RECORD_IMPORT_ROWS:
                flash(
                    f'CSV files may contain at most {MAX_OFFICIAL_RECORD_IMPORT_ROWS} data rows. Nothing was imported.',
                    'error',
                )
                return redirect(url_for('admin_dashboard'))
            if None in row or any(row.get(field) is None for field in required_columns):
                skipped += 1
                continue
            record_values = {
                field: (row.get(field) or '').strip()
                for field in required_columns
            }
            record_values['student_id'] = record_values['student_id'].upper()
            record_values['index_number'] = record_values['index_number'].upper()
            if not all(record_values.values()):
                skipped += 1
                continue
            if any(
                len(value) > OFFICIAL_RECORD_FIELD_LIMITS[field]
                for field, value in record_values.items()
            ):
                skipped += 1
                continue
            if (
                record_values['student_id'] in seen_student_ids
                or record_values['index_number'] in seen_index_numbers
            ):
                skipped += 1
                continue

            seen_student_ids.add(record_values['student_id'])
            seen_index_numbers.add(record_values['index_number'])
            valid_records.append(record_values)
    except csv.Error:
        flash('The uploaded file contains malformed CSV data. Nothing was imported.', 'error')
        return redirect(url_for('admin_dashboard'))

    for record_values in valid_records:
        db.session.add(OfficialStudentRecord(
            school_id=current_user.school_id,
            imported_by=current_user.id,
            **record_values,
        ))
    db.session.add(AdminAuditLog(
        school_id=current_user.school_id,
        actor_id=current_user.id,
        action='school_record_import',
        details=f'Imported {len(valid_records)} official records; skipped {skipped} invalid or duplicate rows.',
    ))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash('The import conflicted with records added concurrently. Nothing from this import was saved; review the data and retry.', 'error')
        return redirect(url_for('admin_dashboard'))
    flash(f'Imported {len(valid_records)} records; skipped {skipped} incomplete, oversized, or duplicate rows.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/admin/approve-student/<int:user_id>', methods=['POST'])
@login_required
def admin_approve_student(user_id):
    if not is_school_admin(current_user):
        flash('Only administrators can change student verification status.', 'error')
        return redirect(url_for('student_login'))

    student = User.query.filter_by(
        id=user_id,
        school_id=current_user.school_id,
        role='student',
    ).first_or_404()
    action = request.form.get('action', 'approve')
    status_map = {
        'approve': 'VERIFIED',
        'reject': 'REJECTED',
        'manual_review': 'MANUAL REVIEW',
        'suspend': 'SUSPENDED',
        'reactivate': 'VERIFIED',
    }
    if action not in status_map:
        flash('Unknown student review action.', 'error')
        return redirect(url_for('admin_dashboard'))
    review_reason = request.form.get('reason', '').strip()
    if len(review_reason) < 10 or len(review_reason) > 500:
        flash('Provide a review reason between 10 and 500 characters.', 'error')
        return redirect(url_for('admin_dashboard'))
    student.status = status_map[action]
    latest_session = VerificationSession.query.filter_by(
        user_id=student.id,
        school_id=current_user.school_id,
    ).order_by(VerificationSession.created_at.desc()).first()
    session_record = VerificationSession(
        user_id=student.id,
        school_id=current_user.school_id,
        record_match=latest_session.record_match if latest_session else False,
        status=student.status,
        reason=review_reason,
        reviewed_by=current_user.id,
    )
    db.session.add(session_record)
    db.session.add(AdminAuditLog(
        school_id=current_user.school_id,
        actor_id=current_user.id,
        action=f'student_{action}',
        details=f'Updated student account to {student.status}. Reason: {review_reason}',
    ))
    db.session.commit()
    flash(f'Student status was updated to {student.status}.', 'success')
    return redirect(url_for('admin_dashboard'))


@app.route('/platform/login', methods=['GET', 'POST'])
@limiter.limit('5 per minute', methods=['POST'])
def platform_login():
    if current_user.is_authenticated and current_user.role == 'platform_admin':
        return redirect(url_for('platform_schools'))

    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        user = User.query.filter_by(email=email, role='platform_admin').first()
        if user and user.status == 'VERIFIED' and user.check_password(password):
            login_user(user)
            return redirect(url_for('platform_schools'))
        flash('Invalid platform administrator credentials.', 'error')

    return render_template('platform_login.html')


@app.route('/platform/schools', methods=['GET', 'POST'])
@login_required
def platform_schools():
    if (
        current_user.role != 'platform_admin'
        or current_user.status != 'VERIFIED'
    ):
        flash('Access denied. Only platform administrators can manage schools.', 'error')
        return redirect(url_for('home'))

    if request.method == 'POST':
        school_name = request.form.get('school_name', '').strip()
        admin_name = request.form.get('admin_name', '').strip()
        admin_email = request.form.get('admin_email', '').strip().lower()
        admin_password = request.form.get('admin_password', '')

        if not all([school_name, admin_name, admin_email, admin_password]):
            flash('Complete all school and administrator fields.', 'error')
            return redirect(url_for('platform_schools'))
        if len(admin_password) < 12:
            flash('School administrator password must be at least 12 characters.', 'error')
            return redirect(url_for('platform_schools'))
        if School.query.filter(db.func.lower(School.name) == school_name.lower()).first():
            flash('A school with that name already exists.', 'error')
            return redirect(url_for('platform_schools'))
        if User.query.filter_by(email=admin_email).first():
            flash('That administrator email is already in use.', 'error')
            return redirect(url_for('platform_schools'))

        school = School(name=school_name, status='active')
        db.session.add(school)
        db.session.flush()
        school_admin = User(
            username=f'school-admin-{school.id}',
            student_id=f'ADMIN-{school.id}',
            email=admin_email,
            full_name=admin_name,
            role='admin',
            school_id=school.id,
            status='VERIFIED',
        )
        school_admin.set_password(admin_password)
        db.session.add(school_admin)
        db.session.flush()
        db.session.add(SchoolAdmin(
            school_id=school.id,
            user_id=school_admin.id,
            full_name=admin_name,
        ))
        db.session.add(AdminAuditLog(
            school_id=school.id,
            actor_id=current_user.id,
            action='school_created',
            details=f'Platform administrator created school {school_name} and its initial school administrator.',
        ))
        db.session.commit()
        flash(f'{school_name} and its school administrator have been added.', 'success')
        return redirect(url_for('platform_schools'))

    schools = School.query.order_by(School.name).all()
    return render_template('platform_schools.html', schools=schools)


@app.route('/logout', methods=['POST'])
def logout():
    logout_user()
    flash('You have been logged out.', 'success')
    return redirect(url_for('home'))


@app.route('/api/student/register', methods=['POST'])
def api_student_register():
    body = api_json_body()
    if body is None:
        return jsonify(error='expected_json_object'), 400
    try:
        school_id = int(body.get('school_id'))
    except (TypeError, ValueError):
        return jsonify(error='invalid_school_id'), 400
    school = School.query.filter_by(id=school_id, status='active').first()
    if school is None:
        return jsonify(error='active_school_not_found'), 404

    string_fields = (
        'full_name', 'student_id', 'password', 'index_number',
        'form_class', 'course', 'house', 'guardian_phone',
    )
    if any(not isinstance(body.get(field), str) for field in string_fields):
        return jsonify(error='registration_fields_must_be_strings'), 400
    fields = {
        'full_name': body['full_name'].strip(),
        'student_id': body['student_id'].strip().upper(),
        'password': body['password'],
        'index_number': body['index_number'].strip().upper(),
        'form_class': body['form_class'].strip(),
        'course': body['course'].strip(),
        'house': body['house'].strip(),
        'guardian_phone': body['guardian_phone'].strip(),
    }
    if not all(fields.values()):
        return jsonify(error='all_registration_fields_are_required'), 400
    for name in ('full_name', 'student_id', 'index_number', 'form_class', 'course', 'house', 'guardian_phone'):
        if len(fields[name]) > OFFICIAL_RECORD_FIELD_LIMITS[name]:
            return jsonify(error='registration_field_too_long', field=name), 400
    if not 8 <= len(fields['password']) <= 128:
        return jsonify(error='password_length_must_be_between_8_and_128'), 400
    if User.query.filter_by(student_id=fields['student_id']).first():
        return jsonify(error='student_id_already_registered'), 409
    if User.query.filter_by(
        school_id=school.id,
        index_number=fields['index_number'],
    ).first():
        return jsonify(error='school_index_number_already_registered'), 409

    record = OfficialStudentRecord.query.filter_by(
        school_id=school.id,
        index_number=fields['index_number'],
    ).first()
    comparisons = (
        ('Student ID', record.student_id if record else '', fields['student_id'], True),
        ('Full name', record.full_name if record else '', fields['full_name'], True),
        ('Class / Form', record.form_class if record else '', fields['form_class'], True),
        ('Course / Subject', record.course if record else '', fields['course'], True),
        ('House', record.house if record else '', fields['house'], True),
        ('Guardian phone', record.guardian_phone if record else '', fields['guardian_phone'], False),
    )
    mismatch_fields = [
        label for label, recorded, submitted, ignore_case in comparisons
        if (
            (recorded or '').strip().casefold() != submitted.casefold()
            if ignore_case else (recorded or '').strip() != submitted
        )
    ]
    record_match = record is not None and not mismatch_fields
    status = 'PENDING' if record_match else 'MANUAL REVIEW'
    reason = (
        'Matched official school records.'
        if record_match
        else (
            f"Submitted fields did not match the school record: {', '.join(mismatch_fields)}."
            if record else 'No official school record was found for the submitted index number.'
        )
    )
    user = User(
        username=fields['student_id'],
        student_id=fields['student_id'],
        index_number=fields['index_number'],
        full_name=fields['full_name'],
        school_id=school.id,
        role='student',
        status=status,
        face_verified=False,
    )
    user.set_password(fields['password'])
    db.session.add(user)
    try:
        db.session.flush()
        db.session.add(StudentRegistrationDetails(
            user_id=user.id,
            school_id=school.id,
            form_class=fields['form_class'],
            course=fields['course'],
            house=fields['house'],
            guardian_phone=fields['guardian_phone'],
        ))
        db.session.add(VerificationSession(
            user_id=user.id,
            school_id=school.id,
            record_match=record_match,
            status=status,
            reason=reason,
        ))
        db.session.add(AdminAuditLog(
            school_id=school.id,
            actor_id=user.id,
            action='student_registration',
            details=f'Student registration submitted with status {status}.',
        ))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify(error='student_id_or_school_index_number_already_registered'), 409

    login_user(user)
    return jsonify(student=api_student_payload(user)), 201


@app.route('/api/student/verify-record', methods=['POST'])
@login_required
def api_student_verify_record():
    if current_user.role != 'student':
        return jsonify(error='student_account_required'), 403
    latest = VerificationSession.query.filter_by(
        user_id=current_user.id,
        school_id=current_user.school_id,
    ).order_by(VerificationSession.created_at.desc()).first()
    if latest is None:
        return jsonify(error='registration_record_not_found'), 404
    return jsonify(
        status=current_user.status,
        record_match=latest.record_match,
        reason=latest.reason,
    )


@app.route('/api/student/send-otp', methods=['POST'])
@login_required
@limiter.limit('5 per minute')
def api_student_send_otp():
    if current_user.role != 'student':
        return jsonify(error='student_account_required'), 403
    provider = get_sms_provider()
    if provider is None:
        return jsonify(error='otp_delivery_not_configured'), 503

    latest = VerificationSession.query.filter_by(
        user_id=current_user.id,
        school_id=current_user.school_id,
    ).order_by(VerificationSession.created_at.desc()).first()
    if (
        latest is None
        or not latest.record_match
        or current_user.status not in {'PENDING', 'VERIFIED'}
    ):
        return jsonify(error='school_record_match_required'), 403

    record = OfficialStudentRecord.query.filter_by(
        school_id=current_user.school_id,
        index_number=current_user.index_number,
    ).first()
    if record is None or not record.guardian_phone:
        return jsonify(error='registered_guardian_contact_unavailable'), 403

    now = datetime.utcnow()
    recent_challenge = OTPChallenge.query.filter_by(
        user_id=current_user.id,
        session_id=latest.id,
    ).order_by(OTPChallenge.created_at.desc()).first()
    if (
        recent_challenge is not None
        and recent_challenge.created_at is not None
        and recent_challenge.created_at > now - OTP_RESEND_COOLDOWN
    ):
        return jsonify(error='otp_resend_cooldown'), 429

    code = f'{secrets.randbelow(10 ** OTP_CODE_LENGTH):0{OTP_CODE_LENGTH}d}'
    message = f'Your school verification code is {code}. It expires in 5 minutes.'
    challenge = OTPChallenge(
        user_id=current_user.id,
        session_id=latest.id,
        guardian_phone=record.guardian_phone,
        otp_hash='',
        expires_at=now + OTP_TTL,
        attempts=0,
    )
    OTPChallenge.query.filter_by(
        user_id=current_user.id,
        verified=False,
    ).update({'expires_at': now})
    db.session.add(challenge)
    db.session.flush()
    challenge.otp_hash = _hash_otp(challenge.id, current_user.id, code)
    db.session.commit()
    try:
        provider.send_sms(
            phone_number=record.guardian_phone,
            message=message,
        )
    except SmsProviderError:
        challenge.expires_at = datetime.utcnow()
        db.session.commit()
        logger.warning('Sandbox SMS provider rejected a student OTP request.')
        return jsonify(error='otp_delivery_failed'), 502

    return jsonify(
        message='A verification code was sent to the guardian contact on the school record.',
        expires_in_seconds=int(OTP_TTL.total_seconds()),
    ), 200


@app.route('/api/student/verify-otp', methods=['POST'])
@login_required
@limiter.limit('5 per minute')
def api_student_verify_otp():
    if current_user.role != 'student':
        return jsonify(error='student_account_required'), 403
    if get_sms_provider() is None:
        return jsonify(error='otp_delivery_not_configured'), 503

    body = api_json_body()
    code = body.get('code') if body else None
    if not isinstance(code, str) or not re.fullmatch(r'\d{6}', code):
        return jsonify(error='invalid_otp_code'), 400

    challenge = OTPChallenge.query.filter_by(
        user_id=current_user.id,
        verified=False,
    ).order_by(OTPChallenge.created_at.desc()).first()
    if challenge is None:
        return jsonify(error='otp_challenge_not_found'), 404

    now = datetime.utcnow()
    if challenge.expires_at <= now or challenge.attempts >= OTP_MAX_ATTEMPTS:
        challenge.expires_at = now
        db.session.commit()
        return jsonify(error='otp_challenge_expired'), 400

    challenge.attempts += 1
    expected_hash = _hash_otp(challenge.id, current_user.id, code)
    if not hmac.compare_digest(challenge.otp_hash, expected_hash):
        if challenge.attempts >= OTP_MAX_ATTEMPTS:
            challenge.expires_at = now
        db.session.commit()
        return jsonify(error='invalid_otp_code'), 400

    challenge.verified = True
    db.session.commit()
    return jsonify(
        verified=True,
        status=current_user.status,
        message='Phone access confirmed. School review is still required for verification.',
    ), 200


def _hash_otp(challenge_id, user_id, code):
    secret_key = app.config['OTP_HASH_SECRET'].encode('utf-8')
    message = f'{challenge_id}:{user_id}:{code}'.encode('utf-8')
    return hmac.new(secret_key, message, hashlib.sha256).hexdigest()


@app.route('/api/student/face-verification', methods=['POST'])
@login_required
@limiter.shared_limit(
    '3 per hour',
    scope='student_face_verification',
)
def api_student_face_verification():
    if current_user.role != 'student':
        return jsonify(error='student_account_required'), 403
    result, status_code = start_sandbox_face_verification(current_user)
    return jsonify(result), status_code


@app.route('/api/face/smile-id/callback', methods=['POST'])
@csrf.exempt
@limiter.limit('30 per minute')
def api_smile_id_face_callback():
    if (
        app.config['APP_ENV'] not in {'development', 'test', 'sandbox'}
        or not app.config['FACE_SANDBOX_ENABLED']
        or app.config['SMILE_ID_ENVIRONMENT'] != 'sandbox'
    ):
        return jsonify(error='face_verification_disabled'), 503
    try:
        provider = get_face_verification_provider()
    except ValueError:
        logger.warning('Smile ID sandbox callback configuration is invalid.')
        return jsonify(error='face_verification_disabled'), 503
    if provider is None:
        return jsonify(error='face_verification_disabled'), 503

    signature = request.headers.get('Response-Signature', '')
    timestamp = request.headers.get('Response-Timestamp', '')
    if not provider.verify_webhook_signature(
        timestamp=timestamp,
        signature=signature,
    ):
        return jsonify(error='invalid_provider_signature'), 401

    job_id = request.headers.get('smileid-job-id')
    payload = request.get_json(silent=True)
    if not job_id or not isinstance(payload, dict):
        return jsonify(error='invalid_provider_callback'), 400
    result_record = FaceVerificationResult.query.filter_by(
        provider='smile_id_sandbox',
        provider_job_id=job_id,
    ).first()
    if result_record is None:
        return jsonify(error='unknown_provider_job'), 404

    result_record.outcome = 'RESULT_RECEIVED'
    db.session.commit()
    return jsonify(accepted=True), 200


@app.route('/api/student/verification-status')
@login_required
def api_student_verification_status():
    if current_user.role != 'student':
        return jsonify(error='student_account_required'), 403
    history = VerificationSession.query.filter_by(
        user_id=current_user.id,
        school_id=current_user.school_id,
    ).order_by(VerificationSession.created_at.desc()).limit(100).all()
    return jsonify(
        student_id=current_user.student_id,
        status=current_user.status,
        history=[
            {
                'status': entry.status,
                'record_match': entry.record_match,
                'reason': entry.reason,
                'created_at': entry.created_at.isoformat(),
            }
            for entry in history
        ],
    )


@app.route('/api/student/login', methods=['POST'])
@limiter.limit('5 per minute')
def api_student_login():
    body = api_json_body()
    if body is None:
        return jsonify(error='expected_json_object'), 400
    student_id = str(body.get('student_id', '')).strip().upper()
    password = body.get('password', '')
    if not student_id or not isinstance(password, str):
        return jsonify(error='student_id_and_password_are_required'), 400
    user = User.query.filter_by(student_id=student_id, role='student').first()
    if user is None or not user.check_password(password):
        return jsonify(error='invalid_credentials'), 401
    login_user(user)
    return jsonify(student=api_student_payload(user))


@app.route('/api/student/profile')
@login_required
def api_student_profile():
    if current_user.role != 'student':
        return jsonify(error='student_account_required'), 403
    details = StudentRegistrationDetails.query.filter_by(
        user_id=current_user.id,
        school_id=current_user.school_id,
    ).first()
    return jsonify(
        student_id=current_user.student_id,
        full_name=current_user.full_name,
        school_id=current_user.school_id,
        status=current_user.status,
        form_class=details.form_class if details else None,
        course=details.course if details else None,
        house=details.house if details else None,
    )


@app.route('/api/admin/students')
@login_required
def api_admin_students():
    if not is_school_admin(current_user):
        return jsonify(error='verified_school_admin_required'), 403
    try:
        page = max(1, int(request.args.get('page', '1')))
    except (TypeError, ValueError):
        page = 1
    query = User.query.filter_by(
        school_id=current_user.school_id,
        role='student',
    )
    search = request.args.get('q', '').strip()[:100]
    status = request.args.get('status', '').strip().upper()
    if search:
        pattern = f'%{search}%'
        query = query.join(
            StudentRegistrationDetails,
            StudentRegistrationDetails.user_id == User.id,
            isouter=True,
        ).filter(db.or_(
            User.full_name.ilike(pattern),
            User.student_id.ilike(pattern),
            User.index_number.ilike(pattern),
            StudentRegistrationDetails.form_class.ilike(pattern),
        ))
    if status in {'PENDING', 'MANUAL REVIEW', 'VERIFIED', 'REJECTED', 'SUSPENDED'}:
        query = query.filter(User.status == status)
    pagination = query.order_by(User.created_at.desc(), User.id.desc()).paginate(
        page=page,
        per_page=50,
        error_out=False,
    )
    return jsonify(
        page=pagination.page,
        pages=pagination.pages,
        total=pagination.total,
        students=[
            {
                'id': student.id,
                'student_id': student.student_id,
                'index_number': student.index_number,
                'full_name': student.full_name,
                'status': student.status,
            }
            for student in pagination.items
        ],
    )


@app.route('/api/admin/import-students', methods=['POST'])
@login_required
def api_admin_import_students():
    if not is_school_admin(current_user):
        return jsonify(error='verified_school_admin_required'), 403
    uploaded = request.files.get('students_csv')
    if uploaded is None or not uploaded.filename:
        return jsonify(error='students_csv_file_required'), 400
    try:
        contents = uploaded.read().decode('utf-8-sig')
        reader = csv.DictReader(io.StringIO(contents), strict=True)
        required = {
            'full_name', 'student_id', 'index_number', 'form_class',
            'course', 'house', 'guardian_phone',
        }
        if not reader.fieldnames:
            return jsonify(error='csv_headers_required'), 400
        headers = [header.strip() for header in reader.fieldnames]
        if len(headers) != len(set(headers)) or not required.issubset(headers):
            return jsonify(error='invalid_csv_headers'), 400
        reader.fieldnames = headers
        rows = list(reader)
    except (UnicodeDecodeError, csv.Error):
        return jsonify(error='invalid_utf8_or_malformed_csv'), 400
    if len(rows) > MAX_OFFICIAL_RECORD_IMPORT_ROWS:
        return jsonify(error='csv_row_limit_exceeded', maximum=MAX_OFFICIAL_RECORD_IMPORT_ROWS), 413

    seen_student_ids = {
        value.upper() for value, in db.session.query(OfficialStudentRecord.student_id)
        .filter(OfficialStudentRecord.student_id.isnot(None)).all()
    }
    seen_index_numbers = {
        value for value, in db.session.query(OfficialStudentRecord.index_number)
        .filter_by(school_id=current_user.school_id).all()
    }
    valid_records = []
    skipped = 0
    for row in rows:
        if None in row or any(row.get(field) is None for field in required):
            skipped += 1
            continue
        values = {field: (row.get(field) or '').strip() for field in required}
        values['student_id'] = values['student_id'].upper()
        values['index_number'] = values['index_number'].upper()
        if not all(values.values()) or any(
            len(value) > OFFICIAL_RECORD_FIELD_LIMITS[field]
            for field, value in values.items()
        ):
            skipped += 1
            continue
        if (
            values['student_id'] in seen_student_ids
            or values['index_number'] in seen_index_numbers
        ):
            skipped += 1
            continue
        seen_student_ids.add(values['student_id'])
        seen_index_numbers.add(values['index_number'])
        valid_records.append(values)
    db.session.add_all([
        OfficialStudentRecord(
            school_id=current_user.school_id,
            imported_by=current_user.id,
            **values,
        )
        for values in valid_records
    ])
    db.session.add(AdminAuditLog(
        school_id=current_user.school_id,
        actor_id=current_user.id,
        action='school_record_import',
        details=f'Imported {len(valid_records)} official records; skipped {skipped} invalid or duplicate rows.',
    ))
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify(error='import_conflicted_with_concurrent_records'), 409
    return jsonify(imported=len(valid_records), skipped=skipped), 201


@app.route('/api/admin/approve-student', methods=['POST'])
@login_required
def api_admin_approve_student():
    if not is_school_admin(current_user):
        return jsonify(error='verified_school_admin_required'), 403
    body = api_json_body()
    if body is None:
        return jsonify(error='expected_json_object'), 400
    try:
        student_id = int(body.get('user_id'))
    except (TypeError, ValueError):
        return jsonify(error='invalid_user_id'), 400
    action = body.get('action')
    if not isinstance(action, str):
        return jsonify(error='invalid_review_action'), 400
    status_map = {
        'approve': 'VERIFIED',
        'reject': 'REJECTED',
        'manual_review': 'MANUAL REVIEW',
        'suspend': 'SUSPENDED',
        'reactivate': 'VERIFIED',
    }
    reason_value = body.get('reason')
    if not isinstance(reason_value, str):
        return jsonify(error='review_reason_must_be_text'), 400
    reason = reason_value.strip()
    if action not in status_map:
        return jsonify(error='invalid_review_action'), 400
    if not 10 <= len(reason) <= 500:
        return jsonify(error='review_reason_must_be_10_to_500_characters'), 400
    student = User.query.filter_by(
        id=student_id,
        school_id=current_user.school_id,
        role='student',
    ).first()
    if student is None:
        return jsonify(error='student_not_found'), 404
    latest = VerificationSession.query.filter_by(
        user_id=student.id,
        school_id=current_user.school_id,
    ).order_by(VerificationSession.created_at.desc()).first()
    student.status = status_map[action]
    db.session.add(VerificationSession(
        user_id=student.id,
        school_id=current_user.school_id,
        record_match=latest.record_match if latest else False,
        status=student.status,
        reason=reason,
        reviewed_by=current_user.id,
    ))
    db.session.add(AdminAuditLog(
        school_id=current_user.school_id,
        actor_id=current_user.id,
        action=f'student_{action}',
        details=f'Updated student account to {student.status}. Reason: {reason}',
    ))
    db.session.commit()
    return jsonify(student_id=student.student_id, status=student.status)


if __name__ == '__main__':
    if app.config['APP_ENV'] != 'development':
        raise RuntimeError(
            'The Flask development server is disabled outside development. '
            'Run the application with a production WSGI server.'
        )
    app.run(debug=True, host='127.0.0.1', port=int(os.getenv('PORT', '5001')))
