import json
import os
import re
import shutil
import subprocess
import tempfile
import time

from .complexity_meter import infer_input_template, measure_complexity


TIME_COMPLEXITIES = (
    "O(1)",
    "O(log n)",
    "O(n)",
    "O(n log n)",
    "O(n^2)",
    "O(n^3)",
    "O(2^n)",
)
SPACE_COMPLEXITIES = ("O(1)", "O(log n)", "O(n)", "O(n^2)")


def _find_compiler():
    compiler = shutil.which("gcc") or shutil.which("clang")
    if compiler is None and os.name == "nt":
        # CodeBlocks derleyiciyi PATH'e eklemeden kurar.
        for variable in ("ProgramFiles", "ProgramFiles(x86)"):
            compiler = shutil.which(
                "gcc",
                path=os.path.join(
                    os.environ.get(variable, ""), "CodeBlocks", "MinGW", "bin"
                ),
            )
            if compiler is not None:
                break
    return compiler


def _normalize_newlines(value):
    return str(value).replace("\r\n", "\n")


def compile_and_run(
    source_code, test_cases, timeout_ms=2000, complexity_input=""
):
    time_complexity, space_complexity = infer_complexities(
        source_code if isinstance(source_code, str) else ""
    )
    if not isinstance(source_code, str) or not source_code.strip():
        return {
            "compile_success": False,
            "compile_output": "Kaynak kod boş olamaz.",
            "test_passed": 0,
            "test_total": len(test_cases),
            "test_results": [],
            "time_complexity": time_complexity,
            "space_complexity": space_complexity,
            "peak_memory_kb": 0,
        }
    if len(source_code) > 100000:
        return {
            "compile_success": False,
            "compile_output": "Kaynak kod en fazla 100000 karakter olabilir.",
            "test_passed": 0,
            "test_total": len(test_cases),
            "test_results": [],
            "time_complexity": time_complexity,
            "space_complexity": space_complexity,
            "peak_memory_kb": 0,
        }

    forbidden_patterns = (
        r"\bsystem\s*\(",
        r"\b_?w?popen\s*\(",
        r"\bfreopen\s*\(",
    )
    for pattern in forbidden_patterns:
        if re.search(pattern, source_code, flags=re.IGNORECASE):
            return {
                "compile_success": False,
                "compile_output": "Güvenlik nedeniyle system/popen/freopen kullanılamaz.",
                "test_passed": 0,
                "test_total": len(test_cases),
                "test_results": [],
                "time_complexity": time_complexity,
                "space_complexity": space_complexity,
                "peak_memory_kb": 0,
            }

    compiler = _find_compiler()
    if compiler is None:
        return {
            "compile_success": False,
            "compile_output": "Sistemde GCC veya Clang derleyicisi bulunamadı.",
            "test_passed": 0,
            "test_total": len(test_cases),
            "test_results": [],
            "time_complexity": time_complexity,
            "space_complexity": space_complexity,
            "peak_memory_kb": 0,
        }

    with tempfile.TemporaryDirectory(prefix="examflow-c-") as workdir:
        source_path = os.path.join(workdir, "submission.c")
        executable_path = os.path.join(workdir, "submission.exe")
        if os.name != "nt":
            executable_path = os.path.join(workdir, "submission")

        with open(source_path, "w", encoding="utf-8", newline="\n") as source_file:
            source_file.write(source_code)

        compiler_env = dict(os.environ)
        compiler_env["PATH"] = (
            os.path.dirname(compiler) + os.pathsep + compiler_env.get("PATH", "")
        )
        compile_command = [
            compiler,
            "-std=c11",
            "-O0",
            "-Wall",
            "-Wextra",
            source_path,
            "-o",
            executable_path,
        ]
        try:
            compile_process = subprocess.run(
                compile_command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=10,
                check=False,
                cwd=workdir,
                env=compiler_env,
            )
        except subprocess.TimeoutExpired:
            compile_process = subprocess.CompletedProcess(
                compile_command, 1, b"",
                "Derleme zaman aşımına uğradı.".encode("utf-8"),
            )
        compile_output = (
            compile_process.stdout + compile_process.stderr
        ).decode("utf-8", errors="replace").strip()
        # Geçici klasör yolunu öğrenciye gösterme.
        compile_output = compile_output.replace(workdir + os.sep, "")
        if compile_process.returncode != 0:
            return {
                "compile_success": False,
                "compile_output": compile_output or "Derleme başarısız.",
                "test_passed": 0,
                "test_total": len(test_cases),
                "test_results": [],
                "time_complexity": time_complexity,
                "space_complexity": space_complexity,
                "peak_memory_kb": 0,
                "execution_time_ms": 0,
            }

        results = []
        passed = 0
        total_execution_ms = 0
        peak_memory_kb = 0
        for index, test_case in enumerate(test_cases, start=1):
            input_text = _normalize_newlines(test_case.get("input_text", ""))
            expected_output = _normalize_newlines(
                test_case.get("expected_output", "")
            )
            case_timeout_ms = max(
                100,
                min(int(test_case.get("timeout_ms", timeout_ms)), 10000),
            )
            started = time.perf_counter()
            try:
                run_process = subprocess.run(
                    [executable_path],
                    input=input_text,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=case_timeout_ms / 1000.0,
                    check=False,
                    cwd=workdir,
                    encoding="utf-8",
                    errors="replace",
                )
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                actual_output = run_process.stdout.strip()
                expected_output = str(expected_output).strip()
                timed_out = False
                runtime_error = run_process.returncode != 0
                passed_case = (
                    not runtime_error
                    and actual_output == expected_output
                )
                if passed_case:
                    passed += 1
                results.append(
                    {
                        "position": index,
                        "passed": passed_case,
                        "actual_output": run_process.stdout,
                        "expected_output": expected_output,
                        "execution_time_ms": elapsed_ms,
                        "timeout": timed_out,
                        "runtime_error": runtime_error,
                        "error_output": run_process.stderr,
                        "hidden": bool(test_case.get("is_hidden", False)),
                    }
                )
                total_execution_ms += elapsed_ms
            except subprocess.TimeoutExpired as error:
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                actual_output = error.stdout.decode(
                    "utf-8", errors="replace"
                ).strip() if isinstance(error.stdout, bytes) else str(error.stdout or "").strip()
                results.append(
                    {
                        "position": index,
                        "passed": False,
                        "actual_output": actual_output,
                        "expected_output": str(expected_output).strip(),
                        "execution_time_ms": elapsed_ms,
                        "timeout": True,
                        "runtime_error": False,
                        "error_output": "Çalışma zaman aşımına uğradı.",
                        "hidden": bool(test_case.get("is_hidden", False)),
                    }
                )

        measured = measure_complexity(
            source_code,
            complexity_input.strip() or infer_input_template(test_cases),
            compiler,
            workdir,
            compiler_env,
        )
        if measured is not None:
            time_complexity = measured["time_complexity"]
            space_complexity = measured["space_complexity"]
            peak_memory_kb = measured["peak_memory_kb"]

    return {
        "compile_success": True,
        "compile_output": compile_output or "Derleme başarılı.",
        "test_passed": passed,
        "test_total": len(test_cases),
        "test_results": results,
        "visible_test_results": [
            result for result in results if not result["hidden"]
        ],
        "hidden_test_passed": sum(
            1 for result in results
            if result["hidden"] and result["passed"]
        ),
        "hidden_test_total": sum(
            1 for result in results if result["hidden"]
        ),
        "time_complexity": time_complexity,
        "space_complexity": space_complexity,
        "peak_memory_kb": peak_memory_kb,
        "analysis_method": "measured" if measured else "static_source_estimate",
        "measurements": measured["measurements"] if measured else [],
        "execution_time_ms": total_execution_ms,
    }


