import json
from datetime import datetime, timedelta, timezone

from flask import abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from ..auth.decorators import roles_required
from ..extensions import db
from ..models import (
    CodeTestCase,
    Exam,
    ExamAssignment,
    ExamQuestion,
    Question,
    QuestionCategory,
    QuestionOption,
    User,
)
from ..submission_logs import read_recent_submission_logs
from . import teacher_bp


DIFFICULTIES = ("easy", "medium", "hard")
MAX_OPTIONS = 4
MIN_OPTIONS = 2
TIME_COMPLEXITIES = (
    "O(1)", "O(log n)", "O(n)", "O(n log n)", "O(n^2)", "O(n^3)", "O(2^n)"
)
SPACE_COMPLEXITIES = ("O(1)", "O(log n)", "O(n)", "O(n^2)")


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _owned_question(question_id):
    question = Question.query.filter_by(
        id=question_id,
        teacher_id=current_user.id,
    ).first()
    if question is None:
        abort(404)
    return question


def _question_used_in_exam(question_id):
    return (
        db.session.query(ExamQuestion.id)
        .join(Exam)
        .filter(
            ExamQuestion.question_id == question_id,
            Exam.teacher_id == current_user.id,
        )
        .first()
        is not None
    )


def _question_form_values():
    text = request.form.get("text", "").strip()
    category_id = request.form.get("category_id", type=int)
    difficulty = request.form.get("difficulty", "")
    question_type = request.form.get("question_type", "multiple_choice")
    expected_answer = request.form.get("expected_answer", "").strip()
    raw_options = [value.strip() for value in request.form.getlist("option_text")]
    correct_option = request.form.get("correct_option", type=int)
    if (
        correct_option is not None
        and 0 <= correct_option < len(raw_options)
        and raw_options[correct_option]
    ):
        correct_option = sum(
            1 for value in raw_options[:correct_option] if value
        )
    elif correct_option is not None:
        correct_option = None
    options = [value for value in raw_options if value]
    return (
        text,
        category_id,
        difficulty,
        question_type,
        expected_answer,
        options,
        correct_option,
    )


def _coding_question_form_values():
    starter_code = request.form.get("starter_code", "")
    expected_time = request.form.get("expected_time_complexity", "")
    expected_space = request.form.get("expected_space_complexity", "")
    timeout_ms = request.form.get("test_timeout_ms", type=int)
    input_values = request.form.getlist("test_input")
    output_values = request.form.getlist("test_output")
    timeout_values = request.form.getlist("test_timeout", type=int)
    hidden_values = set(request.form.getlist("test_hidden"))
    test_score_weight = request.form.get("test_score_weight", type=int)
    time_complexity_weight = request.form.get("time_complexity_weight", type=int)
    space_complexity_weight = request.form.get("space_complexity_weight", type=int)

    test_cases = []
    for index, (input_text, expected_output) in enumerate(
        zip(input_values, output_values)
    ):
        if not expected_output.strip() and not input_text:
            continue
        test_timeout = (
            timeout_values[index]
            if index < len(timeout_values)
            else (timeout_ms or 2000)
        )
        test_cases.append(
            {
                "position": len(test_cases),
                "input_text": input_text,
                "expected_output": expected_output,
                "timeout_ms": (
                    test_timeout
                    if test_timeout is not None and 100 <= test_timeout <= 10000
                    else 2000
                ),
                "is_hidden": str(index) in hidden_values,
            }
        )
    return (
        starter_code,
        expected_time,
        expected_space,
        timeout_ms if timeout_ms is not None else 2000,
        test_cases,
        test_score_weight if test_score_weight is not None else 70,
        time_complexity_weight if time_complexity_weight is not None else 15,
        space_complexity_weight if space_complexity_weight is not None else 15,
    )


