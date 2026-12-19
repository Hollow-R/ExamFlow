"""C kodunu büyüyen girdilerle çalıştırıp zaman ve bellek karmaşıklığını ölçer.

Kod, küçük bir ölçüm dosyasıyla birlikte ayrıca derlenir. Her girdi boyutu için
çalışma süresi, yürütülen adım (temel blok) sayısı ve en yüksek yığın + heap
belleği kaydedilir. Büyüme sınıfı adım ve bellek değerlerine eğri oturtularak
bulunur; adım sayısı, milisaniyenin aksine bilgisayarın yükünden etkilenmez.
"""
import math
import os
import random
import re
import subprocess
import time


SIZES = (7, 13, 31, 61, 127, 251, 1021, 4093, 16381, 65521)
SMALL_SIZES = (8, 11, 14, 17, 20, 23, 26, 29)
RUN_TIMEOUT_SECONDS = 1.5
SLOW_RUN_MS = 250
TOTAL_BUDGET_SECONDS = 8
METRICS_FILE = "examflow_metrics.txt"

_GROWTH = {
    "O(log n)": lambda n: math.log2(n),
    "O(n)": lambda n: float(n),
    "O(n log n)": lambda n: n * math.log2(n),
    "O(n^2)": lambda n: float(n) ** 2,
    "O(n^3)": lambda n: float(n) ** 3,
}
_TIME_CLASSES = ("O(log n)", "O(n)", "O(n log n)", "O(n^2)", "O(n^3)")
_SPACE_CLASSES = ("O(log n)", "O(n)", "O(n^2)")

_HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#ifdef _WIN32
#include <windows.h>
#include <malloc.h>
#define BLOCK_SIZE(p) _msize(p)
static double now_ms(void) {
    LARGE_INTEGER f, c;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&c);
    return 1000.0 * (double)c.QuadPart / (double)f.QuadPart;
}
#else
#include <malloc.h>
#define BLOCK_SIZE(p) malloc_usable_size(p)
static double now_ms(void) {
    struct timespec t;
    timespec_get(&t, TIME_UTC);
    return 1000.0 * (double)t.tv_sec + (double)t.tv_nsec / 1e6;
}
#endif
void *__real_malloc(size_t);
void *__real_calloc(size_t, size_t);
void *__real_realloc(void *, size_t);
void __real_free(void *);
static unsigned long long steps;
static int paused;
static char *stack_base, *stack_low;
static size_t heap_now, peak;
static double started;