def infer_complexities(source_code):
    code = _strip_comments_and_literals(source_code)
    loops = _find_loops(code)

    time_complexity = "O(1)"
    for loop in loops:
        ancestors = [
            parent
            for parent in loops
            if parent["body_start"] <= loop["start"] < parent["body_end"]
            and not parent["constant_bound"]
        ]
        if loop["constant_bound"]:
            continue
        path = ancestors + [loop]
        linear_count = sum(not item["logarithmic"] for item in path)
        logarithmic_count = len(path) - linear_count
        if linear_count >= 3:
            candidate = "O(n^3)"
        elif linear_count >= 2:
            candidate = "O(n^2)"
        elif linear_count == 1 and logarithmic_count:
            candidate = "O(n log n)"
        elif linear_count == 1:
            candidate = "O(n)"
        elif logarithmic_count:
            candidate = "O(log n)"
        else:
            candidate = "O(1)"
        if _time_complexity_rank(candidate) > _time_complexity_rank(time_complexity):
            time_complexity = candidate

    recursive_functions = _find_recursive_functions(code)
    for recursion in recursive_functions:
        candidate = recursion["time_complexity"]
        if _time_complexity_rank(candidate) > _time_complexity_rank(time_complexity):
            time_complexity = candidate

    space_complexity = _infer_space_complexity(code, recursive_functions)
    return time_complexity, space_complexity


