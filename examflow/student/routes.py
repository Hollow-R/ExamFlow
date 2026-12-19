from datetime import datetime, timedelta, timezone

from flask import abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user

from ..auth.decorators import roles_required
from ..extensions import db
from ..models import Exam, ExamAssignment, StudentAnswer, TextStudentAnswer
from ..models import CodeStudentAnswer
from ..code_evaluator import build_complexity_report, compile_and_run
from ..submission_logs import append_submission_log
from . import student_bp


def _assignment_for_current_student(assignment_id):
    assignment = ExamAssignment.query.filter_by(
        id=assignment_id,
        student_id=current_user.id,
    ).first()
    if assignment is None:
        abort(404)
    return assignment


def _exam_ends_at(assignment):
    return assignment.exam.starts_at + timedelta(
        minutes=assignment.exam.duration_minutes
    )


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@student_bp.route("/")
@roles_required("student")
def dashboard():
    assignments = (
        ExamAssignment.query.filter_by(student_id=current_user.id)
        .join(ExamAssignment.exam)
        .order_by(Exam.starts_at)
        .all()
    )
    now = _utc_now()
    return render_template(
        "student/dashboard.html",
        assignments=assignments,
        now=now,
        timedelta=timedelta,
    )


@student_bp.route("/exams/<int:assignment_id>", methods=["GET", "POST"])
@roles_required("student")
def take_exam(assignment_id):
    assignment = _assignment_for_current_student(assignment_id)
    exam = assignment.exam
    now = _utc_now()
    ends_at = _exam_ends_at(assignment)
    compile_reports = {}

    if request.method == "POST":
        if assignment.submitted_at is not None:
            flash("Bu sınavın cevapları daha önce gönderildi.", "warning")
        elif now < exam.starts_at:
            flash("Sınav henüz başlamadı.", "warning")
        elif now >= ends_at:
            flash("Sınav süresi dolduğu için cevap gönderilemedi.", "danger")
        else:
            compile_question_id = request.form.get("compile_question_id", type=int)
            if compile_question_id is not None:
                exam_question = next(
                    (
                        item
                        for item in exam.exam_questions
                        if item.id == compile_question_id
                        and item.question.question_type == "coding"
                    ),
                    None,
                )
                if exam_question is None:
                    flash("Derlenecek kodlama sorusu geçerli değil.", "danger")
                else:
                    source_code = request.form.get(
                        "code_answer_{}".format(exam_question.id),
                        "",
                    )
                    test_cases = [
                        {
                            "input_text": test_case.input_text,
                            "expected_output": test_case.expected_output,
                            "timeout_ms": test_case.timeout_ms,
                            "is_hidden": test_case.is_hidden,
                        }
                        for test_case in exam_question.question.test_cases
                    ]
                    compile_reports[exam_question.id] = compile_and_run(
                        source_code,
                        test_cases,
                        exam_question.question.test_timeout_ms,
                        exam_question.question.complexity_input,
                    )
                    compile_reports[exam_question.id]["source_code"] = source_code
            else:
                answers = []
                text_answers = []
                code_answers = []
                invalid_selection = False
                score = 0
                mc_total = mc_correct = classic_total = classic_correct = 0
                coding_total = coding_score_sum = 0
                for exam_question in exam.exam_questions:
                    question = exam_question.question
                    if question.question_type == "coding":
                        coding_total += 1
                        field_name = "code_answer_{}".format(exam_question.id)
                        source_code = request.form.get(field_name, "")
                        if len(source_code) > 100000:
                            invalid_selection = True
                            break
                        test_cases = [
                            {
                                "input_text": test_case.input_text,
                                "expected_output": test_case.expected_output,
                                "timeout_ms": test_case.timeout_ms,
                                "is_hidden": test_case.is_hidden,
                            }
                            for test_case in question.test_cases
                        ]
                        evaluation = compile_and_run(
                            source_code,
                            test_cases,
                            question.test_timeout_ms,
                            question.complexity_input,
                        )
                        test_ratio = (
                            evaluation["test_passed"] / evaluation["test_total"]
                            if evaluation["test_total"] > 0
                            else 0
                        )
                        time_match = (
                            evaluation["compile_success"]
                            and evaluation.get("time_complexity", "")
                            == question.expected_time_complexity
                        )
                        space_match = (
                            evaluation["compile_success"]
                            and evaluation.get("space_complexity", "")
                            == question.expected_space_complexity
                        )
                        code_score = round(
                            test_ratio * question.test_score_weight
                            + (
                                question.time_complexity_weight
                                if time_match
                                else 0
                            )
                            + (
                                question.space_complexity_weight
                                if space_match
                                else 0
                            )
                        )
                        if test_ratio == 0:
                            # Hiç test geçmeyen kod karmaşıklıktan puan alamaz.
                            code_score = 0
                        coding_score_sum += code_score
                        if test_ratio == 1 and time_match and space_match:
                            score += 1
                        code_answers.append(
                            CodeStudentAnswer(
                                exam_question=exam_question,
                                source_code=source_code,
                                compile_output=evaluation["compile_output"],
                                test_passed=evaluation["test_passed"],
                                test_total=evaluation["test_total"],
                                time_complexity=evaluation.get(
                                    "time_complexity", ""
                                ),
                                space_complexity=evaluation.get(
                                    "space_complexity", ""
                                ),
                                peak_memory_kb=evaluation.get(
                                    "peak_memory_kb", 0
                                ),
                                execution_time_ms=evaluation.get(
                                    "execution_time_ms", 0
                                ),
                                score=code_score,
                                report_json=build_complexity_report(
                                    source_code, evaluation
                                ),
                            )
                        )
                        continue

                    if question.question_type == "classic":
                        classic_total += 1
                        field_name = "text_answer_{}".format(exam_question.id)
                        answer_text = request.form.get(field_name, "")
                        if len(answer_text) > 10000:
                            invalid_selection = True
                            break
                        if field_name in request.form:
                            text_answers.append(
                                TextStudentAnswer(
                                    exam_question=exam_question,
                                    answer_text=answer_text,
                                )
                            )
                        if answer_text.strip().casefold() == question.expected_answer.strip().casefold():
                            score += 1
                            classic_correct += 1
                        continue

                    field_name = "answer_{}".format(exam_question.id)
                    raw_option_id = request.form.get(field_name, "")
                    mc_total += 1
                    if raw_option_id:
                        try:
                            option_id = int(raw_option_id)
                        except ValueError:
                            invalid_selection = True
                            break

                        option = next(
                            (
                                option
                                for option in question.options
                                if option.id == option_id
                            ),
                            None,
                        )
                        if option is None:
                            invalid_selection = True
                            break
                        answers.append(
                            StudentAnswer(
                                exam_question=exam_question,
                                selected_option=option,
                            )
                        )
                        if option.is_correct:
                            score += 1
                            mc_correct += 1

                if invalid_selection:
                    flash("Gönderilen yanıtlardan biri geçersiz veya çok uzun.", "danger")
                else:
                    mc_ratio = mc_correct / mc_total if mc_total else 0
                    classic_ratio = (
                        classic_correct / classic_total
                        if classic_total
                        else 0
                    )
                    coding_ratio = (
                        coding_score_sum / (coding_total * 100)
                        if coding_total
                        else 0
                    )
                    active_categories = []
                    if mc_total:
                        active_categories.append((mc_ratio, exam.mc_weight))
                    if classic_total:
                        active_categories.append((classic_ratio, exam.classic_weight))
                    if coding_total:
                        active_categories.append((coding_ratio, exam.coding_weight))
                    active_weight = sum(weight for _, weight in active_categories)
                    assignment.answers = answers
                    assignment.text_answers = text_answers
                    assignment.code_answers = code_answers
                    assignment.score = score
                    assignment.weighted_score = (
                        round(
                            sum(ratio * weight for ratio, weight in active_categories)
                            * 100
                            / active_weight
                        )
                        if active_weight
                        else 0
                    )
                    assignment.submitted_at = now
                    db.session.commit()
                    try:
                        append_submission_log(current_app, assignment)
                    except OSError:
                        current_app.logger.exception(
                            "Sınav gönderimi veritabanına kaydedildi ancak log dosyasına yazılamadı."
                        )
                        flash(
                            "Cevaplar kaydedildi ancak gönderim logu yazılamadı.",
                            "warning",
                        )
                    flash("Sınav cevaplarınız kaydedildi.", "success")
                    return redirect(url_for("student.take_exam", assignment_id=assignment.id))

    return render_template(
        "student/take_exam.html",
        assignment=assignment,
        exam=exam,
        now=now,
        ends_at=ends_at,
        compile_reports=compile_reports,
    )
