import os
import secrets

import click
from flask import Flask, abort, jsonify, redirect, render_template, url_for
from flask_login import current_user
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from .extensions import db, login_manager


def create_app(test_config=None):
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    app = Flask(
        __name__,
        instance_relative_config=True,
        template_folder=os.path.join(project_root, "templates"),
        static_folder=os.path.join(project_root, "static"),
    )
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("EXAMFLOW_SECRET_KEY")
        or _load_or_create_secret_key(app.instance_path),
        SQLALCHEMY_DATABASE_URI=os.environ.get(
            "EXAMFLOW_DATABASE_URI", "sqlite:///examflow.db"
        ),
        TEACHER_REGISTRATION_CODE=os.environ.get(
            "EXAMFLOW_TEACHER_REGISTRATION_CODE", "0000"
        ),
        SUBMISSION_LOG_PATH=os.environ.get(
            "EXAMFLOW_SUBMISSION_LOG",
            os.path.join(app.instance_path, "submission_logs.jsonl"),
        ),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        REMEMBER_COOKIE_HTTPONLY=True,
        REMEMBER_COOKIE_SAMESITE="Lax",
    )
    if test_config is not None:
        app.config.update(test_config)

    os.makedirs(app.instance_path, exist_ok=True)
    db.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Devam etmek için giriş yapın."
    login_manager.login_message_category = "warning"

    from .models import User
    from .auth.routes import auth_bp
    from .student.routes import student_bp
    from .teacher.routes import teacher_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(teacher_bp)
    app.register_blueprint(student_bp)

    @app.route("/health")
    def health():
        return jsonify({"service": "ExamFlow", "status": "ok"})

    @app.route("/")
    def index():
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        if current_user.role == "teacher":
            return redirect(url_for("teacher.dashboard"))
        if current_user.role == "student":
            return redirect(url_for("student.dashboard"))
        abort(403)

    @app.errorhandler(403)
    def forbidden(error):
        return render_template("errors/403.html", error=error), 403

    @app.cli.command("create-user")
    @click.option("--username", prompt=True, help="Oturum açma kullanıcı adı.")
    @click.option("--full-name", prompt="Ad soyad", help="Kullanıcının görünen adı.")
    @click.option(
        "--role",
        type=click.Choice(["teacher", "student"]),
        prompt=True,
        help="Kullanıcı rolü.",
    )
    def create_user(username, full_name, role):
        """Öğretmen veya öğrenci hesabı oluştur."""
        normalized_username = username.strip().lower()
        normalized_name = full_name.strip()
        if not normalized_username or not normalized_name:
            raise click.ClickException("Kullanıcı adı ve ad soyad boş olamaz.")
        if User.query.filter_by(username=normalized_username).first() is not None:
            raise click.ClickException("Bu kullanıcı adı zaten kayıtlı.")

        password = click.prompt(
            "Şifre", hide_input=True, confirmation_prompt=True
        )
        if len(password) < 8:
            raise click.ClickException("Şifre en az 8 karakter olmalıdır.")

        user = User(
            username=normalized_username,
            full_name=normalized_name,
            role=role,
        )
        user.set_password(password)
        db.session.add(user)
        try:
            db.session.commit()
        except IntegrityError as error:
            db.session.rollback()
            raise click.ClickException("Kullanıcı kaydedilemedi.") from error

        click.echo("{} hesabı oluşturuldu.".format(role))

    with app.app_context():
        db.create_all()
        _migrate_question_schema()
        _migrate_final_schema()

    return app


def _load_or_create_secret_key(instance_path):
    os.makedirs(instance_path, exist_ok=True)
    key_path = os.path.join(instance_path, "secret_key")
    try:
        with open(key_path, "r", encoding="ascii") as key_file:
            secret_key = key_file.read().strip()
        if secret_key:
            return secret_key
    except FileNotFoundError:
        pass
    except OSError as error:
        raise RuntimeError("Flask oturum anahtarı okunamadı.") from error

    secret_key = secrets.token_hex(32)
    try:
        with open(key_path, "x", encoding="ascii") as key_file:
            key_file.write(secret_key)
    except FileExistsError:
        try:
            with open(key_path, "r", encoding="ascii") as key_file:
                existing_key = key_file.read().strip()
        except OSError as error:
            raise RuntimeError("Flask oturum anahtarı okunamadı.") from error
        if not existing_key:
            raise RuntimeError("Flask oturum anahtarı boş.")
        return existing_key
    except OSError as error:
        raise RuntimeError("Flask oturum anahtarı kaydedilemedi.") from error
    return secret_key