def _validate_question_values(
    text,
    category_id,
    difficulty,
    question_type,
    expected_answer,
    options,
    correct_option,
    coding_values=None,
):
    if not text:
        return "Soru metni zorunludur."
    category = QuestionCategory.query.filter_by(
        id=category_id,
        teacher_id=current_user.id,
    ).first()
    if category is None:
        return "Geçerli bir kategori seçin."
    if difficulty not in DIFFICULTIES:
        return "Geçerli bir zorluk seviyesi seçin."
    if question_type not in ("multiple_choice", "classic", "coding"):
        return "Geçerli bir soru türü seçin."
    if question_type == "classic" and not expected_answer:
        return "Klasik soru için beklenen cevap zorunludur."
    if len(expected_answer) > 10000:
        return "Beklenen cevap en fazla 10000 karakter olabilir."
    if question_type == "multiple_choice" and not MIN_OPTIONS <= len(options) <= MAX_OPTIONS:
        return "Bir soru 2 ile 4 arasında dolu şık içermelidir."
    if question_type == "multiple_choice" and (
        correct_option is None or not 0 <= correct_option < len(options)
    ):
        return "Doğru cevabı şıklardan seçin."
    if question_type == "coding":
        (
            _, expected_time, expected_space, timeout_ms, test_cases,
            test_weight, time_weight, space_weight,
        ) = coding_values
        if expected_time not in TIME_COMPLEXITIES:
            return "Beklenen zaman karmaşıklığı seçin."
        if expected_space not in SPACE_COMPLEXITIES:
            return "Beklenen yer karmaşıklığı seçin."
        if not 100 <= timeout_ms <= 10000:
            return "Test süre aşımı 100 ile 10000 ms arasında olmalıdır."
        if any(weight < 0 or weight > 100 for weight in (
            test_weight, time_weight, space_weight
        )) or test_weight + time_weight + space_weight != 100:
            return "Kod puanı ağırlıkları toplam 100 olmalıdır."
        if not test_cases:
            return "Kodlama sorusu için en az bir test case ekleyin."
        if any(len(case["expected_output"]) > 10000 for case in test_cases):
            return "Beklenen çıktılar en fazla 10000 karakter olabilir."
    return None


@teacher_bp.route("/")
@roles_required("teacher")
def dashboard():
    question_count = Question.query.filter_by(teacher_id=current_user.id).count()
    exam_count = Exam.query.filter_by(teacher_id=current_user.id).count()
    return render_template(
        "teacher/dashboard.html",
        question_count=question_count,
        exam_count=exam_count,
    )


