import io
import os
import unittest
import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest import mock

# Keep the module-level Flask app and its seed data out of the local database.
os.environ["DATABASE_URL"] = "sqlite://"
os.environ["APP_ENV"] = "development"

from app import app, initialize_database, limiter
from database.models import (
    AdminAuditLog,
    MarketplaceProduct,
    OfficialStudentRecord,
    School,
    SchoolAdmin,
    StudentRegistrationDetails,
    StudentCartItem,
    User,
    VerificationSession,
    db,
)
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session
from database.migrations import upgrade_schema
from verification.face_provider import get_face_verification_provider


class StudentDatabaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        app.config.update(
            TESTING=True,
            WTF_CSRF_ENABLED=False,
            RATELIMIT_ENABLED=False,
        )
        limiter.reset()
        with app.app_context():
            self.school_id = School.query.filter_by(name='BASEC Academy').one().id
        self.suffix = uuid.uuid4().hex[:8].upper()
        self.student_id = f'TEST-ST-{self.suffix}'
        self.index_number = f'TEST-IDX-{self.suffix}'
        self.name = f'Test Student {self.suffix}'

    def create_student(self, status='VERIFIED', account_tag='primary'):
        with app.app_context():
            account_suffix = f'{self.suffix}-{status.lower()}-{account_tag}'
            student_id = f'CART-STUDENT-{self.suffix}-{status.upper()}-{account_tag.upper()}'
            student = User(
                username=f'cart-student-{account_suffix}',
                student_id=student_id,
                full_name=self.name,
                role='student',
                status=status,
                school_id=self.school_id,
            )
            student.set_password('cart-student-password')
            db.session.add(student)
            db.session.commit()
            return student.student_id

    def login_student(self, status='VERIFIED', account_tag='primary'):
        student_id = self.create_student(status, account_tag)
        client = app.test_client()
        response = client.post('/student/login', data={
            'student_id': student_id,
            'password': 'cart-student-password',
        })
        self.assertEqual(response.status_code, 302)
        return client

    def create_product(self, school_id=None, stock=5, active=True):
        with app.app_context():
            product = MarketplaceProduct(
                school_id=school_id or self.school_id,
                name=f'Product {self.suffix}',
                description='Test product',
                price=Decimal('12.50'),
                stock_quantity=stock,
                is_active=active,
            )
            db.session.add(product)
            db.session.commit()
            return product.id

    def test_verified_student_can_add_update_and_remove_school_cart_items(self):
        product_id = self.create_product(stock=3)
        student = self.login_student()

        marketplace = student.get('/student/marketplace')
        self.assertEqual(marketplace.status_code, 200)
        self.assertIn(f'Product {self.suffix}'.encode(), marketplace.data)

        added = student.post(
            f'/student/cart/add/{product_id}',
            data={'quantity': '2'},
        )
        self.assertEqual(added.status_code, 302)
        with app.app_context():
            item = StudentCartItem.query.filter_by(product_id=product_id).one()
            item_id = item.id
            self.assertEqual(item.quantity, 2)

        over_stock = student.post(
            f'/student/cart/add/{product_id}',
            data={'quantity': '2'},
        )
        self.assertEqual(over_stock.status_code, 302)
        cart = student.get('/student/cart')
        self.assertEqual(cart.status_code, 200)
        self.assertIn(b'25.00', cart.data)

        updated = student.post(
            f'/student/cart/{item_id}/update',
            data={'quantity': '3'},
        )
        self.assertEqual(updated.status_code, 302)
        with app.app_context():
            item = db.session.get(StudentCartItem, item_id)
            self.assertEqual(item.quantity, 3)

        invalid_update = student.post(
            f'/student/cart/{item_id}/update',
            data={'quantity': '4'},
        )
        self.assertEqual(invalid_update.status_code, 302)
        with app.app_context():
            item = db.session.get(StudentCartItem, item_id)
            self.assertEqual(item.quantity, 3)

        removed = student.post(f'/student/cart/{item_id}/remove')
        self.assertEqual(removed.status_code, 302)
        with app.app_context():
            self.assertIsNone(db.session.get(StudentCartItem, item_id))

    def test_student_marketplace_and_cart_are_limited_to_verified_school(self):
        other_school_id = self.create_other_school()
        foreign_product_id = self.create_product(school_id=other_school_id)
        student = self.login_student()

        marketplace = student.get('/student/marketplace')
        self.assertEqual(marketplace.status_code, 200)
        self.assertNotIn(f'Product {self.suffix}'.encode(), marketplace.data)
        add_foreign_product = student.post(
            f'/student/cart/add/{foreign_product_id}',
            data={'quantity': '1'},
        )
        self.assertEqual(add_foreign_product.status_code, 404)

        pending_student = self.login_student(status='PENDING')
        self.assertNotEqual(pending_student.get('/student/marketplace').status_code, 200)
        self.assertNotEqual(pending_student.get('/student/cart').status_code, 200)

    def test_student_cannot_read_or_change_another_students_cart(self):
        product_id = self.create_product()
        owner = self.login_student(account_tag='owner')
        added = owner.post(
            f'/student/cart/add/{product_id}',
            data={'quantity': '1'},
        )
        self.assertEqual(added.status_code, 302)
        with app.app_context():
            item_id = StudentCartItem.query.filter_by(product_id=product_id).one().id

        other_student = self.login_student(account_tag='other')
        cart = other_student.get('/student/cart')
        self.assertEqual(cart.status_code, 200)
        self.assertNotIn(f'Product {self.suffix}'.encode(), cart.data)
        update = other_student.post(
            f'/student/cart/{item_id}/update',
            data={'quantity': '2'},
        )
        remove = other_student.post(f'/student/cart/{item_id}/remove')
        self.assertEqual(update.status_code, 404)
        self.assertEqual(remove.status_code, 404)
        with app.app_context():
            item = db.session.get(StudentCartItem, item_id)
            self.assertEqual(item.quantity, 1)

    def create_other_school(self):
        with app.app_context():
            school = School(name=f'Cart Test School {self.suffix}', status='active')
            db.session.add(school)
            db.session.commit()
            return school.id

    def test_school_admin_can_manage_only_valid_products(self):
        admin = app.test_client()
        login = admin.post('/admin/login', data={
            'email': 'admin@basec.local',
            'password': 'admin123',
        })
        self.assertEqual(login.status_code, 302)

        invalid_price = admin.post('/admin/products', data={
            'name': 'Invalid price product',
            'price': '1.999',
            'stock_quantity': '3',
        })
        self.assertEqual(invalid_price.status_code, 302)
        with app.app_context():
            self.assertIsNone(MarketplaceProduct.query.filter_by(name='Invalid price product').first())

        added = admin.post('/admin/products', data={
            'name': f'Admin Product {self.suffix}',
            'description': 'School listing',
            'price': '8.25',
            'stock_quantity': '4',
        })
        self.assertEqual(added.status_code, 302)
        with app.app_context():
            product = MarketplaceProduct.query.filter_by(
                name=f'Admin Product {self.suffix}',
            ).one()
            product_id = product.id
            self.assertEqual(product.school_id, self.school_id)
            self.assertEqual(product.price, Decimal('8.25'))
            product_log = AdminAuditLog.query.filter_by(
                action='marketplace_product_added',
            ).one()
            self.assertIn(product.name, product_log.details)

        updated = admin.post(
            f'/admin/products/{product_id}/update',
            data={
                'name': f'Updated Product {self.suffix}',
                'description': 'Updated description',
                'price': '9.75',
                'stock_quantity': '12',
            },
        )
        self.assertEqual(updated.status_code, 302)
        with app.app_context():
            product = db.session.get(MarketplaceProduct, product_id)
            self.assertEqual(product.name, f'Updated Product {self.suffix}')
            self.assertEqual(product.description, 'Updated description')
            self.assertEqual(product.price, Decimal('9.75'))
            self.assertEqual(product.stock_quantity, 12)
            update_log = AdminAuditLog.query.filter_by(
                action='marketplace_product_updated',
            ).one()
            self.assertIn(product.name, update_log.details)

        other_school_id = self.create_other_school()
        foreign_product_id = self.create_product(school_id=other_school_id)
        forbidden_update = admin.post(
            f'/admin/products/{foreign_product_id}/update',
            data={
                'name': 'Unauthorized update',
                'description': '',
                'price': '1.00',
                'stock_quantity': '1',
            },
        )
        self.assertEqual(forbidden_update.status_code, 404)
        forbidden_toggle = admin.post(
            f'/admin/products/{foreign_product_id}/availability',
        )
        self.assertEqual(forbidden_toggle.status_code, 404)

        toggle = admin.post(f'/admin/products/{product_id}/availability')
        self.assertEqual(toggle.status_code, 302)
        with app.app_context():
            product = db.session.get(MarketplaceProduct, product_id)
            self.assertFalse(product.is_active)
            availability_log = AdminAuditLog.query.filter_by(
                action='marketplace_product_availability_changed',
            ).one()
            self.assertIn(product.name, availability_log.details)

    def test_registration_matches_school_record_and_admin_approval_gates_access(self):
        admin = app.test_client()
        response = admin.post('/admin/login', data={
            'email': 'admin@basec.local',
            'password': 'admin123',
        })
        self.assertEqual(response.status_code, 302)

        response = admin.post('/admin/add-student-record', data={
            'full_name': self.name,
            'student_id': self.student_id,
            'index_number': self.index_number.lower(),
            'form_class': 'Form 2',
            'course': 'Science',
            'house': 'House 1',
            'guardian_phone': '+233000000001',
        })
        self.assertEqual(response.status_code, 302)

        student = app.test_client()
        response = student.post('/student/register', data={'school_id': str(self.school_id)})
        self.assertEqual(response.status_code, 302)
        registration_url = response.location
        response = student.post(registration_url, data={
            'full_name': self.name,
            'student_id': self.student_id,
            'password': 'trial-password-123',
            'index_number': self.index_number,
            'form_class': 'Form 2',
            'course': 'Science',
            'house': 'House 1',
            'guardian_phone': '+233000000001',
        })
        self.assertEqual(response.status_code, 302)

        with app.app_context():
            account = User.query.filter_by(student_id=self.student_id).one()
            account_id = account.id
            session = VerificationSession.query.filter_by(user_id=account_id).one()
            registration_log = AdminAuditLog.query.filter_by(
                action='student_registration',
                actor_id=account_id,
            ).one()
        self.assertTrue(session.record_match)
        self.assertEqual(session.reason, 'Matched official school records.')
        self.assertNotIn(self.name, registration_log.details)
        self.assertNotIn(self.student_id, registration_log.details)
        self.assertEqual(account.status, 'PENDING')
        self.assertNotEqual(student.get('/student/marketplace').status_code, 200)

        missing_reason = admin.post(
            f'/admin/approve-student/{account_id}',
            data={'action': 'approve', 'reason': '   '},
        )
        self.assertEqual(missing_reason.status_code, 302)
        with app.app_context():
            account = db.session.get(User, account_id)
            self.assertEqual(account.status, 'PENDING')

        response = admin.post(
            f'/admin/approve-student/{account_id}',
            data={
                'action': 'approve',
                'reason': 'School records reviewed and details confirmed.',
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(student.get('/student/marketplace').status_code, 200)
        status_page = student.get('/student/verification-status')
        self.assertIn(b'Verification history', status_page.data)
        self.assertIn(b'School records reviewed and details confirmed.', status_page.data)
        with app.app_context():
            review = VerificationSession.query.filter_by(
                user_id=account_id,
                reviewed_by=User.query.filter_by(email='admin@basec.local').one().id,
            ).one()
            self.assertEqual(review.status, 'VERIFIED')
            self.assertEqual(review.reason, 'School records reviewed and details confirmed.')

    def test_unmatched_record_is_manual_review(self):
        student = app.test_client()
        response = student.post('/student/register', data={'school_id': str(self.school_id)})
        registration_url = response.location
        response = student.post(registration_url, data={
            'full_name': self.name,
            'student_id': self.student_id,
            'password': 'trial-password-123',
            'index_number': self.index_number,
            'form_class': 'Form 2',
            'course': 'Science',
            'house': 'House 1',
            'guardian_phone': '+233000000001',
        })
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            account = User.query.filter_by(student_id=self.student_id).one()
            session = VerificationSession.query.filter_by(user_id=account.id).one()
        self.assertFalse(session.record_match)
        self.assertEqual(account.status, 'MANUAL REVIEW')
        self.assertIn('No official school record', session.reason)
        self.assertNotEqual(student.get('/student/marketplace').status_code, 200)

    def test_registration_record_mismatch_names_only_the_fields_to_review(self):
        admin = app.test_client()
        admin.post('/admin/login', data={
            'email': 'admin@basec.local',
            'password': 'admin123',
        })
        admin.post('/admin/add-student-record', data={
            'full_name': self.name,
            'student_id': self.student_id,
            'index_number': self.index_number,
            'form_class': 'Form 2',
            'course': 'Science',
            'house': 'House 1',
            'guardian_phone': '+233000000001',
        })
        student = app.test_client()
        register_school = student.post(
            '/student/register',
            data={'school_id': str(self.school_id)},
        )
        response = student.post(register_school.location, data={
            'full_name': self.name,
            'student_id': self.student_id,
            'password': 'trial-password-123',
            'index_number': self.index_number,
            'form_class': 'Form 2',
            'course': 'Arts',
            'house': 'House 1',
            'guardian_phone': '+233000000001',
        })
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            account = User.query.filter_by(student_id=self.student_id).one()
            session = VerificationSession.query.filter_by(user_id=account.id).one()
        self.assertFalse(session.record_match)
        self.assertEqual(
            session.reason,
            'Submitted fields did not match the school record: Course / Subject.',
        )
        self.assertNotIn('+233000000001', session.reason)

    def test_second_student_account_cannot_reuse_school_index_number(self):
        first_client = app.test_client()
        first_school = first_client.post(
            '/student/register',
            data={'school_id': str(self.school_id)},
        )
        first_registration = first_client.post(first_school.location, data={
            'full_name': self.name,
            'student_id': self.student_id,
            'password': 'trial-password-123',
            'index_number': self.index_number,
            'form_class': 'Form 2',
            'course': 'Science',
            'house': 'House 1',
            'guardian_phone': '+233000000001',
        })
        self.assertEqual(first_registration.status_code, 302)

        second_client = app.test_client()
        second_school = second_client.post(
            '/student/register',
            data={'school_id': str(self.school_id)},
        )
        different_id = f'OTHER-ST-{self.suffix}'
        second_registration = second_client.post(second_school.location, data={
            'full_name': self.name,
            'student_id': different_id,
            'password': 'different-password-123',
            'index_number': self.index_number.lower(),
            'form_class': 'Form 2',
            'course': 'Science',
            'house': 'House 1',
            'guardian_phone': '+233000000001',
        })
        self.assertEqual(second_registration.status_code, 200)
        self.assertIn(b'An account already exists for that school index number', second_registration.data)
        with app.app_context():
            accounts = User.query.filter_by(
                school_id=self.school_id,
                index_number=self.index_number,
                role='student',
            ).all()
            self.assertEqual(len(accounts), 1)

    def test_index_number_uniqueness_is_scoped_to_school(self):
        other_school_id = self.create_other_school()
        with app.app_context():
            students = [
                User(
                    username=f'{self.student_id}-{school_id}',
                    student_id=f'{self.student_id}-{school_id}',
                    index_number=self.index_number,
                    full_name=self.name,
                    password_hash='test-hash',
                    role='student',
                    status='PENDING',
                    school_id=school_id,
                )
                for school_id in (self.school_id, other_school_id)
            ]
            db.session.add_all(students)
            db.session.commit()
            self.assertEqual(
                User.query.filter_by(index_number=self.index_number).count(),
                2,
            )

    def test_registration_rejects_fields_exceeding_database_limits(self):
        student = app.test_client()
        school_selection = student.post(
            '/student/register',
            data={'school_id': str(self.school_id)},
        )
        response = student.post(school_selection.location, data={
            'full_name': self.name,
            'student_id': self.student_id,
            'password': 'trial-password-123',
            'index_number': self.index_number,
            'form_class': 'Form 2',
            'course': 'Science',
            'house': 'House 1',
            'guardian_phone': '+233000000001' * 5,
        })
        self.assertEqual(response.status_code, 200)
        with app.app_context():
            self.assertIsNone(User.query.filter_by(student_id=self.student_id).first())

    def test_school_admin_can_correct_only_owned_official_records_with_reason(self):
        admin = app.test_client()
        admin.post('/admin/login', data={
            'email': 'admin@basec.local',
            'password': 'admin123',
        })
        added = admin.post('/admin/add-student-record', data={
            'full_name': self.name,
            'student_id': self.student_id,
            'index_number': self.index_number,
            'form_class': 'Form 2',
            'course': 'Science',
            'house': 'House 1',
            'guardian_phone': '+233000000001',
        })
        self.assertEqual(added.status_code, 302)
        with app.app_context():
            record = OfficialStudentRecord.query.filter_by(
                school_id=self.school_id,
                index_number=self.index_number,
            ).one()
            record_id = record.id
            other_school_id = self.create_other_school()
            foreign_record = OfficialStudentRecord(
                school_id=other_school_id,
                full_name='Foreign Student',
                student_id=f'FOREIGN-{self.suffix}',
                index_number=f'FOREIGN-IDX-{self.suffix}',
                form_class='Form 1',
                course='Science',
                house='House 2',
                guardian_phone='+233000000002',
            )
            db.session.add(foreign_record)
            db.session.commit()
            foreign_record_id = foreign_record.id

        updated_values = {
            'full_name': f'Corrected {self.name}',
            'student_id': self.student_id,
            'index_number': self.index_number,
            'form_class': 'Form 3',
            'course': 'Arts',
            'house': 'House 2',
            'guardian_phone': '+233000000003',
            'reason': 'School source document confirmed the corrected class.',
        }
        updated = admin.post(
            f'/admin/student-records/{record_id}/update',
            data=updated_values,
        )
        self.assertEqual(updated.status_code, 302)
        with app.app_context():
            record = db.session.get(OfficialStudentRecord, record_id)
            self.assertEqual(record.full_name, updated_values['full_name'])
            self.assertEqual(record.form_class, 'Form 3')
            self.assertEqual(record.course, 'Arts')
            audit_log = AdminAuditLog.query.filter_by(
                action='school_record_updated',
            ).one()
            self.assertIn(updated_values['reason'], audit_log.details)

        duplicate = admin.post(
            f'/admin/student-records/{record_id}/update',
            data={
                **updated_values,
                'student_id': f'FOREIGN-{self.suffix}',
            },
        )
        self.assertEqual(duplicate.status_code, 302)
        with app.app_context():
            record = db.session.get(OfficialStudentRecord, record_id)
            self.assertEqual(record.student_id, self.student_id)

        foreign_update = admin.post(
            f'/admin/student-records/{foreign_record_id}/update',
            data=updated_values,
        )
        self.assertEqual(foreign_update.status_code, 404)

    def test_school_admin_cannot_view_or_change_another_schools_student(self):
        with app.app_context():
            other_school = School(name=f'Other School {self.suffix}', status='active')
            db.session.add(other_school)
            db.session.flush()
            other_admin = User(
                username=f'other-admin-{self.suffix}',
                student_id=f'OTHER-ADMIN-{self.suffix}',
                email=f'other-admin-{self.suffix.lower()}@example.test',
                full_name='Other School Admin',
                role='admin',
                status='VERIFIED',
                school_id=other_school.id,
            )
            other_admin.set_password('other-admin-password')
            db.session.add(other_admin)
            db.session.flush()
            db.session.add(SchoolAdmin(
                school_id=other_school.id,
                user_id=other_admin.id,
                full_name=other_admin.full_name,
            ))
            target_student = User(
                username=self.student_id,
                student_id=self.student_id,
                index_number=self.index_number,
                full_name=self.name,
                role='student',
                status='PENDING',
                school_id=self.school_id,
            )
            target_student.set_password('student-password')
            db.session.add_all([other_admin, target_student])
            db.session.commit()
            target_student_id = target_student.id
            other_admin_email = other_admin.email

        other_admin_client = app.test_client()
        login = other_admin_client.post('/admin/login', data={
            'email': other_admin_email,
            'password': 'other-admin-password',
        })
        self.assertEqual(login.status_code, 302)

        dashboard = other_admin_client.get('/admin/dashboard')
        self.assertEqual(dashboard.status_code, 200)
        self.assertNotIn(self.name.encode(), dashboard.data)

        approval = other_admin_client.post(
            f'/admin/approve-student/{target_student_id}',
            data={
                'action': 'approve',
                'reason': 'Records reviewed for the assigned school.',
            },
        )
        self.assertEqual(approval.status_code, 404)
        with app.app_context():
            target_student = db.session.get(User, target_student_id)
            self.assertEqual(target_student.status, 'PENDING')

    def test_admin_dashboard_search_filters_and_paginates_school_data(self):
        admin = app.test_client()
        login = admin.post('/admin/login', data={
            'email': 'admin@basec.local',
            'password': 'admin123',
        })
        self.assertEqual(login.status_code, 302)

        with app.app_context():
            matching_student = User(
                username=f'dashboard-match-{self.suffix}',
                student_id=f'DASH-ST-{self.suffix}',
                index_number=f'DASH-IDX-{self.suffix}',
                full_name=f'Dashboard Match {self.suffix}',
                password_hash='test-hash',
                role='student',
                status='PENDING',
                school_id=self.school_id,
            )
            foreign_school_id = self.create_other_school()
            foreign_student = User(
                username=f'dashboard-foreign-{self.suffix}',
                student_id=f'FOREIGN-DASH-ST-{self.suffix}',
                index_number=f'FOREIGN-DASH-IDX-{self.suffix}',
                full_name=f'Foreign Dashboard {self.suffix}',
                password_hash='test-hash',
                role='student',
                status='PENDING',
                school_id=foreign_school_id,
            )
            db.session.add_all([matching_student, foreign_student])
            db.session.flush()
            db.session.add(StudentRegistrationDetails(
                user_id=matching_student.id,
                school_id=self.school_id,
                form_class='Special Search Class',
                course='Science',
                house='House 1',
                guardian_phone='+233000000001',
            ))
            db.session.add_all([
                OfficialStudentRecord(
                    school_id=self.school_id,
                    full_name=f'Dashboard Record {self.suffix} {index:02d}',
                    student_id=f'DASH-RECORD-ST-{self.suffix}-{index:02d}',
                    index_number=f'DASH-RECORD-IDX-{self.suffix}-{index:02d}',
                    form_class='Form 2',
                    course='Science',
                    house='House 1',
                    guardian_phone='+233000000001',
                )
                for index in range(51)
            ])
            db.session.commit()

        by_class = admin.get(
            '/admin/dashboard?q=Special%20Search%20Class&status=pending',
        )
        self.assertEqual(by_class.status_code, 200)
        self.assertIn(f'Dashboard Match {self.suffix}'.encode(), by_class.data)
        self.assertNotIn(f'Foreign Dashboard {self.suffix}'.encode(), by_class.data)
        self.assertNotIn(f'Dashboard Record {self.suffix} 50'.encode(), by_class.data)
        self.assertIn(b'Next records', by_class.data)

        next_records = admin.get(
            '/admin/dashboard?q=Special%20Search%20Class&status=pending&records_page=2',
        )
        self.assertEqual(next_records.status_code, 200)
        self.assertIn(f'Dashboard Record {self.suffix} 50'.encode(), next_records.data)

        by_id = admin.get(
            f'/admin/dashboard?q=DASH-ST-{self.suffix}&status=VERIFIED',
        )
        self.assertEqual(by_id.status_code, 200)
        self.assertNotIn(f'Dashboard Match {self.suffix}'.encode(), by_id.data)

        invalid_params = admin.get(
            '/admin/dashboard?page=invalid&records_page=-1&status=invalid',
        )
        self.assertEqual(invalid_params.status_code, 200)
        self.assertIn(f'Dashboard Match {self.suffix}'.encode(), invalid_params.data)

    def test_school_admin_login_requires_school_assignment(self):
        with app.app_context():
            unassigned_admin = User(
                username=f'unassigned-admin-{self.suffix}',
                student_id=f'UNASSIGNED-ADMIN-{self.suffix}',
                email=f'unassigned-admin-{self.suffix.lower()}@example.test',
                full_name='Unassigned Admin',
                role='admin',
                status='VERIFIED',
                school_id=self.school_id,
            )
            unassigned_admin.set_password('unassigned-admin-password')
            db.session.add(unassigned_admin)
            db.session.commit()
            email = unassigned_admin.email

        client = app.test_client()
        response = client.post('/admin/login', data={
            'email': email,
            'password': 'unassigned-admin-password',
        })

        self.assertEqual(response.status_code, 200)
        with client.session_transaction() as session:
            self.assertNotIn('_user_id', session)

    def test_school_admin_cannot_change_non_student_account_status(self):
        with app.app_context():
            other_admin = User(
                username=f'same-school-admin-{self.suffix}',
                student_id=f'SAME-SCHOOL-ADMIN-{self.suffix}',
                email=f'same-school-admin-{self.suffix.lower()}@example.test',
                full_name='Additional School Admin',
                role='admin',
                status='VERIFIED',
                school_id=self.school_id,
            )
            other_admin.set_password('additional-admin-password')
            db.session.add(other_admin)
            db.session.flush()
            db.session.add(SchoolAdmin(
                school_id=self.school_id,
                user_id=other_admin.id,
                full_name=other_admin.full_name,
            ))
            db.session.commit()
            other_admin_id = other_admin.id

        admin = app.test_client()
        admin.post('/admin/login', data={
            'email': 'admin@basec.local',
            'password': 'admin123',
        })
        response = admin.post(
            f'/admin/approve-student/{other_admin_id}',
            data={
                'action': 'suspend',
                'reason': 'Administrative account suspension test.',
            },
        )

        self.assertEqual(response.status_code, 404)
        with app.app_context():
            other_admin = db.session.get(User, other_admin_id)
            self.assertEqual(other_admin.status, 'VERIFIED')

    def test_school_admin_audit_log_is_school_scoped_and_paginated(self):
        admin = app.test_client()
        login = admin.post('/admin/login', data={
            'email': 'admin@basec.local',
            'password': 'admin123',
        })
        self.assertEqual(login.status_code, 302)
        with app.app_context():
            other_school = School(name=f'Audit School {self.suffix}', status='active')
            db.session.add(other_school)
            db.session.flush()
            other_actor = User(
                username=f'audit-admin-{self.suffix}',
                student_id=f'AUDIT-ADMIN-{self.suffix}',
                email=f'audit-admin-{self.suffix.lower()}@example.test',
                full_name='Other School Reviewer',
                role='admin',
                status='VERIFIED',
                school_id=other_school.id,
            )
            other_actor.set_password('other-school-reviewer-password')
            db.session.add(other_actor)
            db.session.flush()
            db.session.add_all([
                AdminAuditLog(
                    school_id=self.school_id,
                    actor_id=User.query.filter_by(email='admin@basec.local').one().id,
                    action='identity_review_test',
                    details=f'Current school event {self.suffix}',
                ),
                AdminAuditLog(
                    school_id=other_school.id,
                    actor_id=other_actor.id,
                    action='identity_review_test',
                    details=f'Foreign school event {self.suffix}',
                ),
            ])
            db.session.commit()

        response = admin.get('/admin/audit-logs')
        self.assertEqual(response.status_code, 200)
        self.assertIn(f'Current school event {self.suffix}'.encode(), response.data)
        self.assertNotIn(f'Foreign school event {self.suffix}'.encode(), response.data)
        self.assertEqual(admin.get('/admin/audit-logs?page=bad').status_code, 200)

    def test_platform_admin_cannot_create_school_admin_with_short_password(self):
        platform_admin = app.test_client()
        login = platform_admin.post('/platform/login', data={
            'email': 'platform@basec.local',
            'password': 'platform123',
        })
        self.assertEqual(login.status_code, 302)

        school_name = f'Short Password School {self.suffix}'
        response = platform_admin.post('/platform/schools', data={
            'school_name': school_name,
            'admin_name': 'School Admin',
            'admin_email': f'short-password-{self.suffix.lower()}@example.test',
            'admin_password': 'shortpass',
        })
        self.assertEqual(response.status_code, 302)
        with app.app_context():
            self.assertIsNone(School.query.filter_by(name=school_name).first())

    def test_suspended_platform_admin_session_cannot_manage_schools(self):
        platform_admin = app.test_client()
        login = platform_admin.post('/platform/login', data={
            'email': 'platform@basec.local',
            'password': 'platform123',
        })
        self.assertEqual(login.status_code, 302)

        with app.app_context():
            account = User.query.filter_by(email='platform@basec.local').one()
            account.status = 'SUSPENDED'
            db.session.commit()

        try:
            response = platform_admin.get('/platform/schools')
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response.location, '/')
        finally:
            with app.app_context():
                account = User.query.filter_by(email='platform@basec.local').one()
                account.status = 'VERIFIED'
                db.session.commit()

    def test_csv_template_and_import_store_school_official_record_fields(self):
        admin = app.test_client()
        admin.post('/admin/login', data={
            'email': 'admin@basec.local',
            'password': 'admin123',
        })

        template = admin.get('/admin/records-template')
        self.assertEqual(template.status_code, 200)
        self.assertIn(
            b'full_name,student_id,index_number,form_class,course,house,guardian_phone',
            template.data,
        )

        csv_content = (
            'full_name,student_id,index_number,form_class,course,house,guardian_phone\n'
            f'{self.name},{self.student_id},{self.index_number},Form 2,Science,House 1,+233000000001\n'
        )
        response = admin.post(
            '/admin/import-students',
            data={'students_csv': (io.BytesIO(csv_content.encode('utf-8')), 'records.csv')},
            content_type='multipart/form-data',
        )
        self.assertEqual(response.status_code, 302)

        with app.app_context():
            record = OfficialStudentRecord.query.filter_by(
                school_id=self.school_id,
                student_id=self.student_id,
            ).one()
            self.assertEqual(record.index_number, self.index_number)
            self.assertEqual(record.course, 'Science')

    def test_csv_import_skips_duplicates_within_file_and_commits_valid_rows(self):
        admin = app.test_client()
        login = admin.post('/admin/login', data={
            'email': 'admin@basec.local',
            'password': 'admin123',
        })
        self.assertEqual(login.status_code, 302)
        csv_content = (
            'full_name,student_id,index_number,form_class,course,house,guardian_phone\n'
            f'{self.name},{self.student_id},{self.index_number},Form 2,Science,House 1,+233000000001\n'
            f'Duplicate Student,{self.student_id},DUPLICATE-IDX-{self.suffix},Form 1,Arts,House 2,+233000000002\n'
            f'Other Duplicate ID,OTHER-{self.suffix},{self.index_number},Form 3,Science,House 3,+233000000003\n'
            f'Valid Student,VALID-{self.suffix},VALID-IDX-{self.suffix},Form 1,Arts,House 2,+233000000004\n'
        )
        response = admin.post(
            '/admin/import-students',
            data={'students_csv': (io.BytesIO(csv_content.encode('utf-8')), 'records.csv')},
            content_type='multipart/form-data',
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Imported 2 records; skipped 2', response.data)
        with app.app_context():
            records = OfficialStudentRecord.query.filter_by(
                school_id=self.school_id,
            ).filter(
                OfficialStudentRecord.index_number.in_([
                    self.index_number,
                    f'DUPLICATE-IDX-{self.suffix}',
                    f'VALID-IDX-{self.suffix}',
                ])
            ).all()
            self.assertEqual(
                {record.index_number for record in records},
                {self.index_number, f'VALID-IDX-{self.suffix}'},
            )
            audit_log = AdminAuditLog.query.filter_by(
                action='school_record_import',
            ).order_by(AdminAuditLog.id.desc()).first()
            self.assertIn('Imported 2 official records; skipped 2', audit_log.details)

    def test_malformed_csv_is_rejected_without_partial_import(self):
        admin = app.test_client()
        admin.post('/admin/login', data={
            'email': 'admin@basec.local',
            'password': 'admin123',
        })
        csv_content = (
            'full_name,student_id,index_number,form_class,course,house,guardian_phone\n'
            f'{self.name},{self.student_id},{self.index_number},Form 2,Science,House 1,+233000000001\n'
            '"Unclosed field,INVALID-{self.suffix},IDX-INVALID,Form 1,Arts,House 2,+233000000002\n'
        )
        response = admin.post(
            '/admin/import-students',
            data={'students_csv': (io.BytesIO(csv_content.encode('utf-8')), 'records.csv')},
            content_type='multipart/form-data',
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'malformed CSV data. Nothing was imported.', response.data)
        with app.app_context():
            self.assertIsNone(OfficialStudentRecord.query.filter_by(
                school_id=self.school_id,
                index_number=self.index_number,
            ).first())

    def test_database_contains_school_identity_and_verification_tables(self):
        with app.app_context():
            inspector = inspect(db.engine)
            table_names = set(inspector.get_table_names())
            user_indexes = {
                index['name'] for index in inspector.get_indexes('users')
            }
            columns = {
                column['name']
                for column in inspector.get_columns('official_student_records')
            }
        self.assertTrue({
            'schools',
            'users',
            'school_admins',
            'official_student_records',
            'student_registration_details',
            'verification_sessions',
            'admin_audit_logs',
            'biometric_consents',
            'face_verification_results',
            'marketplace_products',
            'student_cart_items',
        }.issubset(table_names))
        self.assertIn('uq_user_school_index_number', user_indexes)
        self.assertTrue({
            'school_id',
            'student_id',
            'index_number',
            'full_name',
            'form_class',
            'course',
            'house',
            'guardian_phone',
        }.issubset(columns))

    def test_user_index_migration_refuses_duplicates_without_deleting_data(self):
        engine = create_engine('sqlite://')
        with engine.begin() as connection:
            connection.execute(text(
                'CREATE TABLE users (id INTEGER PRIMARY KEY, school_id INTEGER, index_number VARCHAR(80))'
            ))
            connection.execute(text(
                "INSERT INTO users (school_id, index_number) VALUES (1, 'DUPLICATE')"
            ))
            connection.execute(text(
                "INSERT INTO users (school_id, index_number) VALUES (1, 'DUPLICATE')"
            ))
        migration_db = SimpleNamespace(engine=engine, session=Session(engine))
        try:
            with mock.patch('database.migrations.db', migration_db):
                with self.assertRaisesRegex(RuntimeError, 'Resolve duplicates manually'):
                    upgrade_schema()
            with migration_db.engine.connect() as connection:
                count = connection.execute(text('SELECT COUNT(*) FROM users')).scalar_one()
            self.assertEqual(count, 2)

            migration_db.session.execute(text(
                'DELETE FROM users WHERE id = '
                '(SELECT MAX(id) FROM users)'
            ))
            migration_db.session.commit()
            with mock.patch('database.migrations.db', migration_db):
                upgrade_schema()
            index_names = {
                index['name'] for index in inspect(engine).get_indexes('users')
            }
            self.assertIn('uq_user_school_index_number', index_names)
        finally:
            migration_db.session.close()
            engine.dispose()

    def test_face_result_migration_adds_unique_provider_job_id(self):
        engine = create_engine('sqlite://')
        with engine.begin() as connection:
            connection.execute(text(
                'CREATE TABLE face_verification_results ('
                'id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, '
                'school_id INTEGER NOT NULL, provider VARCHAR(80), '
                'outcome VARCHAR(40), reference VARCHAR(200), '
                'created_at DATETIME)'
            ))
        migration_db = SimpleNamespace(engine=engine, session=Session(engine))
        try:
            with mock.patch('database.migrations.db', migration_db):
                upgrade_schema()
            columns = {
                column['name']
                for column in inspect(engine).get_columns(
                    'face_verification_results',
                )
            }
            indexes = {
                index['name']
                for index in inspect(engine).get_indexes(
                    'face_verification_results',
                )
            }
            self.assertIn('provider_job_id', columns)
            self.assertIn('uq_face_provider_job_id', indexes)
        finally:
            migration_db.session.close()
            engine.dispose()

    def test_face_provider_is_disabled_and_no_face_upload_is_offered_by_default(self):
        with app.app_context():
            self.assertIsNone(get_face_verification_provider())

        student = app.test_client()
        response = student.post('/student/login', data={
            'student_id': 'DEMO-ST-1001',
            'password': 'student123',
        })
        self.assertEqual(response.status_code, 302)

        response = student.get('/student/face-verification')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<h2>Face verification</h2>', response.data)
        self.assertIn(b'does not collect, upload, store, or compare face images', response.data)
        self.assertIn(b'School review (available)', response.data)
        self.assertNotIn(b'type="file"', response.data)

    def test_production_database_initialization_does_not_seed_demo_accounts(self):
        with app.app_context():
            with mock.patch('app.seed_data') as seed_data:
                with mock.patch.object(db, 'create_all') as create_all:
                    with mock.patch('app.upgrade_schema') as upgrade_schema:
                        app.config['APP_ENV'] = 'production'
                        try:
                            initialize_database()
                        finally:
                            app.config['APP_ENV'] = 'development'

        seed_data.assert_not_called()
        create_all.assert_not_called()
        upgrade_schema.assert_not_called()


if __name__ == '__main__':
    unittest.main()
