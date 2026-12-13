from sqlalchemy import inspect, text

from database.models import db


def upgrade_schema():
    inspector = inspect(db.engine)
    table_names = set(inspector.get_table_names())
    if 'official_student_records' in table_names:
        columns = {
            column['name']
            for column in inspector.get_columns('official_student_records')
        }
        if 'student_id' not in columns:
            db.session.execute(
                text('ALTER TABLE official_student_records ADD COLUMN student_id VARCHAR(80)')
            )
            db.session.commit()
        if 'course' not in columns:
            db.session.execute(
                text('ALTER TABLE official_student_records ADD COLUMN course VARCHAR(120)')
            )
            db.session.commit()

        record_indexes = {
            index['name']
            for index in inspect(db.engine).get_indexes('official_student_records')
        }
        if 'uq_official_student_id' not in record_indexes:
            db.session.execute(
                text(
                    'CREATE UNIQUE INDEX uq_official_student_id '
                    'ON official_student_records (student_id)'
                )
            )
            db.session.commit()

    if 'face_verification_results' in table_names:
        face_columns = {
            column['name']
            for column in inspect(db.engine).get_columns(
                'face_verification_results',
            )
        }
        if 'provider_job_id' not in face_columns:
            db.session.execute(text(
                'ALTER TABLE face_verification_results '
                'ADD COLUMN provider_job_id VARCHAR(120)'
            ))
            db.session.commit()
        face_indexes = {
            index['name']
            for index in inspect(db.engine).get_indexes(
                'face_verification_results',
            )
        }
        if 'uq_face_provider_job_id' not in face_indexes:
            db.session.execute(text(
                'CREATE UNIQUE INDEX uq_face_provider_job_id '
                'ON face_verification_results (provider_job_id)'
            ))
            db.session.commit()

    if 'users' not in table_names:
        return
    user_indexes = {
        index['name'] for index in inspect(db.engine).get_indexes('users')
    }
    if 'uq_user_school_index_number' in user_indexes:
        return
    duplicate = db.session.execute(text(
        'SELECT 1 FROM users '
        'WHERE index_number IS NOT NULL AND index_number != \'\' '
        'GROUP BY school_id, index_number HAVING COUNT(*) > 1 LIMIT 1'
    )).first()
    if duplicate:
        raise RuntimeError(
            'Cannot enforce school index-number uniqueness: duplicate user records '
            'exist. Resolve duplicates manually, then rerun the schema upgrade.'
        )
    db.session.execute(text(
        'CREATE UNIQUE INDEX uq_user_school_index_number '
        'ON users (school_id, index_number)'
    ))
    db.session.commit()