@teacher_bp.route("/questions", methods=["GET", "POST"])
@roles_required("teacher")
def questions():
    categories = QuestionCategory.query.filter_by(
        teacher_id=current_user.id
    ).order_by(QuestionCategory.name).all()
    form_text = ""
    form_category_id = None
    form_difficulty = "easy"
    form_question_type = "multiple_choice"
    form_expected_answer = ""
    form_options = []
    form_correct_option = None
    form_starter_code = ""
    form_expected_time_complexity = "O(n)"
    form_expected_space_complexity = "O(1)"
    form_test_timeout_ms = 2000
    form_test_cases = []
    form_test_score_weight = 70
    form_time_complexity_weight = 15
    form_space_complexity_weight = 15

    if request.method == "POST":
        (
            text,
            category_id,
            difficulty,
            question_type,
            expected_answer,
            options,
            correct_option,
        ) = _question_form_values()
        form_text = text
        form_category_id = category_id
        form_difficulty = difficulty
        form_question_type = question_type
        form_expected_answer = expected_answer
        form_options = request.form.getlist("option_text")
        form_correct_option = request.form.get("correct_option", type=int)
        coding_values = _coding_question_form_values()
        (
            form_starter_code,
            form_expected_time_complexity,
            form_expected_space_complexity,
            form_test_timeout_ms,
            form_test_cases,
            form_test_score_weight,
            form_time_complexity_weight,
            form_space_complexity_weight,
        ) = coding_values
        error = _validate_question_values(
            text,
            category_id,
            difficulty,
            question_type,
            expected_answer,
            options,
            correct_option,
            coding_values,
        )
        if error:
            flash(error, "danger")
        else:
            question = Question(
                teacher_id=current_user.id,
                category_id=category_id,
                text=text,
                difficulty=difficulty,
                question_type=question_type,
                expected_answer=(
                    expected_answer if question_type == "classic" else ""
                ),
                complexity_input=(
                    request.form.get("complexity_input", "").strip()
                    if question_type == "coding"
                    else ""
                ),
                starter_code=(
                    form_starter_code if question_type == "coding" else ""
                ),
                expected_time_complexity=(
                    form_expected_time_complexity
                    if question_type == "coding"
                    else ""
                ),
                expected_space_complexity=(
                    form_expected_space_complexity
                    if question_type == "coding"
                    else ""
                ),
                test_timeout_ms=(
                    form_test_timeout_ms
                    if question_type == "coding"
                    else 2000
                ),
                test_score_weight=form_test_score_weight,
                time_complexity_weight=form_time_complexity_weight,
                space_complexity_weight=form_space_complexity_weight,
            )
            if question_type == "multiple_choice":
                question.options = [
                    QuestionOption(text=option, is_correct=index == correct_option)
                    for index, option in enumerate(options)
                ]
            if question_type == "coding":
                question.test_cases = [
                    CodeTestCase(
                        position=test_case["position"],
                        input_text=test_case["input_text"],
                        expected_output=test_case["expected_output"],
                        timeout_ms=test_case["timeout_ms"],
                        is_hidden=test_case["is_hidden"],
                    )
                    for test_case in form_test_cases
                ]
            db.session.add(question)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                flash("Soru kaydedilemedi. Bilgileri kontrol edip yeniden deneyin.", "danger")
            else:
                flash("Soru soru bankasına eklendi.", "success")
                return redirect(url_for("teacher.questions"))

    question_list = (
        Question.query.filter_by(teacher_id=current_user.id)
        .order_by(Question.id.desc())
        .all()
    )
    return render_template(
        "teacher/questions.html",
        categories=categories,
        questions=question_list,
        difficulties=DIFFICULTIES,
        form_text=form_text,
        form_category_id=form_category_id,
        form_difficulty=form_difficulty,
        form_question_type=form_question_type,
        form_expected_answer=form_expected_answer,
        form_options=form_options,
        form_correct_option=form_correct_option,
        time_complexities=TIME_COMPLEXITIES,
        space_complexities=SPACE_COMPLEXITIES,
        form_starter_code=form_starter_code,
        form_expected_time_complexity=form_expected_time_complexity,
        form_expected_space_complexity=form_expected_space_complexity,
        form_test_timeout_ms=form_test_timeout_ms,
        form_test_cases=form_test_cases,
        form_test_score_weight=form_test_score_weight,
        form_time_complexity_weight=form_time_complexity_weight,
        form_space_complexity_weight=form_space_complexity_weight,
    )


@teacher_bp.route("/categories", methods=["POST"])
@roles_required("teacher")
def create_category():
    name = request.form.get("name", "").strip()
    if not name or len(name) > 80:
        flash("Kategori adı 1 ile 80 karakter arasında olmalıdır.", "danger")
    elif QuestionCategory.query.filter_by(
        teacher_id=current_user.id,
        name=name,
    ).first() is not None:
        flash("Bu kategori zaten mevcut.", "danger")
    else:
        db.session.add(QuestionCategory(teacher_id=current_user.id, name=name))
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("Bu kategori zaten mevcut.", "danger")
        else:
            flash("Kategori eklendi.", "success")
    return redirect(url_for("teacher.questions"))