static void update_peak(void) {
    size_t total = heap_now + (size_t)(stack_base - stack_low);
    if (total > peak) peak = total;
}
void __sanitizer_cov_trace_pc(void) {
    char *here = (char *)__builtin_frame_address(0);
    if (!paused) steps++;
    if (!stack_base) stack_base = stack_low = here;
    if (here > stack_base) return;
    stack_low = here;
    update_peak();
}
void examflow_pause(void) { paused++; }
void examflow_resume(void) { paused--; }
static void *grown(void *p) {
    if (p) heap_now += BLOCK_SIZE(p);
    update_peak();
    return p;
}
void *__wrap_malloc(size_t n) { return grown(__real_malloc(n)); }
void *__wrap_calloc(size_t a, size_t b) { return grown(__real_calloc(a, b)); }
void *__wrap_realloc(void *p, size_t n) {
    size_t old = p ? BLOCK_SIZE(p) : 0;
    void *q = __real_realloc(p, n);
    if (q || n == 0) heap_now -= old;
    return grown(q);
}
void __wrap_free(void *p) {
    if (p) heap_now -= BLOCK_SIZE(p);
    __real_free(p);
}
__attribute__((constructor)) static void begin(void) { started = now_ms(); }
__attribute__((destructor)) static void finish(void) {
    double elapsed = now_ms() - started;
    FILE *f = fopen("examflow_metrics.txt", "w");
    if (!f) return;
    fprintf(f, "%llu %llu %.4f", steps, (unsigned long long)peak, elapsed);
    fclose(f);
}
"""


def infer_input_template(test_cases):
    """Test girdilerinin biçiminden büyüyen girdi şablonunu çıkar."""
    templates = set()
    for test_case in test_cases:
        tokens = str(test_case.get("input_text", "")).split()
        if not tokens:
            return ""
        try:
            numbers = [int(token) for token in tokens]
        except ValueError:
            if len(tokens) != 1:
                return ""
            templates.add("{metin}")
            continue
        if len(numbers) == 1:
            templates.add("{n}")
        elif numbers[0] == len(numbers) - 1:
            templates.add("{n}\n{dizi}")
        elif numbers[0] == len(numbers) - 2:
            values = numbers[1:-1]
            templates.add(
                "{n}\n{sirali}\n{x}"
                if values == sorted(values)
                else "{n}\n{dizi}\n{x}"
            )
        else:
            return ""
    if templates == {"{n}\n{sirali}\n{x}", "{n}\n{dizi}\n{x}"}:
        return "{n}\n{dizi}\n{x}"
    return templates.pop() if len(templates) == 1 else ""


def render_input(template, size):
    ordered = [2 * index for index in range(size)]
    shuffled = ordered[:]
    random.Random(size).shuffle(shuffled)
    values = {
        "{n}": str(size),
        "{dizi}": " ".join(map(str, shuffled)),
        "{sirali}": " ".join(map(str, ordered)),
        # Dizide bulunmayan değer: aramalarda en kötü durum.
        "{x}": str(2 * size + 1),
        "{metin}": "a" * size,
    }
    text = template.replace("\r\n", "\n")
    for placeholder, value in values.items():
        text = text.replace(placeholder, value)
    return text + "\n"


def measure_complexity(source_code, template, compiler, workdir, env=None):
    """Ölçüm sonucunu, ölçüm yapılamazsa None döndür."""
    if not template:
        return None
    executable = _build(source_code, compiler, workdir, env)
    if executable is None:
        return None

    deadline = time.monotonic() + TOTAL_BUDGET_SECONDS
    points = {}
    for size in SIZES:
        point = _run(executable, template, size, workdir, deadline)
        if point is None:
            break
        points[size] = point
        if point["time_ms"] > SLOW_RUN_MS:
            break
    if len(points) < 5:
        for size in SMALL_SIZES:
            if size in points:
                continue
            point = _run(executable, template, size, workdir, deadline)
            if point is None:
                break
            points[size] = point
            if point["time_ms"] > SLOW_RUN_MS:
                break
    if len(points) < 4:
        return None

    ordered = [points[size] for size in sorted(points)]
    sizes = [point["n"] for point in ordered]
    return {
        "time_complexity": classify_growth(
            sizes, [point["steps"] for point in ordered], _TIME_CLASSES, 3,
            exponential=True,
        ),
        "space_complexity": classify_growth(
            sizes, [point["memory_bytes"] for point in ordered],
            _SPACE_CLASSES, 32,
        ),
        "peak_memory_kb": math.ceil(
            max(point["memory_bytes"] for point in ordered) / 1024
        ),
        "measurements": ordered,
    }


def classify_growth(sizes, values, classes, tolerance, exponential=False):
    tail = values[len(values) // 2:]
    if max(tail) - min(tail) <= max(tolerance, 0.02 * max(tail)):
        return "O(1)"
    if exponential and values[-2] > 0:
        slope = math.log(values[-1] / values[-2]) / math.log(
            sizes[-1] / sizes[-2]
        )
        if slope > 4.5:
            return "O(2^n)"
    return min(
        classes,
        key=lambda name: _fit_error([_GROWTH[name](n) for n in sizes], values),
    )


def _fit_error(growth, values):
    """values ≈ a + b·growth (a, b ≥ 0) için bağıl hata karelerinin toplamı."""
    rows = [(1 / max(v, 1), g / max(v, 1)) for g, v in zip(growth, values)]
    s11 = sum(p * p for p, _ in rows)
    s12 = sum(p * q for p, q in rows)
    s22 = sum(q * q for _, q in rows)
    t1 = sum(p for p, _ in rows)
    t2 = sum(q for _, q in rows)
    determinant = s11 * s22 - s12 * s12
    a = b = -1
    if determinant > 1e-12 * s11 * s22:
        a = (t1 * s22 - t2 * s12) / determinant
        b = (t2 * s11 - t1 * s12) / determinant
    if a < 0 or b < 0:
        a, b = 0, t2 / s22
    return sum((a * p + b * q - 1) ** 2 for p, q in rows)


def _build(source_code, compiler, workdir, env):
    student_path = os.path.join(workdir, "measured.c")
    harness_path = os.path.join(workdir, "harness.c")
    student_object = os.path.join(workdir, "measured.o")
    executable = os.path.join(workdir, "measured.exe")
    with open(student_path, "w", encoding="utf-8", newline="\n") as source_file:
        source_file.write(
            "void examflow_pause(void);void examflow_resume(void);\n"
            "#line 1\n" + _exclude_input_reading(source_code)
        )
    with open(harness_path, "w", encoding="utf-8", newline="\n") as source_file:
        source_file.write(_HARNESS)
    commands = (
        [
            compiler, "-std=c11", "-O0", "-w",
            "-fsanitize-coverage=trace-pc",
            # Sabit boyutlu dizi taşarsa büyük girdilerle ölçümü durdur.
            "-fsanitize=bounds", "-fsanitize-undefined-trap-on-error",
            "-c", student_path, "-o", student_object,
        ],
        [
            compiler, "-O1", "-w", harness_path, student_object,
            "-Wl,--wrap=malloc,--wrap=calloc,--wrap=realloc,--wrap=free",
            "-o", executable, "-lm",
        ],
    )
    for command in commands:
        try:
            process = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                input=b"",
                timeout=10,
                check=False,
                cwd=workdir,
                env=env,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if process.returncode != 0:
            return None
    return executable if os.path.exists(executable) else None


def _run(executable, template, size, workdir, deadline):
    timeout = min(RUN_TIMEOUT_SECONDS, deadline - time.monotonic())
    if timeout <= 0:
        return None
    metrics_path = os.path.join(workdir, METRICS_FILE)
    if os.path.exists(metrics_path):
        os.remove(metrics_path)
    try:
        process = subprocess.run(
            [executable],
            input=render_input(template, size),
            text=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            cwd=workdir,
        )
        if process.returncode != 0:
            return None
        with open(metrics_path, "r", encoding="ascii") as metrics_file:
            steps, memory, elapsed = metrics_file.read().split()
        return {
            "n": size,
            "steps": int(steps),
            "memory_bytes": int(memory),
            "time_ms": round(float(elapsed), 3),
        }
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _mask(source_code):
    """Yorum ve metinleri, konumları bozmadan boşlukla değiştir."""
    return re.sub(
        r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|/\*.*?\*/|//[^\n]*',
        lambda match: re.sub(r"[^\n]", " ", match.group(0)),
        source_code,
        flags=re.DOTALL,
    )


_READ_LOOP = re.compile(
    r"\bfor\s*\([^;(){}]*;[^;(){}]*;[^;(){}]*\)\s*"
    r"(?P<open>\{\s*)?"
    r"(?:if\s*\(\s*scanf\s*\([^;{}]*\)\s*!=\s*1\s*\)\s*"
    r"(?:return\s*[-\w]*\s*;|\{\s*return\s*[-\w]*\s*;\s*\})"
    r"|(?:\(\s*void\s*\)\s*)?scanf\s*\([^;{}]*\)\s*;)"
    r"(?(open)\s*\})"
)


def _exclude_input_reading(source_code):
    """Yalnızca diziye girdi okuyan döngüleri algoritma adımlarına katma."""
    masked = _mask(source_code)
    pieces = []
    position = 0
    for match in _READ_LOOP.finditer(masked):
        pieces.append(source_code[position:match.start()])
        pieces.append(
            "{examflow_pause();" + source_code[match.start():match.end()]
            + "examflow_resume();}"
        )
        position = match.end()
    pieces.append(source_code[position:])
    return "".join(pieces)
