import os

from database.models import (
    AdminAuditLog,
    Course,
    House,
    OfficialStudentRecord,
    School,
    SchoolAdmin,
    SchoolClass,
    User,
    db,
)


def seed_data():
    is_demo = os.getenv('APP_ENV', '').strip().lower() == 'demo'
    platform_password = os.getenv('DEMO_PLATFORM_ADMIN_PASSWORD', 'platform123')
    school_admin_password = os.getenv('DEMO_SCHOOL_ADMIN_PASSWORD', 'admin123')
    student_password = os.getenv('DEMO_STUDENT_PASSWORD', 'student123')

    school = School.query.filter_by(name='BASEC Academy').first()
    if school is None:
        school = School(name='BASEC Academy', status='active')
        db.session.add(school)
        db.session.commit()

    platform_admin = User.query.filter_by(email='platform@basec.local').first()
    if platform_admin is None:
        platform_admin = User(
            username='platform-admin',
            student_id='PLATFORM-001',
            email='platform@basec.local',
            full_name='Platform Administrator',
            role='platform_admin',
            school_id=school.id,
            status='VERIFIED',
        )
        platform_admin.set_password(platform_password)
        db.session.add(platform_admin)
        db.session.flush()
    elif is_demo:
        platform_admin.set_password(platform_password)
    if platform_admin.school_id != school.id:
        platform_admin.school_id = school.id

    admin_user = User.query.filter_by(email='admin@basec.local').first()
    if admin_user is None:
        admin_user = User(
            username='admin',
            student_id='ADM-001',
            email='admin@basec.local',
            full_name='School Administrator',
            role='admin',
            school_id=school.id,
            status='VERIFIED',
            face_verified=False,
        )
        admin_user.set_password(school_admin_password)
        db.session.add(admin_user)
        db.session.flush()
        db.session.add(SchoolAdmin(school_id=school.id, user_id=admin_user.id, full_name='School Administrator'))
    elif is_demo:
        admin_user.set_password(school_admin_password)

    for class_name in ['Form 1', 'Form 2', 'Form 3']:
        exists = SchoolClass.query.filter_by(school_id=school.id, name=class_name).first()
        if exists is None:
            db.session.add(SchoolClass(school_id=school.id, name=class_name))

    for house_name in ['House 1', 'House 2', 'House 3']:
        exists = House.query.filter_by(school_id=school.id, name=house_name).first()
        if exists is None:
            db.session.add(House(school_id=school.id, name=house_name))

    for course_name in ['Mathematics', 'English', 'ICT', 'Science']:
        exists = Course.query.filter_by(school_id=school.id, name=course_name).first()
        if exists is None:
            db.session.add(Course(school_id=school.id, name=course_name))

    official_record = OfficialStudentRecord.query.filter_by(
        school_id=school.id,
        index_number='DEMO-INDEX-1001',
    ).first()
    if official_record is None:
        legacy_demo_record = OfficialStudentRecord.query.filter_by(
            school_id=school.id,
            index_number='ST-1001',
            full_name='Ama Boateng',
            imported_by=admin_user.id,
        ).first()
        if legacy_demo_record:
            legacy_demo_record.index_number = 'DEMO-INDEX-1001'
            official_record = legacy_demo_record
    if official_record is None:
        official_record = OfficialStudentRecord(
            school_id=school.id,
            full_name='Demo Student',
            student_id='DEMO-ST-1001',
            index_number='DEMO-INDEX-1001',
            form_class='Form 2',
            course='Mathematics',
            house='House 1',
            guardian_phone='+233000000000',
            imported_by=admin_user.id,
        )
        db.session.add(official_record)
        db.session.flush()
    else:
        official_record.full_name = 'Demo Student'
        official_record.student_id = 'DEMO-ST-1001'
        official_record.guardian_phone = '+233000000000'
    if official_record.course is None:
        official_record.course = 'Mathematics'

    sample_student = User.query.filter_by(student_id='DEMO-ST-1001').first()
    if sample_student is None:
        sample_student = User.query.filter_by(student_id='ST-1001').first()
        if sample_student and sample_student.full_name == 'Ama Boateng':
            sample_student.student_id = 'DEMO-ST-1001'
            sample_student.username = 'DEMO-ST-1001'
            sample_student.index_number = 'DEMO-INDEX-1001'
            sample_student.full_name = 'Demo Student'
            sample_student.email = 'demo-student@example.test'
    if sample_student is None:
        sample_student = User(
            username='DEMO-ST-1001',
            student_id='DEMO-ST-1001',
            index_number='DEMO-INDEX-1001',
            email='demo-student@example.test',
            full_name='Demo Student',
            role='student',
            school_id=school.id,
            status='VERIFIED',
            face_verified=False,
        )
        sample_student.set_password(student_password)
        db.session.add(sample_student)
        db.session.flush()
    else:
        if is_demo:
            sample_student.set_password(student_password)
        sample_student.index_number = 'DEMO-INDEX-1001'
        sample_student.full_name = 'Demo Student'
        sample_student.face_verified = False

    if not AdminAuditLog.query.filter_by(action='initial_seed', school_id=school.id).first():
        db.session.add(
            AdminAuditLog(
                school_id=school.id,
                actor_id=admin_user.id,
                action='initial_seed',
                details='Initial BASEC school, admin account, and sample student records were seeded.',
            )
        )

    db.session.commit()