@teacher_bp.route("/questions/<int:question_id>/edit", methods=["GET", "POST"])
@roles_required("teacher")
def edit_question(question_id):
    question = _owned_question(question_id)
    if _question_used_in_exam(question_id):
        flash("Yayımlanmış sınavlardaki sorular değiştirilemez.", "warning")
        return redirect(url_for("teacher.questions"))

    categories = QuestionCategory.query.filter_by(
        teacher_id=current_user.id
    ).order_by(QuestionCategory.name).all()
    form_text = None
    form_category_id = None
    form_difficulty = None
    form_question_type = None
    form_expected_answer = None
    form_options = None
    form_correct_option = None
    form_starter_code = None
    form_expected_time_complexity = None
    form_expected_space_complexity = None
    form_test_timeout_ms = None
    form_test_cases = None
    form_test_score_weight = None
    form_time_complexity_weight = None
    form_space_complexity_weight = None

    if request.method == "POST":
        (
            text,
            category_id,
            difficulty,
            question_type,
            expected_answer,
            options,
            correct_option,
        ) = _question_form_values()
        form_text = text
        form_category_id = category_id
        form_difficulty = difficulty
        form_question_type = question_type
        form_expected_answer = expected_answer
        form_options = request.form.getlist("option_text")
        form_correct_option = request.form.get("correct_option", type=int)
        coding_values = _coding_question_form_values()
        (
            form_starter_code,
            form_expected_time_complexity,
            form_expected_space_complexity,
            form_test_timeout_ms,
            form_test_cases,
            form_test_score_weight,
            form_time_complexity_weight,
            form_space_complexity_weight,
        ) = coding_values
        error = _validate_question_values(
            text,
            category_id,
            difficulty,
            question_type,
            expected_answer,
            options,
            correct_option,
            coding_values,
        )
        if error:
            flash(error, "danger")
        else:
            question.text = text
            question.category_id = category_id
            question.difficulty = difficulty
            question.question_type = question_type
            question.expected_answer = (
                expected_answer if question_type == "classic" else ""
            )
            question.complexity_input = (
                request.form.get("complexity_input", "").strip()
                if question_type == "coding"
                else ""
            )
            question.starter_code = (
                form_starter_code if question_type == "coding" else ""
            )
            question.expected_time_complexity = (
                form_expected_time_complexity
                if question_type == "coding"
                else ""
            )
            question.expected_space_complexity = (
                form_expected_space_complexity
                if question_type == "coding"
                else ""
            )
            question.test_timeout_ms = (
                form_test_timeout_ms if question_type == "coding" else 2000
            )
            question.test_score_weight = (
                form_test_score_weight if question_type == "coding" else 70
            )
            question.time_complexity_weight = (
                form_time_complexity_weight if question_type == "coding" else 15
            )
            question.space_complexity_weight = (
                form_space_complexity_weight if question_type == "coding" else 15
            )
            question.options = (
                [
                    QuestionOption(text=option, is_correct=index == correct_option)
                    for index, option in enumerate(options)
                ]
                if question_type == "multiple_choice"
                else []
            )
            # Eski satırlar önce silinmeli; aksi halde (soru, sıra) çakışır.
            question.test_cases = []
            db.session.flush()
            if question_type == "coding":
                question.test_cases = [
                    CodeTestCase(
                        position=test_case["position"],
                        input_text=test_case["input_text"],
                        expected_output=test_case["expected_output"],
                        timeout_ms=test_case["timeout_ms"],
                        is_hidden=test_case["is_hidden"],
                    )
                    for test_case in form_test_cases
                ]
            db.session.commit()
            flash("Soru güncellendi.", "success")
            return redirect(url_for("teacher.questions"))

    return render_template(
        "teacher/question_form.html",
        categories=categories,
        difficulties=DIFFICULTIES,
        question=question,
        form_text=form_text,
        form_category_id=form_category_id,
        form_difficulty=form_difficulty,
        form_question_type=form_question_type,
        form_expected_answer=form_expected_answer,
        form_options=form_options,
        form_correct_option=form_correct_option,
        time_complexities=TIME_COMPLEXITIES,
        space_complexities=SPACE_COMPLEXITIES,
        form_starter_code=form_starter_code,
        form_expected_time_complexity=form_expected_time_complexity,
        form_expected_space_complexity=form_expected_space_complexity,
        form_test_timeout_ms=form_test_timeout_ms,
        form_test_cases=form_test_cases,
        form_test_score_weight=form_test_score_weight,
        form_time_complexity_weight=form_time_complexity_weight,
        form_space_complexity_weight=form_space_complexity_weight,
    )