def _strip_comments_and_literals(source_code):
    code = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', " ", source_code)
    code = re.sub(r"/\*.*?\*/", " ", code, flags=re.DOTALL)
    return re.sub(r"//.*?$", " ", code, flags=re.MULTILINE)


def _matching_delimiter(code, start, opening, closing):
    depth = 0
    for index in range(start, len(code)):
        if code[index] == opening:
            depth += 1
        elif code[index] == closing:
            depth -= 1
            if depth == 0:
                return index
    return len(code) - 1


def _statement_end(code, start):
    while start < len(code) and code[start].isspace():
        start += 1
    if start >= len(code):
        return start
    if code[start] == "{":
        return _matching_delimiter(code, start, "{", "}") + 1

    control = re.match(r"(?:for|while|if|switch)\s*\(", code[start:])
    if control:
        opening = start + control.group(0).find("(")
        closing = _matching_delimiter(code, opening, "(", ")")
        end = _statement_end(code, closing + 1)
        if control.group(0).startswith("if"):
            else_match = re.match(r"\s*else\b", code[end:])
            if else_match:
                end = _statement_end(code, end + else_match.end())
        return end

    paren_depth = 0
    for index in range(start, len(code)):
        if code[index] == "(":
            paren_depth += 1
        elif code[index] == ")":
            paren_depth = max(0, paren_depth - 1)
        elif code[index] == ";" and paren_depth == 0:
            return index + 1
    return len(code)


def _find_loops(code):
    loops = []
    for match in re.finditer(r"\b(for|while)\s*\(", code):
        opening = match.end() - 1
        closing = _matching_delimiter(code, opening, "(", ")")
        body_start = closing + 1
        body_end = _statement_end(code, body_start)
        header = code[opening + 1:closing]
        logarithmic = bool(
            re.search(
                r"(?:/=\s*2|>>=\s*1|\*=\s*2|(?:/|>>|\*)\s*2\b)",
                header,
            )
        )
        constant_bound = False
        if match.group(1) == "for":
            header_parts = header.split(";")
            if len(header_parts) == 3:
                variable_match = re.search(
                    r"(?:[A-Za-z_]\w*\s+)?([A-Za-z_]\w*)\s*=",
                    header_parts[0],
                )
                loop_variable = variable_match.group(1) if variable_match else ""
                condition_identifiers = set(
                    re.findall(r"\b[A-Za-z_]\w*\b", header_parts[1])
                )
                condition_identifiers.discard(loop_variable)
                condition_identifiers.difference_update(
                    re.findall(
                        r"^\s*#\s*define\s+([A-Za-z_]\w*)\s+\d+\b",
                        code,
                        re.MULTILINE,
                    )
                )
                constant_bound = not condition_identifiers
        if match.group(1) == "while" and not re.search(
            r"\b(?:for|while)\s*\(", code[body_start:body_end]
        ):
            logarithmic = logarithmic or bool(
                re.search(
                    r"(?:/=\s*2|>>=\s*1|\*=\s*2)",
                    code[body_start:body_end],
                )
            )
        loops.append(
            {
                "start": match.start(),
                "body_start": body_start,
                "body_end": body_end,
                "logarithmic": logarithmic,
                "constant_bound": constant_bound,
            }
        )
    return loops