def _migrate_question_schema():
    if db.engine.dialect.name != "sqlite":
        raise RuntimeError("Şema güncellemesi yalnızca SQLite için yapılandırılmıştır.")

    existing_columns = {
        column["name"] for column in inspect(db.engine).get_columns("questions")
    }
    with db.engine.begin() as connection:
        if "question_type" not in existing_columns:
            connection.execute(
                text(
                    "ALTER TABLE questions ADD COLUMN question_type "
                    "VARCHAR(20) NOT NULL DEFAULT 'multiple_choice'"
                )
            )
            existing_columns.add("question_type")
        if "expected_answer" not in existing_columns:
            connection.execute(
                text(
                    "ALTER TABLE questions ADD COLUMN expected_answer "
                    "TEXT NOT NULL DEFAULT ''"
                )
            )
            existing_columns.add("expected_answer")
        for column_name, column_sql in (
            ("starter_code", "TEXT NOT NULL DEFAULT ''"),
            ("expected_time_complexity", "VARCHAR(20) NOT NULL DEFAULT ''"),
            ("expected_space_complexity", "VARCHAR(20) NOT NULL DEFAULT ''"),
            ("complexity_input", "TEXT NOT NULL DEFAULT ''"),
            ("test_timeout_ms", "INTEGER NOT NULL DEFAULT 2000"),
            ("test_score_weight", "INTEGER NOT NULL DEFAULT 70"),
            ("time_complexity_weight", "INTEGER NOT NULL DEFAULT 15"),
            ("space_complexity_weight", "INTEGER NOT NULL DEFAULT 15"),
        ):
            if column_name not in existing_columns:
                connection.execute(
                    text(
                        "ALTER TABLE questions ADD COLUMN {} {}".format(
                            column_name, column_sql
                        )
                    )
                )

        table_sql_row = connection.execute(
            text(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'questions'"
            )
        ).fetchone()
        table_sql = table_sql_row[0] if table_sql_row else ""
        if "ck_questions_type" in (table_sql or "") and (
            "'multiple_choice', 'classic'" in table_sql
            and "'coding'" not in table_sql
        ):
            connection.exec_driver_sql("PRAGMA foreign_keys = OFF")
            connection.exec_driver_sql("PRAGMA legacy_alter_table = ON")
            connection.exec_driver_sql(
                "ALTER TABLE questions RENAME TO questions_legacy"
            )
            connection.exec_driver_sql(
                """
                CREATE TABLE questions (
                    id INTEGER NOT NULL PRIMARY KEY,
                    teacher_id INTEGER NOT NULL,
                    category_id INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    difficulty VARCHAR(10) NOT NULL,
                    question_type VARCHAR(20) NOT NULL DEFAULT 'multiple_choice',
                    expected_answer TEXT NOT NULL DEFAULT '',
                    starter_code TEXT NOT NULL DEFAULT '',
                    expected_time_complexity VARCHAR(20) NOT NULL DEFAULT '',
                    expected_space_complexity VARCHAR(20) NOT NULL DEFAULT '',
                    complexity_input TEXT NOT NULL DEFAULT '',
                    test_timeout_ms INTEGER NOT NULL DEFAULT 2000,
                    test_score_weight INTEGER NOT NULL DEFAULT 70,
                    time_complexity_weight INTEGER NOT NULL DEFAULT 15,
                    space_complexity_weight INTEGER NOT NULL DEFAULT 15,
                    FOREIGN KEY(teacher_id) REFERENCES users (id),
                    FOREIGN KEY(category_id) REFERENCES question_categories (id),
                    CONSTRAINT ck_questions_type CHECK (
                        question_type IN ('multiple_choice', 'classic', 'coding')
                    ),
                    CONSTRAINT ck_questions_difficulty CHECK (
                        difficulty IN ('easy', 'medium', 'hard')
                    )
                )
                """
            )
            connection.exec_driver_sql(
                """
                INSERT INTO questions (
                    id, teacher_id, category_id, text, difficulty, question_type,
                    expected_answer, starter_code, expected_time_complexity,
                    expected_space_complexity, complexity_input, test_timeout_ms, test_score_weight,
                    time_complexity_weight, space_complexity_weight
                )
                SELECT id, teacher_id, category_id, text, difficulty,
                       question_type, expected_answer,
                       COALESCE(starter_code, ''),
                       COALESCE(expected_time_complexity, ''),
                       COALESCE(expected_space_complexity, ''),
                       COALESCE(complexity_input, ''),
                       COALESCE(test_timeout_ms, 2000),
                       COALESCE(test_score_weight, 70),
                       COALESCE(time_complexity_weight, 15),
                       COALESCE(space_complexity_weight, 15)
                FROM questions_legacy
                """
            )
            connection.exec_driver_sql("DROP TABLE questions_legacy")
            connection.exec_driver_sql("PRAGMA legacy_alter_table = OFF")
            connection.exec_driver_sql("PRAGMA foreign_keys = ON")


def _migrate_final_schema():
    if db.engine.dialect.name != "sqlite":
        raise RuntimeError("Şema güncellemesi yalnızca SQLite için yapılandırılmıştır.")

    with db.engine.begin() as connection:
        exam_columns = {
            column["name"] for column in inspect(db.engine).get_columns("exams")
        }
        for column_name, default_value in (
            ("mc_weight", "40"),
            ("classic_weight", "30"),
            ("coding_weight", "30"),
        ):
            if column_name not in exam_columns:
                connection.execute(
                    text(
                        "ALTER TABLE exams ADD COLUMN {} "
                        "INTEGER NOT NULL DEFAULT {}".format(
                            column_name, default_value
                        )
                    )
                )

        assignment_columns = {
            column["name"]
            for column in inspect(db.engine).get_columns("exam_assignments")
        }
        if "weighted_score" not in assignment_columns:
            connection.execute(
                text(
                    "ALTER TABLE exam_assignments ADD COLUMN "
                    "weighted_score INTEGER NOT NULL DEFAULT 0"
                )
            )