@teacher_bp.route("/questions/<int:question_id>/delete", methods=["POST"])
@roles_required("teacher")
def delete_question(question_id):
    question = _owned_question(question_id)
    exam_links = ExamQuestion.query.filter_by(question_id=question_id).all()
    if any(link.exam.teacher_id == current_user.id for link in exam_links):
        flash("Bir sınavda kullanılan soru silinemez.", "warning")
    else:
        db.session.delete(question)
        db.session.commit()
        flash("Soru silindi.", "success")
    return redirect(url_for("teacher.questions"))


@teacher_bp.route("/exams", methods=["GET", "POST"])
@roles_required("teacher")
def exams():
    questions = (
        Question.query.filter_by(teacher_id=current_user.id)
        .order_by(Question.id.desc())
        .all()
    )
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        starts_at_value = request.form.get("starts_at_utc", "")
        duration_minutes = request.form.get("duration_minutes", type=int)
        mc_weight = request.form.get("mc_weight", type=int, default=40)
        classic_weight = request.form.get("classic_weight", type=int, default=30)
        coding_weight = request.form.get("coding_weight", type=int, default=30)
        question_ids = request.form.getlist("question_ids", type=int)
        unique_question_ids = list(dict.fromkeys(question_ids))

        if not title or len(title) > 120:
            flash("Sınav adı 1 ile 120 karakter arasında olmalıdır.", "danger")
        elif duration_minutes is None or not 1 <= duration_minutes <= 480:
            flash("Sınav süresi 1 ile 480 dakika arasında olmalıdır.", "danger")
        elif (
            mc_weight < 0
            or classic_weight < 0
            or coding_weight < 0
            or mc_weight + classic_weight + coding_weight != 100
        ):
            flash("Puan ağırlıkları 0 veya daha büyük olmalı ve toplamları 100 olmalıdır.", "danger")
        elif not unique_question_ids:
            flash("Sınava en az bir soru ekleyin.", "danger")
        else:
            try:
                starts_at = datetime.fromisoformat(
                    starts_at_value.replace("Z", "+00:00")
                )
                if starts_at.tzinfo is None:
                    raise ValueError("UTC timezone is required")
                starts_at = starts_at.astimezone(timezone.utc).replace(tzinfo=None)
            except (TypeError, ValueError):
                starts_at = None

            if starts_at is None or starts_at <= _utc_now():
                flash("Sınav başlangıç zamanı gelecekte olmalıdır.", "danger")
            else:
                question_by_id = {
                    question.id: question
                    for question in Question.query.filter(
                        Question.teacher_id == current_user.id,
                        Question.id.in_(unique_question_ids),
                    ).all()
                }
                selected_questions = [
                    question_by_id[question_id]
                    for question_id in unique_question_ids
                    if question_id in question_by_id
                ]
                students = User.query.filter_by(role="student").order_by(User.id).all()
                if len(selected_questions) != len(unique_question_ids):
                    flash("Seçilen sorulardan biri size ait değil veya bulunamadı.", "danger")
                elif not students:
                    flash("Sınavı atamak için kayıtlı öğrenci bulunamadı.", "danger")
                else:
                    exam = Exam(
                        teacher_id=current_user.id,
                        title=title,
                        starts_at=starts_at,
                        duration_minutes=duration_minutes,
                        created_at=_utc_now(),
                        mc_weight=mc_weight,
                        classic_weight=classic_weight,
                        coding_weight=coding_weight,
                    )
                    exam.exam_questions = [
                        ExamQuestion(question=question, position=index)
                        for index, question in enumerate(selected_questions)
                    ]
                    exam.assignments = [
                        ExamAssignment(student=student) for student in students
                    ]
                    db.session.add(exam)
                    try:
                        db.session.commit()
                    except IntegrityError:
                        db.session.rollback()
                        flash("Sınav kaydedilemedi. Lütfen tekrar deneyin.", "danger")
                    else:
                        flash(
                            "Sınav yayımlandı ve {} öğrenciye atandı.".format(
                                len(students)
                            ),
                            "success",
                        )
                        return redirect(url_for("teacher.exams"))

    exam_list = (
        Exam.query.filter_by(teacher_id=current_user.id)
        .order_by(Exam.starts_at.desc())
        .all()
    )
    return render_template(
        "teacher/exams.html",
        questions=questions,
        exams=exam_list,
        now=_utc_now(),
        student_count=User.query.filter_by(role="student").count(),
    )