def _find_recursive_functions(code):
    functions = []
    definition_pattern = re.compile(
        r"\b(?:int|void|long|double|float|char|unsigned|size_t)\s+"
        r"([A-Za-z_]\w*)\s*\([^;{}]*\)\s*\{"
    )
    for match in definition_pattern.finditer(code):
        name = match.group(1)
        opening = code.find("{", match.start(), match.end())
        closing = _matching_delimiter(code, opening, "{", "}")
        body = code[opening + 1:closing]
        calls = list(re.finditer(r"\b{}\s*\(([^)]*)\)".format(re.escape(name)), body))
        if not calls:
            continue
        if len(calls) > 1:
            complexity = "O(2^n)"
        elif re.search(r"/\s*2|>>\s*1", calls[0].group(1)):
            complexity = "O(log n)"
        else:
            complexity = "O(n)"
        functions.append(
            {
                "time_complexity": complexity,
                "space_complexity": (
                    "O(log n)" if complexity == "O(log n)" else "O(n)"
                ),
            }
        )
    return functions


def _infer_space_complexity(code, recursive_functions):
    dimensions = re.findall(
        r"\b(?:char|short|int|long|float|double|struct\s+\w+)\s+"
        r"(?:\*+\s*)?\w+\s*((?:\[\s*[^\]]+\s*\])+)",
        code,
    )
    dimensions = re.findall(r"\[\s*([^\]]+)\s*\]", " ".join(dimensions))
    variable_dimensions = [
        dimension
        for dimension in dimensions
        if re.search(r"[A-Za-z_]\w*", dimension)
        and not re.fullmatch(r"\s*\d+\s*", dimension)
    ]
    variable_allocations = []
    allocation_pattern = re.compile(r"\b(?:malloc|calloc|realloc)\s*\(")
    constant_macros = set(
        re.findall(r"^\s*#\s*define\s+([A-Za-z_]\w*)\s+\d+\b", code, re.MULTILINE)
    )
    for match in allocation_pattern.finditer(code):
        opening = code.find("(", match.start())
        closing = _matching_delimiter(code, opening, "(", ")")
        size = re.sub(r"\bsizeof\s*(?:\([^)]*\)|\*+\s*\w+)", " ", code[opening + 1:closing])
        identifiers = [
            item for item in re.findall(r"\b[A-Za-z_]\w*\b", size)
            if item not in constant_macros
        ]
        if identifiers:
            variable_allocations.append((size, identifiers))
    if any("*" in size and len(identifiers) > 1 for size, identifiers in variable_allocations):
        return "O(n^2)"
    if variable_dimensions:
        return "O(n^2)" if len(variable_dimensions) >= 2 else "O(n)"
    if variable_allocations:
        return "O(n)"
    if any(item["space_complexity"] == "O(n)" for item in recursive_functions):
        return "O(n)"
    if recursive_functions:
        return "O(log n)"
    return "O(1)"


def _time_complexity_rank(complexity):
    return {
        "O(1)": 0,
        "O(log n)": 1,
        "O(n)": 2,
        "O(n log n)": 3,
        "O(n^2)": 4,
        "O(n^3)": 5,
        "O(2^n)": 6,
    }.get(complexity, 0)


def build_complexity_report(source_code, evaluation):
    report = {
        "compile_success": evaluation["compile_success"],
        "compile_output": evaluation["compile_output"],
        "test_passed": evaluation["test_passed"],
        "test_total": evaluation["test_total"],
        "time_complexity": evaluation.get("time_complexity", ""),
        "space_complexity": evaluation.get("space_complexity", ""),
        "analysis_method": evaluation.get(
            "analysis_method", "static_source_estimate"
        ),
        "measurements": evaluation.get("measurements", []),
        "peak_memory_kb": evaluation.get("peak_memory_kb", 0),
        "execution_time_ms": evaluation.get("execution_time_ms", 0),
        "test_results": evaluation.get("test_results", []),
    }
    report["source_complexity"] = infer_complexities(source_code)
    return json.dumps(report, ensure_ascii=False)