@teacher_bp.route("/exams/<int:exam_id>/results")
@roles_required("teacher")
def exam_results(exam_id):
    exam = Exam.query.filter_by(
        id=exam_id,
        teacher_id=current_user.id,
    ).first_or_404()
    assignments = (
        ExamAssignment.query.filter_by(exam_id=exam.id)
        .join(User, ExamAssignment.student_id == User.id)
        .order_by(User.full_name)
        .all()
    )
    submitted = [assignment for assignment in assignments if assignment.submitted_at]
    submitted_scores = [
        assignment.weighted_score for assignment in submitted
    ]
    code_answers = [
        answer
        for assignment in submitted
        for answer in assignment.code_answers
    ]
    code_reports = {}
    for answer in code_answers:
        try:
            report = json.loads(answer.report_json)
        except (TypeError, ValueError):
            current_app.logger.exception(
                "Invalid code evaluation report for answer %s", answer.id
            )
            abort(500)
        if not isinstance(report, dict):
            current_app.logger.error(
                "Invalid code evaluation report for answer %s", answer.id
            )
            abort(500)
        code_reports[answer.id] = report
    # Derlenmeyen kod çalışmadığı için süre ve karmaşıklık istatistiğine girmez.
    compiled_answers = [
        answer for answer in code_answers
        if code_reports[answer.id].get("compile_success")
    ]
    class_average = (
        round(sum(submitted_scores) / len(submitted_scores), 1)
        if submitted_scores
        else 0
    )
    code_pass_ratio = (
        round(
            sum(
                answer.test_passed / answer.test_total
                if answer.test_total
                else 0
                for answer in code_answers
            ) / len(code_answers) * 100,
            1,
        )
        if code_answers
        else 0
    )
    average_execution_ms = (
        round(
            sum(answer.execution_time_ms for answer in compiled_answers)
            / len(compiled_answers)
        )
        if compiled_answers
        else 0
    )
    space_complexity_counts = {
        complexity: sum(
            1 for answer in compiled_answers
            if answer.space_complexity == complexity
        )
        for complexity in SPACE_COMPLEXITIES
    }
    time_complexity_counts = {
        complexity: sum(
            1 for answer in compiled_answers
            if answer.time_complexity == complexity
        )
        for complexity in TIME_COMPLEXITIES
    }
    return render_template(
        "teacher/results.html",
        exam=exam,
        assignments=assignments,
        now=_utc_now(),
        ends_at=exam.starts_at + timedelta(minutes=exam.duration_minutes),
        class_average=class_average,
        submitted_count=len(submitted),
        code_pass_ratio=code_pass_ratio,
        average_execution_ms=average_execution_ms,
        space_complexity_counts=space_complexity_counts,
        time_complexity_counts=time_complexity_counts,
        code_reports=code_reports,
    )


@teacher_bp.route("/logs")
@roles_required("teacher")
def submission_logs():
    path = current_app.config["SUBMISSION_LOG_PATH"]
    try:
        events = read_recent_submission_logs(path)
    except (OSError, ValueError):
        current_app.logger.exception("Gönderim log dosyası okunamadı: %s", path)
        abort(500)
    return render_template("teacher/logs.html", events=events)
